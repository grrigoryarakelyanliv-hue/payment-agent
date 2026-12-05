"""Подготовить демо: заказы в SQLite и платежи в тестовом магазине ЮKassa под одного клиента.

Запуск: .venv\\Scripts\\python.exe -m scripts.seed_demo --as <ваш telegram_id>

Платёж получает статус succeeded только после оплаты тестовой картой, поэтому скрипт печатает
ссылки — откройте их и оплатите:
  - успешная оплата: тестовая карта из документации ЮKassa (раздел «Тестовые карты»);
  - отказ: карта, которая отклоняется (например, «недостаточно средств»).
"""
from __future__ import annotations

import argparse
import asyncio
import uuid

from app.db import DB
from app.settings import ROOT, load_config, load_secrets
from app.yookassa_api import YooKassaAPI

ORDERS = [
    # order_id, title, amount, сколько платежей создать, что сделать с каждым
    ("DEMO-1", "Наушники", "2490.00", ["оплатить успешной тестовой картой"]),
    ("DEMO-2", "Рюкзак", "3990.00", ["оплатить картой с ОТКАЗОМ (не хватает средств)"]),
    ("DEMO-3", "Кроссовки", "1490.00", ["оплатить успешной картой", "оплатить успешной картой ещё раз"]),
]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as", dest="tid", required=True)
    a = ap.parse_args()
    s, cfg = load_secrets(), load_config()
    if not (s.yookassa_shop_id and s.yookassa_secret_key):
        raise SystemExit("Заполните YOOKASSA_SHOP_ID и YOOKASSA_SECRET_KEY в .env")
    db = DB(ROOT / cfg.db_path)
    api = YooKassaAPI(s.yookassa_shop_id, s.yookassa_secret_key)
    print(f"Клиент telegram_id={a.tid}\n")
    for order_id, title, amount, actions in ORDERS:
        db.upsert_order(order_id, a.tid, title, amount)
        for i, action in enumerate(actions, 1):
            p = await api.create_payment(
                amount=amount, currency=cfg.currency, description=f"Заказ {order_id}: {title}",
                metadata={"order_id": order_id, "telegram_id": str(a.tid), "source": "payment-agent"},
                return_url=cfg.return_url, idempotence_key=str(uuid.uuid4()),
            )
            url = (p.get("confirmation") or {}).get("confirmation_url")
            print(f"{order_id} «{title}» {amount} ₽ — платёж {i}: {action}\n   {url}\n")
    print("После оплаты статусы появятся в ЮKassa через несколько секунд. "
          "Заказ DEMO-1 будет оплачен — для сценария «где заказ?».")


if __name__ == "__main__":
    asyncio.run(main())
