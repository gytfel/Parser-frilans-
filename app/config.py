from __future__ import annotations

from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Bot
    bot_token: str = Field(default="", alias="BOT_TOKEN")
    admin_ids_raw: str = Field(default="", alias="ADMIN_IDS")

    # Telethon userbot
    tg_api_id: int | None = Field(default=None, alias="TG_API_ID")
    tg_api_hash: str = Field(default="", alias="TG_API_HASH")
    tg_session_name: str = Field(default="data/collector_session", alias="TG_SESSION_NAME")

    # LLM
    llm_provider: str = Field(default="heuristic", alias="LLM_PROVIDER")
    llm_api_key: str = Field(default="", alias="LLM_API_KEY")
    llm_model: str = Field(default="gemini-2.5-flash", alias="LLM_MODEL")
    llm_base_url: str = Field(default="https://api.openai.com/v1", alias="LLM_BASE_URL")

    # Monetization & limits
    free_delay_minutes: int = Field(default=25, alias="FREE_DELAY_MINUTES")
    free_daily_limit: int = Field(default=5, alias="FREE_DAILY_LIMIT")
    referral_bonus_days: int = Field(default=7, alias="REFERRAL_BONUS_DAYS")
    pro_7d_stars: int = Field(default=99, alias="PRO_7D_STARS")
    pro_30d_stars: int = Field(default=299, alias="PRO_30D_STARS")
    pro_90d_stars: int = Field(default=749, alias="PRO_90D_STARS")

    # Showcase channel
    showcase_channel_id: str = Field(default="", alias="SHOWCASE_CHANNEL_ID")
    showcase_delay_minutes: int = Field(default=60, alias="SHOWCASE_DELAY_MINUTES")

    # Storage
    db_path: str = Field(default="data/radar.db", alias="DB_PATH")
    sources_file: str = Field(default="sources.txt", alias="SOURCES_FILE")

    @property
    def admin_ids(self) -> set[int]:
        ids: set[int] = set()
        for chunk in self.admin_ids_raw.split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                ids.add(int(chunk))
        return ids

    @property
    def collector_enabled(self) -> bool:
        return bool(self.tg_api_id and self.tg_api_hash.strip())

    def load_sources(self) -> list[str | int]:
        path = Path(self.sources_file)
        if not path.exists():
            return []
        sources: list[str | int] = []
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lstrip("-").isdigit():
                sources.append(int(line))
            else:
                sources.append(line.lstrip("@"))
        return sources


def load_settings() -> Settings:
    return Settings()
