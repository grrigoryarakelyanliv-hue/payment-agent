"""Telegram-бот (aiogram 3): покупатель пишет агенту, менеджер одобряет возвраты кнопками.

Запуск: .venv\\Scripts\\python.exe -m app.bot
"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from . import services, stats
from .runtime import Runtime, build

log = logging.getLogger(__name__)


class TelegramNotifier:
    def __init__(self, bot: Bot, manager_chat_id: int):
        self.bot = bot
        self.manager_chat_id = manager_chat_id

    async def send_user(self, telegram_id: str, text: str) -> None:
        await self.bot.send_message(int(telegram_id), text)

    async def send_refund_card(self, request: dict, payment: dict, large: bool) -> None:
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Одобрить", callback_data=f"rf:ok:{request['id']}"),
            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"rf:no:{request['id']}"),
        ]])
        meta = payment.get("metadata") or {}
        text = (
            f"{'⚠️ КРУПНАЯ СУММА\n' if large else ''}"
            f"Заявка на возврат #{request['id']}\n"
            f"Клиент: {request['telegram_id']}\n"
            f"Платёж: {payment.get('id')} ({payment.get('status')}, "
            f"{(payment.get('amount') or {}).get('value')} ₽, заказ {meta.get('order_id')})\n"
            f"Сумма возврата: {request['amount']} ₽\n"
            f"Причина (со слов агента): {request['reason']}\n\n"
            f"Возврат выполнится только после нажатия «Одобрить»; сумма берётся из заявки."
        )
        await self.bot.send_message(self.manager_chat_id, text, reply_markup=kb)

    async def send_escalation(self, telegram_id: str, summary: str) -> None:
        await self.bot.send_message(
            self.manager_chat_id, f"🙋 Нужен менеджер\nКлиент: {telegram_id}\n{summary}"
        )


def setup(dp: Dispatcher, rt: Runtime, notifier: TelegramNotifier) -> None:
    manager_id = rt.secrets.manager_chat_id

    @dp.message(CommandStart())
    async def start(m: Message) -> None:
        rt.agent.reset(str(m.from_user.id))
        await m.answer(
            f"Здравствуйте! Я помощник магазина «{rt.cfg.shop_name}» по вопросам оплаты.\n"
            "Напишите, что случилось: «я оплатил, где заказ?», «не прошла оплата», «списали дважды»."
        )

    @dp.message(Command("stats"))
    async def show_stats(m: Message) -> None:
        if m.chat.id != manager_id:
            return
        await m.answer(stats.render(stats.compute(rt.db)))

    @dp.message(Command("myid"))
    async def my_id(m: Message) -> None:
        await m.answer(f"Ваш telegram_id: {m.from_user.id}, chat_id: {m.chat.id}")

    @dp.callback_query(F.data.startswith("rf:"))
    async def refund_decision(cb: CallbackQuery) -> None:
        if cb.message is None or cb.message.chat.id != manager_id:
            await cb.answer("Нет прав", show_alert=True)
            return
        _, action, req_id = cb.data.split(":")
        await cb.answer("Обрабатываю…")
        if action == "ok":
            result = await services.approve_refund(int(req_id), db=rt.db, gw=rt.gw, api=rt.api,
                                                   cfg=rt.cfg, notifier=notifier)
        else:
            result = await services.reject_refund(int(req_id), db=rt.db, notifier=notifier)
        await cb.message.edit_reply_markup(reply_markup=None)
        await cb.message.answer(f"Заявка #{req_id}: {result}")

    @dp.message(F.text & (F.chat.type == "private"))
    async def customer(m: Message) -> None:
        await m.bot.send_chat_action(m.chat.id, "typing")
        reply = await rt.agent.handle(str(m.from_user.id), m.text)
        await m.answer(reply, disable_web_page_preview=True)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from .settings import load_secrets

    secrets = load_secrets()
    if not secrets.telegram_bot_token or not secrets.manager_chat_id:
        raise SystemExit("Заполните TELEGRAM_BOT_TOKEN и MANAGER_CHAT_ID в .env")
    bot = Bot(secrets.telegram_bot_token)
    notifier = TelegramNotifier(bot, secrets.manager_chat_id)
    rt = await build(notifier)
    dp = Dispatcher()
    setup(dp, rt, notifier)
    poller = asyncio.create_task(services.poll_forever(db=rt.db, gw=rt.gw, cfg=rt.cfg, notifier=notifier))
    try:
        await dp.start_polling(bot)
    finally:
        poller.cancel()
        await rt.mcp.close()


if __name__ == "__main__":
    asyncio.run(main())
