import argparse
import asyncio
from uuid import UUID

import firebase_admin
from sqlalchemy.exc import SQLAlchemyError

from app.db import create_engine, create_sessionmaker
from app.push import send_push
from app.settings import Settings


async def run(user_id: UUID, title: str, body: str) -> int:
    engine = create_engine(Settings())
    try:
        firebase_app = firebase_admin.initialize_app()
        try:
            result = await send_push(
                create_sessionmaker(engine), firebase_app, user_id, title=title, body=body
            )
        finally:
            firebase_admin.delete_app(firebase_app)
    finally:
        await engine.dispose()

    print(
        f"Принято FCM: {result.accepted}, недействительных: {result.invalid}, "
        f"ошибок: {result.failed}"
    )
    return int(result.accepted == 0 or result.failed > 0)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Отправить тестовый push зарегистрированным устройствам"
    )
    parser.add_argument("user_id", type=UUID)
    parser.add_argument("--title", default="Tusumba")
    parser.add_argument("--body", default="Тестовое уведомление")
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.user_id, args.title, args.body))
    except (SQLAlchemyError, OSError, ValueError):
        parser.exit(1, "Не удалось выполнить отправку. Проверьте настройки БД и Firebase.\n")


if __name__ == "__main__":
    raise SystemExit(main())
