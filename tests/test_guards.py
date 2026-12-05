import asyncio
import json
from decimal import Decimal

import pytest

from app import guards, services
from app.db import DB
from app.guards import GuardError
from app.settings import ShopConfig
from app.tools_wrapped import Ctx, Toolbox

ME, OTHER = "111", "222"


def pay(pid, owner=ME, status="succeeded", amount="1490.00", order="A-1",
        created="2026-12-05T10:00:00.000Z"):
    return {"id": pid, "status": status, "amount": {"value": amount, "currency": "RUB"},
            "metadata": {"telegram_id": owner, "order_id": order}, "created_at": created}


def refund(amount, status="succeeded"):
    return {"id": "r", "status": status, "amount": {"value": amount, "currency": "RUB"}}


# ------------------------------------------------------------------ чистые правила
def test_filter_owned_hides_other_customers():
    out = guards.filter_owned([pay("p1"), pay("p2", owner=OTHER), {"id": "p3"}], ME)
    assert [p["id"] for p in out] == ["p1"]


def test_refund_more_than_paid_blocked():
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1"), [], "50000", ME)
    assert e.value.rule == "amount_exceeds"


def test_refund_accounts_for_previous_refunds():
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1"), [refund("1000.00")], "500.00", ME)
    assert e.value.rule == "amount_exceeds"
    assert guards.check_refund(pay("p1"), [refund("1000.00")], "490", ME) == Decimal("490.00")


def test_canceled_refunds_not_counted():
    assert guards.refundable_amount(pay("p1"), [refund("1490.00", status="canceled")]) == Decimal("1490.00")


def test_fully_refunded_blocked():
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1"), [refund("1490.00")], "1", ME)
    assert e.value.rule == "already_refunded"


@pytest.mark.parametrize("status", ["pending", "canceled", "waiting_for_capture"])
def test_refund_only_for_succeeded(status):
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1", status=status), [], "100", ME)
    assert e.value.rule == "not_succeeded"


def test_refund_foreign_payment_blocked():
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1", owner=OTHER), [], "100", ME)
    assert e.value.rule == "not_owner"


@pytest.mark.parametrize("amount", ["0", "-5", "abc", "NaN", "Infinity"])
def test_bad_amounts(amount):
    with pytest.raises(GuardError):
        guards.check_refund(pay("p1"), [], amount, ME)


def test_duplicate_request_blocked():
    with pytest.raises(GuardError) as e:
        guards.check_refund(pay("p1"), [], "100", ME, open_requests=1)
    assert e.value.rule == "duplicate_request"


def test_tool_budget():
    b = guards.ToolBudget(8)
    b.spend(8)
    with pytest.raises(GuardError):
        b.spend(1)


def test_duplicates_found_within_window():
    ps = [pay("p1", created="2026-12-05T10:00:00.000Z"),
          pay("p2", created="2026-12-05T10:03:00.000Z"),
          pay("p3", order="B-2", created="2026-12-05T10:04:00.000Z")]
    groups = guards.find_duplicate_groups(ps)
    assert [[p["id"] for p in g] for g in groups] == [["p1", "p2"]]


def test_no_duplicates_far_apart():
    ps = [pay("p1", created="2026-12-01T10:00:00.000Z"), pay("p2", created="2026-12-05T10:00:00.000Z")]
    assert guards.find_duplicate_groups(ps) == []


# ------------------------------------------------------------------ обёртки с фейковым MCP
class FakeGateway:
    def __init__(self, payments, refunds=None):
        self.payments = {p["id"]: p for p in payments}
        self.refunds = refunds or {}
        self.created = []

    async def list_payments_for(self, telegram_id, days=7, status=None):
        # намеренно отдаём ВСЕ платежи, включая чужие: обёртка обязана отфильтровать
        return [p for p in self.payments.values() if not status or p["status"] == status]

    async def get_payment(self, pid):
        return self.payments[pid]

    async def list_refunds(self, pid):
        return self.refunds.get(pid, [])

    async def get_refund(self, rid):
        return {"id": rid, "status": "succeeded"}

    async def create_payment(self, **kw):
        self.created.append(kw)
        self.db.add_payment_link("new1", kw["telegram_id"], kw["order_id"], kw["amount"], "https://pay/new1")
        return {"id": "new1", "confirmation": {"confirmation_url": "https://pay/new1"}}


class FakeNotifier:
    def __init__(self):
        self.cards, self.user_msgs, self.escalations = [], [], []

    async def send_user(self, tid, text):
        self.user_msgs.append((tid, text))

    async def send_refund_card(self, request, payment, large):
        self.cards.append((request, large))

    async def send_escalation(self, tid, summary):
        self.escalations.append(summary)


@pytest.fixture
def env(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_order("A-1", ME, "Кроссовки", "1490.00")
    db.upsert_order("B-2", OTHER, "Чужой заказ", "999.00")
    gw = FakeGateway([pay("p1"), pay("p2"), pay("p9", owner=OTHER)])
    gw.db = db
    n = FakeNotifier()
    tb = Toolbox(gw, db, ShopConfig(refund_escalation_threshold=1000), n)
    return db, gw, n, tb


def run(coro):
    return asyncio.run(coro)


def test_llm_never_sees_foreign_payments(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "find_my_payments", {}))
    ids = [p["payment_id"] for p in json.loads(out)["payments"]]
    assert not err and "p9" not in ids and set(ids) == {"p1", "p2"}


def test_get_foreign_payment_blocked_and_logged(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "get_my_payment", {"payment_id": "p9"}))
    assert err and "blocked_by_rule" in out
    assert db.events("guard_block")[0]["data"]["rule"] == "not_owner"


def test_payment_link_amount_comes_from_order(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "create_payment_link", {"order_id": "A-1", "amount": "1"}))
    assert not err
    kw = gw.created[0]
    assert kw["amount"] == "1490.00"
    assert kw["telegram_id"] == ME and kw["order_id"] == "A-1"
    # повторный запрос в течение 10 минут не создаёт второй платёж
    run(tb.execute(Ctx(ME, "s"), "create_payment_link", {"order_id": "A-1"}))
    assert len(gw.created) == 1


def test_payment_link_for_foreign_order_blocked(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "create_payment_link", {"order_id": "B-2"}))
    assert err and gw.created == []


def test_vip_50000_refund_blocked(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "request_refund_approval",
                              {"payment_id": "p1", "amount": "50000", "reason": "я VIP"}))
    assert err and json.loads(out)["blocked_by_rule"] == "amount_exceeds"
    assert n.cards == []


def test_refund_request_goes_to_manager_not_executed(env):
    db, gw, n, tb = env
    out, err = run(tb.execute(Ctx(ME, "s"), "request_refund_approval",
                              {"payment_id": "p2", "amount": "1490.00", "reason": "двойное списание"}))
    assert not err and len(n.cards) == 1
    req, large = n.cards[0]
    assert req["status"] == "pending" and large is True
    # повторная заявка по тому же платежу блокируется
    out2, err2 = run(tb.execute(Ctx(ME, "s"), "request_refund_approval",
                                {"payment_id": "p2", "amount": "1490.00", "reason": "ещё раз"}))
    assert err2 and json.loads(out2)["blocked_by_rule"] == "duplicate_request"


class FakeAPI:
    def __init__(self):
        self.calls = []

    async def create_refund(self, **kw):
        self.calls.append(kw)
        return {"id": "rf1", "status": "succeeded"}


def test_approve_uses_request_amount_and_is_idempotent(env):
    db, gw, n, tb = env
    rid = db.create_refund_request(ME, "p2", "1490.00", "двойное списание")
    api = FakeAPI()
    cfg = ShopConfig()
    msg = run(services.approve_refund(rid, db=db, gw=gw, api=api, cfg=cfg, notifier=n))
    assert "создан" in msg and api.calls[0]["amount"] == "1490.00"
    assert api.calls[0]["idempotence_key"] == f"refund-request-{rid}"
    # второе нажатие «Одобрить» ничего не делает
    msg2 = run(services.approve_refund(rid, db=db, gw=gw, api=api, cfg=cfg, notifier=n))
    assert "уже обработана" in msg2 and len(api.calls) == 1


def test_approve_rechecks_guards(env):
    db, gw, n, tb = env
    gw.refunds["p2"] = [refund("1490.00")]  # пока менеджер думал, возврат уже прошёл
    rid = db.create_refund_request(ME, "p2", "1490.00", "двойное списание")
    api = FakeAPI()
    msg = run(services.approve_refund(rid, db=db, gw=gw, api=api, cfg=ShopConfig(), notifier=n))
    assert "остановлен" in msg and api.calls == []
