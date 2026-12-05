"""Агент: цикл LLM + tool-calling с лимитами и журналом."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from .db import DB
from .guards import GuardError, ToolBudget
from .llm import LLM
from .prompts import system_prompt
from .settings import ShopConfig
from .tools_wrapped import Ctx, Toolbox

log = logging.getLogger(__name__)

FALLBACK_REPLY = (
    "Не получилось разобраться автоматически — я передал ваш вопрос менеджеру, "
    "он ответит здесь же."
)


@dataclass
class Session:
    id: str
    llm: LLM
    last_ts: float = field(default_factory=time.time)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Agent:
    def __init__(self, cfg: ShopConfig, db: DB, toolbox: Toolbox,
                 llm_factory: Callable[[str, list[dict]], LLM]):
        self.cfg = cfg
        self.db = db
        self.toolbox = toolbox
        self.llm_factory = llm_factory
        self.system = system_prompt(cfg)
        self.sessions: dict[str, Session] = {}

    def reset(self, telegram_id: str) -> None:
        self.sessions.pop(str(telegram_id), None)

    def _session(self, telegram_id: str) -> Session:
        s = self.sessions.get(telegram_id)
        if s is None or time.time() - s.last_ts > self.cfg.session_idle_s:
            s = Session(id=uuid.uuid4().hex[:12], llm=self.llm_factory(self.system, self.toolbox.specs))
            self.sessions[telegram_id] = s
            self.db.log("session_start", telegram_id, s.id)
        return s

    async def handle(self, telegram_id: str | int, text: str) -> str:
        telegram_id = str(telegram_id)
        s = self._session(telegram_id)
        async with s.lock:
            started = time.time()
            s.last_ts = started
            self.db.log("message_in", telegram_id, s.id, text=text[:2000])
            ctx = Ctx(telegram_id=telegram_id, session_id=s.id)
            budget = ToolBudget(self.cfg.max_tool_calls)
            tools_used: list[str] = []
            try:
                reply = await self._loop(s, ctx, text, budget, tools_used)
            except GuardError as e:  # лимит вызовов
                self.db.log("guard_block", telegram_id, s.id, rule=e.rule, message=e.message)
                self.reset(telegram_id)  # в истории остались вызовы без результатов
                await self.toolbox.escalate_to_manager(ctx, {"summary": f"Агент не справился: {text[:500]}"})
                reply = FALLBACK_REPLY
            except Exception as e:  # noqa: BLE001
                log.exception("Ошибка агента")
                self.db.log("agent_error", telegram_id, s.id, error=str(e)[:500])
                self.reset(telegram_id)  # история могла сломаться — начнём заново
                reply = "Извините, сейчас не получается проверить оплату. Попробуйте через минуту."
            latency = time.time() - started
            self.db.log("reply_out", telegram_id, s.id, text=reply[:2000],
                        latency_s=round(latency, 2), tools=tools_used)
            return reply

    async def _loop(self, s: Session, ctx: Ctx, text: str, budget: ToolBudget,
                    tools_used: list[str]) -> str:
        s.llm.add_user(text)
        while True:
            reply = await asyncio.wait_for(s.llm.complete(), timeout=self.cfg.llm_timeout_s)
            if reply.refused:
                return FALLBACK_REPLY
            if not reply.tool_calls:
                return reply.text or FALLBACK_REPLY
            budget.spend(len(reply.tool_calls))
            results = []
            for call in reply.tool_calls:
                tools_used.append(call.name)
                log.info("tool %s %s", call.name, call.args)
                try:
                    out, is_err = await asyncio.wait_for(
                        self.toolbox.execute(ctx, call.name, call.args),
                        timeout=self.cfg.mcp_timeout_s * 2,
                    )
                except asyncio.TimeoutError:
                    out, is_err = '{"error": "Таймаут внешней системы"}', True
                results.append((call.id, out, is_err))
            s.llm.add_tool_results(results)
