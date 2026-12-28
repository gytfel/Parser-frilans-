from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from app.config import Settings
from app.db import Database, RedditDraftRecord
from app.reddit_agent import RedditPromoterAgent

logger = logging.getLogger(__name__)


class RedditTaskStates(StatesGroup):
    waiting_subreddit = State()
    waiting_task = State()


REWRITE_PRESETS: dict[str, str] = {
    "lively": "Перепиши более живо, разговорно и по-человечески, как обычный разработчик на Reddit, убери любой налёт ИИ-текста.",
    "shorter": "Сделай текст короче на 40%, убери воду, оставь только самую суть и конкретику.",
    "soft": "Убери любое прямое упоминание продукта/ссылок, оставь 100% чистой пользы и личного опыта, чтобы точно не словить бан модераторов.",
}


def reddit_panel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✍️ Написать пост по задаче", callback_data="rd:new_post"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔍 Сканировать треды сейчас", callback_data="rd:scan_now"
                )
            ],
        ]
    )


def draft_keyboard(draft: RedditDraftRecord, *, can_publish_api: bool) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if draft.status == "pending":
        pub_label = (
            "✅ Опубликовать на Reddit"
            if can_publish_api
            else "✅ Опубликовать (нужен Reddit API)"
        )
        rows.append(
            [InlineKeyboardButton(text=pub_label, callback_data=f"rd:pub:{draft.id}")]
        )
        rows.append(
            [
                InlineKeyboardButton(text="🔄 Живее", callback_data=f"rd:rw:{draft.id}:lively"),
                InlineKeyboardButton(text="✂️ Короче", callback_data=f"rd:rw:{draft.id}:shorter"),
                InlineKeyboardButton(text="🕊 Мягче", callback_data=f"rd:rw:{draft.id}:soft"),
            ]
        )
        rows.append(
            [InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rd:rej:{draft.id}")]
        )

    link_url = draft.published_url or draft.target_url
    if link_url:
        link_text = (
            "🌐 Открыть опубликованное"
            if draft.published_url
            else ("🔗 Открыть тред на Reddit" if draft.kind == "comment" else "🔗 Открыть r/" + draft.subreddit)
        )
        rows.append([InlineKeyboardButton(text=link_text, url=link_url)])

    return InlineKeyboardMarkup(inline_keyboard=rows)


def render_draft_text(draft: RedditDraftRecord) -> str:
    kind_label = "📝 Пост на Reddit" if draft.kind == "post" else "💬 Комментарий на Reddit"
    status_badge = {
        "pending": "⏳ Ожидает одобрения",
        "published": "✅ Опубликовано",
        "rejected": "🗑 Отклонено",
    }.get(draft.status, draft.status)

    lines = [
        f"<b>{kind_label} #{draft.id}</b> — <code>r/{html.escape(draft.subreddit)}</code>",
        f"Статус: <b>{status_badge}</b>",
    ]
    if draft.kind == "comment" and draft.target_title:
        lines.append(f"🎯 <b>Тред:</b> {html.escape(draft.target_title[:160])}")
    if draft.kind == "post":
        lines.append(f"\n<b>Заголовок:</b>\n<code>{html.escape(draft.title)}</code>")

    body_preview = draft.body
    if len(body_preview) > 2800:
        body_preview = body_preview[:2797].rstrip() + "..."
    lines.append(f"\n<b>Текст:</b>\n{html.escape(body_preview)}")

    if draft.rules_note:
        lines.append(f"\n⚠️ <i>Проверка правил: {html.escape(draft.rules_note)}</i>")

    return "\n".join(lines)


def build_reddit_router(
    *,
    db: Database,
    settings: Settings,
    agent: RedditPromoterAgent,
) -> Router:
    router = Router()

    def _is_admin(user_id: int | None) -> bool:
        return user_id is not None and user_id in settings.admin_ids

    @router.message(Command("reddit"))
    async def cmd_reddit_panel(message: Message, state: FSMContext) -> None:
        if not _is_admin(message.from_user.id if message.from_user else None):
            return
        await state.clear()
        subs = settings.load_reddit_subreddits()
        pub_24h = await db.count_reddit_published_last_24h()
        api_status = "✅ Подключён (публикация в 1 клик)" if settings.reddit_publish_enabled else "📝 Только черновики (добавьте ключи Reddit в .env для автопубликации)"
        llm_status = (
            f"✅ {settings.llm_provider} ({settings.llm_model})"
            if settings.llm_api_key.strip() and settings.llm_provider != "heuristic"
            else "⚠️ Шаблонный режим (добавьте LLM_API_KEY в .env для ИИ-генерации)"
        )
        subs_text = ", ".join(f"r/{s}" for s in subs) if subs else "не заданы"

        await message.answer(
            "🤖 <b>Reddit ИИ-агент продвижения</b>\n\n"
            f"• Reddit API: {api_status}\n"
            f"• ИИ-модель: {html.escape(llm_status)}\n"
            f"• Опубликовано за 24ч: <b>{pub_24h} / {settings.reddit_max_publishes_per_day}</b>\n"
            f"• Сабреддиты: {html.escape(subs_text)}\n\n"
            "Быстрые команды:\n"
            "• <code>/reddit_post SideProject Расскажи про моего бота...</code>\n"
            "• <code>/reddit_scan</code> — найти свежие вопросы на Reddit",
            reply_markup=reddit_panel_keyboard(),
        )

    @router.message(Command("reddit_post"))
    async def cmd_reddit_post(message: Message, command: CommandObject) -> None:
        if not _is_admin(message.from_user.id if message.from_user else None):
            return
        raw = (command.args or "").strip()
        parts = raw.split(maxsplit=1)
        if len(parts) < 2:
            await message.answer(
                "Использование:\n"
                "<code>/reddit_post SideProject Расскажи честно как я сделал Python-бота с ИИ-фильтром для фриланс-чатов</code>"
            )
            return
        subreddit, task = parts[0], parts[1]
        status_msg = await message.answer(
            f"⏳ Изучаю правила и топ-посты <code>r/{html.escape(subreddit.removeprefix('r/'))}</code>, пишу черновик..."
        )
        draft = await agent.draft_post_from_task(subreddit, task)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    @router.message(Command("reddit_scan"))
    async def cmd_reddit_scan(message: Message) -> None:
        if not _is_admin(message.from_user.id if message.from_user else None):
            return
        await _run_manual_scan(message)

    async def _run_manual_scan(target: Message) -> None:
        subs = settings.load_reddit_subreddits()
        if not subs:
            await target.answer(
                "Список сабреддитов пуст. Добавьте их в файл <code>reddit_subreddits.txt</code>."
            )
            return
        status_msg = await target.answer(
            f"🔍 Сканирую {len(subs)} сабреддит(ов) на свежие релевантные вопросы..."
        )
        drafts = await agent.scan_subreddits_and_draft(subs, max_drafts=3)
        if not drafts:
            await status_msg.edit_text(
                "Пока нет новых подходящих тредов (либо Reddit ограничил анонимный запрос — "
                "при подключённом OAuth сканирование стабильнее)."
            )
            return
        await status_msg.edit_text(f"✅ Найдено подходящих тредов: <b>{len(drafts)}</b>. Отправляю черновики:")
        for draft in drafts:
            await target.answer(
                render_draft_text(draft),
                reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.callback_query(F.data == "rd:scan_now")
    async def cb_scan_now(callback: CallbackQuery) -> None:
        if not _is_admin(callback.from_user.id if callback.from_user else None):
            await callback.answer("Только для администратора", show_alert=True)
            return
        await callback.answer("Запускаю скан...")
        if callback.message:
            await _run_manual_scan(callback.message)

    @router.callback_query(F.data == "rd:new_post")
    async def cb_new_post(callback: CallbackQuery, state: FSMContext) -> None:
        if not _is_admin(callback.from_user.id if callback.from_user else None):
            await callback.answer("Только для администратора", show_alert=True)
            return
        await state.set_state(RedditTaskStates.waiting_subreddit)
        if callback.message:
            await callback.message.answer(
                "📌 В какой сабреддит пишем пост? Отправь название (например: <code>SideProject</code> или <code>TelegramBots</code>)."
            )
        await callback.answer()

    @router.message(RedditTaskStates.waiting_subreddit)
    async def fsm_got_subreddit(message: Message, state: FSMContext) -> None:
        if not _is_admin(message.from_user.id if message.from_user else None):
            await state.clear()
            return
        sub = (message.text or "").strip().removeprefix("r/").removeprefix("/r/").strip("/")
        if not sub or " " in sub:
            await message.answer("Введите одно название сабреддита без пробелов, например: <code>SideProject</code>")
            return
        await state.update_data(subreddit=sub)
        await state.set_state(RedditTaskStates.waiting_task)
        await message.answer(
            f"✍️ Опиши задачу для поста в <code>r/{html.escape(sub)}</code> (можно по-русски — "
            "агент сам напишет на нужном языке с учётом правил сабреддита).\n\n"
            "Например: <i>Расскажи, как я за выходные сделал Python-бота с ИИ-фильтром спама "
            "для поиска фриланс-заказов и спроси у сообщества, какие фичи добавить</i>."
        )

    @router.message(RedditTaskStates.waiting_task)
    async def fsm_got_task(message: Message, state: FSMContext) -> None:
        if not _is_admin(message.from_user.id if message.from_user else None):
            await state.clear()
            return
        task = (message.text or "").strip()
        if len(task) < 10:
            await message.answer("Опиши задачу чуть подробнее (хотя бы 10 символов).")
            return
        data = await state.get_data()
        sub = str(data.get("subreddit") or "SideProject")
        await state.clear()

        status_msg = await message.answer(
            f"⏳ Читаю правила <code>r/{html.escape(sub)}</code> и готовлю черновик..."
        )
        draft = await agent.draft_post_from_task(sub, task)
        await status_msg.edit_text(
            render_draft_text(draft),
            reply_markup=draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled),
            disable_web_page_preview=True,
        )

    @router.callback_query(F.data.startswith("rd:pub:"))
    async def cb_publish_draft(callback: CallbackQuery) -> None:
        if not _is_admin(callback.from_user.id if callback.from_user else None):
            await callback.answer("Только для администратора", show_alert=True)
            return
        assert callback.data is not None
        draft_id = int(callback.data.split(":")[2])
        ok, info = await agent.publish_draft(draft_id)
        if not ok:
            await callback.answer(info[:190], show_alert=True)
            return
        updated = await db.get_reddit_draft(draft_id)
        if updated and callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )
        await callback.answer("Опубликовано на Reddit!", show_alert=True)

    @router.callback_query(F.data.startswith("rd:rw:"))
    async def cb_rewrite_draft(callback: CallbackQuery) -> None:
        if not _is_admin(callback.from_user.id if callback.from_user else None):
            await callback.answer("Только для администратора", show_alert=True)
            return
        assert callback.data is not None
        parts = callback.data.split(":")
        draft_id = int(parts[2])
        preset = parts[3]
        instruction = REWRITE_PRESETS.get(preset, REWRITE_PRESETS["lively"])
        await callback.answer("Переписываю черновик...")

        updated = await agent.rewrite_draft(draft_id, instruction)
        if updated is None:
            await callback.answer("Черновик уже нельзя редактировать", show_alert=True)
            return
        if callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )

    @router.callback_query(F.data.startswith("rd:rej:"))
    async def cb_reject_draft(callback: CallbackQuery) -> None:
        if not _is_admin(callback.from_user.id if callback.from_user else None):
            await callback.answer("Только для администратора", show_alert=True)
            return
        assert callback.data is not None
        draft_id = int(callback.data.split(":")[2])
        await db.set_reddit_draft_status(draft_id, "rejected")
        updated = await db.get_reddit_draft(draft_id)
        if updated and callback.message:
            await callback.message.edit_text(
                render_draft_text(updated),
                reply_markup=draft_keyboard(updated, can_publish_api=settings.reddit_publish_enabled),
                disable_web_page_preview=True,
            )
        await callback.answer("Черновик отклонён")

    return router


async def run_reddit_scanner(
    *,
    bot: Bot,
    settings: Settings,
    agent: RedditPromoterAgent,
    stop_event: asyncio.Event,
) -> None:
    interval_min = settings.reddit_scan_interval_minutes
    if interval_min <= 0 or not settings.admin_ids:
        logger.info(
            "Background Reddit scanner disabled (REDDIT_SCAN_INTERVAL_MINUTES=%s). "
            "Use /reddit or /reddit_scan manually.",
            interval_min,
        )
        return

    logger.info("Background Reddit scanner started (every %d min)", interval_min)
    while not stop_event.is_set():
        try:
            drafts = await agent.scan_subreddits_and_draft(max_drafts=2)
            for draft in drafts:
                text = render_draft_text(draft)
                markup = draft_keyboard(draft, can_publish_api=settings.reddit_publish_enabled)
                for admin_id in settings.admin_ids:
                    try:
                        await bot.send_message(
                            admin_id,
                            text,
                            reply_markup=markup,
                            disable_web_page_preview=True,
                        )
                    except Exception as exc:
                        logger.warning("Failed sending Reddit draft to admin %s: %s", admin_id, exc)
        except Exception as exc:
            logger.exception("Reddit background scanner error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_min * 60)
        except asyncio.TimeoutError:
            pass
    logger.info("Background Reddit scanner stopped")
