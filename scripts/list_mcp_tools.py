"""Подключиться к MCP ЮKassa, вывести tools/list и сохранить схемы в docs/mcp_tools.json.

Запуск:  .venv\\Scripts\\python.exe -m scripts.list_mcp_tools
"""
from __future__ import annotations

import asyncio
import json
import sys

from app.mcp_client import YooKassaMCP
from app.settings import ROOT, load_secrets


async def main() -> int:
    s = load_secrets()
    if not s.yookassa_mcp_token:
        print("Нет YOOKASSA_MCP_TOKEN в .env", file=sys.stderr)
        return 1
    mcp = YooKassaMCP(s.yookassa_mcp_url, s.yookassa_mcp_token)
    await mcp.connect()
    try:
        out = []
        for t in mcp.tools.values():
            out.append({
                "name": t.name,
                "description": t.description,
                "input_schema": t.input_schema,
            })
            print(f"\n=== {t.name}\n{t.description}\n"
                  f"{json.dumps(t.input_schema, ensure_ascii=False, indent=2)}")
        docs = ROOT / "docs"
        docs.mkdir(exist_ok=True)
        (docs / "mcp_tools.json").write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nСохранено: docs/mcp_tools.json ({len(out)} инструментов)")
    finally:
        await mcp.close()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
