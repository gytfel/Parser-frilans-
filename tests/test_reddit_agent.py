from __future__ import annotations

from app.config import Settings
from app.db import Database
from app.reddit_agent import RedditPost, RedditPromoterAgent, is_relevant_thread
from app.reddit_handlers import draft_keyboard, render_draft_text


class FakeRedditClient:
    def __init__(self) -> None:
        self.submitted_posts: list[tuple[str, str, str]] = []
        self.submitted_comments: list[tuple[str, str]] = []

    async def close(self) -> None:
        return None

    async def fetch_subreddit_rules(self, subreddit: str) -> list[str]:
        return ["- No blatant spam: Share real learnings, not ads."]

    async def fetch_posts(
        self, subreddit: str, *, sort: str = "new", limit: int = 15
    ) -> list[RedditPost]:
        return [
            RedditPost(
                reddit_id="abc123",
                fullname="t3_abc123",
                subreddit=subreddit,
                title="How do you find freelance clients faster in 2026?",
                selftext="Job boards feel super crowded lately, looking for practical tips.",
                url=f"https://www.reddit.com/r/{subreddit}/comments/abc123/find_clients/",
                score=18,
                num_comments=7,
            ),
            RedditPost(
                reddit_id="zzz999",
                fullname="t3_zzz999",
                subreddit=subreddit,
                title="Cute cat photo",
                selftext="Just sharing my cat.",
                url=f"https://www.reddit.com/r/{subreddit}/comments/zzz999/cat/",
                score=50,
                num_comments=12,
            ),
        ]

    async def submit_self_post(self, subreddit: str, title: str, body: str) -> str:
        self.submitted_posts.append((subreddit, title, body))
        return f"https://www.reddit.com/r/{subreddit}/comments/newpost1/"

    async def submit_comment(self, thing_id: str, body: str) -> str:
        self.submitted_comments.append((thing_id, body))
        return "https://www.reddit.com/r/freelance/comments/abc123/comment/c1/"


def test_is_relevant_thread() -> None:
    good = RedditPost(
        reddit_id="1",
        fullname="t3_1",
        subreddit="freelance",
        title="Where do you find freelance clients without Upwork?",
        selftext="Struggling to land first clients as a Python developer.",
        url="https://reddit.com/1",
        score=5,
        num_comments=2,
    )
    bad = RedditPost(
        reddit_id="2",
        fullname="t3_2",
        subreddit="pics",
        title="Nice sunset today",
        selftext="Taken from my balcony.",
        url="https://reddit.com/2",
        score=100,
        num_comments=10,
    )
    assert is_relevant_thread(good) is True
    assert is_relevant_thread(bad) is False


async def test_reddit_draft_scan_and_antiban_limit() -> None:
    settings = Settings(
        BOT_TOKEN="test:token",
        LLM_PROVIDER="heuristic",
        REDDIT_CLIENT_ID="cid",
        REDDIT_CLIENT_SECRET="csec",
        REDDIT_USERNAME="devuser",
        REDDIT_PASSWORD="secret",
        REDDIT_MAX_PUBLISHES_PER_DAY=1,
        DB_PATH=":memory:",
    )
    db = Database(":memory:")
    await db.connect()
    fake_reddit = FakeRedditClient()
    agent = RedditPromoterAgent(db=db, settings=settings, reddit_client=fake_reddit)  # type: ignore[arg-type]

    try:
        # 1. Generate a post draft from a user task
        post_draft = await agent.draft_post_from_task(
            "SideProject",
            "Tell the story of building an AI spam-filtered Telegram freelance radar bot in Python",
        )
        assert post_draft.kind == "post"
        assert post_draft.subreddit == "SideProject"
        assert post_draft.status == "pending"
        assert "SideProject" in render_draft_text(post_draft)
        assert draft_keyboard(post_draft, can_publish_api=True) is not None

        # 2. Scan subreddits -> creates comment draft only for relevant post, not cat photo
        scanned = await agent.scan_subreddits_and_draft(["freelance"], max_drafts=3)
        assert len(scanned) == 1
        assert scanned[0].kind == "comment"
        assert scanned[0].target_thing_id == "t3_abc123"

        # Re-scanning should skip already-seen threads
        scanned_again = await agent.scan_subreddits_and_draft(["freelance"], max_drafts=3)
        assert scanned_again == []

        # 3. Rewrite draft
        rewritten = await agent.rewrite_draft(post_draft.id, "Сделай короче")
        assert rewritten is not None

        # 4. Publish first draft succeeds
        ok1, url1 = await agent.publish_draft(post_draft.id)
        assert ok1 is True
        assert "reddit.com/r/SideProject" in url1
        assert len(fake_reddit.submitted_posts) == 1

        # 5. Publishing second draft within 24h hits anti-ban limit (max=1)
        ok2, msg2 = await agent.publish_draft(scanned[0].id)
        assert ok2 is False
        assert "антибан-лимит" in msg2
        assert len(fake_reddit.submitted_comments) == 0
    finally:
        await agent.close()
        await db.close()


async def test_publish_requires_reddit_credentials() -> None:
    settings = Settings(
        BOT_TOKEN="test:token",
        LLM_PROVIDER="heuristic",
        DB_PATH=":memory:",
    )
    db = Database(":memory:")
    await db.connect()
    fake_reddit = FakeRedditClient()
    agent = RedditPromoterAgent(db=db, settings=settings, reddit_client=fake_reddit)  # type: ignore[arg-type]
    try:
        draft = await agent.draft_post_from_task("SideProject", "Share my Python Telegram bot MVP")
        ok, err = await agent.publish_draft(draft.id)
        assert ok is False
        assert "Reddit API не подключён" in err
    finally:
        await agent.close()
        await db.close()
