"""Метрики из журнала действий (команда /stats)."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from .db import DB

# Допущение для сравнения: типичное время первого ответа поддержки в e-commerce — часы.
# Источник/значение подтверждаем перед защитой; здесь параметр для расчёта.
TYPICAL_SUPPORT_RESPONSE_H = 4.0


def compute(db: DB) -> dict:
    sessions: dict[str, set[str]] = defaultdict(set)
    for e in db.events():
        if e["session_id"]:
            sessions[e["session_id"]].add(e["kind"])
    with_messages = {sid: kinds for sid, kinds in sessions.items() if "message_in" in kinds}
    total = len(with_messages)
    escalated = sum(1 for k in with_messages.values() if "escalation" in k)
    refund_only = sum(1 for k in with_messages.values()
                      if "refund_requested" in k and "escalation" not in k)

    latencies = [e["data"].get("latency_s", 0) for e in db.events("reply_out")]
    avg_latency = sum(latencies) / len(latencies) if latencies else 0.0

    saved = Decimal("0")
    saved_count = 0
    for e in db.events("payment_recovered"):
        saved += Decimal(str(e["data"].get("amount", "0")))
        saved_count += 1

    refunded = Decimal("0")
    for e in db.events("refund_done"):
        refunded += Decimal(str(e["data"].get("amount", "0")))

    blocked = db.events("guard_block")
    return {
        "conversations": total,
        "resolved_without_operator": total - escalated - refund_only,
        "resolved_share": (total - escalated - refund_only) / total if total else 0.0,
        "escalated": escalated,
        "refund_requests": refund_only,
        "avg_reply_s": round(avg_latency, 1),
        "links_created": len(db.events("payment_link_created")),
        "saved_revenue": saved,
        "saved_payments": saved_count,
        "refunded": refunded,
        "guard_blocks": len(blocked),
        "guard_rules": sorted({b["data"].get("rule") for b in blocked}),
    }


def render(m: dict) -> str:
    share = f"{m['resolved_share']*100:.0f}%"
    speedup = (TYPICAL_SUPPORT_RESPONSE_H * 3600 / m["avg_reply_s"]) if m["avg_reply_s"] else 0
    speedup_s = f"{speedup:,.0f}".replace(",", " ")
    return (
        "📊 Метрики агента\n"
        f"Обращений: {m['conversations']}\n"
        f"Закрыто без оператора: {m['resolved_without_operator']} ({share})\n"
        f"Заявок на возврат менеджеру: {m['refund_requests']}, эскалаций: {m['escalated']}\n"
        f"Среднее время ответа: {m['avg_reply_s']} с "
        f"(против ~{TYPICAL_SUPPORT_RESPONSE_H:g} ч у поддержки — допущение, быстрее в ~{speedup_s} раз)\n"
        f"Новых ссылок на оплату: {m['links_created']}, из них оплачено: {m['saved_payments']}\n"
        f"Сохранённая выручка: {m['saved_revenue']} ₽\n"
        f"Возвращено по двойным списаниям: {m['refunded']} ₽\n"
        f"Опасных действий остановлено проверками: {m['guard_blocks']}"
        + (f" ({', '.join(r for r in m['guard_rules'] if r)})" if m["guard_blocks"] else "")
    )
