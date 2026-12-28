from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass

import httpx

from app.categories import CATEGORIES, VALID_CATEGORY_CODES
from app.config import Settings

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://\S+|t\.me/\S+", re.IGNORECASE)
MENTION_RE = re.compile(r"@\w+")
NON_ALNUM_RE = re.compile(r"[^\w\s]+", re.UNICODE)
WHITESPACE_RE = re.compile(r"\s+")

BUDGET_RE = re.compile(
    r"(?:бюджет[:\s-]*|оплата[:\s-]*|ставка[:\s-]*|до\s+|от\s+)?"
    r"(\d[\d\s.,]{0,12}\s?(?:₽|руб\.?|р\.|тыс\.?|к|k|\$|usd|usdt|€|eur)(?:\s*/\s*(?:час|месяц|мес|проект|ролик))?)",
    re.IGNORECASE,
)

# Phrases that strongly signal a freelancer advertising themselves or spam rather than a client
SELF_PROMO_PATTERNS = (
    "#резюме",
    "#услуги",
    "ищу работу",
    "в поиске работы",
    "ищу заказы",
    "возьму заказ",
    "возьму проект",
    "свободен для заказов",
    "свободна для заказов",
    "открыт к заказам",
    "открыта к заказам",
    "предлагаю услуги",
    "оказываю услуги",
    "моё портфолио",
    "мое портфолио",
    "сделаю для вас",
    "выполню на заказ",
    "помогу с запуском",
    "продаю курс",
    "заработок без вложений",
    "криптосигнал",
    "казино",
)

# Phrases that strongly signal a real client looking to hire / buy work
CLIENT_INTENT_PATTERNS = (
    "ищу ",
    "ищем ",
    "нужен ",
    "нужна ",
    "нужны ",
    "нужно ",
    "требуется ",
    "требуются ",
    "кто сможет",
    "кто может",
    "посоветуйте ",
    "ищу специалиста",
    "ищу исполнителя",
    "в команду нужен",
    "в проект нужен",
    "на проект нужен",
    "задача:",
    "вакансия",
    "looking for",
    "hiring",
    "need a ",
)

SYSTEM_PROMPT = f"""Ты фильтр фриланс-заказов и вакансий из Telegram-чатов.
Определи, является ли сообщение РЕАЛЬНЫМ ЗАКАЗОМ или ВАКАНСИЕЙ от заказчика/работодателя (is_order=true).
Если это самореклама исполнителя ("сделаю дизайн", "ищу работу", "моё портфолио"), спам, реклама курсов/каналов, флуд или вопрос не про найм/заказ — ставь is_order=false.

Доступные категории (выбери ровно одну, самую подходящую, или null если is_order=false):
{", ".join(VALID_CATEGORY_CODES)}

Верни строго JSON без markdown-обёрток со следующей структурой:
{{
  "is_order": true/false,
  "category": "<код категории или null>",
  "summary": "<краткая суть заказа в 1 предложение до 140 символов на русском>",
  "budget": "<бюджет если указан, иначе 'Не указан'>"
}}"""


@dataclass
class ClassificationResult:
    is_order: bool
    category: str | None
    summary: str
    budget: str
    reason: str = ""


def normalize_for_dedup(text: str) -> str:
    cleaned = text.lower()
    cleaned = URL_RE.sub(" ", cleaned)
    cleaned = MENTION_RE.sub(" ", cleaned)
    cleaned = NON_ALNUM_RE.sub(" ", cleaned)
    cleaned = WHITESPACE_RE.sub(" ", cleaned).strip()
    return cleaned


def make_dedup_hash(text: str) -> str:
    norm = normalize_for_dedup(text)
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def quick_reject_reason(text: str) -> str | None:
    stripped = text.strip()
    if len(stripped) < 25:
        return "too_short"
    lowered = stripped.lower()
    for bad in SELF_PROMO_PATTERNS:
        if bad in lowered:
            return f"self_promo:{bad}"
    return None


def extract_budget(text: str) -> str:
    match = BUDGET_RE.search(text)
    if not match:
        return "Не указан"
    return WHITESPACE_RE.sub(" ", match.group(1)).strip()


def detect_category_heuristic(text: str) -> str | None:
    lowered = f" {text.lower()} "
    best_code: str | None = None
    best_score = 0
    for cat in CATEGORIES:
        score = sum(1 for kw in cat.keywords if kw in lowered)
        if score > best_score:
            best_score = score
            best_code = cat.code
    return best_code


def make_short_summary(text: str, max_len: int = 140) -> str:
    single_line = WHITESPACE_RE.sub(" ", text).strip()
    if len(single_line) <= max_len:
        return single_line
    return single_line[: max_len - 1].rstrip() + "…"


def classify_heuristic(text: str) -> ClassificationResult:
    reject = quick_reject_reason(text)
    if reject:
        return ClassificationResult(False, None, "", "Не указан", reason=reject)

    lowered = text.lower()
    has_client_intent = any(pat in lowered for pat in CLIENT_INTENT_PATTERNS)
    category = detect_category_heuristic(text)

    if not has_client_intent or category is None:
        return ClassificationResult(
            False,
            None,
            "",
            "Не указан",
            reason="no_client_intent_or_category",
        )

    return ClassificationResult(
        is_order=True,
        category=category,
        summary=make_short_summary(text),
        budget=extract_budget(text),
        reason="heuristic_match",
    )


def _parse_llm_json(raw_content: str, fallback_text: str) -> ClassificationResult:
    cleaned = raw_content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.DOTALL).strip()

    data = json.loads(cleaned)
    is_order = bool(data.get("is_order", False))
    category = data.get("category")
    if category not in VALID_CATEGORY_CODES:
        category = detect_category_heuristic(fallback_text) if is_order else None
    if is_order and category is None:
        is_order = False

    summary = str(data.get("summary") or "").strip() or make_short_summary(fallback_text)
    budget = str(data.get("budget") or "").strip() or extract_budget(fallback_text)

    return ClassificationResult(
        is_order=is_order,
        category=category if is_order else None,
        summary=summary[:160],
        budget=budget[:60],
        reason="llm",
    )


class OrderClassifier:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client = httpx.AsyncClient(timeout=20.0)

    async def close(self) -> None:
        await self._client.aclose()

    async def classify(self, text: str) -> ClassificationResult:
        reject = quick_reject_reason(text)
        if reject:
            return ClassificationResult(False, None, "", "Не указан", reason=reject)

        provider = self.settings.llm_provider.strip().lower()
        api_key = self.settings.llm_api_key.strip()

        if provider == "heuristic" or not api_key:
            return classify_heuristic(text)

        try:
            if provider == "gemini":
                return await self._classify_gemini(text, api_key)
            if provider == "openai_compatible":
                return await self._classify_openai_compatible(text, api_key)
            logger.warning("Unknown LLM_PROVIDER=%s, falling back to heuristic", provider)
            return classify_heuristic(text)
        except Exception as exc:
            logger.warning("LLM classification failed (%s), falling back to heuristic", exc)
            return classify_heuristic(text)

    async def _classify_gemini(self, text: str, api_key: str) -> ClassificationResult:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.settings.llm_model}:generateContent"
        )
        payload = {
            "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"parts": [{"text": text[:2500]}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        resp = await self._client.post(url, params={"key": api_key}, json=payload)
        resp.raise_for_status()
        body = resp.json()
        raw_content = body["candidates"][0]["content"]["parts"][0]["text"]
        return _parse_llm_json(raw_content, text)

    async def _classify_openai_compatible(
        self, text: str, api_key: str
    ) -> ClassificationResult:
        url = f"{self.settings.llm_base_url.rstrip('/')}/chat/completions"
        headers = {"Authorization": f"Bearer {api_key}"}
        payload = {
            "model": self.settings.llm_model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text[:2500]},
            ],
        }
        resp = await self._client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        body = resp.json()
        raw_content = body["choices"][0]["message"]["content"]
        return _parse_llm_json(raw_content, text)
