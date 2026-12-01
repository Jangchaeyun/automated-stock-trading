"""손절·익절: 감시 화면 값, 거절 뒤 재시도 한도, 체결 확인 전 중복 매도 차단, 종목별 오류 격리, 매매 시간, 결과를 모르는 오류."""

import json
from datetime import datetime

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Candle, Order, Symbol
from backend.services import trading_settings
from backend.services.market_data import KST
from backend.tests.test_kis import PAPER_ENV, FakeKis, _configure, _holding, _kis_fill, _reset, _restore, _risk

CODES = ("999201", "999202", "999203", "999204")


def _cleanup() -> None:
    _reset()
    db = SessionLocal()
    try:
        db.execute(delete(Candle).where(Candle.symbol_code.in_(CODES)))
        db.execute(delete(Symbol).where(Symbol.code.in_(CODES)))
        db.commit()
    finally:
        db.close()


def _register(client: TestClient, *codes: str) -> None:
    for code in codes:
        assert client.post("/api/symbols", json={"code": code, "name": f"종목{code}"}).status_code == 201


def test_exit_watch_and_rejected_exits_stop_after_daily_limit(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.holdings = [
        _holding("999201", 10, 10, "70000.0000", 66000),
        _holding("999202", 5, 5, "10000.0000", 11000),
        _holding("999203", 3, 3, "20000.0000", 18000),
        _holding("999204", 2, 2, "50000.0000", 51000),
    ]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            _register(client, "999201", "999202", "999204")
            assert client.put("/api/risk", json=_risk()).status_code == 200

            watch = client.get("/api/trading/exits")
            assert watch.status_code == 200
            body = watch.json()
            assert (body["route"], body["stop_loss_percent"], body["take_profit_percent"]) == ("kis-paper", 5, 10)
            items = {item["code"]: item for item in body["items"]}
            assert [items[code]["state"] for code in CODES] == ["stop", "take", "unregistered", "watching"]
            assert (items["999201"]["stop_price"], items["999201"]["take_price"]) == (66500, 77000)
            assert items["999201"]["pnl_rate"] == -5.71
            assert items["999202"]["take_price"] == 11000
            assert items["999203"]["state_label"] == "등록 안 된 종목"
            assert fake.calls("/order-cash") == [], "감시 화면은 주문을 내지 않는다"

            fake.order_mode = "reject"
            first = client.post("/api/orders/exits")
            assert first.status_code == 200
            assert first.json()["orders"] == []
            notes = " ".join(first.json()["notes"])
            assert "종목999201 손절 매도를 내지 못했습니다" in notes and "거절" in notes
            assert "종목999202 익절 매도를 내지 못했습니다" in notes
            assert "등록되지 않은 종목이라 팔지 않았습니다" in notes
            assert len(fake.calls("/order-cash")) == 2
            assert client.get("/api/status").json()["new_orders_allowed"] is True, "거절은 새 주문을 멈추지 않는다"

            client.post("/api/orders/exits")
            client.post("/api/orders/exits")
            assert len(fake.calls("/order-cash")) == 6, "거절되면 다음 확인 때 새 키로 다시 낸다"
            assert len(_exit_keys()) == 6

            stopped = client.post("/api/orders/exits").json()
            assert len(fake.calls("/order-cash")) == 6
            assert sum("3번 거절·취소되어 더 내지 않습니다" in item for item in stopped["notes"]) == 2
            states = {item["code"]: item["state"] for item in client.get("/api/trading/exits").json()["items"]}
            assert states["999201"] == "gave_up" and states["999202"] == "gave_up"
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def test_exit_waits_for_fill_isolates_blocked_holdings_and_halts_on_unknown(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.holdings = [
        _holding("999201", 10, 10, "70000.0000", 66000),
        _holding("999202", 5, 0, "10000.0000", 11000),
    ]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            _register(client, "999201", "999202")
            assert client.put("/api/risk", json=_risk()).status_code == 200

            run = client.post("/api/orders/exits").json()
            assert [(item["symbol_code"], item["quantity"], item["source"]) for item in run["orders"]] == [("999201", 10, "exit")]
            assert "손절 기준 5%" in run["orders"][0]["message"]
            assert any("종목999202 익절 기준에 닿았지만 주문가능 수량이 0주" in item for item in run["notes"])
            sent = fake.calls("/order-cash")
            assert len(sent) == 1
            assert json.loads(sent[0].content)["ORD_QTY"] == "10"
            assert sent[0].headers["tr_id"] == "VTTC0011U"

            again = client.post("/api/orders/exits").json()
            assert again["orders"] == []
            assert any("체결을 기다리고 있어 새로 내지 않았습니다" in item for item in again["notes"])
            assert len(fake.calls("/order-cash")) == 1, "체결 확인 전에는 같은 종목을 다시 팔지 않는다"
            watch = {item["code"]: item for item in client.get("/api/trading/exits").json()["items"]}
            assert watch["999201"]["state"] == "selling"
            assert watch["999201"]["last_exit"]["status"] == "submitted"
            assert watch["999202"]["state"] == "locked"

            order_no = run["orders"][0]["broker_order_id"]
            fake.fill_pages = [[_kis_fill(order_no, "01", ordered=10, filled=10, amount=660000, remaining=0, code="999201")]]
            assert client.post("/api/kis/sync").json()["filled"] == 1
            fake.holdings = [_holding("999202", 5, 0, "10000.0000", 11000)]
            assert client.get(f"/api/orders/{run['orders'][0]['id']}").json()["status"] == "filled"
            assert [item["code"] for item in client.get("/api/trading/exits").json()["items"]] == ["999202"]

            monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 28, 10, 0, tzinfo=KST))
            weekend = client.post("/api/orders/exits")
            assert weekend.status_code == 409
            assert "매매 가능 시간에만" in weekend.json()["detail"]
            assert len(fake.calls("/order-cash")) == 1
            monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 25, 10, 0, tzinfo=KST))

            fake.holdings = [_holding("999202", 5, 5, "10000.0000", 11000)]
            fake.order_mode = "timeout"
            unknown = client.post("/api/orders/exits")
            assert unknown.status_code == 502
            assert client.get("/api/status").json()["new_orders_allowed"] is False, "결과를 모르면 새 주문을 멈춘다"
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def _exit_keys() -> set[str]:
    db = SessionLocal()
    try:
        return set(db.scalars(select(Order.idempotency_key).where(Order.idempotency_key.like("exit-%"))).all())
    finally:
        db.close()
