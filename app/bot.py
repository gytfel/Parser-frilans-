from __future__ import annotations

import html
import logging
from typing import Callable

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
    ReplyKeyboardMarkup,
)

from app.categories import CATEGORIES, CATEGORY_BY_CODE
from app.config import Settings
from app.db import Database, UserRecord
from app.dispatcher import IncomingMessage, OrderPipeline

logger = logging.getLogger(__name__)


class FilterStates(StatesGroup):
    waiting_keywords = State()
    waiting_stop_words = State()


def main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🎯 Категории"), KeyboardButton(text="🔎 Фильтры")],
            [KeyboardButton(text="⚡️ PRO подписка"), KeyboardButton(text="🎁 Рефералка")],
            [KeyboardButton(text="👤 Профиль")],
        ],
        resize_keyboard=True,
    )


def categories_keyboard(selected: list[str]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for cat in CATEGORIES:
        mark = "✅" if cat.code in selected else "⬜"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {cat.label}",
                    callback_data=f"cat:{cat.code}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def filters_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ Задать ключевые слова", callback_data="flt:set_kw"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🚫 Задать стоп-слова", callback_data="flt:set_sw"
                )
            ],
            [
                InlineKeyboardButton(text="🗑 Очистить ключевые", callback_data="flt:clear_kw"),
                InlineKeyboardButton(text="🗑 Очистить стоп-слова", callback_data="flt:clear_sw"),
            ],
        ]
    )


def pro_plans_keyboard(settings: Settings) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"⭐️ 7 дней PRO — {settings.pro_7d_stars} Stars",
                    callback_data="buy:7",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🔥 30 дней PRO — {settings.pro_30d_stars} Stars",
                    callback_data="buy:30",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"💎 90 дней PRO — {settings.pro_90d_stars} Stars",
                    callback_data="buy:90",
                )
            ],
        ]
    )


def profile_keyboard(is_active: bool) -> InlineKeyboardMarkup:
    toggle_text = "⏸ Приостановить уведомления" if is_active else "▶️ Включить уведомления"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=toggle_text, callback_data="profile:toggle_active")],
            [InlineKeyboardButton(text="⚡️ Продлить PRO", callback_data="open_pro")],
        ]
    )


def render_profile_text(user: UserRecord, settings: Settings) -> str:
    if user.is_pro():
        assert user.pro_until is not None
        status = f"⚡️ <b>PRO</b> (до {user.pro_until.strftime('%d.%m.%Y %H:%M UTC')})"
    else:
        status = (
            f"🆓 <b>Бесплатный</b> (задержка {settings.free_delay_minutes} мин, "
            f"до {settings.free_daily_limit} заказов/день)"
        )

    cats = (
        ", ".join(
            CATEGORY_BY_CODE[c].label for c in user.categories if c in CATEGORY_BY_CODE
        )
        or "не выбраны"
    )
    kws = ", ".join(user.keywords) if user.keywords else "не заданы"
    sws = ", ".join(user.stop_words) if user.stop_words else "не заданы"
    alerts = "✅ Включены" if user.is_active else "⏸ На паузе"

    return (
        f"👤 <b>Ваш профиль</b>\n\n"
        f"• Тариф: {status}\n"
        f"• Уведомления: {alerts}\n"
        f"• Категории: {html.escape(cats)}\n"
        f"• Ключевые слова: {html.escape(kws)}\n"
        f"• Стоп-слова: {html.escape(sws)}\n"
        f"• Приглашено друзей: <b>{user.referrals_count}</b>"
    )


def build_router(
    *,
    db: Database,
    settings: Settings,
    pipeline: OrderPipeline,
    get_bot_username: Callable[[], str],
) -> Router:
    router = Router()

    def _plan_stars(days: int) -> int | None:
        return {
            7: settings.pro_7d_stars,
            30: settings.pro_30d_stars,
            90: settings.pro_90d_stars,
        }.get(days)

    @router.message(CommandStart())
    async def cmd_start(message: Message, command: CommandObject, state: FSMContext) -> None:
        await state.clear()
        assert message.from_user is not None

        referred_by: int | None = None
        arg = (command.args or "").strip()
        if arg.startswith("ref_"):
            raw_id = arg[4:]
            if raw_id.isdigit():
                referred_by = int(raw_id)

        user, is_new, referral_applied = await db.register_or_get_user(
            user_id=message.from_user.id,
            username=message.from_user.username,
            referred_by=referred_by,
            referral_bonus_days=settings.referral_bonus_days,
        )

        welcome = [
            "👋 <b>Привет! Я радар фриланс-заказов с ИИ-фильтром.</b>",
            "",
            "Я мониторю Telegram-чаты 24/7, отсеиваю спам и саморекламу исполнителей "
            "и присылаю только реальные запросы от заказчиков.",
        ]
        if referral_applied:
            welcome.append(
                f"\n🎁 <b>Бонус по приглашению активирован:</b> вам начислено "
                f"<b>+{settings.referral_bonus_days} дней PRO</b> (мгновенные заказы)!"
            )
            if referred_by and message.bot:
                try:
                    await message.bot.send_message(
                        referred_by,
                        f"🎉 По вашей ссылке пришёл новый пользователь! "
                        f"Вам начислено <b>+{settings.referral_bonus_days} дней PRO</b>.",
                    )
                except Exception:
                    pass

        welcome.append("\n👇 Выберите интересные категории, чтобы начать получать заказы:")

        await message.answer(
            "\n".join(welcome),
            reply_markup=main_menu_keyboard(),
        )
        await message.answer(
            "🎯 <b>Выберите направления:</b>",
            reply_markup=categories_keyboard(user.categories),
        )

    @router.message(F.text == "🎯 Категории")
    async def open_categories(message: Message, state: FSMContext) -> None:
        await state.clear()
        assert message.from_user is not None
        user, _, _ = await db.register_or_get_user(
            message.from_user.id, message.from_user.username
        )
        await message.answer(
            "🎯 <b>Выберите категории заказов</b> (нажимайте для включения/выключения):",
            reply_markup=categories_keyboard(user.categories),
        )

    @router.callback_query(F.data.startswith("cat:"))
    async def toggle_category_cb(callback: CallbackQuery) -> None:
        assert callback.data is not None and callback.from_user is not None
        code = callback.data.split(":", 1)[1]
        if code not in CATEGORY_BY_CODE:
            await callback.answer("Неизвестная категория", show_alert=True)
            return
        updated = await db.toggle_category(callback.from_user.id, code)
        if callback.message:
            await callback.message.edit_reply_markup(
                reply_markup=categories_keyboard(updated)
            )
        await callback.answer("Обновлено")

    @router.message(F.text == "🔎 Фильтры")
    async def open_filters(message: Message, state: FSMContext) -> None:
        await state.clear()
        assert message.from_user is not None
        user, _, _ = await db.register_or_get_user(
            message.from_user.id, message.from_user.username
        )
        kws = ", ".join(user.keywords) if user.keywords else "не заданы"
        sws = ", ".join(user.stop_words) if user.stop_words else "не заданы"
        await message.answer(
            "🔎 <b>Персональные фильтры</b>\n\n"
            f"• <b>Ключевые слова:</b> {html.escape(kws)}\n"
            "  <i>Пришлём заказ, если в тексте есть любое из этих слов.</i>\n\n"
            f"• <b>Стоп-слова:</b> {html.escape(sws)}\n"
            "  <i>Скроем заказ, если в тексте встретится стоп-слово.</i>",
            reply_markup=filters_keyboard(),
        )

    @router.callback_query(F.data == "flt:set_kw")
    async def ask_keywords(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(FilterStates.waiting_keywords)
        if callback.message:
            await callback.message.answer(
                "✍️ Отправьте ключевые слова через запятую (до 20 шт.).\n"
                "Например: <code>python, парсер, telegram бот, fastapi</code>"
            )
        await callback.answer()

    @router.callback_query(F.data == "flt:set_sw")
    async def ask_stop_words(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(FilterStates.waiting_stop_words)
        if callback.message:
            await callback.message.answer(
                "🚫 Отправьте стоп-слова через запятую (до 20 шт.).\n"
                "Например: <code>бартер, бесплатно, за отзыв, 1с</code>"
            )
        await callback.answer()

    @router.callback_query(F.data == "flt:clear_kw")
    async def clear_keywords(callback: CallbackQuery) -> None:
        assert callback.from_user is not None
        await db.set_keywords(callback.from_user.id, [])
        await callback.answer("Ключевые слова очищены", show_alert=True)

    @router.callback_query(F.data == "flt:clear_sw")
    async def clear_stop_words(callback: CallbackQuery) -> None:
        assert callback.from_user is not None
        await db.set_stop_words(callback.from_user.id, [])
        await callback.answer("Стоп-слова очищены", show_alert=True)

    @router.message(FilterStates.waiting_keywords)
    async def save_keywords(message: Message, state: FSMContext) -> None:
        assert message.from_user is not None
        parts = [p.strip() for p in (message.text or "").split(",")]
        saved = await db.set_keywords(message.from_user.id, parts)
        await state.clear()
        label = ", ".join(saved) if saved else "пусто"
        await message.answer(
            f"✅ Ключевые слова сохранены: <code>{html.escape(label)}</code>",
            reply_markup=main_menu_keyboard(),
        )

    @router.message(FilterStates.waiting_stop_words)
    async def save_stop_words(message: Message, state: FSMContext) -> None:
        assert message.from_user is not None
        parts = [p.strip() for p in (message.text or "").split(",")]
        saved = await db.set_stop_words(message.from_user.id, parts)
        await state.clear()
        label = ", ".join(saved) if saved else "пусто"
        await message.answer(
            f"✅ Стоп-слова сохранены: <code>{html.escape(label)}</code>",
            reply_markup=main_menu_keyboard(),
        )

    async def _send_pro_menu(target: Message) -> None:
        await target.answer(
            "⚡️ <b>PRO подписка — будь первым в личке у заказчика</b>\n\n"
            "Что даёт PRO:\n"
            "• 🚀 <b>Мгновенные уведомления</b> (без задержки "
            f"{settings.free_delay_minutes} мин)\n"
            "• ♾ <b>Безлимит</b> заказов в сутки\n"
            "• 🎯 Все категории + персональные фильтры\n\n"
            "Оплата проходит мгновенно внутри Telegram через <b>Telegram Stars ⭐️</b>:",
            reply_markup=pro_plans_keyboard(settings),
        )

    @router.message(F.text == "⚡️ PRO подписка")
    async def open_pro_message(message: Message, state: FSMContext) -> None:
        await state.clear()
        await _send_pro_menu(message)

    @router.callback_query(F.data == "open_pro")
    async def open_pro_cb(callback: CallbackQuery) -> None:
        if callback.message:
            await _send_pro_menu(callback.message)
        await callback.answer()

    @router.callback_query(F.data.startswith("buy:"))
    async def send_stars_invoice(callback: CallbackQuery) -> None:
        assert callback.data is not None and callback.message is not None
        days_str = callback.data.split(":", 1)[1]
        if not days_str.isdigit():
            await callback.answer("Неверный тариф", show_alert=True)
            return
        days = int(days_str)
        stars = _plan_stars(days)
        if stars is None:
            await callback.answer("Тариф не найден", show_alert=True)
            return

        await callback.message.answer_invoice(
            title=f"PRO доступ на {days} дней",
            description=(
                f"Мгновенные уведомления о фриланс-заказах без задержек и лимитов на {days} дн."
            ),
            payload=f"pro_days:{days}",
            provider_token="",  # Обязательно пустая строка для Telegram Stars (XTR)
            currency="XTR",
            prices=[LabeledPrice(label=f"PRO ({days} дней)", amount=stars)],
        )
        await callback.answer()

    @router.pre_checkout_query()
    async def process_pre_checkout(query: PreCheckoutQuery) -> None:
        if not query.invoice_payload.startswith("pro_days:"):
            await query.answer(ok=False, error_message="Некорректный платёж.")
            return
        await query.answer(ok=True)

    @router.message(F.successful_payment)
    async def process_successful_payment(message: Message) -> None:
        assert message.from_user is not None and message.successful_payment is not None
        payment = message.successful_payment
        payload = payment.invoice_payload
        days = int(payload.split(":", 1)[1]) if payload.startswith("pro_days:") else 30

        new_until = await db.record_payment(
            user_id=message.from_user.id,
            payload=payload,
            stars_amount=payment.total_amount,
            charge_id=payment.telegram_payment_charge_id,
            days_added=days,
        )
        if new_until is None:
            await message.answer("Платёж уже был обработан ранее.")
            return

        await message.answer(
            f"🎉 <b>Спасибо за оплату!</b>\n\n"
            f"PRO активирован на <b>{days} дн.</b> и действует до "
            f"<b>{new_until.strftime('%d.%m.%Y %H:%M UTC')}</b>.\n"
            f"Теперь заказы будут приходить мгновенно!"
        )

    @router.message(F.text == "🎁 Рефералка")
    async def open_referral(message: Message, state: FSMContext) -> None:
        await state.clear()
        assert message.from_user is not None
        user, _, _ = await db.register_or_get_user(
            message.from_user.id, message.from_user.username
        )
        bot_username = get_bot_username()
        ref_link = f"https://t.me/{bot_username}?start=ref_{user.user_id}"
        await message.answer(
            "🎁 <b>Получи PRO бесплатно!</b>\n\n"
            f"Отправь свою ссылку другу-фрилансеру — когда он запустит бота, "
            f"<b>вы оба получите +{settings.referral_bonus_days} дней PRO</b>.\n\n"
            f"🔗 Ваша ссылка:\n<code>{ref_link}</code>\n\n"
            f"👥 Уже приглашено друзей: <b>{user.referrals_count}</b>"
        )

    @router.message(F.text == "👤 Профиль")
    async def open_profile(message: Message, state: FSMContext) -> None:
        await state.clear()
        assert message.from_user is not None
        user, _, _ = await db.register_or_get_user(
            message.from_user.id, message.from_user.username
        )
        await message.answer(
            render_profile_text(user, settings),
            reply_markup=profile_keyboard(user.is_active),
        )

    @router.callback_query(F.data == "profile:toggle_active")
    async def toggle_active_cb(callback: CallbackQuery) -> None:
        assert callback.from_user is not None
        user = await db.get_user(callback.from_user.id)
        if user is None:
            await callback.answer()
            return
        new_state = not user.is_active
        await db.set_active(user.user_id, new_state)
        user.is_active = new_state
        if callback.message:
            await callback.message.edit_text(
                render_profile_text(user, settings),
                reply_markup=profile_keyboard(user.is_active),
            )
        await callback.answer("Уведомления включены" if new_state else "Уведомления на паузе")

    # === Admin commands ===

    @router.message(Command("stats"))
    async def admin_stats(message: Message) -> None:
        assert message.from_user is not None
        if message.from_user.id not in settings.admin_ids:
            return
        stats = await db.get_stats()
        await message.answer(
            "📊 <b>Статистика бота</b>\n\n"
            f"• Всего пользователей: <b>{stats['total_users']}</b>\n"
            f"• Активных PRO: <b>{stats['pro_users']}</b>\n"
            f"• Обработано сообщений: <b>{stats['total_messages']}</b>\n"
            f"• Реальных заказов: <b>{stats['real_orders']}</b> "
            f"(за 24ч: {stats['orders_24h']})\n"
            f"• Отсеяно спама/дублей: <b>{stats['spam_filtered']}</b>\n"
            f"• Заработано Stars: <b>{stats['total_stars']} ⭐️</b>"
        )

    @router.message(Command("simulate"))
    async def admin_simulate(message: Message, command: CommandObject) -> None:
        """Тестовая команда: прогоняет текст через весь конвейер (фильтр -> БД -> рассылка)."""
        assert message.from_user is not None
        if message.from_user.id not in settings.admin_ids:
            return
        sample = (command.args or "").strip()
        if not sample:
            await message.answer(
                "Использование:\n<code>/simulate Ищу Python-разработчика для Telegram-бота, бюджет 30 000 ₽</code>"
            )
            return
        res = await pipeline.process_incoming(
            IncomingMessage(
                source_chat="@demo_test_chat",
                source_message_id=message.message_id,
                text=sample,
                author_username=message.from_user.username,
                author_id=message.from_user.id,
            )
        )
        await message.answer(
            f"🧪 <b>Результат прогона:</b>\n<code>{html.escape(str(res))}</code>"
        )

    @router.message(Command("grant_pro"))
    async def admin_grant_pro(message: Message, command: CommandObject) -> None:
        assert message.from_user is not None
        if message.from_user.id not in settings.admin_ids:
            return
        args = (command.args or "").split()
        if len(args) != 2 or not args[0].isdigit() or not args[1].isdigit():
            await message.answer("Использование: <code>/grant_pro USER_ID DAYS</code>")
            return
        target_id, days = int(args[0]), int(args[1])
        user = await db.get_user(target_id)
        if user is None:
            await message.answer("Пользователь не найден в базе (он должен нажать /start).")
            return
        until = await db.add_pro_days(target_id, days)
        await message.answer(
            f"✅ Пользователю <code>{target_id}</code> выдан PRO на {days} дн. "
            f"(до {until.strftime('%d.%m.%Y %H:%M UTC')})."
        )
        if message.bot:
            try:
                await message.bot.send_message(
                    target_id,
                    f"🎁 Вам выдан <b>PRO доступ на {days} дн.</b> "
                    f"(до {until.strftime('%d.%m.%Y %H:%M UTC')})!",
                )
            except Exception:
                pass

    return router
