from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiosqlite


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def from_iso(raw: str | None) -> datetime | None:
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


@dataclass
class UserRecord:
    user_id: int
    username: str | None
    categories: list[str]
    keywords: list[str]
    stop_words: list[str]
    pro_until: datetime | None
    referred_by: int | None
    referrals_count: int
    daily_free_sent: int
    last_free_date: str | None
    is_active: bool
    created_at: datetime

    def is_pro(self, now: datetime | None = None) -> bool:
        now = now or utc_now()
        return self.pro_until is not None and self.pro_until > now


@dataclass
class OrderRecord:
    id: int
    dedup_hash: str
    source_chat: str
    source_message_id: int
    message_link: str | None
    author_username: str | None
    author_id: int | None
    raw_text: str
    category: str | None
    summary: str
    budget: str
    is_real_order: bool
    created_at: datetime


@dataclass
class PendingDeliveryRecord:
    id: int
    order_id: int
    target_type: str  # "user" | "channel"
    target_id: str
    deliver_at: datetime
    is_delayed_free: bool


@dataclass
class RedditDraftRecord:
    id: int
    kind: str  # "post" | "comment"
    subreddit: str
    task_prompt: str
    target_thing_id: str | None
    target_url: str | None
    target_title: str | None
    title: str
    body: str
    rules_note: str
    status: str  # "pending" | "published" | "rejected"
    published_url: str | None
    created_at: datetime
    published_at: datetime | None


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY,
    username TEXT,
    categories TEXT NOT NULL DEFAULT '[]',
    keywords TEXT NOT NULL DEFAULT '[]',
    stop_words TEXT NOT NULL DEFAULT '[]',
    pro_until TEXT,
    referred_by INTEGER,
    referrals_count INTEGER NOT NULL DEFAULT 0,
    daily_free_sent INTEGER NOT NULL DEFAULT 0,
    last_free_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT NOT NULL UNIQUE,
    source_chat TEXT NOT NULL,
    source_message_id INTEGER NOT NULL,
    message_link TEXT,
    author_username TEXT,
    author_id INTEGER,
    raw_text TEXT NOT NULL,
    category TEXT,
    summary TEXT NOT NULL,
    budget TEXT NOT NULL,
    is_real_order INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_deliveries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    deliver_at TEXT NOT NULL,
    is_delayed_free INTEGER NOT NULL DEFAULT 1,
    sent_at TEXT,
    FOREIGN KEY(order_id) REFERENCES orders(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_pending_due
    ON pending_deliveries (sent_at, deliver_at);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    payload TEXT NOT NULL,
    stars_amount INTEGER NOT NULL,
    telegram_payment_charge_id TEXT NOT NULL UNIQUE,
    days_added INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reddit_seen_posts (
    reddit_id TEXT PRIMARY KEY,
    subreddit TEXT NOT NULL,
    seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reddit_drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    subreddit TEXT NOT NULL,
    task_prompt TEXT NOT NULL,
    target_thing_id TEXT,
    target_url TEXT,
    target_title TEXT,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    rules_note TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    published_url TEXT,
    created_at TEXT NOT NULL,
    published_at TEXT
);
"""


class Database:
    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        path = Path(self.db_path)
        if self.db_path != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(self.db_path)
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA journal_mode=WAL;")
        await self._conn.execute("PRAGMA foreign_keys=ON;")
        await self._conn.executescript(SCHEMA_SQL)
        await self._conn.commit()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not connected")
        return self._conn

    @staticmethod
    def _row_to_user(row: aiosqlite.Row) -> UserRecord:
        return UserRecord(
            user_id=int(row["user_id"]),
            username=row["username"],
            categories=json.loads(row["categories"] or "[]"),
            keywords=json.loads(row["keywords"] or "[]"),
            stop_words=json.loads(row["stop_words"] or "[]"),
            pro_until=from_iso(row["pro_until"]),
            referred_by=row["referred_by"],
            referrals_count=int(row["referrals_count"]),
            daily_free_sent=int(row["daily_free_sent"]),
            last_free_date=row["last_free_date"],
            is_active=bool(row["is_active"]),
            created_at=from_iso(row["created_at"]) or utc_now(),
        )

    @staticmethod
    def _row_to_order(row: aiosqlite.Row) -> OrderRecord:
        return OrderRecord(
            id=int(row["id"]),
            dedup_hash=row["dedup_hash"],
            source_chat=row["source_chat"],
            source_message_id=int(row["source_message_id"]),
            message_link=row["message_link"],
            author_username=row["author_username"],
            author_id=row["author_id"],
            raw_text=row["raw_text"],
            category=row["category"],
            summary=row["summary"],
            budget=row["budget"],
            is_real_order=bool(row["is_real_order"]),
            created_at=from_iso(row["created_at"]) or utc_now(),
        )

    async def get_user(self, user_id: int) -> UserRecord | None:
        async with self.conn.execute(
            "SELECT * FROM users WHERE user_id = ?", (user_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_user(row) if row else None

    async def register_or_get_user(
        self,
        user_id: int,
        username: str | None,
        referred_by: int | None = None,
        referral_bonus_days: int = 7,
    ) -> tuple[UserRecord, bool, bool]:
        """Returns (user, is_new, referral_applied)."""
        existing = await self.get_user(user_id)
        if existing is not None:
            if username != existing.username:
                await self.conn.execute(
                    "UPDATE users SET username = ? WHERE user_id = ?",
                    (username, user_id),
                )
                await self.conn.commit()
                existing.username = username
            return existing, False, False

        now = utc_now()
        valid_referrer: int | None = None
        if referred_by and referred_by != user_id:
            ref_user = await self.get_user(referred_by)
            if ref_user is not None:
                valid_referrer = referred_by

        initial_pro = (
            now + timedelta(days=referral_bonus_days) if valid_referrer else None
        )

        await self.conn.execute(
            """
            INSERT INTO users (user_id, username, pro_until, referred_by, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (user_id, username, to_iso(initial_pro), valid_referrer, to_iso(now)),
        )

        if valid_referrer is not None:
            await self._extend_pro_no_commit(valid_referrer, referral_bonus_days, now)
            await self.conn.execute(
                "UPDATE users SET referrals_count = referrals_count + 1 WHERE user_id = ?",
                (valid_referrer,),
            )

        await self.conn.commit()
        user = await self.get_user(user_id)
        assert user is not None
        return user, True, valid_referrer is not None

    async def _extend_pro_no_commit(
        self, user_id: int, days: int, now: datetime | None = None
    ) -> datetime:
        now = now or utc_now()
        user = await self.get_user(user_id)
        base = now
        if user and user.pro_until and user.pro_until > now:
            base = user.pro_until
        new_until = base + timedelta(days=days)
        await self.conn.execute(
            "UPDATE users SET pro_until = ? WHERE user_id = ?",
            (to_iso(new_until), user_id),
        )
        return new_until

    async def add_pro_days(self, user_id: int, days: int) -> datetime:
        new_until = await self._extend_pro_no_commit(user_id, days)
        await self.conn.commit()
        return new_until

    async def toggle_category(self, user_id: int, category_code: str) -> list[str]:
        user = await self.get_user(user_id)
        if user is None:
            return []
        categories = list(user.categories)
        if category_code in categories:
            categories.remove(category_code)
        else:
            categories.append(category_code)
        await self.conn.execute(
            "UPDATE users SET categories = ? WHERE user_id = ?",
            (json.dumps(categories, ensure_ascii=False), user_id),
        )
        await self.conn.commit()
        return categories

    async def set_keywords(self, user_id: int, keywords: list[str]) -> list[str]:
        cleaned = [k.strip().lower() for k in keywords if k.strip()][:20]
        await self.conn.execute(
            "UPDATE users SET keywords = ? WHERE user_id = ?",
            (json.dumps(cleaned, ensure_ascii=False), user_id),
        )
        await self.conn.commit()
        return cleaned

    async def set_stop_words(self, user_id: int, stop_words: list[str]) -> list[str]:
        cleaned = [w.strip().lower() for w in stop_words if w.strip()][:20]
        await self.conn.execute(
            "UPDATE users SET stop_words = ? WHERE user_id = ?",
            (json.dumps(cleaned, ensure_ascii=False), user_id),
        )
        await self.conn.commit()
        return cleaned

    async def set_active(self, user_id: int, is_active: bool) -> None:
        await self.conn.execute(
            "UPDATE users SET is_active = ? WHERE user_id = ?",
            (1 if is_active else 0, user_id),
        )
        await self.conn.commit()

    async def list_active_users(self) -> list[UserRecord]:
        async with self.conn.execute(
            "SELECT * FROM users WHERE is_active = 1"
        ) as cursor:
            rows = await cursor.fetchall()
        return [self._row_to_user(r) for r in rows]

    async def consume_free_quota(
        self, user_id: int, daily_limit: int, now: datetime | None = None
    ) -> bool:
        """Atomically checks and increments daily free alert count. Returns True if allowed."""
        now = now or utc_now()
        today = now.strftime("%Y-%m-%d")
        user = await self.get_user(user_id)
        if user is None:
            return False
        sent_today = user.daily_free_sent if user.last_free_date == today else 0
        if sent_today >= daily_limit:
            return False
        await self.conn.execute(
            "UPDATE users SET daily_free_sent = ?, last_free_date = ? WHERE user_id = ?",
            (sent_today + 1, today, user_id),
        )
        await self.conn.commit()
        return True

    async def has_dedup_hash(self, dedup_hash: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM orders WHERE dedup_hash = ? LIMIT 1", (dedup_hash,)
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def save_order(
        self,
        *,
        dedup_hash: str,
        source_chat: str,
        source_message_id: int,
        message_link: str | None,
        author_username: str | None,
        author_id: int | None,
        raw_text: str,
        category: str | None,
        summary: str,
        budget: str,
        is_real_order: bool,
    ) -> OrderRecord | None:
        now = utc_now()
        try:
            cursor = await self.conn.execute(
                """
                INSERT INTO orders (
                    dedup_hash, source_chat, source_message_id, message_link,
                    author_username, author_id, raw_text, category,
                    summary, budget, is_real_order, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_hash,
                    source_chat,
                    source_message_id,
                    message_link,
                    author_username,
                    author_id,
                    raw_text,
                    category,
                    summary,
                    budget,
                    1 if is_real_order else 0,
                    to_iso(now),
                ),
            )
            await self.conn.commit()
            order_id = int(cursor.lastrowid)
        except aiosqlite.IntegrityError:
            return None

        return await self.get_order(order_id)

    async def get_order(self, order_id: int) -> OrderRecord | None:
        async with self.conn.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_order(row) if row else None

    async def queue_delivery(
        self,
        *,
        order_id: int,
        target_type: str,
        target_id: str,
        deliver_at: datetime,
        is_delayed_free: bool = True,
    ) -> int:
        cursor = await self.conn.execute(
            """
            INSERT INTO pending_deliveries (order_id, target_type, target_id, deliver_at, is_delayed_free)
            VALUES (?, ?, ?, ?, ?)
            """,
            (order_id, target_type, target_id, to_iso(deliver_at), 1 if is_delayed_free else 0),
        )
        await self.conn.commit()
        return int(cursor.lastrowid)

    async def fetch_due_deliveries(
        self, now: datetime | None = None, limit: int = 50
    ) -> list[PendingDeliveryRecord]:
        now_iso = to_iso(now or utc_now())
        async with self.conn.execute(
            """
            SELECT id, order_id, target_type, target_id, deliver_at, is_delayed_free
            FROM pending_deliveries
            WHERE sent_at IS NULL AND deliver_at <= ?
            ORDER BY deliver_at ASC
            LIMIT ?
            """,
            (now_iso, limit),
        ) as cursor:
            rows = await cursor.fetchall()
        return [
            PendingDeliveryRecord(
                id=int(r["id"]),
                order_id=int(r["order_id"]),
                target_type=r["target_type"],
                target_id=r["target_id"],
                deliver_at=from_iso(r["deliver_at"]) or utc_now(),
                is_delayed_free=bool(r["is_delayed_free"]),
            )
            for r in rows
        ]

    async def mark_delivery_sent(self, delivery_id: int) -> None:
        await self.conn.execute(
            "UPDATE pending_deliveries SET sent_at = ? WHERE id = ?",
            (to_iso(utc_now()), delivery_id),
        )
        await self.conn.commit()

    async def record_payment(
        self,
        *,
        user_id: int,
        payload: str,
        stars_amount: int,
        charge_id: str,
        days_added: int,
    ) -> datetime | None:
        """Records a Telegram Stars payment idempotently and extends PRO."""
        try:
            await self.conn.execute(
                """
                INSERT INTO payments (
                    user_id, payload, stars_amount, telegram_payment_charge_id, days_added, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (user_id, payload, stars_amount, charge_id, days_added, to_iso(utc_now())),
            )
            new_until = await self._extend_pro_no_commit(user_id, days_added)
            await self.conn.commit()
            return new_until
        except aiosqlite.IntegrityError:
            return None

    async def get_stats(self) -> dict[str, Any]:
        now = utc_now()
        now_iso = to_iso(now)
        day_ago_iso = to_iso(now - timedelta(hours=24))

        async with self.conn.execute("SELECT COUNT(*) FROM users") as c:
            total_users = int((await c.fetchone())[0])
        async with self.conn.execute(
            "SELECT COUNT(*) FROM users WHERE pro_until IS NOT NULL AND pro_until > ?",
            (now_iso,),
        ) as c:
            pro_users = int((await c.fetchone())[0])
        async with self.conn.execute("SELECT COUNT(*) FROM orders") as c:
            total_messages = int((await c.fetchone())[0])
        async with self.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE is_real_order = 1"
        ) as c:
            real_orders = int((await c.fetchone())[0])
        async with self.conn.execute(
            "SELECT COUNT(*) FROM orders WHERE is_real_order = 1 AND created_at >= ?",
            (day_ago_iso,),
        ) as c:
            orders_24h = int((await c.fetchone())[0])
        async with self.conn.execute(
            "SELECT COALESCE(SUM(stars_amount), 0) FROM payments"
        ) as c:
            total_stars = int((await c.fetchone())[0])

        return {
            "total_users": total_users,
            "pro_users": pro_users,
            "total_messages": total_messages,
            "real_orders": real_orders,
            "spam_filtered": total_messages - real_orders,
            "orders_24h": orders_24h,
            "total_stars": total_stars,
        }

    # === Reddit Promoter storage ===

    @staticmethod
    def _row_to_reddit_draft(row: aiosqlite.Row) -> RedditDraftRecord:
        return RedditDraftRecord(
            id=int(row["id"]),
            kind=row["kind"],
            subreddit=row["subreddit"],
            task_prompt=row["task_prompt"],
            target_thing_id=row["target_thing_id"],
            target_url=row["target_url"],
            target_title=row["target_title"],
            title=row["title"],
            body=row["body"],
            rules_note=row["rules_note"] or "",
            status=row["status"],
            published_url=row["published_url"],
            created_at=from_iso(row["created_at"]) or utc_now(),
            published_at=from_iso(row["published_at"]),
        )

    async def is_reddit_post_seen(self, reddit_id: str) -> bool:
        async with self.conn.execute(
            "SELECT 1 FROM reddit_seen_posts WHERE reddit_id = ? LIMIT 1",
            (reddit_id,),
        ) as cursor:
            return (await cursor.fetchone()) is not None

    async def mark_reddit_post_seen(self, reddit_id: str, subreddit: str) -> None:
        await self.conn.execute(
            """
            INSERT OR IGNORE INTO reddit_seen_posts (reddit_id, subreddit, seen_at)
            VALUES (?, ?, ?)
            """,
            (reddit_id, subreddit, to_iso(utc_now())),
        )
        await self.conn.commit()

    async def create_reddit_draft(
        self,
        *,
        kind: str,
        subreddit: str,
        task_prompt: str,
        title: str,
        body: str,
        rules_note: str = "",
        target_thing_id: str | None = None,
        target_url: str | None = None,
        target_title: str | None = None,
    ) -> RedditDraftRecord:
        cursor = await self.conn.execute(
            """
            INSERT INTO reddit_drafts (
                kind, subreddit, task_prompt, target_thing_id, target_url,
                target_title, title, body, rules_note, status, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (
                kind,
                subreddit,
                task_prompt,
                target_thing_id,
                target_url,
                target_title,
                title,
                body,
                rules_note,
                to_iso(utc_now()),
            ),
        )
        await self.conn.commit()
        draft = await self.get_reddit_draft(int(cursor.lastrowid))
        assert draft is not None
        return draft

    async def get_reddit_draft(self, draft_id: int) -> RedditDraftRecord | None:
        async with self.conn.execute(
            "SELECT * FROM reddit_drafts WHERE id = ?", (draft_id,)
        ) as cursor:
            row = await cursor.fetchone()
        return self._row_to_reddit_draft(row) if row else None

    async def update_reddit_draft_content(
        self, draft_id: int, *, title: str, body: str, rules_note: str | None = None
    ) -> RedditDraftRecord | None:
        if rules_note is None:
            await self.conn.execute(
                "UPDATE reddit_drafts SET title = ?, body = ? WHERE id = ?",
                (title, body, draft_id),
            )
        else:
            await self.conn.execute(
                "UPDATE reddit_drafts SET title = ?, body = ?, rules_note = ? WHERE id = ?",
                (title, body, rules_note, draft_id),
            )
        await self.conn.commit()
        return await self.get_reddit_draft(draft_id)

    async def set_reddit_draft_status(
        self,
        draft_id: int,
        status: str,
        *,
        published_url: str | None = None,
    ) -> None:
        pub_at = to_iso(utc_now()) if status == "published" else None
        await self.conn.execute(
            """
            UPDATE reddit_drafts
            SET status = ?, published_url = COALESCE(?, published_url),
                published_at = COALESCE(?, published_at)
            WHERE id = ?
            """,
            (status, published_url, pub_at, draft_id),
        )
        await self.conn.commit()

    async def count_reddit_published_last_24h(self) -> int:
        day_ago = to_iso(utc_now() - timedelta(hours=24))
        async with self.conn.execute(
            """
            SELECT COUNT(*) FROM reddit_drafts
            WHERE status = 'published' AND published_at >= ?
            """,
            (day_ago,),
        ) as cursor:
            return int((await cursor.fetchone())[0])
