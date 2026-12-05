"""Подготовить демо: заказы в SQLite и платежи в тестовом магазине через MCP ЮKassa.

Запуск: .venv\\Scripts\\python.exe -m scripts.seed_demo --as <telegram_id клиента>

Платёж становится succeeded только после оплаты тестовой картой, поэтому скрипт печатает
ссылки — откройте их и оплатите (тестовые карты — в документации ЮKassa, раздел «Тестовые карты»).
"""
from __future__ import annotations

import argparse
import asyncio

from app.db import DB
from app.mcp_client import YooKassaMCP
from app.payments import PaymentsGateway
from app.settings import ROOT, load_config, load_secrets

ORDERS = [
    # order_id, название, сумма, что сделать с каждым платежом
    ("DEMO-1", "Наушники", "2490.00", ["оплатить УСПЕШНОЙ тестовой картой"]),
    ("DEMO-2", "Рюкзак", "3990.00", ["оплатить картой с ОТКАЗОМ (например, «недостаточно средств»)"]),
    ("DEMO-3", "Кроссовки", "1490.00", ["оплатить УСПЕШНОЙ картой", "оплатить УСПЕШНОЙ картой ещё раз"]),
    ("DEMO-4", "Куртка", "4590.00", ["оплатить картой с ОТКАЗОМ 5555 5555 5555 4600 (4642 в этом магазине проходит)"]),
]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as", dest="tid", required=True)
    a = ap.parse_args()
    s, cfg = load_secrets(), load_config()
    db = DB(ROOT / cfg.db_path)
    mcp = YooKassaMCP(s.yookassa_mcp_url, s.yookassa_mcp_token)
    await mcp.connect()
    gw = PaymentsGateway(mcp, db, None, cfg.mcp_tool_names)
    try:
        print(f"Клиент telegram_id={a.tid}\n")
        for order_id, title, amount, actions in ORDERS:
            db.upsert_order(order_id, a.tid, title, amount)
            for i, action in enumerate(actions, 1):
                p = await gw.create_payment(amount=amount, currency=cfg.currency,
                                            description=f"Заказ {order_id}: {title}",
                                            telegram_id=a.tid, order_id=order_id, source="seed")
                url = (p.get("confirmation") or {}).get("confirmation_url")
                print(f"{order_id} «{title}» {amount} ₽ — платёж {i}: {action}\n   {url}\n")
    finally:
        await mcp.close()


if __name__ == "__main__":
    asyncio.run(main())
