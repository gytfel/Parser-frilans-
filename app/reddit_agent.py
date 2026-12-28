from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.db import Database, RedditDraftRecord

logger = logging.getLogger(__name__)

# Keywords indicating a thread where a helpful developer/freelance answer is actually relevant
RELEVANT_THREAD_PATTERNS = (
    "find clients",
    "get clients",
    "freelance",
    "upwork",
    "job board",
    "finding work",
    "get orders",
    "telegram bot",
    "side project",
    "feedback",
    "roast my",
    "how do you find",
    "looking for tools",
    "where do you find",
    "first clients",
    "клиент",
    "заказ",
    "фриланс",
)

POST_SYSTEM_PROMPT = """You are an experienced indie developer writing an authentic, value-first Reddit post.
Rules you MUST follow:
1. Respect the subreddit's rules strictly. If self-promotion or links are restricted, do NOT include promotional links — write a genuine build-in-public story, lessons learned, or discussion question instead.
2. Sound like a real developer talking to peers: concise, honest, specific, zero marketing buzzwords ("game-changer", "revolutionary", "unlock").
3. Include real technical/practical details (architecture, challenges, numbers, or open questions for the community).
4. Write in the same language as the subreddit (English for English subreddits, Russian if the user explicitly asks for Russian).

Return STRICT JSON with no markdown wrapper:
{
  "title": "<compelling non-clickbait Reddit post title, max 140 chars>",
  "body": "<full Reddit post text in clean Markdown>",
  "rules_note": "<short Russian reminder about subreddit rules / whether links are safe here, max 180 chars>"
}"""

COMMENT_SYSTEM_PROMPT = """You are an experienced developer helping someone on Reddit.
Read the Reddit thread and the subreddit rules carefully.
Decide if you can leave a genuinely helpful, non-spammy comment.
Rules:
1. At least 85% of the comment must directly answer the OP's question with practical, actionable advice.
2. Mention the developer's product ONLY if it naturally fits AND subreddit rules allow it; NEVER push hard or drop unsolicited promotional links. If self-promo is forbidden, give pure helpful advice with zero mention of the product.
3. Sound like a normal Reddit user — casual, concise, specific, no corporate fluff.
4. If the thread is irrelevant or replying would look spammy, set "should_reply": false.

Return STRICT JSON with no markdown wrapper:
{
  "should_reply": true/false,
  "body": "<helpful Reddit comment text in Markdown, or empty string if should_reply=false>",
  "rules_note": "<short Russian explanation of why this thread fits & rule check, max 180 chars>"
}"""

REWRITE_SYSTEM_PROMPT = """You rewrite a Reddit draft based on the user's instruction while keeping it natural, human, concise, and compliant with Reddit anti-spam culture.
Return STRICT JSON with no markdown wrapper:
{
  "title": "<updated title, or keep original if comment>",
  "body": "<updated Markdown text>",
  "rules_note": "<short Russian note about what changed>"
}"""


@dataclass
class RedditPost:
    reddit_id: str
    fullname: str
    subreddit: str
    title: str
    selftext: str
    url: str
    score: int
    num_comments: int


def is_relevant_thread(post: RedditPost) -> bool:
    haystack = f"{post.title}\n{post.selftext}".lower()
    if len(haystack.strip()) < 30:
        return False
    return any(pat in haystack for pat in RELEVANT_THREAD_PATTERNS)


def _clean_json_text(raw: str) -> dict:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()
    return json.loads(cleaned)


class RedditClient:
    """Async client for official Reddit JSON/OAuth2 API."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        ua = settings.reddit_user_agent.strip() or "python:tg-freelance-radar-assistant:1.0"
        if settings.reddit_username.strip() and "(by /u/" not in ua:
            ua = f"{ua} (by /u/{settings.reddit_username.strip()})"
        self.user_agent = ua
        self._http = httpx.AsyncClient(
            timeout=20.0,
            headers={"User-Agent": self.user_agent},
            follow_redirects=True,
        )
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    async def close(self) -> None:
        await self._http.aclose()

    async def _get_access_token(self) -> str:
        if not self.settings.reddit_publish_enabled:
            raise RuntimeError(
                "Reddit OAuth credentials (REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, "
                "REDDIT_USERNAME, REDDIT_PASSWORD) are not configured in .env."
            )
        now = time.monotonic()
        if self._access_token and now < self._token_expires_at - 60:
            return self._access_token

        resp = await self._http.post(
            "https://www.reddit.com/api/v1/access_token",
            auth=(
                self.settings.reddit_client_id.strip(),
                self.settings.reddit_client_secret.strip(),
            ),
            data={
                "grant_type": "password",
                "username": self.settings.reddit_username.strip(),
                "password": self.settings.reddit_password.strip(),
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        if "access_token" not in payload:
            raise RuntimeError(f"Reddit OAuth error: {payload}")
        self._access_token = str(payload["access_token"])
        self._token_expires_at = now + float(payload.get("expires_in", 3600))
        return self._access_token

    async def _api_get(self, path: str, params: dict | None = None) -> dict:
        if self.settings.reddit_publish_enabled:
            token = await self._get_access_token()
            url = f"https://oauth.reddit.com{path}"
            headers = {"Authorization": f"bearer {token}"}
        else:
            url = f"https://www.reddit.com{path}"
            headers = {}
        resp = await self._http.get(url, params=params, headers=headers)
        resp.raise_for_status()
        return resp.json()

    async def fetch_subreddit_rules(self, subreddit: str) -> list[str]:
        sub = subreddit.removeprefix("r/").strip("/")
        try:
            data = await self._api_get(f"/r/{sub}/about/rules.json")
            rules = data.get("rules", [])
            result: list[str] = []
            for r in rules[:10]:
                short_name = (r.get("short_name") or "").strip()
                desc = (r.get("description") or "").strip().replace("\n", " ")
                if short_name:
                    line = f"- {short_name}"
                    if desc:
                        line += f": {desc[:160]}"
                    result.append(line)
            return result
        except Exception as exc:
            logger.warning("Failed fetching rules for r/%s: %s", sub, exc)
            return []

    async def fetch_posts(
        self, subreddit: str, *, sort: str = "new", limit: int = 15
    ) -> list[RedditPost]:
        sub = subreddit.removeprefix("r/").strip("/")
        try:
            data = await self._api_get(
                f"/r/{sub}/{sort}.json",
                params={"limit": min(max(limit, 1), 50), "raw_json": 1},
            )
        except Exception as exc:
            logger.warning("Failed fetching r/%s/%s: %s", sub, sort, exc)
            return []

        children = data.get("data", {}).get("children", [])
        posts: list[RedditPost] = []
        for child in children:
            item = child.get("data") or {}
            if item.get("stickied"):
                continue
            rid = str(item.get("id") or "")
            if not rid:
                continue
            permalink = str(item.get("permalink") or "")
            full_url = f"https://www.reddit.com{permalink}" if permalink else str(item.get("url") or "")
            posts.append(
                RedditPost(
                    reddit_id=rid,
                    fullname=str(item.get("name") or f"t3_{rid}"),
                    subreddit=str(item.get("subreddit") or sub),
                    title=str(item.get("title") or "").strip(),
                    selftext=str(item.get("selftext") or "").strip(),
                    url=full_url,
                    score=int(item.get("score") or 0),
                    num_comments=int(item.get("num_comments") or 0),
                )
            )
        return posts

    async def submit_self_post(self, subreddit: str, title: str, body: str) -> str:
        token = await self._get_access_token()
        sub = subreddit.removeprefix("r/").strip("/")
        resp = await self._http.post(
            "https://oauth.reddit.com/api/submit",
            headers={"Authorization": f"bearer {token}"},
            data={
                "api_type": "json",
                "kind": "self",
                "sr": sub,
                "title": title[:300],
                "text": body,
                "resubmit": "true",
            },
        )
        resp.raise_for_status()
        payload = resp.json().get("json", {})
        errors = payload.get("errors") or []
        if errors:
            raise RuntimeError(f"Reddit rejected post: {errors}")
        url = payload.get("data", {}).get("url") or f"https://www.reddit.com/r/{sub}/new/"
        return str(url)

    async def submit_comment(self, thing_id: str, body: str) -> str:
        token = await self._get_access_token()
        resp = await self._http.post(
            "https://oauth.reddit.com/api/comment",
            headers={"Authorization": f"bearer {token}"},
            data={
                "api_type": "json",
                "thing_id": thing_id,
                "text": body,
            },
        )
        resp.raise_for_status()
        payload = resp.json().get("json", {})
        errors = payload.get("errors") or []
        if errors:
            raise RuntimeError(f"Reddit rejected comment: {errors}")
        things = payload.get("data", {}).get("things") or []
        if things:
            permalink = things[0].get("data", {}).get("permalink")
            if permalink:
                return f"https://www.reddit.com{permalink}"
        return "https://www.reddit.com/"


class RedditPromoterAgent:
    """AI assistant that researches subreddits, drafts posts/comments, and publishes ONLY after approval."""

    def __init__(
        self,
        *,
        db: Database,
        settings: Settings,
        reddit_client: RedditClient | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.reddit = reddit_client or RedditClient(settings)
        self._llm_http = httpx.AsyncClient(timeout=35.0)

    async def close(self) -> None:
        await self.reddit.close()
        await self._llm_http.aclose()

    async def _call_llm_json(self, system_prompt: str, user_prompt: str) -> dict | None:
        provider = self.settings.llm_provider.strip().lower()
        api_key = self.settings.llm_api_key.strip()
        if provider == "heuristic" or not api_key:
            return None

        try:
            if provider == "gemini":
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.settings.llm_model}:generateContent"
                )
                payload = {
                    "system_instruction": {"parts": [{"text": system_prompt}]},
                    "contents": [{"parts": [{"text": user_prompt[:5000]}]}],
                    "generationConfig": {
                        "temperature": 0.6,
                        "responseMimeType": "application/json",
                    },
                }
                resp = await self._llm_http.post(url, params={"key": api_key}, json=payload)
                resp.raise_for_status()
                raw = resp.json()["candidates"][0]["content"]["parts"][0]["text"]
                return _clean_json_text(raw)

            if provider == "openai_compatible":
                url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
                resp = await self._llm_http.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={
                        "model": self.settings.llm_model,
                        "temperature": 0.6,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_prompt[:5000]},
                        ],
                    },
                )
                resp.raise_for_status()
                raw = resp.json()["choices"][0]["message"]["content"]
                return _clean_json_text(raw)
        except Exception as exc:
            logger.warning("Reddit AI LLM call failed (%s); using template fallback", exc)
            return None
        return None

    async def draft_post_from_task(
        self, subreddit: str, task_prompt: str
    ) -> RedditDraftRecord:
        sub = subreddit.removeprefix("r/").removeprefix("/r/").strip("/")
        rules = await self.reddit.fetch_subreddit_rules(sub)
        hot_posts = await self.reddit.fetch_posts(sub, sort="hot", limit=5)

        rules_block = "\n".join(rules) if rules else "No public rules fetched; avoid direct self-promo links."
        hot_titles = "\n".join(f"- {p.title}" for p in hot_posts) or "N/A"

        user_prompt = (
            f"Target subreddit: r/{sub}\n\n"
            f"Subreddit rules:\n{rules_block}\n\n"
            f"Recent popular post titles in r/{sub} (match this style):\n{hot_titles}\n\n"
            f"Product context:\n{self.settings.reddit_product_brief}\n\n"
            f"User's task for this post:\n{task_prompt}\n"
        )

        llm_data = await self._call_llm_json(POST_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("title") and llm_data.get("body"):
            title = str(llm_data["title"]).strip()[:200]
            body = str(llm_data["body"]).strip()
            rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
        else:
            # Clean fallback when LLM_API_KEY is not yet configured
            title = f"Built a small Python tool: {task_prompt[:90].strip()}"
            body = (
                f"Hey r/{sub},\n\n"
                f"{task_prompt.strip()}\n\n"
                f"Context: {self.settings.reddit_product_brief}\n\n"
                "Curious how others here handle this problem — happy to share the technical stack "
                "or lessons learned if anyone is interested!"
            )
            rules_note = (
                "Шаблонный черновик (подключите LLM_API_KEY в .env для полноценного ИИ-текста). "
                + (f"Найдено правил сабреддита: {len(rules)}." if rules else "Проверьте правила сабреддита перед публикацией.")
            )

        return await self.db.create_reddit_draft(
            kind="post",
            subreddit=sub,
            task_prompt=task_prompt,
            title=title,
            body=body,
            rules_note=rules_note,
            target_url=f"https://www.reddit.com/r/{sub}/submit",
        )

    async def scan_subreddits_and_draft(
        self,
        subreddits: list[str] | None = None,
        *,
        max_drafts: int = 3,
    ) -> list[RedditDraftRecord]:
        subs = subreddits if subreddits is not None else self.settings.load_reddit_subreddits()
        created: list[RedditDraftRecord] = []

        for sub in subs:
            if len(created) >= max_drafts:
                break
            posts = await self.reddit.fetch_posts(sub, sort="new", limit=15)
            rules: list[str] | None = None

            for post in posts:
                if len(created) >= max_drafts:
                    break
                if await self.db.is_reddit_post_seen(post.reddit_id):
                    continue
                await self.db.mark_reddit_post_seen(post.reddit_id, post.subreddit)

                if not is_relevant_thread(post):
                    continue

                if rules is None:
                    rules = await self.reddit.fetch_subreddit_rules(sub)
                rules_block = "\n".join(rules) if rules else "Avoid direct promo links; give helpful advice."

                user_prompt = (
                    f"Subreddit: r/{post.subreddit}\n"
                    f"Rules:\n{rules_block}\n\n"
                    f"Thread title: {post.title}\n"
                    f"Thread text:\n{post.selftext[:1500]}\n\n"
                    f"Your product (mention ONLY if genuinely relevant & allowed): "
                    f"{self.settings.reddit_product_brief}\n"
                )
                llm_data = await self._call_llm_json(COMMENT_SYSTEM_PROMPT, user_prompt)

                if llm_data is not None:
                    if not llm_data.get("should_reply"):
                        continue
                    body = str(llm_data.get("body") or "").strip()
                    if not body:
                        continue
                    rules_note = str(llm_data.get("rules_note") or "").strip()[:240]
                else:
                    body = (
                        "What worked best for me was monitoring niche communities/chats with strict keyword "
                        "filtering instead of competing on saturated job boards hours after a post goes live. "
                        "Replying within the first 5–10 minutes with 2–3 relevant portfolio examples made "
                        "the biggest difference."
                    )
                    rules_note = (
                        "Найден релевантный тред (шаблонный ответ без LLM_API_KEY; проверьте перед отправкой)."
                    )

                draft = await self.db.create_reddit_draft(
                    kind="comment",
                    subreddit=post.subreddit,
                    task_prompt=f"Reply to thread: {post.title}",
                    target_thing_id=post.fullname,
                    target_url=post.url,
                    target_title=post.title,
                    title=f"Комментарий в r/{post.subreddit}",
                    body=body,
                    rules_note=rules_note,
                )
                created.append(draft)

        return created

    async def rewrite_draft(
        self, draft_id: int, instruction: str
    ) -> RedditDraftRecord | None:
        draft = await self.db.get_reddit_draft(draft_id)
        if draft is None or draft.status != "pending":
            return None

        user_prompt = (
            f"Kind: {draft.kind}\n"
            f"Subreddit: r/{draft.subreddit}\n"
            f"Current title: {draft.title}\n"
            f"Current body:\n{draft.body}\n\n"
            f"Rewrite instruction: {instruction}\n"
        )
        llm_data = await self._call_llm_json(REWRITE_SYSTEM_PROMPT, user_prompt)
        if llm_data and llm_data.get("body"):
            new_title = (
                str(llm_data.get("title") or draft.title).strip()[:200]
                if draft.kind == "post"
                else draft.title
            )
            new_body = str(llm_data["body"]).strip()
            new_note = str(llm_data.get("rules_note") or draft.rules_note).strip()[:240]
            return await self.db.update_reddit_draft_content(
                draft_id, title=new_title, body=new_body, rules_note=new_note
            )

        # Fallback simple rewrite when LLM is not configured
        updated_body = draft.body
        if "короче" in instruction.lower() and len(updated_body) > 260:
            updated_body = updated_body[:257].rstrip() + "..."
        return await self.db.update_reddit_draft_content(
            draft_id,
            title=draft.title,
            body=updated_body,
            rules_note="Для умного ИИ-рерайта укажите LLM_PROVIDER=gemini и LLM_API_KEY в .env.",
        )

    async def publish_draft(self, draft_id: int) -> tuple[bool, str]:
        draft = await self.db.get_reddit_draft(draft_id)
        if draft is None:
            return False, "Черновик не найден."
        if draft.status != "pending":
            return False, f"Черновик уже имеет статус '{draft.status}'."

        if not self.settings.reddit_publish_enabled:
            return (
                False,
                "Reddit API не подключён в .env (REDDIT_CLIENT_ID / SECRET / USERNAME / PASSWORD). "
                "Скопируйте текст вручную и откройте ссылку на тред/сабреддит ниже.",
            )

        published_24h = await self.db.count_reddit_published_last_24h()
        if published_24h >= self.settings.reddit_max_publishes_per_day:
            return (
                False,
                f"Сработал антибан-лимит: уже опубликовано {published_24h}/"
                f"{self.settings.reddit_max_publishes_per_day} за последние 24ч. "
                "Подождите или увеличьте REDDIT_MAX_PUBLISHES_PER_DAY в .env.",
            )

        try:
            if draft.kind == "post":
                url = await self.reddit.submit_self_post(
                    draft.subreddit, draft.title, draft.body
                )
            else:
                if not draft.target_thing_id:
                    return False, "У черновика комментария отсутствует target_thing_id."
                url = await self.reddit.submit_comment(
                    draft.target_thing_id, draft.body
                )
        except Exception as exc:
            logger.warning("Reddit publish failed for draft %s: %s", draft_id, exc)
            return False, f"Ошибка Reddit API: {exc}"

        await self.db.set_reddit_draft_status(draft_id, "published", published_url=url)
        return True, url
