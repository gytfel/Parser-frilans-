from __future__ import annotations

import asyncio
import logging

from telethon import TelegramClient, events

from app.config import Settings
from app.dispatcher import IncomingMessage, OrderPipeline

logger = logging.getLogger(__name__)


def _build_message_link(chat, message_id: int) -> str | None:
    username = getattr(chat, "username", None)
    if username:
        return f"https://t.me/{username}/{message_id}"
    chat_id = getattr(chat, "id", None)
    if chat_id:
        bare = str(chat_id).removeprefix("-100").lstrip("-")
        return f"https://t.me/c/{bare}/{message_id}"
    return None


async def run_collector(
    settings: Settings,
    pipeline: OrderPipeline,
    stop_event: asyncio.Event,
) -> None:
    if not settings.collector_enabled:
        logger.info(
            "Userbot collector disabled (TG_API_ID / TG_API_HASH not set). "
            "You can still test the bot via /simulate."
        )
        return

    sources = settings.load_sources()
    if not sources:
        logger.warning(
            "No chats configured in %s. Add public chat @usernames to start live collection.",
            settings.sources_file,
        )
        return

    assert settings.tg_api_id is not None
    client = TelegramClient(
        settings.tg_session_name,
        settings.tg_api_id,
        settings.tg_api_hash,
    )

    await client.connect()
    if not await client.is_user_authorized():
        logger.warning(
            "Userbot session '%s' is not authorized yet. "
            "Run 'py scripts/auth_userbot.py' once to log in.",
            settings.tg_session_name,
        )
        await client.disconnect()
        return

    @client.on(events.NewMessage(chats=sources))
    async def on_new_message(event: events.NewMessage.Event) -> None:
        text = (event.raw_text or "").strip()
        if not text:
            return
        try:
            chat = await event.get_chat()
            sender = await event.get_sender()
            chat_title = (
                f"@{chat.username}"
                if getattr(chat, "username", None)
                else getattr(chat, "title", str(event.chat_id))
            )
            author_username = getattr(sender, "username", None)
            author_id = getattr(sender, "id", None)
            msg = IncomingMessage(
                source_chat=chat_title,
                source_message_id=event.id,
                text=text,
                message_link=_build_message_link(chat, event.id),
                author_username=author_username,
                author_id=author_id,
            )
            result = await pipeline.process_incoming(msg)
            logger.info(
                "Processed message %s from %s -> %s",
                event.id,
                chat_title,
                result.get("status"),
            )
        except Exception as exc:
            logger.exception("Error handling message %s: %s", event.id, exc)

    logger.info("Userbot collector listening to %d chat(s)", len(sources))
    try:
        await stop_event.wait()
    finally:
        await client.disconnect()
        logger.info("Userbot collector stopped")
