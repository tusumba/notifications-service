import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import firebase_admin
from fastapi import FastAPI
from faststream.rabbit import RabbitBroker
from google.auth.exceptions import GoogleAuthError
from tusumba_common import install_error_handlers

from app.api import health, v1
from app.broker import register_consumers
from app.db import create_engine, create_sessionmaker
from app.delivery import deliver_notifications
from app.events_client import EventsClient
from app.logging import configure_logging
from app.middleware import RequestIdMiddleware
from app.purchase_email import PurchaseEmails
from app.settings import Settings
from app.smtp import SmtpSettings

logger = logging.getLogger(__name__)


def load_firebase_credentials(firebase_app: firebase_admin.App) -> None:
    firebase_app.credential.get_credential()
    if not firebase_app.project_id:
        raise ValueError("Missing Firebase project ID")


async def stop_delivery(task: asyncio.Task[None], stopped: asyncio.Event) -> None:
    stopped.set()
    await task


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.service_name, settings.log_level, settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings)
        sessions = create_sessionmaker(engine)
        app.state.sessionmaker = sessions
        async with AsyncExitStack() as cleanup:
            cleanup.push_async_callback(engine.dispose)
            if settings.rabbitmq_url:
                events = EventsClient(settings.events_url)
                cleanup.push_async_callback(events.aclose)
                smtp = SmtpSettings() if settings.smtp_host else None
                firebase_app = firebase_admin.initialize_app(name=settings.service_name)
                cleanup.callback(firebase_admin.delete_app, firebase_app)
                try:
                    await asyncio.to_thread(load_firebase_credentials, firebase_app)
                except (GoogleAuthError, OSError, ValueError):
                    logger.warning("Firebase credentials unavailable; push will remain queued")
                    firebase_app = None
                broker = RabbitBroker(settings.rabbitmq_url.get_secret_value())
                register_consumers(broker, sessions, events)
                cleanup.push_async_callback(broker.stop)
                await broker.start()
                stopped = asyncio.Event()
                purchase_emails = PurchaseEmails(
                    events, settings.identity_url, settings.ticketing_url
                )
                task = asyncio.create_task(
                    deliver_notifications(
                        sessions, events, firebase_app, smtp, purchase_emails, stopped
                    )
                )
                cleanup.push_async_callback(stop_delivery, task, stopped)
            yield

    app = FastAPI(title=settings.service_name, lifespan=lifespan)
    app.state.settings = settings
    install_error_handlers(app)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(health.router)
    app.include_router(v1.router)
    return app
