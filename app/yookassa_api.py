"""REST API ЮKassa — только то, чего нет в MCP.

- create_refund: возврат (через MCP его создать нельзя). Вызывается ТОЛЬКО из обработчика
  кнопки менеджера, не из LLM.
- list_refunds / get_refund: MCP-токен тестового магазина получает на них "forbidden".
"""
from __future__ import annotations

from typing import Any

import httpx

API = "https://api.yookassa.ru/v3"


class YooKassaAPI:
    def __init__(self, shop_id: str, secret_key: str, timeout: float = 30.0):
        self.auth = (shop_id, secret_key)
        self.timeout = timeout

    async def _post(self, path: str, body: dict, idempotence_key: str) -> dict:
        async with httpx.AsyncClient(timeout=self.timeout, auth=self.auth) as c:
            r = await c.post(f"{API}{path}", json=body, headers={"Idempotence-Key": idempotence_key})
            if r.status_code >= 400:
                raise YooKassaError(r.status_code, r.text)
            return r.json()

    async def _get(self, path: str) -> dict:
        async with httpx.AsyncClient(timeout=self.timeout, auth=self.auth) as c:
            r = await c.get(f"{API}{path}")
            if r.status_code >= 400:
                raise YooKassaError(r.status_code, r.text)
            return r.json()

    async def create_refund(self, payment_id: str, amount: str, currency: str,
                            idempotence_key: str, description: str = "") -> dict:
        body: dict[str, Any] = {
            "payment_id": payment_id,
            "amount": {"value": amount, "currency": currency},
        }
        if description:
            body["description"] = description[:250]
        return await self._post("/refunds", body, idempotence_key)

    async def list_refunds(self, payment_id: str) -> list[dict]:
        async with httpx.AsyncClient(timeout=self.timeout, auth=self.auth) as c:
            r = await c.get(f"{API}/refunds", params={"payment_id": payment_id, "limit": 100})
            if r.status_code >= 400:
                raise YooKassaError(r.status_code, r.text)
            return r.json().get("items", [])

    async def get_refund(self, refund_id: str) -> dict:
        return await self._get(f"/refunds/{refund_id}")

    async def create_payment(self, amount: str, currency: str, description: str,
                             metadata: dict, return_url: str, idempotence_key: str) -> dict:
        body = {
            "amount": {"value": amount, "currency": currency},
            "capture": True,
            "confirmation": {"type": "redirect", "return_url": return_url},
            "description": description[:128],
            "metadata": metadata,
        }
        return await self._post("/payments", body, idempotence_key)

    async def get_payment(self, payment_id: str) -> dict:
        return await self._get(f"/payments/{payment_id}")


class YooKassaError(RuntimeError):
    def __init__(self, status: int, body: str):
        super().__init__(f"ЮKassa API {status}: {body[:500]}")
        self.status = status
        self.body = body
