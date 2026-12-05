"""Действия, которые выполняет код без LLM: возврат по решению менеджера и опрос оплат."""
from __future__ import annotations

import asyncio
import logging
import time

from . import guards
from .db import DB
from .guards import GuardError
from .payments import PaymentsGateway
from .settings import ShopConfig
from .tools_wrapped import Notifier
from .yookassa_api import YooKassaAPI

log = logging.getLogger(__name__)


async def approve_refund(req_id: int, *, db: DB, gw: PaymentsGateway, api: YooKassaAPI,
                         cfg: ShopConfig, notifier: Notifier) -> str:
    """Менеджер нажал «Одобрить». Сумма и платёж — только из заявки. Возвращает текст для менеджера."""
    if not db.claim_refund_request(req_id):
        return "Заявка уже обработана."
    req = db.get_refund_request(req_id)
    try:
        # Повторная проверка правил: за время ожидания мог пройти другой возврат.
        payment = await gw.get_payment(req["payment_id"])
        refunds = await gw.list_refunds(req["payment_id"])
        amount = guards.check_refund(payment, refunds, req["amount"], req["telegram_id"])
        refund = await api.create_refund(
            payment_id=req["payment_id"], amount=str(amount), currency=cfg.currency,
            idempotence_key=f"refund-request-{req_id}",
            description=f"Возврат по заявке #{req_id}: {req['reason']}",
        )
    except GuardError as e:
        db.finish_refund_request(req_id, "failed", note=e.message)
        db.log("guard_block", req["telegram_id"], None, tool="approve_refund", rule=e.rule,
               message=e.message, request_id=req_id)
        return f"Возврат остановлен проверкой: {e.message}"
    except Exception as e:  # noqa: BLE001
        db.finish_refund_request(req_id, "failed", note=str(e)[:300])
        db.log("refund_error", req["telegram_id"], None, request_id=req_id, error=str(e)[:500])
        return f"Ошибка при создании возврата: {str(e)[:300]}"

    refund_id = refund.get("id")
    status = refund.get("status")
    # Статус возврата перепроверяем через MCP — так в демо видно и REST, и MCP.
    try:
        if refund_id:
            status = (await gw.get_refund(refund_id)).get("status", status)
    except Exception as e:  # noqa: BLE001
        log.warning("Не удалось проверить возврат через MCP: %s", e)
    db.finish_refund_request(req_id, "done", refund_id=refund_id, note=status)
    db.log("refund_done", req["telegram_id"], None, request_id=req_id, refund_id=refund_id,
           amount=str(amount), status=status)
    await notifier.send_user(
        req["telegram_id"],
        f"Менеджер одобрил возврат {amount} ₽ за лишнее списание. "
        f"Деньги вернутся на карту, обычно это занимает от 1 до 7 рабочих дней в зависимости от банка.",
    )
    return f"Возврат {amount} ₽ создан ({refund_id}), статус: {status}. Клиент уведомлён."


async def reject_refund(req_id: int, *, db: DB, notifier: Notifier) -> str:
    if not db.reject_refund_request(req_id, "отклонено менеджером"):
        return "Заявка уже обработана."
    req = db.get_refund_request(req_id)
    db.log("refund_rejected", req["telegram_id"], None, request_id=req_id)
    await notifier.send_user(
        req["telegram_id"],
        "Менеджер проверил заявку на возврат и пока не подтвердил её. Он свяжется с вами в этом чате.",
    )
    return "Заявка отклонена, клиент уведомлён."


async def poll_payment_links_once(*, db: DB, gw: PaymentsGateway, cfg: ShopConfig,
                                  notifier: Notifier) -> None:
    """Вебхуков через MCP нет — опрашиваем статус новых ссылок."""
    now = time.time()
    for link in db.pending_links():
        if now - link["created_at"] > cfg.payment_poll_duration_s:
            db.set_link_status(link["payment_id"], "expired")
            continue
        try:
            p = await gw.get_payment(link["payment_id"])
        except Exception as e:  # noqa: BLE001
            log.warning("Опрос платежа %s: %s", link["payment_id"], e)
            continue
        status = p.get("status")
        if status == "succeeded":
            db.set_link_status(link["payment_id"], "succeeded")
            db.set_order_status(link["order_id"], "paid")
            db.log("payment_recovered", link["telegram_id"], None, payment_id=link["payment_id"],
                   order_id=link["order_id"], amount=link["amount"])
            await notifier.send_user(
                link["telegram_id"],
                f"Оплата прошла ✅ Заказ {link['order_id']} на {link['amount']} ₽ оплачен, передаём его в работу.",
            )
        elif status == "canceled":
            db.set_link_status(link["payment_id"], "canceled")
            reason = (p.get("cancellation_details") or {}).get("reason", "")
            db.log("payment_link_canceled", link["telegram_id"], None,
                   payment_id=link["payment_id"], reason=reason)
            await notifier.send_user(
                link["telegram_id"],
                "Оплата по новой ссылке тоже не прошла. Напишите мне — разберёмся, в чём причина.",
            )


async def poll_forever(*, db: DB, gw: PaymentsGateway, cfg: ShopConfig, notifier: Notifier) -> None:
    while True:
        try:
            await poll_payment_links_once(db=db, gw=gw, cfg=cfg, notifier=notifier)
        except Exception:  # noqa: BLE001
            log.exception("Ошибка опроса оплат")
        await asyncio.sleep(cfg.payment_poll_interval_s)
