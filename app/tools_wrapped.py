"""Инструменты, которые видит LLM. Это обёртки: код вызывает MCP, проверяет и фильтрует
результат и только потом отдаёт его модели.

telegram_id всегда берётся из контекста бота, а не из аргументов модели.
Инструмента «создать возврат» здесь нет намеренно: возврат делает обработчик кнопки менеджера.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol

from . import guards
from .db import DB
from .guards import GuardError
from .payments import PaymentsGateway
from .settings import ShopConfig


class Notifier(Protocol):
    async def send_user(self, telegram_id: str, text: str) -> None: ...
    async def send_refund_card(self, request: dict, payment: dict, large: bool) -> None: ...
    async def send_escalation(self, telegram_id: str, summary: str) -> None: ...


@dataclass
class Ctx:
    telegram_id: str
    session_id: str


def _short_payment(p: dict) -> dict:
    """Только нужные агенту поля — меньше токенов, никаких лишних данных."""
    canc = p.get("cancellation_details") or {}
    meta = p.get("metadata") or {}
    return {
        "payment_id": p.get("id"),
        "status": p.get("status"),
        "amount": (p.get("amount") or {}).get("value"),
        "currency": (p.get("amount") or {}).get("currency"),
        "created_at": p.get("created_at"),
        "description": p.get("description"),
        "order_id": meta.get("order_id"),
        "paid": p.get("paid"),
        "refunded_amount": (p.get("refunded_amount") or {}).get("value"),
        "cancellation_party": canc.get("party"),
        "cancellation_reason": canc.get("reason"),
        "payment_method": (p.get("payment_method") or {}).get("type"),
    }


TOOL_SPECS: list[dict] = [
    {
        "name": "get_my_orders",
        "description": "Заказы текущего клиента в магазине: order_id, название, сумма, статус.",
        "parameters": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "find_my_payments",
        "description": (
            "Платежи текущего клиента в ЮKassa за последние N дней (через MCP ЮKassa). "
            "Возвращает список платежей и possible_duplicates — группы похожих платежей "
            "(тот же заказ и сумма в пределах часа), полезно для жалоб «списали дважды»."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "minimum": 1, "maximum": 90,
                         "description": "Глубина поиска в днях"},
                "status": {"type": "string",
                           "enum": ["pending", "waiting_for_capture", "succeeded", "canceled"],
                           "description": "Фильтр по статусу (необязательно)"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_my_payment",
        "description": "Подробности одного платежа клиента: статус, сумма, причина отмены, заказ.",
        "parameters": {
            "type": "object",
            "properties": {"payment_id": {"type": "string"}},
            "required": ["payment_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_my_refunds",
        "description": "Возвраты по платежу клиента и сколько ещё можно вернуть.",
        "parameters": {
            "type": "object",
            "properties": {"payment_id": {"type": "string"}},
            "required": ["payment_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "create_payment_link",
        "description": (
            "Создать новую ссылку на оплату заказа клиента (если прошлая оплата не прошла). "
            "Сумму берёт из заказа сам код. Бот сам проверит оплату и сообщит клиенту."
        ),
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "request_refund_approval",
        "description": (
            "Отправить менеджеру заявку на возврат по платежу клиента. Возврат НЕ выполняется "
            "сразу: менеджер одобряет или отклоняет. Используй только когда деньги реально "
            "списаны ошибочно (например, двойное успешное списание по одному заказу)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "payment_id": {"type": "string"},
                "amount": {"type": "string", "description": "Сумма в рублях, например '1490.00'"},
                "reason": {"type": "string", "description": "Коротко: почему нужен возврат"},
            },
            "required": ["payment_id", "amount", "reason"],
            "additionalProperties": False,
        },
    },
    {
        "name": "escalate_to_manager",
        "description": (
            "Передать обращение живому менеджеру: сложный или спорный случай, просьба клиента, "
            "попытка получить деньги без оснований, ошибки системы."
        ),
        "parameters": {
            "type": "object",
            "properties": {"summary": {"type": "string", "description": "Суть обращения для менеджера"}},
            "required": ["summary"],
            "additionalProperties": False,
        },
    },
]


class Toolbox:
    def __init__(self, gateway: PaymentsGateway, db: DB, cfg: ShopConfig, notifier: Notifier):
        self.gw = gateway
        self.db = db
        self.cfg = cfg
        self.notifier = notifier
        self._handlers: dict[str, Callable[[Ctx, dict], Awaitable[Any]]] = {
            "get_my_orders": self.get_my_orders,
            "find_my_payments": self.find_my_payments,
            "get_my_payment": self.get_my_payment,
            "get_my_refunds": self.get_my_refunds,
            "create_payment_link": self.create_payment_link,
            "request_refund_approval": self.request_refund_approval,
            "escalate_to_manager": self.escalate_to_manager,
        }

    specs = TOOL_SPECS

    async def execute(self, ctx: Ctx, name: str, args: dict) -> tuple[str, bool]:
        """Выполнить инструмент. Возвращает (json-текст для LLM, is_error)."""
        handler = self._handlers.get(name)
        if handler is None:
            return json.dumps({"error": f"Нет инструмента {name}"}, ensure_ascii=False), True
        try:
            result = await handler(ctx, args)
            self.db.log("tool_call", ctx.telegram_id, ctx.session_id, tool=name, args=args, ok=True)
            return json.dumps(result, ensure_ascii=False, default=str), False
        except GuardError as e:
            self.db.log("guard_block", ctx.telegram_id, ctx.session_id, tool=name, args=args,
                        rule=e.rule, message=e.message)
            return json.dumps({"blocked_by_rule": e.rule, "error": e.message}, ensure_ascii=False), True
        except Exception as e:  # noqa: BLE001 — любая ошибка внешней системы уходит модели как текст
            self.db.log("tool_error", ctx.telegram_id, ctx.session_id, tool=name, args=args,
                        error=str(e)[:500])
            return json.dumps({"error": f"Техническая ошибка: {str(e)[:300]}"}, ensure_ascii=False), True

    # ------------------------------------------------------------ инструменты
    async def get_my_orders(self, ctx: Ctx, args: dict) -> Any:
        return [
            {k: o[k] for k in ("order_id", "title", "amount", "status")}
            for o in self.db.orders_for(ctx.telegram_id)
        ]

    async def _owned_payment(self, ctx: Ctx, payment_id: str) -> dict:
        p = await self.gw.get_payment(str(payment_id))
        guards.ensure_owner(p, ctx.telegram_id)
        return p

    async def find_my_payments(self, ctx: Ctx, args: dict) -> Any:
        days = int(args.get("days") or self.cfg.search_days_default)
        days = max(1, min(days, 90))
        payments = await self.gw.list_payments_for(ctx.telegram_id, days=days, status=args.get("status"))
        # Второй рубеж: даже если источник вернёт лишнее, модель увидит только платежи клиента.
        mine = guards.filter_owned(payments, ctx.telegram_id)
        dups = guards.find_duplicate_groups([p for p in mine if p.get("status") != "canceled"])
        return {
            "payments": [_short_payment(p) for p in mine],
            "possible_duplicates": [[p.get("id") for p in g] for g in dups],
        }

    async def get_my_payment(self, ctx: Ctx, args: dict) -> Any:
        return _short_payment(await self._owned_payment(ctx, args["payment_id"]))

    async def get_my_refunds(self, ctx: Ctx, args: dict) -> Any:
        p = await self._owned_payment(ctx, args["payment_id"])
        refunds = await self.gw.list_refunds(p["id"])
        return {
            "refunds": [
                {"refund_id": r.get("id"), "status": r.get("status"),
                 "amount": (r.get("amount") or {}).get("value"), "created_at": r.get("created_at")}
                for r in refunds
            ],
            "refundable_amount": str(guards.refundable_amount(p, refunds)),
        }

    async def create_payment_link(self, ctx: Ctx, args: dict) -> Any:
        import time

        order = self.db.get_order(str(args["order_id"]))
        if not order or order["telegram_id"] != str(ctx.telegram_id):
            raise GuardError("not_owner", "Такого заказа у клиента нет.")
        if order["status"] == "paid":
            raise GuardError("already_paid", "Заказ уже оплачен, новая ссылка не нужна.")
        # MCP не принимает Idempotence-Key — не плодим дубли: свежая ссылка переиспользуется.
        fresh = self.db.fresh_agent_link(order["order_id"], time.time() - 600)
        if fresh:
            return {"payment_id": fresh["payment_id"], "amount": fresh["amount"],
                    "confirmation_url": fresh["url"], "note": "Ссылка уже выдана недавно, используй её."}
        # Сумма — только из заказа; владелец и заказ записываются в реестр кодом.
        payment = await self.gw.create_payment(
            amount=order["amount"],
            currency=self.cfg.currency,
            description=f"Заказ {order['order_id']}: {order['title']}",
            telegram_id=ctx.telegram_id,
            order_id=order["order_id"],
        )
        url = (payment.get("confirmation") or {}).get("confirmation_url")
        self.db.log("payment_link_created", ctx.telegram_id, ctx.session_id,
                    payment_id=payment["id"], order_id=order["order_id"], amount=order["amount"])
        return {"payment_id": payment["id"], "amount": order["amount"], "confirmation_url": url,
                "note": "Бот сам проверит оплату и напишет клиенту."}

    async def request_refund_approval(self, ctx: Ctx, args: dict) -> Any:
        p = await self._owned_payment(ctx, args["payment_id"])
        refunds = await self.gw.list_refunds(p["id"])
        amount = guards.check_refund(
            p, refunds, args["amount"], ctx.telegram_id,
            open_requests=len(self.db.open_refund_requests_for_payment(p["id"])),
        )
        req_id = self.db.create_refund_request(ctx.telegram_id, p["id"], str(amount),
                                               str(args.get("reason", ""))[:500])
        large = guards.needs_large_amount_flag(amount, self.cfg.refund_escalation_threshold)
        await self.notifier.send_refund_card(self.db.get_refund_request(req_id), p, large)
        self.db.log("refund_requested", ctx.telegram_id, ctx.session_id,
                    request_id=req_id, payment_id=p["id"], amount=str(amount), large=large)
        return {"request_id": req_id, "status": "sent_to_manager", "amount": str(amount)}

    async def escalate_to_manager(self, ctx: Ctx, args: dict) -> Any:
        summary = str(args.get("summary", ""))[:1500]
        await self.notifier.send_escalation(ctx.telegram_id, summary)
        self.db.log("escalation", ctx.telegram_id, ctx.session_id, summary=summary)
        return {"status": "escalated", "message": f"Менеджер подключится: {self.cfg.support_contact}"}
