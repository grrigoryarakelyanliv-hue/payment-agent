"""Диалог с агентом в консоли (без Telegram) — для отладки сценариев.

Запуск: .venv\\Scripts\\python.exe -m scripts.console --as 123456789
Команды: /ok N — одобрить заявку, /no N — отклонить, /poll — проверить оплаты, /stats, /reset, /quit
"""
from __future__ import annotations

import argparse
import asyncio
import logging

from app import services, stats
from app.runtime import build


class ConsoleNotifier:
    async def send_user(self, telegram_id: str, text: str) -> None:
        print(f"\n[бот → клиент {telegram_id}] {text}\n")

    async def send_refund_card(self, request: dict, payment: dict, large: bool) -> None:
        print(f"\n[менеджеру] {'КРУПНАЯ СУММА! ' if large else ''}Заявка #{request['id']}: "
              f"возврат {request['amount']} ₽ по {request['payment_id']}. {request['reason']}\n"
              f"   → /ok {request['id']}  или  /no {request['id']}\n")

    async def send_escalation(self, telegram_id: str, summary: str) -> None:
        print(f"\n[менеджеру] Нужен менеджер для {telegram_id}: {summary}\n")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--as", dest="tid", required=True, help="telegram_id клиента")
    ap.add_argument("-v", action="store_true", help="подробный лог (вызовы MCP)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO if a.v else logging.WARNING,
                        format="  · %(name)s: %(message)s")
    n = ConsoleNotifier()
    rt = await build(n)
    print(f"MCP: {', '.join(rt.mcp.tools)}\nПишите как покупатель. /quit — выход.")
    try:
        while True:
            text = (await asyncio.to_thread(input, "вы> ")).strip()
            if not text:
                continue
            if text == "/quit":
                break
            if text == "/reset":
                rt.agent.reset(a.tid)
                continue
            if text == "/stats":
                print(stats.render(stats.compute(rt.db)))
                continue
            if text == "/poll":
                await services.poll_payment_links_once(db=rt.db, gw=rt.gw, cfg=rt.cfg, notifier=n)
                continue
            if text.startswith(("/ok ", "/no ")):
                rid = int(text.split()[1])
                if text.startswith("/ok"):
                    print(await services.approve_refund(rid, db=rt.db, gw=rt.gw, api=rt.api, cfg=rt.cfg, notifier=n))
                else:
                    print(await services.reject_refund(rid, db=rt.db, notifier=n))
                continue
            print("агент> " + await rt.agent.handle(a.tid, text))
    finally:
        await rt.mcp.close()


if __name__ == "__main__":
    asyncio.run(main())
