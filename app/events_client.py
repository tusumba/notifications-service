import datetime as dt
from uuid import UUID

import httpx
from pydantic import BaseModel, ValidationError
from tusumba_common import InternalClient
from tusumba_contracts.types import EventStatus


class EventInfo(BaseModel):
    id: UUID
    title: str
    date: dt.date
    status: EventStatus


class EventsUnavailable(RuntimeError):
    pass


class EventsClient:
    def __init__(self, base_url: str, *, client: httpx.AsyncClient | None = None) -> None:
        self._base_url = base_url
        self._http = client

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def get_event(self, event_id: UUID) -> EventInfo | None:
        if self._http is None:
            try:
                self._http = InternalClient(base_url=self._base_url)
            except RuntimeError:
                raise EventsUnavailable("Unable to initialize the Events client") from None
        try:
            response = await self._http.get(f"/internal/events/{event_id}")
            if response.status_code == 404:
                return None
            response.raise_for_status()
            event = EventInfo.model_validate_json(response.content)
        except (httpx.HTTPError, ValidationError):
            raise EventsUnavailable("Unable to load event from Events") from None
        if event.id != event_id:
            raise EventsUnavailable("Events returned a different event")
        return event
