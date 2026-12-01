"""주문 금액으로 수량 계산, 지정가 상·하한, 체결 확인 전 재주문 차단, 주문 확인(주문 없이 점검)."""

import json

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, update

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Candle, Symbol
from backend.tests.test_kis import PAPER_ENV, FakeKis, _configure, _kis_fill, _reset, _restore, _risk

CODES = ("999101", "999102")


def _cleanup() -> None:
    _reset()
    db = SessionLocal()
    try:
        db.execute(delete(Candle).where(Candle.symbol_code.in_(CODES)))
        db.execute(delete(Symbol).where(Symbol.code.in_(CODES)))
        db.commit()
    finally:
        db.close()


def test_kis_paper_amount_limit_range_check_and_pending_gate(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.quote_output = {"stck_prpr": "70000", "stck_mxpr": "91000", "stck_llam": "49000", "prdy_ctrt": "1.50"}
    fake.holdings = [{"pdno": "999101", "prdt_name": "점검종목", "hldg_qty": "5", "ord_psbl_qty": "5",
                      "pchs_avg_pric": "60000.0000", "prpr": "70000", "evlu_amt": "350000", "evlu_pfls_amt": "50000"}]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": "999101", "name": "점검종목"}).status_code == 201
            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200

            check = client.post("/api/orders/check", json={"code": "999101", "side": "buy", "amount": 250_000})
            assert check.status_code == 200
            body = check.json()
            assert body["ok"] is True and body["blocks"] == []
            assert (body["quantity"], body["basis_price"], body["order_amount"]) == (3, 70000, 210_000)
            assert (body["upper_limit"], body["lower_limit"], body["change_rate"]) == (91000, 49000, 1.5)
            assert body["buyable_quantity"] == 100 and body["orderable_cash"] == 9_000_000
            assert body["mode"] == "paper" and body["route"] == "kis-paper"
            assert fake.calls("/order-cash") == [], "주문 확인은 주문을 내지 않는다"

            sell_check = client.post("/api/orders/check", json={"code": "999101", "side": "sell", "quantity": 7}).json()
            assert sell_check["ok"] is False and sell_check["sellable"] == 5
            assert any("주문가능 수량이 5주" in item for item in sell_check["blocks"])

            limit_check = client.post(
                "/api/orders/check",
                json={"code": "999101", "side": "buy", "amount": 2_000_000, "order_type": "limit", "price": 95000},
            ).json()
            assert limit_check["quantity"] == 21
            assert any("상한가 91,000원" in item for item in limit_check["blocks"])
            assert any("1회 주문 금액" in item for item in limit_check["blocks"]), "막힌 이유를 모두 모은다"

            assert client.post("/api/orders/check", json={"code": "999101", "side": "buy"}).status_code == 422
            both = client.post("/api/orders/check", json={"code": "999101", "side": "buy", "quantity": 1, "amount": 1})
            assert both.status_code == 422
            assert client.post("/api/orders/check", json={"code": "999101", "side": "sell", "amount": 100_000}).status_code == 422
            small = client.post("/api/orders/check", json={"code": "999101", "side": "buy", "amount": 50_000}).json()
            assert small["quantity"] == 0 and any("1주(70,000원)도 살 수 없습니다" in item for item in small["blocks"])

            low = client.post(
                "/api/orders/buy",
                json={"code": "999101", "quantity": 1, "idempotency_key": "chk-low", "order_type": "limit", "price": 48000},
            )
            assert low.status_code == 409 and "하한가 49,000원" in low.json()["detail"]
            assert fake.calls("/order-cash") == []

            bought = client.post("/api/orders/buy", json={"code": "999101", "amount": 250_000, "idempotency_key": "chk-amount"})
            assert bought.status_code == 200
            assert bought.json()["quantity"] == 3
            assert json.loads(fake.calls("/order-cash")[-1].content)["ORD_QTY"] == "3"
            order_no = bought.json()["broker_order_id"]

            fake.fill_pages = [[_kis_fill(order_no, "02", ordered=3, filled=1, amount=70000, remaining=2, code="999101")]]
            again = client.post("/api/orders/buy", json={"code": "999101", "quantity": 1, "idempotency_key": "chk-again"})
            assert again.status_code == 409
            assert "일부 체결" in again.json()["detail"]
            pending = client.post("/api/orders/check", json={"code": "999101", "side": "buy", "quantity": 1}).json()
            assert any("체결 확인 전인 매수 주문" in item for item in pending["blocks"])
            assert len(fake.calls("/order-cash")) == 1

            sell = client.post("/api/orders/sell", json={"code": "999101", "quantity": 1, "idempotency_key": "chk-sell"})
            assert sell.status_code == 200, "다른 방향 주문은 막지 않는다"

            fake.fill_pages = [[_kis_fill(order_no, "02", ordered=3, filled=3, amount=210000, remaining=0, code="999101")]]
            after = client.post("/api/orders/buy", json={"code": "999101", "quantity": 1, "idempotency_key": "chk-after"})
            assert after.status_code == 200
            assert client.get(f"/api/orders/{bought.json()['id']}").json()["status"] == "filled"

            db = SessionLocal()
            try:
                db.execute(update(Account).values(new_orders_allowed=False))
                db.commit()
            finally:
                db.close()
            halted = client.post("/api/orders/check", json={"code": "999101", "side": "sell", "quantity": 1}).json()
            assert halted["ok"] is False and any("새 주문이 중지" in item for item in halted["blocks"])
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def test_local_paper_amount_and_check():
    with auth_client() as client:
        try:
            assert client.post("/api/symbols", json={"code": "999102", "name": "로컬종목"}).status_code == 201
            bar = {"timestamp": "2026-11-27T15:30:00+09:00", "open": 10000, "high": 10000, "low": 10000, "close": 10000, "volume": 1}
            assert client.post("/api/symbols/999102/candles", json={"timeframe": "1d", "candles": [bar]}).status_code == 200

            check = client.post("/api/orders/check", json={"code": "999102", "side": "buy", "amount": 35_000}).json()
            assert check["ok"] is True and check["quantity"] == 3 and check["route"] == "local-paper"
            assert check["buyable_quantity"] is None

            bought = client.post("/api/orders/buy", json={"code": "999102", "amount": 35_000, "idempotency_key": "local-amount"})
            assert bought.status_code == 200
            assert (bought.json()["quantity"], bought.json()["status"], bought.json()["position_quantity"]) == (3, "filled", 3)

            again = client.post("/api/orders/buy", json={"code": "999102", "quantity": 1, "idempotency_key": "local-again"})
            assert again.status_code == 200, "로컬 모의는 즉시 체결이라 기다릴 주문이 없다"

            sell = client.post("/api/orders/check", json={"code": "999102", "side": "sell", "quantity": 5}).json()
            assert sell["sellable"] == 4 and any("보유 수량이 4주" in item for item in sell["blocks"])
            limit = client.post(
                "/api/orders/check", json={"code": "999102", "side": "buy", "quantity": 1, "order_type": "limit", "price": 9000}
            )
            assert limit.status_code == 409
        finally:
            _cleanup()
