"""모의 주문이 현금, 수량, 손절·익절, 하루 횟수, 중복 키를 지키는지 확인한다."""

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Fill, Order, Position, RiskLimit


def test_paper_orders_keep_cash_limits_and_reject_duplicates():
    with auth_client() as client:
        try:
            _symbol(client, "777701", "주문종목", 10_000)
            saved = client.put("/api/risk", json=_risk(max_daily_buys=1))
            assert saved.status_code == 200
            assert saved.json()["stop_loss_percent"] == 5

            first = client.post("/api/symbols/777701/orders", json=_order("buy", 10, "buy-once"))
            assert first.status_code == 200
            body = first.json()
            assert body["duplicate"] is False
            assert body["price"] == 10_000
            assert body["quantity"] == 10
            assert body["status"] == "filled"
            assert body["position_quantity"] == 10
            assert body["cash"] == 10_000_000 - 100_000
            assert "증권사 주문은 나가지 않았습니다" in body["message"]
            assert client.get("/api/status").json()["cash"] == body["cash"]

            again = client.post("/api/symbols/777701/orders", json=_order("buy", 10, "buy-once"))
            assert again.status_code == 200
            assert again.json()["duplicate"] is True
            assert again.json()["cash"] == body["cash"]
            assert len(client.get("/api/orders").json()) == 1

            limited = client.post("/api/symbols/777701/orders", json=_order("buy", 1, "buy-second"))
            assert limited.status_code == 409
            assert "한도" in limited.json()["detail"]
            assert client.get("/api/status").json()["cash"] == body["cash"]

            assert client.put("/api/risk", json=_risk(max_daily_buys=10, max_quantity=2)).status_code == 200
            too_many = client.post("/api/symbols/777701/orders", json=_order("buy", 3, "buy-qty"))
            assert too_many.status_code == 409
            assert "최대 수량" in too_many.json()["detail"]

            assert client.put("/api/risk", json=_risk(max_daily_buys=10, order_amount=1_000)).status_code == 200
            too_big = client.post("/api/symbols/777701/orders", json=_order("buy", 1, "buy-amount"))
            assert too_big.status_code == 409
            assert "1회 주문 금액" in too_big.json()["detail"]
            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200

            oversell = client.post("/api/symbols/777701/orders", json=_order("sell", 11, "sell-too-many"))
            assert oversell.status_code == 409
            assert "보유 수량" in oversell.json()["detail"]
            assert client.get("/api/positions").json()[0]["quantity"] == 10

            quiet = client.post("/api/orders/exits")
            assert quiet.status_code == 200
            assert quiet.json()["orders"] == []

            _candle(client, "777701", "2024-10-02T15:30:00+09:00", 9_000)
            stopped = client.post("/api/orders/exits")
            assert stopped.status_code == 200
            sold = stopped.json()["orders"][0]
            assert sold["side"] == "sell"
            assert sold["price"] == 9_000
            assert sold["quantity"] == 10
            assert "손절" in sold["message"]
            assert sold["cash"] == 10_000_000 - 100_000 + 90_000
            assert sold["position_quantity"] == 0
            assert client.post("/api/orders/exits").json()["orders"] == []

            _symbol(client, "777702", "익절종목", 10_000)
            bought = client.post("/api/symbols/777702/orders", json=_order("buy", 10, "take-buy"))
            assert bought.status_code == 200
            _candle(client, "777702", "2024-10-03T15:30:00+09:00", 11_000)
            taken = client.post("/api/orders/exits")
            assert taken.status_code == 200
            take_fill = taken.json()["orders"][0]
            assert take_fill["price"] == 11_000
            assert "익절" in take_fill["message"]
            assert take_fill["cash"] == sold["cash"] - 100_000 + 110_000

            _symbol(client, "777703", "봉없는종목", None)
            missing = client.post("/api/symbols/777703/orders", json=_order("buy", 1, "no-bar"))
            assert missing.status_code == 409
            assert "봉" in missing.json()["detail"]

            invalid = client.put("/api/risk", json=_risk(stop_loss_percent=80))
            assert invalid.status_code == 422
            assert "손절" in invalid.json()["detail"]

            _halt()
            blocked = client.post("/api/symbols/777702/orders", json=_order("buy", 1, "halted"))
            assert blocked.status_code == 409
            assert "중지" in blocked.json()["detail"]
            assert client.post("/api/orders/resume").json()["new_orders_allowed"] is True
            resumed = client.post("/api/symbols/777702/orders", json=_order("buy", 1, "resumed"))
            assert resumed.status_code == 200
            assert resumed.json()["duplicate"] is False
        finally:
            _reset()


def _symbol(client: TestClient, code: str, name: str, close: int | None) -> None:
    assert client.post("/api/symbols", json={"code": code, "name": name}).status_code == 201
    if close is None:
        return
    _candle(client, code, "2024-10-01T15:30:00+09:00", close)


def _candle(client: TestClient, code: str, timestamp: str, close: int) -> None:
    saved = client.post(
        f"/api/symbols/{code}/candles",
        json={
            "timeframe": "1d",
            "candles": [
                {"timestamp": timestamp, "open": close, "high": close, "low": close, "close": close, "volume": 100}
            ],
        },
    )
    assert saved.status_code == 200


def _order(side: str, quantity: int, key: str) -> dict:
    return {"side": side, "quantity": quantity, "idempotency_key": key}


def _risk(**overrides) -> dict:
    body = {
        "order_amount": 1_000_000,
        "max_quantity": None,
        "stop_loss_percent": 5,
        "take_profit_percent": 10,
        "max_daily_buys": 3,
    }
    body.update(overrides)
    return body


def _halt() -> None:
    db = SessionLocal()
    try:
        account = db.scalars(select(Account).order_by(Account.id)).one()
        account.new_orders_allowed = False
        db.commit()
    finally:
        db.close()


def _reset() -> None:
    db = SessionLocal()
    try:
        db.execute(delete(Fill))
        db.execute(delete(Order))
        db.execute(delete(Position))
        account = db.scalars(select(Account).order_by(Account.id)).one()
        account.cash = 10_000_000
        account.new_orders_allowed = True
        account.live_trading_enabled = False
        risk = db.scalars(select(RiskLimit).where(RiskLimit.account_id == account.id)).first()
        if risk is not None:
            risk.order_amount = 1_000_000
            risk.max_quantity = None
            risk.stop_loss_percent = 5
            risk.take_profit_percent = 10
            risk.max_daily_buys = 3
        db.commit()
    finally:
        db.close()
