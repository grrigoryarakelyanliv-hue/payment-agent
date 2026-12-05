"""Правила безопасности, которые проверяет код, а не промпт.

Все функции чистые (без сети), поэтому легко покрываются тестами.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Iterable


class GuardError(Exception):
    """Действие запрещено правилом безопасности. Текст — понятное объяснение для LLM и журнала."""

    def __init__(self, rule: str, message: str):
        super().__init__(message)
        self.rule = rule
        self.message = message


def money(value: Any) -> Decimal:
    """'1500.00' / 1500 / {'value': '1500.00'} → Decimal с 2 знаками."""
    if isinstance(value, dict):
        value = value.get("value")
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise GuardError("amount_format", f"Некорректная сумма: {value!r}")
    if not d.is_finite():
        raise GuardError("amount_format", f"Некорректная сумма: {value!r}")
    return d.quantize(Decimal("0.01"))


def payment_owner(payment: dict) -> str | None:
    meta = payment.get("metadata") or {}
    tid = meta.get("telegram_id")
    return str(tid) if tid is not None else None


def is_owned_by(payment: dict, telegram_id: str) -> bool:
    return payment_owner(payment) == str(telegram_id)


def filter_owned(payments: Iterable[dict], telegram_id: str) -> list[dict]:
    """Правило 3: клиент видит только свои платежи (по metadata.telegram_id)."""
    return [p for p in payments if is_owned_by(p, telegram_id)]


def ensure_owner(payment: dict, telegram_id: str) -> None:
    if not is_owned_by(payment, telegram_id):
        # Не раскрываем, существует ли чужой платёж.
        raise GuardError("not_owner", "Платёж не найден среди платежей этого клиента.")


def refunded_total(refunds: Iterable[dict]) -> Decimal:
    """Сумма уже сделанных и ещё обрабатываемых возвратов (canceled не считаем)."""
    total = Decimal("0.00")
    for r in refunds:
        if r.get("status") in ("succeeded", "pending"):
            total += money(r.get("amount"))
    return total


def refundable_amount(payment: dict, refunds: Iterable[dict]) -> Decimal:
    paid = money(payment.get("amount"))
    left = paid - refunded_total(refunds)
    return max(left, Decimal("0.00"))


def check_refund(payment: dict, refunds: Iterable[dict], amount: Any, telegram_id: str,
                 open_requests: int = 0) -> Decimal:
    """Правила 1–2: можно ли вообще просить возврат этой суммы по этому платежу.

    Возвращает проверенную сумму (Decimal). Бросает GuardError, если нельзя.
    """
    ensure_owner(payment, telegram_id)
    if payment.get("status") != "succeeded":
        raise GuardError(
            "not_succeeded",
            f"Платёж в статусе «{payment.get('status')}»: деньги не списаны, возвращать нечего.",
        )
    amt = money(amount)
    if amt <= 0:
        raise GuardError("amount_nonpositive", "Сумма возврата должна быть больше нуля.")
    refunds = list(refunds)
    left = refundable_amount(payment, refunds)
    if left <= 0:
        raise GuardError("already_refunded", "По этому платежу возврат уже сделан полностью.")
    if amt > left:
        raise GuardError(
            "amount_exceeds",
            f"Запрошено {amt} ₽, а вернуть по этому платежу можно не больше {left} ₽.",
        )
    if open_requests > 0:
        raise GuardError("duplicate_request", "По этому платежу уже есть заявка на возврат у менеджера.")
    return amt


def needs_large_amount_flag(amount: Decimal, threshold: float) -> bool:
    return amount > Decimal(str(threshold))


class ToolBudget:
    """Правило 5: не больше N вызовов инструментов на одно сообщение клиента."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def spend(self, n: int = 1) -> None:
        if self.used + n > self.limit:
            raise GuardError("tool_budget", f"Превышен лимит {self.limit} вызовов инструментов.")
        self.used += n


def find_duplicate_groups(payments: Iterable[dict], window_s: float = 3600) -> list[list[dict]]:
    """Группы похожих платежей: один order_id (или без него) + одна сумма, созданы в пределах окна.

    Помогает сценарию «списали дважды». Решение, что делать, — за агентом и менеджером.
    """
    from datetime import datetime

    def ts(p: dict) -> float:
        s = str(p.get("created_at", "")).replace("Z", "+00:00")
        try:
            return datetime.fromisoformat(s).timestamp()
        except ValueError:
            return 0.0

    buckets: dict[tuple, list[dict]] = {}
    for p in payments:
        key = ((p.get("metadata") or {}).get("order_id"), str(money(p.get("amount"))))
        buckets.setdefault(key, []).append(p)
    groups = []
    for items in buckets.values():
        if len(items) < 2:
            continue
        items.sort(key=ts)
        if ts(items[-1]) - ts(items[0]) <= window_s:
            groups.append(items)
    return groups
