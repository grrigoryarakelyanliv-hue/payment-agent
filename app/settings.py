"""Настройки: секреты из .env, поведение магазина из config.yaml. Код под магазин не правится."""
from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


class Secrets(BaseModel):
    telegram_bot_token: str = ""
    manager_chat_id: int = 0
    yookassa_mcp_url: str = "https://mcp.yookassa.ru"
    yookassa_mcp_token: str = ""
    yookassa_shop_id: str = ""
    yookassa_secret_key: str = ""
    llm_provider: str = "anthropic"
    llm_api_key: str = ""
    llm_model: str = "claude-opus-5-5"
    llm_base_url: str = ""


class ShopConfig(BaseModel):
    shop_name: str = "Магазин"
    tone: str = "вежливо и коротко"
    currency: str = "RUB"
    return_url: str = "https://t.me/"
    refund_escalation_threshold: float = 5000
    max_tool_calls: int = 8
    llm_timeout_s: float = 60
    mcp_timeout_s: float = 30
    payment_poll_interval_s: int = 30
    payment_poll_duration_s: int = 900
    search_days_default: int = 7
    refund_policy: str = ""
    support_contact: str = ""
    llm_effort: str = "medium"
    llm_fallbacks: bool = True
    db_path: str = "data.db"
    session_idle_s: int = 1800
    # Реальные имена инструментов MCP ЮKassa (из tools/list) — если отличаются от наших по умолчанию
    mcp_tool_names: dict[str, str] = {}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def load_secrets() -> Secrets:
    data = {k: _env(k.upper()) for k in Secrets.model_fields}
    return Secrets(**{k: v for k, v in data.items() if v != ""})


def load_config(path: Path | None = None) -> ShopConfig:
    path = path or Path(_env("CONFIG_PATH") or ROOT / "config.yaml")
    with open(path, encoding="utf-8") as f:
        return ShopConfig(**(yaml.safe_load(f) or {}))
