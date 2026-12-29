from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from telethon import TelegramClient
from app.config import load_settings


async def main() -> None:
    settings = load_settings()
    if not settings.collector_enabled or settings.tg_api_id is None:
        print("Сначала заполните TG_API_ID и TG_API_HASH в файле .env (получить на https://my.telegram.org).")
        sys.exit(1)

    session_path = Path(settings.tg_session_name)
    if session_path.parent and str(session_path.parent) != ".":
        session_path.parent.mkdir(parents=True, exist_ok=True)

    client = TelegramClient(
        settings.tg_session_name,
        settings.tg_api_id,
        settings.tg_api_hash,
    )
    await client.start()
    me = await client.get_me()
    print(f"Успешно! Сессия '{settings.tg_session_name}.session' создана для @{me.username or me.id}.")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
