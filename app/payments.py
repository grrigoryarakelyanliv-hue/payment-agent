"""Шлюз к платежам: MCP ЮKassa + локальный реестр владельцев + REST для возвратов.

Реальные инструменты MCP (tools/list, docs/mcp_tools.json):
  create_payment(amount, description)      → id, status, amount, confirmation_url, created_at
  get_payment(id)                          → тот же объект + cancellation_details и т.д.
  get_payments(created_at_gte, status, …)  → {"items": [...]}
  get_refunds / get_refund                 → в тестовом магазине токен получает "forbidden"
  create_invoice / get_invoice             → счета (в проекте не используются)

Особенности, которые учитывает код:
- MCP не сохраняет metadata, поэтому «чей платёж и какой заказ» хранится в нашей БД
  (payment_links) и подмешивается в объект платежа как metadata — guards работают одинаково.
- Права на возвраты у MCP-токена нет → список возвратов и статус возврата берём из REST API.
- Idempotence-Key в MCP create_payment не передаётся → дубли ссылок отсекает код
  (переиспользуем свежую неоплаченную ссылку по тому же заказу).
"""
from __future__ import annotations

import asyncio
from typing import Any

from .db import DB
from .mcp_client import YooKassaMCP
from .yookassa_api import YooKassaAPI

DEFAULT_NAMES = {
    "list_payments": "get_payments",
    "get_payment": "get_payment",
    "create_payment": "create_payment",
}


def _items(data: Any) -> list[dict]:
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        for key in ("items", "payments", "refunds", "result", "data"):
            if key in data:
                return _items(data[key])
    return []


def _obj(data: Any) -> dict:
    if isinstance(data, dict):
        for key in ("payment", "refund", "result", "data"):
            if key in data and isinstance(data[key], dict):
                return data[key]
        return data
    raise ValueError(f"Неожиданный ответ MCP: {str(data)[:300]}")


class PaymentsGateway:
    def __init__(self, mcp: YooKassaMCP, db: DB, api: YooKassaAPI | None = None,
                 names: dict[str, str] | None = None):
        self.mcp = mcp
        self.db = db
        self.api = api
        self.names = {**DEFAULT_NAMES, **(names or {})}

    def _enrich(self, p: dict) -> dict:
        """Подмешать владельца и заказ из локального реестра (MCP их не хранит)."""
        p = dict(p)
        rec = self.db.payment_record(str(p.get("id")))
        meta = dict(p.get("metadata") or {})
        if rec:
            meta.setdefault("telegram_id", rec["telegram_id"])
            meta.setdefault("order_id", rec["order_id"])
        p["metadata"] = meta
        if p.get("confirmation_url") and not p.get("confirmation"):
            p["confirmation"] = {"confirmation_url": p["confirmation_url"]}
        return p

    async def get_payment(self, payment_id: str) -> dict:
        data = await self.mcp.call(self.names["get_payment"], {"id": payment_id})
        return self._enrich(_obj(data))

    async def list_payments_for(self, telegram_id: str, days: int = 7,
                                status: str | None = None) -> list[dict]:
        """Платежи клиента: id из реестра → get_payment через MCP (параллельно)."""
        import time

        recs = self.db.payments_for(telegram_id, since_ts=time.time() - days * 86400)
        results = await asyncio.gather(*(self.get_payment(r["payment_id"]) for r in recs),
                                       return_exceptions=True)
        out = [p for p in results if isinstance(p, dict)]
        if status:
            out = [p for p in out if p.get("status") == status]
        return out

    async def create_payment(self, *, amount: str, currency: str, description: str,
                             telegram_id: str, order_id: str, source: str = "agent") -> dict:
        data = await self.mcp.call(self.names["create_payment"], {
            "amount": {"value": amount, "currency": currency},
            "description": description[:128],
        })
        p = _obj(data)
        url = p.get("confirmation_url") or (p.get("confirmation") or {}).get("confirmation_url")
        self.db.add_payment_link(p["id"], telegram_id, order_id, amount, url, source=source)
        return self._enrich(p)

    async def list_refunds(self, payment_id: str) -> list[dict]:
        if self.api is None:
            raise RuntimeError("Для проверки возвратов нужен секретный ключ магазина (YOOKASSA_SECRET_KEY)")
        return await self.api.list_refunds(payment_id)

    async def get_refund(self, refund_id: str) -> dict:
        if self.api is None:
            raise RuntimeError("Нет секретного ключа магазина")
        return await self.api.get_refund(refund_id)
