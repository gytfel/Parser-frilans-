from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = ROOT / ".env"
ENV_EXAMPLE_PATH = ROOT / ".env.example"

PLACEHOLDER_MARKER = "REPLACE_WITH_YOUR"


def parse_env_lines(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, val = stripped.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def is_env_configured(env_path: Path = ENV_PATH) -> bool:
    if not env_path.exists():
        return False
    values = parse_env_lines(env_path.read_text(encoding="utf-8"))
    token = values.get("BOT_TOKEN", "").strip()
    return bool(token) and PLACEHOLDER_MARKER not in token


def apply_env_updates(template_text: str, updates: dict[str, str]) -> str:
    seen: set[str] = set()
    out_lines: list[str] = []
    for raw_line in template_text.splitlines():
        stripped = raw_line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                out_lines.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out_lines.append(raw_line)

    for key, val in updates.items():
        if key not in seen:
            out_lines.append(f"{key}={val}")

    return "\n".join(out_lines).rstrip("\n") + "\n"


def _ask(prompt: str, *, required: bool = False, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    while True:
        try:
            raw = input(f"{prompt}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nНастройка отменена.")
            sys.exit(1)
        if raw:
            return raw
        if default:
            return default
        if not required:
            return ""
        print("  Это поле обязательно. Попробуйте ещё раз.")


def run_interactive_setup(env_path: Path = ENV_PATH, example_path: Path = ENV_EXAMPLE_PATH) -> None:
    base_text = (
        env_path.read_text(encoding="utf-8")
        if env_path.exists()
        else example_path.read_text(encoding="utf-8")
    )
    existing = parse_env_lines(base_text)

    print("\n=== Настройка Freelance Radar Bot (.env) ===")
    print("Нажимайте Enter, чтобы оставить значение по умолчанию или пропустить опциональные поля.\n")

    current_token = existing.get("BOT_TOKEN", "")
    if PLACEHOLDER_MARKER in current_token:
        current_token = ""
    bot_token = _ask("1. BOT_TOKEN (получить у @BotFather)", required=True, default=current_token)

    current_admin = existing.get("ADMIN_IDS", "")
    if current_admin == "123456789":
        current_admin = ""
    admin_ids = _ask("2. ADMIN_IDS — ваш Telegram ID (узнать у @userinfobot)", default=current_admin)

    llm_provider = _ask(
        "3. LLM_PROVIDER (gemini / openai_compatible / heuristic)",
        default=existing.get("LLM_PROVIDER", "heuristic") or "heuristic",
    ).lower()
    llm_api_key = ""
    llm_model = existing.get("LLM_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash"
    llm_base_url = existing.get("LLM_BASE_URL", "https://api.openai.com/v1")

    if llm_provider in {"gemini", "openai_compatible"}:
        llm_api_key = _ask(
            "4. LLM_API_KEY (ключ Gemini / OpenRouter / DeepSeek, можно пропустить)",
            default=existing.get("LLM_API_KEY", ""),
        )
        llm_model = _ask("5. LLM_MODEL", default=llm_model)
        if llm_provider == "openai_compatible":
            llm_base_url = _ask("6. LLM_BASE_URL", default=llm_base_url)
        if not llm_api_key:
            llm_provider = "heuristic"

    updates = {
        "BOT_TOKEN": bot_token,
        "ADMIN_IDS": admin_ids,
        "LLM_PROVIDER": llm_provider,
        "LLM_API_KEY": llm_api_key,
        "LLM_MODEL": llm_model,
        "LLM_BASE_URL": llm_base_url,
    }
    env_path.write_text(apply_env_updates(base_text, updates), encoding="utf-8")
    print(f"\nГотово! Конфиг сохранён в {env_path}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Interactive .env setup for Freelance Radar Bot")
    parser.add_argument("--check", action="store_true", help="Exit 0 if .env is configured, else 1")
    parser.add_argument("--force", action="store_true", help="Re-run setup even if .env is configured")
    args = parser.parse_args()

    if args.check:
        sys.exit(0 if is_env_configured() else 1)

    if not args.force and is_env_configured():
        return

    run_interactive_setup()


if __name__ == "__main__":
    main()
