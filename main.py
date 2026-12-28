from __future__ import annotations

import asyncio
import logging
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from app.bot import build_router
from app.classifier import OrderClassifier
from app.collector import run_collector
from app.config import load_settings
from app.db import Database
from app.dispatcher import OrderPipeline
from app.reddit_agent import RedditPromoterAgent
from app.reddit_handlers import build_reddit_router, run_reddit_scanner


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
    )


async def run() -> None:
    configure_logging()
    logger = logging.getLogger("main")
    settings = load_settings()

    if not settings.bot_token or "REPLACE_WITH_YOUR_BOT_TOKEN" in settings.bot_token:
        logger.error(
            "BOT_TOKEN is not configured! Copy .env.example to .env and set BOT_TOKEN from @BotFather."
        )
        sys.exit(1)

    db = Database(settings.db_path)
    await db.connect()

    classifier = OrderClassifier(settings)
    reddit_agent = RedditPromoterAgent(db=db, settings=settings)
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    me = await bot.get_me()
    bot_username = me.username or ""
    logger.info("Bot authorized as @%s (id=%s)", bot_username, me.id)

    pipeline = OrderPipeline(
        db=db,
        classifier=classifier,
        settings=settings,
        bot=bot,
        bot_username=bot_username,
    )

    dp = Dispatcher()
    dp.include_router(
        build_reddit_router(
            db=db,
            settings=settings,
            agent=reddit_agent,
        )
    )
    dp.include_router(
        build_router(
            db=db,
            settings=settings,
            pipeline=pipeline,
            get_bot_username=lambda: bot_username,
        )
    )

    stop_event = asyncio.Event()
    worker_task = asyncio.create_task(pipeline.run_delayed_worker(stop_event))
    collector_task = asyncio.create_task(run_collector(settings, pipeline, stop_event))
    reddit_task = asyncio.create_task(
        run_reddit_scanner(
            bot=bot,
            settings=settings,
            agent=reddit_agent,
            stop_event=stop_event,
        )
    )

    try:
        logger.info("Starting bot polling...")
        await dp.start_polling(bot)
    finally:
        stop_event.set()
        for task in (worker_task, collector_task, reddit_task):
            task.cancel()
        await asyncio.gather(worker_task, collector_task, reddit_task, return_exceptions=True)
        await reddit_agent.close()
        await classifier.close()
        await bot.session.close()
        await db.close()
        logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
