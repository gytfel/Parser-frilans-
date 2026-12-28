from __future__ import annotations

import asyncio
import html
import logging
from dataclasses import dataclass
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.categories import CATEGORY_BY_CODE
from app.classifier import OrderClassifier, make_dedup_hash
from app.config import Settings
from app.db import Database, OrderRecord, UserRecord, utc_now

logger = logging.getLogger(__name__)


@dataclass
class IncomingMessage:
    source_chat: str
    source_message_id: int
    text: str
    message_link: str | None = None
    author_username: str | None = None
    author_id: int | None = None


def matches_user(order: OrderRecord, user: UserRecord) -> bool:
    if not user.is_active:
        return False

    lowered = order.raw_text.lower()
    for stop in user.stop_words:
        if stop and stop in lowered:
            return False

    if order.category and order.category in user.categories:
        return True

    for kw in user.keywords:
        if kw and kw in lowered:
            return True

    return False


def format_order_card(
    order: OrderRecord,
    *,
    is_delayed_free: bool,
    free_delay_minutes: int,
    for_channel: bool = False,
    bot_username: str | None = None,
) -> tuple[str, InlineKeyboardMarkup | None]:
    cat = CATEGORY_BY_CODE.get(order.category or "")
    cat_label = cat.label if cat else "📌 Заказ"

    body = order.raw_text.strip()
    if len(body) > 900:
        body = body[:897].rstrip() + "..."

    lines = [
        f"<b>{html.escape(cat_label)}</b>",
        f"💰 <b>Бюджет:</b> {html.escape(order.budget)}",
    ]
    if order.summary:
        lines.append(f"📝 <b>Суть:</b> {html.escape(order.summary)}")

    lines.append("")
    lines.append(html.escape(body))

    if not for_channel and order.source_chat:
        lines.append("")
        lines.append(f"<i>Источник: {html.escape(order.source_chat)}</i>")

    if is_delayed_free and not for_channel:
        lines.append(
            f"\n⏱ <i>Отправлено с задержкой {free_delay_minutes} мин (Free). "
            f"В PRO заказы приходят мгновенно.</i>"
        )
    elif for_channel:
        lines.append(
            "\n⚡️ <i>В канале заказы выходят с задержкой. "
            "Мгновенные уведомления по твоей профессии — в боте ниже.</i>"
        )

    buttons: list[list[InlineKeyboardButton]] = []
    if for_channel:
        if bot_username:
            buttons.append(
                [
                    InlineKeyboardButton(
                        text="⚡️ Получать заказы мгновенно",
                        url=f"https://t.me/{bot_username}?start=channel",
                    )
                ]
            )
    else:
        action_row: list[InlineKeyboardButton] = []
        if order.author_username:
            action_row.append(
                InlineKeyboardButton(
                    text="✉️ Написать заказчику",
                    url=f"https://t.me/{order.author_username.lstrip('@')}",
                )
            )
        if order.message_link:
            action_row.append(
                InlineKeyboardButton(
                    text="🔗 Оригинал",
                    url=order.message_link,
                )
            )
        if action_row:
            buttons.append(action_row)
        if is_delayed_free:
            buttons.append(
                [
                    InlineKeyboardButton(
                        text="⚡️ Убрать задержку (PRO)",
                        callback_data="open_pro",
                    )
                ]
            )

    markup = InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    return "\n".join(lines), markup


class OrderPipeline:
    def __init__(
        self,
        *,
        db: Database,
        classifier: OrderClassifier,
        settings: Settings,
        bot: Bot | None = None,
        bot_username: str | None = None,
    ) -> None:
        self.db = db
        self.classifier = classifier
        self.settings = settings
        self.bot = bot
        self.bot_username = bot_username

    async def process_incoming(self, msg: IncomingMessage) -> dict[str, object]:
        text = (msg.text or "").strip()
        if not text:
            return {"status": "empty"}

        dedup_hash = make_dedup_hash(text)
        if await self.db.has_dedup_hash(dedup_hash):
            return {"status": "duplicate"}

        result = await self.classifier.classify(text)
        order = await self.db.save_order(
            dedup_hash=dedup_hash,
            source_chat=msg.source_chat,
            source_message_id=msg.source_message_id,
            message_link=msg.message_link,
            author_username=msg.author_username,
            author_id=msg.author_id,
            raw_text=text,
            category=result.category,
            summary=result.summary,
            budget=result.budget,
            is_real_order=result.is_order,
        )
        if order is None:
            return {"status": "duplicate"}

        if not order.is_real_order:
            return {
                "status": "filtered",
                "reason": result.reason,
                "order_id": order.id,
            }

        now = utc_now()
        users = await self.db.list_active_users()
        sent_pro = 0
        queued_free = 0
        skipped_quota = 0

        for user in users:
            if not matches_user(order, user):
                continue

            if user.is_pro(now):
                delivered = await self._send_to_user(
                    user.user_id, order, is_delayed_free=False
                )
                if delivered:
                    sent_pro += 1
            else:
                allowed = await self.db.consume_free_quota(
                    user.user_id, self.settings.free_daily_limit, now
                )
                if not allowed:
                    skipped_quota += 1
                    continue

                if self.settings.free_delay_minutes <= 0:
                    await self._send_to_user(user.user_id, order, is_delayed_free=True)
                    queued_free += 1
                else:
                    deliver_at = now + timedelta(minutes=self.settings.free_delay_minutes)
                    await self.db.queue_delivery(
                        order_id=order.id,
                        target_type="user",
                        target_id=str(user.user_id),
                        deliver_at=deliver_at,
                        is_delayed_free=True,
                    )
                    queued_free += 1

        queued_channel = False
        channel_id = self.settings.showcase_channel_id.strip()
        if channel_id:
            deliver_at = now + timedelta(minutes=max(0, self.settings.showcase_delay_minutes))
            await self.db.queue_delivery(
                order_id=order.id,
                target_type="channel",
                target_id=channel_id,
                deliver_at=deliver_at,
                is_delayed_free=False,
            )
            queued_channel = True

        return {
            "status": "accepted",
            "order_id": order.id,
            "category": order.category,
            "budget": order.budget,
            "summary": order.summary,
            "sent_pro": sent_pro,
            "queued_free": queued_free,
            "skipped_quota": skipped_quota,
            "queued_channel": queued_channel,
        }

    async def _send_to_user(
        self, user_id: int, order: OrderRecord, *, is_delayed_free: bool
    ) -> bool:
        if self.bot is None:
            return True
        text, markup = format_order_card(
            order,
            is_delayed_free=is_delayed_free,
            free_delay_minutes=self.settings.free_delay_minutes,
            for_channel=False,
            bot_username=self.bot_username,
        )
        try:
            await self.bot.send_message(
                chat_id=user_id,
                text=text,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            return True
        except TelegramForbiddenError:
            logger.info("User %s blocked the bot; pausing alerts", user_id)
            await self.db.set_active(user_id, False)
            return False
        except TelegramBadRequest as exc:
            logger.warning("Failed sending order %s to user %s: %s", order.id, user_id, exc)
            return False
        except Exception as exc:
            logger.exception("Unexpected error sending order %s to user %s: %s", order.id, user_id, exc)
            return False

    async def _send_to_channel(self, channel_id: str, order: OrderRecord) -> bool:
        if self.bot is None:
            return True
        text, markup = format_order_card(
            order,
            is_delayed_free=False,
            free_delay_minutes=self.settings.free_delay_minutes,
            for_channel=True,
            bot_username=self.bot_username,
        )
        chat_target: int | str = (
            int(channel_id) if channel_id.lstrip("-").isdigit() else channel_id
        )
        try:
            await self.bot.send_message(
                chat_id=chat_target,
                text=text,
                reply_markup=markup,
                disable_web_page_preview=True,
            )
            return True
        except Exception as exc:
            logger.warning("Failed posting order %s to channel %s: %s", order.id, channel_id, exc)
            return False

    async def dispatch_due_once(self) -> int:
        due = await self.db.fetch_due_deliveries()
        processed = 0
        for item in due:
            order = await self.db.get_order(item.order_id)
            if order is None:
                await self.db.mark_delivery_sent(item.id)
                continue

            if item.target_type == "user":
                user_id = int(item.target_id)
                user = await self.db.get_user(user_id)
                if user and user.is_active:
                    await self._send_to_user(
                        user_id, order, is_delayed_free=item.is_delayed_free
                    )
            elif item.target_type == "channel":
                await self._send_to_channel(item.target_id, order)

            await self.db.mark_delivery_sent(item.id)
            processed += 1
        return processed

    async def run_delayed_worker(self, stop_event: asyncio.Event) -> None:
        logger.info("Delayed delivery worker started")
        while not stop_event.is_set():
            try:
                await self.dispatch_due_once()
            except Exception as exc:
                logger.exception("Delayed worker error: %s", exc)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=15.0)
            except asyncio.TimeoutError:
                pass
        logger.info("Delayed delivery worker stopped")
