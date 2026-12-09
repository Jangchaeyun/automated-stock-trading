"""실행은 최신 봉 신호만 모의 체결하고, 중지는 보유를 팔지 않는다."""

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Fill, Order, Position, RiskLimit, Symbol


def test_start_orders_only_the_latest_bar_and_stop_keeps_the_position():
    with auth_client() as client:
        hidden: list[str] = []
        try:
            refused = client.put("/api/strategy", json=_strategy(enabled=False))
            assert refused.status_code == 200
            blocked = client.post("/api/trading/start")
            assert blocked.status_code == 409
            assert "꺼져" in blocked.json()["detail"]
            assert client.get("/api/status").json()["auto_trading_enabled"] is False

            _symbol(client, "888801")
            hidden = _hide_others(client, "888801")
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            quiet = client.post("/api/trading/start")
            assert quiet.status_code == 200
            quiet_body = quiet.json()
            assert quiet_body["auto_trading_enabled"] is True
            assert quiet_body["placed"] == []
            assert quiet_body["cash"] == 10_000_000
            assert any("최신 봉" in note for note in quiet_body["notes"])

            # 자동매매가 켜진 동안에는 전략을 못 바꾸므로, 잠깐 멈추고 바꾼 뒤 다시 시작한다.
            assert client.post("/api/trading/stop").status_code == 200
            assert client.put("/api/strategy", json=_strategy(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2)).status_code == 200
            assert client.put("/api/risk", json=_risk(order_amount=120, stop_loss_percent=50, take_profit_percent=200, max_daily_buys=10)).status_code == 200
            started = client.post("/api/trading/start")
            assert started.status_code == 200
            bought = started.json()
            assert bought["auto_trading_enabled"] is True
            assert bought["cash"] == 10_000_000 - 120
            fills = [item for item in bought["placed"] if item["symbol_code"] == "888801"]
            assert len(fills) == 1
            assert fills[0]["side"] == "buy"
            assert fills[0]["quantity"] == 10
            assert fills[0]["price"] == 12
            assert fills[0]["duplicate"] is False
            assert "자동매매" in fills[0]["message"]
            assert "증권사 주문은 나가지 않았습니다" in fills[0]["message"]

            again = client.post("/api/trading/start")
            assert again.status_code == 200
            assert again.json()["cash"] == bought["cash"]
            assert again.json()["placed"] == []
            assert any("이미 처리된" in note for note in again.json()["notes"])
            assert len([item for item in client.get("/api/orders").json() if item["symbol_code"] == "888801"]) == 1

            stopped = client.post("/api/trading/stop")
            assert stopped.status_code == 200
            assert stopped.json()["auto_trading_enabled"] is False
            assert stopped.json()["cash"] == bought["cash"]
            assert stopped.json()["placed"] == []
            assert client.get("/api/status").json()["auto_trading_enabled"] is False
            held = client.get("/api/positions").json()
            assert held[0]["symbol_code"] == "888801"
            assert held[0]["quantity"] == 10

            _candle(client, "888801", "2024-12-06T15:30:00+09:00", 12)
            _candle(client, "888801", "2024-12-09T15:30:00+09:00", 8)
            sold = client.post("/api/trading/start")
            assert sold.status_code == 200
            sale = sold.json()
            assert sale["cash"] == bought["cash"] + 80
            exits = [item for item in sale["placed"] if item["symbol_code"] == "888801"]
            assert len(exits) == 1
            assert exits[0]["side"] == "sell"
            assert exits[0]["quantity"] == 10
            assert exits[0]["price"] == 8
            assert client.get("/api/positions").json() == []

            assert client.post("/api/trading/stop").status_code == 200
            _halt()
            halted = client.post("/api/trading/start")
            assert halted.status_code == 409
            assert "중지" in halted.json()["detail"]
            assert client.get("/api/status").json()["auto_trading_enabled"] is False
        finally:
            client.post("/api/trading/stop")
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            _reset(hidden)


def _symbol(client: TestClient, code: str) -> None:
    assert client.post("/api/symbols", json={"code": code, "name": "실행종목"}).status_code == 201
    candles = []
    for offset, close in enumerate([10, 10, 10, 12]):
        candles.append(
            {
                "timestamp": f"2024-12-0{offset + 2}T15:30:00+09:00",
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "volume": 1000,
            }
        )
    assert client.post(f"/api/symbols/{code}/candles", json={"timeframe": "1d", "candles": candles}).status_code == 200


def _candle(client: TestClient, code: str, timestamp: str, close: int) -> None:
    saved = client.post(
        f"/api/symbols/{code}/candles",
        json={
            "timeframe": "1d",
            "candles": [
                {"timestamp": timestamp, "open": close, "high": close, "low": close, "close": close, "volume": 1000}
            ],
        },
    )
    assert saved.status_code == 200


def _hide_others(client: TestClient, code: str) -> list[str]:
    hidden = []
    for item in client.get("/api/symbols").json():
        if item["code"] == code:
            continue
        assert client.delete(f"/api/symbols/{item['code']}").status_code == 204
        hidden.append(item["code"])
    return hidden


def _strategy(**overrides) -> dict:
    body = {
        "enabled": True,
        "timeframe": "1d",
        "ma_short": 5,
        "ma_long": 20,
        "rsi_period": 14,
        "rsi_oversold": 30,
        "rsi_overbought": 70,
        "use_rsi_filter": True,
        "volume_period": 20,
        "volume_ratio_min": 1,
        "use_volume_filter": False,
    }
    body.update(overrides)
    return body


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


def _reset(hidden: list[str]) -> None:
    db = SessionLocal()
    try:
        db.execute(delete(Fill))
        db.execute(delete(Order))
        db.execute(delete(Position))
        for code in hidden:
            symbol = db.get(Symbol, code)
            if symbol is not None:
                symbol.is_active = True
        account = db.scalars(select(Account).order_by(Account.id)).one()
        account.cash = 10_000_000
        account.auto_trading_enabled = False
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
