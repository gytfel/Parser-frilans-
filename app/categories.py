from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Category:
    code: str
    title: str
    emoji: str
    keywords: tuple[str, ...]

    @property
    def label(self) -> str:
        return f"{self.emoji} {self.title}"


CATEGORIES: tuple[Category, ...] = (
    Category(
        code="dev",
        title="Разработка и IT",
        emoji="💻",
        keywords=(
            "python", "javascript", "typescript", "react", "vue", "node", "django",
            "fastapi", "php", "laravel", "сайт", "лендинг", "верстк", "вёрстк",
            "разработчик", "программист", "парсер", "скрипт", "приложение", "tilda",
            "wordpress", "1с", "backend", "frontend", "fullstack", "api",
        ),
    ),
    Category(
        code="ai_auto",
        title="Боты и ИИ-автоматизация",
        emoji="🤖",
        keywords=(
            "бот", "telegram", "телеграм", "mini app", "чат-бот", "чатбот",
            "нейросет", "chatgpt", "ai ", "ии ", "n8n", "make.com", "автоматизац",
            "интеграц", "aiogram", "crm",
        ),
    ),
    Category(
        code="design",
        title="Дизайн и графика",
        emoji="🎨",
        keywords=(
            "дизайнер", "дизайн", "figma", "фигма", "логотип", "баннер", "обложк",
            "инфографик", "презентац", "фирменный стиль", "ui/ux", "ux/ui",
            "иллюстрац", "3d", "креатив", "карточк",
        ),
    ),
    Category(
        code="video",
        title="Монтаж и видео",
        emoji="🎬",
        keywords=(
            "монтаж", "монтажер", "монтажёр", "reels", "рилс", "shorts", "шортс",
            "tiktok", "тикток", "youtube", "ютуб", "видео", "premiere", "after effects",
            "capcut", "моушн", "motion", "видеограф",
        ),
    ),
    Category(
        code="marketing",
        title="Маркетинг и трафик",
        emoji="📈",
        keywords=(
            "таргет", "таргетолог", "маркетолог", "директ", "яндекс директ", "авитолог",
            "smm", "смм", "продвижен", "трафик", "закуп", "реклам", "seo", "сео",
            "контекст", "лидогенерац", "tg ads",
        ),
    ),
    Category(
        code="copywriting",
        title="Тексты и контент",
        emoji="✍️",
        keywords=(
            "копирайтер", "текст", "стать", "контент", "сценари", "редактор",
            "посты", "переводчик", "перевод", "контент-менеджер", "райтер",
        ),
    ),
    Category(
        code="mp",
        title="Маркетплейсы (WB / Ozon)",
        emoji="🛒",
        keywords=(
            "wildberries", "вайлдберриз", "wb", "вб", "ozon", "озон",
            "маркетплейс", "селлер", "карточки товаров", "менеджер wb", "менеджер ozon",
        ),
    ),
)

CATEGORY_BY_CODE: dict[str, Category] = {c.code: c for c in CATEGORIES}
VALID_CATEGORY_CODES: tuple[str, ...] = tuple(c.code for c in CATEGORIES)
