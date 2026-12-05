"""Сборка всех частей приложения (общая для бота и консоли)."""
from __future__ import annotations

from dataclasses import dataclass

from .agent import Agent
from .db import DB
from .llm import make_llm
from .mcp_client import YooKassaMCP
from .payments import PaymentsGateway
from .settings import ROOT, Secrets, ShopConfig, load_config, load_secrets
from .tools_wrapped import Notifier, Toolbox
from .yookassa_api import YooKassaAPI


@dataclass
class Runtime:
    secrets: Secrets
    cfg: ShopConfig
    db: DB
    mcp: YooKassaMCP
    gw: PaymentsGateway
    api: YooKassaAPI
    toolbox: Toolbox
    agent: Agent


async def build(notifier: Notifier) -> Runtime:
    secrets = load_secrets()
    cfg = load_config()
    missing = [n for n in ("yookassa_mcp_token", "llm_api_key") if not getattr(secrets, n)]
    if missing:
        raise SystemExit(f"Заполните в .env: {', '.join(m.upper() for m in missing)}")
    db = DB(ROOT / cfg.db_path)
    mcp = YooKassaMCP(secrets.yookassa_mcp_url, secrets.yookassa_mcp_token, cfg.mcp_timeout_s)
    await mcp.connect()
    api = YooKassaAPI(secrets.yookassa_shop_id, secrets.yookassa_secret_key, cfg.mcp_timeout_s)
    gw = PaymentsGateway(mcp, db, api if secrets.yookassa_secret_key else None, cfg.mcp_tool_names)
    toolbox = Toolbox(gw, db, cfg, notifier)
    agent = Agent(cfg, db, toolbox,
                  lambda system, tools: make_llm(secrets, cfg, system, tools))
    return Runtime(secrets, cfg, db, mcp, gw, api, toolbox, agent)
