"""Шлюз к платежам через MCP ЮKassa.

Единственное место, где знаем имена и аргументы инструментов MCP. Если реальные имена
из tools/list отличаются — переопределяются в config.yaml → mcp_tool_names, код не трогаем.
Аргументы построены по образцу REST API ЮKassa; сверить с docs/mcp_tools.json.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .mcp_client import YooKassaMCP

DEFAULT_NAMES = {
    "list_payments": "list_payments",
    "get_payment": "get_payment",
    "create_payment": "create_payment",
    "list_refunds": "list_refunds",
    "get_refund": "get_refund",
}


def _items(data: Any) -> list[dict]:
    """MCP может вернуть {'items': [...]}, список или объект с вложенным ответом."""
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
    def __init__(self, mcp: YooKassaMCP, names: dict[str, str] | None = None):
        self.mcp = mcp
        self.names = {**DEFAULT_NAMES, **(names or {})}

    async def list_payments(self, days: int = 7, status: str | None = None,
                            limit: int = 100) -> list[dict]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        args: dict[str, Any] = {
            "created_at.gte": since.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
            "limit": limit,
        }
        if status:
            args["status"] = status
        return _items(await self.mcp.call(self.names["list_payments"], args))

    async def get_payment(self, payment_id: str) -> dict:
        return _obj(await self.mcp.call(self.names["get_payment"], {"payment_id": payment_id}))

    async def create_payment(self, *, amount: str, currency: str, description: str,
                             metadata: dict, return_url: str, idempotence_key: str) -> dict:
        args = {
            "amount": {"value": amount, "currency": currency},
            "capture": True,
            "confirmation": {"type": "redirect", "return_url": return_url},
            "description": description[:128],
            "metadata": metadata,
            "idempotence_key": idempotence_key,
        }
        return _obj(await self.mcp.call(self.names["create_payment"], args))

    async def list_refunds(self, payment_id: str) -> list[dict]:
        return _items(await self.mcp.call(self.names["list_refunds"], {"payment_id": payment_id}))

    async def get_refund(self, refund_id: str) -> dict:
        return _obj(await self.mcp.call(self.names["get_refund"], {"refund_id": refund_id}))
