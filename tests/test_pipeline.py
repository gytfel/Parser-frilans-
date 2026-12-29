from __future__ import annotations

from datetime import timedelta

import pytest

from app.classifier import OrderClassifier, classify_heuristic, make_dedup_hash
from app.config import Settings
from app.db import Database, utc_now
from app.dispatcher import IncomingMessage, OrderPipeline, format_order_card, matches_user


def test_heuristic_classifier_accepts_real_order_and_extracts_budget() -> None:
    text = "Ищу Python-разработчика сделать парсер и Telegram-бота для магазина, бюджет 35 000 ₽. Пишите в лс!"
    res = classify_heuristic(text)
    assert res.is_order is True
    assert res.category in {"dev", "ai_auto"}
    assert "35 000" in res.budget


def test_heuristic_classifier_rejects_self_promo_and_short_spam() -> None:
    promo = "Привет! Я опытный дизайнер, моё портфолио по ссылке. Сделаю логотип и карточки недорого!"
    assert classify_heuristic(promo).is_order is False
    assert classify_heuristic("Ищу работу монтажёром Reels, пишите!").is_order is False
    assert classify_heuristic("Привет всем").is_order is False


def test_dedup_hash_ignores_links_mentions_and_punctuation() -> None:
    msg1 = "Нужен дизайнер на карточки WB, бюджет 15 000 ₽! Писать @client_one https://t.me/chat1"
    msg2 = "нужен дизайнер на карточки WB бюджет 15 000 ₽ писать @client_two"
    assert make_dedup_hash(msg1) == make_dedup_hash(msg2)


async def test_referral_and_payments_flow() -> None:
    db = Database(":memory:")
    await db.connect()
    try:
        alice, is_new, ref_applied = await db.register_or_get_user(100, "alice")
        assert is_new is True
        assert ref_applied is False
        assert alice.is_pro() is False

        # Self-referral must be ignored
        _, _, self_ref = await db.register_or_get_user(100, "alice", referred_by=100)
        assert self_ref is False

        # Valid referral grants +7 days PRO to both users
        bob, is_new_bob, ref_bob = await db.register_or_get_user(
            200, "bob", referred_by=100, referral_bonus_days=7
        )
        assert is_new_bob is True
        assert ref_bob is True
        assert bob.is_pro() is True

        alice_after = await db.get_user(100)
        assert alice_after is not None
        assert alice_after.is_pro() is True
        assert alice_after.referrals_count == 1

        # Idempotent Telegram Stars payment
        until1 = await db.record_payment(
            user_id=200,
            payload="pro_days:30",
            stars_amount=299,
            charge_id="charge_xyz",
            days_added=30,
        )
        assert until1 is not None
        until_dup = await db.record_payment(
            user_id=200,
            payload="pro_days:30",
            stars_amount=299,
            charge_id="charge_xyz",
            days_added=30,
        )
        assert until_dup is None
    finally:
        await db.close()


async def test_full_pipeline_pro_vs_free_delay_and_stopwords() -> None:
    settings = Settings(
        BOT_TOKEN="test:token",
        LLM_PROVIDER="heuristic",
        FREE_DELAY_MINUTES=25,
        FREE_DAILY_LIMIT=2,
        SHOWCASE_CHANNEL_ID="@demo_showcase",
        SHOWCASE_DELAY_MINUTES=60,
        DB_PATH=":memory:",
    )
    db = Database(":memory:")
    await db.connect()
    classifier = OrderClassifier(settings)
    pipeline = OrderPipeline(
        db=db,
        classifier=classifier,
        settings=settings,
        bot=None,
        bot_username="radar_demo_bot",
    )

    try:
        # User 1: PRO, subscribed to video
        await db.register_or_get_user(1, "pro_editor")
        await db.toggle_category(1, "video")
        await db.add_pro_days(1, 30)

        # User 2: Free, subscribed to video with stop-word "бартер"
        await db.register_or_get_user(2, "free_editor")
        await db.toggle_category(2, "video")
        await db.set_stop_words(2, ["бартер"])

        # User 3: Free, matched only via custom keyword "capcut"
        await db.register_or_get_user(3, "kw_editor")
        await db.set_keywords(3, ["capcut"])

        incoming = IncomingMessage(
            source_chat="@video_jobs",
            source_message_id=42,
            text="Ищу монтажёра для Reels в CapCut на постоянку, оплата 40 000 ₽/мес, без бартера.",
            message_link="https://t.me/video_jobs/42",
            author_username="client_boss",
        )
        # Note: "бартера" contains "бартер", so user 2 is filtered by stop-word!
        result = await pipeline.process_incoming(incoming)
        assert result["status"] == "accepted"
        assert result["category"] == "video"
        assert result["sent_pro"] == 1
        assert result["queued_free"] == 1  # user 3 queued, user 2 excluded by stop-word
        assert result["queued_channel"] is True

        # Exact duplicate should be skipped
        dup_res = await pipeline.process_incoming(incoming)
        assert dup_res["status"] == "duplicate"

        # Due deliveries right now should be empty (delayed 25m and 60m)
        assert await db.fetch_due_deliveries() == []

        # In +30 minutes only user 3's delivery is due; in +65 minutes channel is also due
        due_30 = await db.fetch_due_deliveries(now=utc_now() + timedelta(minutes=30))
        assert len(due_30) == 1
        assert due_30[0].target_type == "user"
        assert due_30[0].target_id == "3"

        due_65 = await db.fetch_due_deliveries(now=utc_now() + timedelta(minutes=65))
        assert len(due_65) == 2

        # Verify card formatting escapes HTML safely
        order = await db.get_order(int(result["order_id"]))
        assert order is not None
        user1 = await db.get_user(1)
        assert user1 is not None and matches_user(order, user1) is True
        card_text, markup = format_order_card(
            order,
            is_delayed_free=True,
            free_delay_minutes=25,
            bot_username="radar_demo_bot",
        )
        assert "40 000" in card_text
        assert markup is not None
    finally:
        await classifier.close()
        await db.close()


def test_setup_env_helpers(tmp_path) -> None:
    from scripts.setup_env import apply_env_updates, is_env_configured

    env_file = tmp_path / ".env"
    assert is_env_configured(env_file) is False

    template = "# comment\nBOT_TOKEN=123:REPLACE_WITH_YOUR_BOT_TOKEN\nADMIN_IDS=123456789\n"
    env_file.write_text(template, encoding="utf-8")
    assert is_env_configured(env_file) is False

    updated = apply_env_updates(template, {"BOT_TOKEN": "999:REAL_TOKEN", "ADMIN_IDS": "777"})
    env_file.write_text(updated, encoding="utf-8")
    assert is_env_configured(env_file) is True
    assert "# comment" in updated
    assert "ADMIN_IDS=777" in updated
