"""Подключение к MCP ЮKassa (Streamable HTTP): tools/list и call_tool."""
from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

log = logging.getLogger(__name__)


class YooKassaMCP:
    """Одна долгоживущая MCP-сессия на процесс бота."""

    def __init__(self, url: str, token: str, timeout: float = 30.0):
        self.url = url
        self.token = token
        self.timeout = timeout
        self._stack: AsyncExitStack | None = None
        self.session: ClientSession | None = None
        self.tools: dict[str, Any] = {}

    async def connect(self) -> None:
        import httpx2  # транспорт SDK mcp

        self._stack = AsyncExitStack()
        http = create_mcp_http_client(
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=httpx2.Timeout(self.timeout, read=self.timeout * 2),
        )
        await self._stack.enter_async_context(http)
        read, write = await self._stack.enter_async_context(
            streamable_http_client(self.url, http_client=http)
        )
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        result = await self.session.list_tools()
        self.tools = {t.name: t for t in result.tools}
        log.info("MCP ЮKassa: %d инструментов: %s", len(self.tools), ", ".join(self.tools))

    async def close(self) -> None:
        if self._stack:
            await self._stack.aclose()
            self._stack = None
            self.session = None

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        """Вызвать инструмент MCP и вернуть разобранный JSON (или текст)."""
        if self.session is None:
            raise RuntimeError("MCP не подключён")
        log.info("MCP → %s %s", name, json.dumps(arguments, ensure_ascii=False))
        res = await self.session.call_tool(name, arguments)
        if getattr(res, "structured_content", None):
            data: Any = res.structured_content
        else:
            texts = [c.text for c in res.content if getattr(c, "type", "") == "text"]
            raw = "\n".join(texts)
            try:
                data = json.loads(raw)
            except (ValueError, TypeError):
                data = raw
        if getattr(res, "is_error", False):
            raise MCPToolError(f"{name}: {data}")
        return data


class MCPToolError(RuntimeError):
    pass
