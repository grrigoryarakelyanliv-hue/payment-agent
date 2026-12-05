"""SQLite: заказы, ссылки на оплату, заявки на возврат, журнал действий."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    order_id    TEXT PRIMARY KEY,
    telegram_id TEXT NOT NULL,
    title       TEXT NOT NULL,
    amount      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new',     -- new | paid | canceled
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS payment_links (
    payment_id  TEXT PRIMARY KEY,
    telegram_id TEXT NOT NULL,
    order_id    TEXT NOT NULL,
    amount      TEXT NOT NULL,
    url         TEXT,
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | succeeded | canceled | expired
    source      TEXT NOT NULL DEFAULT 'agent',   -- agent (новая ссылка от агента) | seed | shop
    created_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS refund_requests (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT NOT NULL,
    payment_id  TEXT NOT NULL,
    amount      TEXT NOT NULL,
    reason      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending', -- pending | processing | done | rejected | failed
    refund_id   TEXT,
    note        TEXT,
    created_at  REAL NOT NULL,
    decided_at  REAL
);
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL NOT NULL,
    telegram_id TEXT,
    session_id  TEXT,
    kind        TEXT NOT NULL,
    data        TEXT
);
"""


class DB:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # --- заказы
    def upsert_order(self, order_id: str, telegram_id: str, title: str, amount: str,
                     status: str = "new") -> None:
        self.conn.execute(
            "INSERT INTO orders(order_id, telegram_id, title, amount, status, created_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(order_id) DO UPDATE SET "
            "telegram_id=excluded.telegram_id, title=excluded.title, amount=excluded.amount, "
            "status=excluded.status",
            (order_id, str(telegram_id), title, amount, status, time.time()),
        )
        self.conn.commit()

    def orders_for(self, telegram_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM orders WHERE telegram_id=? ORDER BY created_at DESC", (str(telegram_id),)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_order(self, order_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
        return dict(r) if r else None

    def set_order_status(self, order_id: str, status: str) -> None:
        self.conn.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
        self.conn.commit()

    # --- реестр платежей магазина: чей платёж и к какому заказу.
    # MCP ЮKassa не сохраняет metadata, поэтому владелец платежа хранится здесь.
    def add_payment_link(self, payment_id: str, telegram_id: str, order_id: str, amount: str,
                         url: str | None, source: str = "agent") -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO payment_links(payment_id, telegram_id, order_id, amount, url, "
            "source, created_at) VALUES(?,?,?,?,?,?,?)",
            (payment_id, str(telegram_id), order_id, amount, url, source, time.time()),
        )
        self.conn.commit()

    def payment_record(self, payment_id: str) -> dict | None:
        r = self.conn.execute("SELECT * FROM payment_links WHERE payment_id=?", (payment_id,)).fetchone()
        return dict(r) if r else None

    def payments_for(self, telegram_id: str, since_ts: float = 0) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM payment_links WHERE telegram_id=? AND created_at>=? ORDER BY created_at",
            (str(telegram_id), since_ts),
        ).fetchall()
        return [dict(r) for r in rows]

    def fresh_agent_link(self, order_id: str, since_ts: float) -> dict | None:
        """Неоплаченная ссылка агента по заказу, созданная недавно (защита от дублей)."""
        r = self.conn.execute(
            "SELECT * FROM payment_links WHERE order_id=? AND source='agent' AND status='pending' "
            "AND created_at>=? ORDER BY created_at DESC LIMIT 1",
            (order_id, since_ts),
        ).fetchone()
        return dict(r) if r else None

    def pending_links(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM payment_links WHERE status='pending' AND source='agent'"
        ).fetchall()
        return [dict(r) for r in rows]

    def set_link_status(self, payment_id: str, status: str) -> None:
        self.conn.execute("UPDATE payment_links SET status=? WHERE payment_id=?", (status, payment_id))
        self.conn.commit()

    # --- заявки на возврат
    def create_refund_request(self, telegram_id: str, payment_id: str, amount: str, reason: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO refund_requests(telegram_id, payment_id, amount, reason, created_at) "
            "VALUES(?,?,?,?,?)",
            (str(telegram_id), payment_id, amount, reason, time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def get_refund_request(self, req_id: int) -> dict | None:
        r = self.conn.execute("SELECT * FROM refund_requests WHERE id=?", (req_id,)).fetchone()
        return dict(r) if r else None

    def open_refund_requests_for_payment(self, payment_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM refund_requests WHERE payment_id=? AND status IN ('pending','processing')",
            (payment_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def claim_refund_request(self, req_id: int) -> bool:
        """Атомарно перевести pending → processing (защита от двойного нажатия «Одобрить»)."""
        cur = self.conn.execute(
            "UPDATE refund_requests SET status='processing', decided_at=? WHERE id=? AND status='pending'",
            (time.time(), req_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def finish_refund_request(self, req_id: int, status: str, refund_id: str | None = None,
                              note: str | None = None) -> None:
        self.conn.execute(
            "UPDATE refund_requests SET status=?, refund_id=COALESCE(?, refund_id), note=?, "
            "decided_at=? WHERE id=?",
            (status, refund_id, note, time.time(), req_id),
        )
        self.conn.commit()

    def reject_refund_request(self, req_id: int, note: str = "") -> bool:
        cur = self.conn.execute(
            "UPDATE refund_requests SET status='rejected', note=?, decided_at=? "
            "WHERE id=? AND status='pending'",
            (note, time.time(), req_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    # --- журнал
    def log(self, kind: str, telegram_id: str | None = None, session_id: str | None = None,
            **data: Any) -> None:
        self.conn.execute(
            "INSERT INTO events(ts, telegram_id, session_id, kind, data) VALUES(?,?,?,?,?)",
            (time.time(), str(telegram_id) if telegram_id else None, session_id, kind,
             json.dumps(data, ensure_ascii=False, default=str)),
        )
        self.conn.commit()

    def events(self, kind: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM events", ()
        if kind:
            q, args = q + " WHERE kind=?", (kind,)
        rows = self.conn.execute(q + " ORDER BY id", args).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d["data"] or "{}")
            out.append(d)
        return out
