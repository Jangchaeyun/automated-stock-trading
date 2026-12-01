"""11단계 오류·안전성 점검. 가짜 KIS 서버로만 돌린다(실제 증권사로 나가지 않음).

- 전일 대비 가격이 비정상적으로 움직이면 신규 매수만 막고, 보유분 매도(손절 포함)는 막지 않는다.
- 현재가 조회 중 연결이 끊기면 주문하지 않고 신규 주문을 멈춘다. 재개 전까지 다시 주문하지 않는다.
- 토큰이 만료되면 토큰을 새로 받아 조회를 한 번 다시 하고, 그래도 실패하면 멈춘다."""

import httpx
from sqlalchemy import delete

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.models.tables import Candle, Symbol
from backend.tests.auth_client import auth_client
from backend.tests.test_kis import PAPER_ENV, FakeKis, _configure, _holding, _reset, _restore, _risk

CODE = "999701"


def _cleanup() -> None:
    _reset()
    db = SessionLocal()
    try:
        db.execute(delete(Candle).where(Candle.symbol_code == CODE))
        db.execute(delete(Symbol).where(Symbol.code == CODE))
        db.commit()
    finally:
        db.close()


def _quote(change_rate: str) -> dict:
    return {"stck_prpr": "70000", "prdy_ctrt": change_rate, "stck_mxpr": "91000", "stck_llam": "49000"}


def test_abnormal_price_move_blocks_new_buys_but_not_sells(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.quote_output = _quote("20.00")
    fake.holdings = [_holding(CODE, 5, 5, "60000.0000", 70000)]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": CODE, "name": "급등점검"}).status_code == 201
            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200

            buy = client.post("/api/orders/check", json={"code": CODE, "side": "buy", "quantity": 1}).json()
            assert buy["ok"] is False
            assert any("비정상적으로 움직여" in item for item in buy["blocks"])

            blocked = client.post("/api/orders/buy", json={"code": CODE, "quantity": 1, "idempotency_key": "surge-buy"})
            assert blocked.status_code == 409
            assert "비정상적으로 움직여" in blocked.json()["detail"]
            assert fake.calls("/order-cash") == [], "급등 종목은 매수 주문을 내지 않는다"

            sell = client.post("/api/orders/check", json={"code": CODE, "side": "sell", "quantity": 1}).json()
            assert sell["ok"] is True, "보유분 매도(손절 포함)는 급등·급락 기준으로 막지 않는다"

            sold = client.post("/api/orders/sell", json={"code": CODE, "quantity": 1, "idempotency_key": "surge-sell"})
            assert sold.status_code == 200, sold.text
            assert len(fake.calls("/order-cash")) == 1

            fake.quote_output = _quote("3.00")
            calm = client.post("/api/orders/check", json={"code": CODE, "side": "buy", "quantity": 1}).json()
            assert calm["ok"] is True, calm["blocks"]
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def test_network_drop_while_pricing_halts_new_orders_until_resumed(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    down = {"on": False}

    def handler(request: httpx.Request) -> httpx.Response:
        if down["on"] and request.url.path.endswith("/quotations/inquire-price"):
            raise httpx.ConnectError("연결이 끊겼습니다", request=request)
        return fake(request)

    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(handler))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": CODE, "name": "끊김점검"}).status_code == 201
            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200

            down["on"] = True
            lost = client.post("/api/orders/buy", json={"code": CODE, "quantity": 1, "idempotency_key": "net-lost"})
            assert lost.status_code == 502
            assert fake.calls("/order-cash") == [], "현재가를 못 받았으면 주문하지 않는다"
            assert client.get("/api/status").json()["new_orders_allowed"] is False

            down["on"] = False
            still_halted = client.post("/api/orders/buy", json={"code": CODE, "quantity": 1, "idempotency_key": "net-after"})
            assert still_halted.status_code == 409
            assert "중지" in still_halted.json()["detail"]
            assert fake.calls("/order-cash") == []

            assert client.post("/api/orders/resume").status_code == 200
            ok = client.post("/api/orders/buy", json={"code": CODE, "quantity": 1, "idempotency_key": "net-ok"})
            assert ok.status_code == 200, ok.text
            assert len(fake.calls("/order-cash")) == 1
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def test_expired_token_is_renewed_once_and_the_quote_goes_through(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    expire_once = {"on": True}

    def handler(request: httpx.Request) -> httpx.Response:
        if expire_once["on"] and request.url.path.endswith("/quotations/inquire-price"):
            expire_once["on"] = False
            return httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다."})
        return fake(request)

    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(handler))
    kis._memory_tokens.clear()
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": CODE, "name": "토큰점검"}).status_code == 201

            quote = client.get(f"/api/symbols/{CODE}/kis-quote")
            assert quote.status_code == 200, quote.text
            assert quote.json()["price"] == 70000
            assert len(fake.calls("/oauth2/tokenP")) == 2, "처음 발급 한 번, 만료 뒤 재발급 한 번"
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()
