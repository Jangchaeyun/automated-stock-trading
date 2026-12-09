"""실현 손익은 평균 매입가로 계산하고, 자동매매 매도만 전략 성과에 넣는다."""

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Fill, Order, Position, RiskLimit, Symbol


def test_performance_splits_realized_pnl_by_day_and_strategy():
    with auth_client() as client:
        hidden: list[str] = []
        try:
            empty = client.get("/api/performance")
            assert empty.status_code == 200
            assert empty.json()["realized_pnl"] == 0
            assert empty.json()["trades"] == []
            assert "수수료" in empty.json()["note"]

            assert client.put("/api/risk", json=_risk(order_amount=10_000_000, max_daily_buys=10)).status_code == 200
            _symbol(client, "888803", "수동종목", [10_000])
            assert client.post("/api/symbols/888803/orders", json=_order("buy", 10, "perf-buy")).status_code == 200
            _candle(client, "888803", "2024-12-10T15:30:00+09:00", 11_000)
            assert client.post("/api/symbols/888803/orders", json=_order("sell", 10, "perf-sell")).status_code == 200

            manual = client.get("/api/performance").json()
            assert manual["realized_pnl"] == 10_000
            assert manual["unrealized_pnl"] == 0
            assert manual["total_pnl"] == 10_000
            assert manual["cash"] == 10_010_000
            assert manual["equity"] == 10_010_000
            assert manual["return_percent"] == 0.1
            assert manual["closed_trades"] == 1
            assert manual["wins"] == 1
            assert manual["losses"] == 0
            assert manual["strategies"] == [
                {"name": "직접 주문", "buy_count": 1, "sell_count": 1, "realized_pnl": 10_000, "wins": 1, "losses": 0}
            ]
            assert manual["days"][0]["buy_count"] == 1
            assert manual["days"][0]["sell_count"] == 1
            assert manual["days"][0]["buy_amount"] == 100_000
            assert manual["days"][0]["sell_amount"] == 110_000
            assert manual["days"][0]["realized_pnl"] == 10_000
            assert manual["months"][0]["period"] == manual["days"][0]["period"][:7]
            assert manual["months"][0]["realized_pnl"] == 10_000
            sold = next(item for item in manual["trades"] if item["side"] == "sell")
            bought = next(item for item in manual["trades"] if item["side"] == "buy")
            assert sold["realized_pnl"] == 10_000
            assert sold["symbol_name"] == "수동종목"
            assert sold["strategy_name"] == "직접 주문"
            assert bought["realized_pnl"] is None

            _symbol(client, "888802", "전략종목", [10, 10, 10, 12])
            hidden = _hide_others(client, "888802")
            assert client.put(
                "/api/strategy",
                json=_strategy(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2),
            ).status_code == 200
            assert client.put(
                "/api/risk",
                json=_risk(order_amount=120, stop_loss_percent=50, take_profit_percent=200, max_daily_buys=10),
            ).status_code == 200
            assert client.post("/api/trading/start").status_code == 200
            _candle(client, "888802", "2024-12-06T15:30:00+09:00", 12)
            _candle(client, "888802", "2024-12-09T15:30:00+09:00", 8)
            assert client.post("/api/trading/start").status_code == 200
            mixed = client.get("/api/performance").json()
            golden = next(item for item in mixed["strategies"] if item["name"] == "골든크로스")
            direct = next(item for item in mixed["strategies"] if item["name"] == "직접 주문")
            assert golden["realized_pnl"] == -40
            assert golden["buy_count"] == 1
            assert golden["sell_count"] == 1
            assert golden["losses"] == 1
            assert direct["realized_pnl"] == 10_000
            assert mixed["realized_pnl"] == 9_960
            assert mixed["unrealized_pnl"] == 0

            assert client.post("/api/trading/stop").status_code == 200
            assert client.put("/api/risk", json=_risk(order_amount=10_000_000, max_daily_buys=10)).status_code == 200
            _symbol(client, "888804", "평가종목", [10_000])
            assert client.post("/api/symbols/888804/orders", json=_order("buy", 10, "perf-open")).status_code == 200
            _candle(client, "888804", "2024-12-10T15:30:00+09:00", 9_000)
            assert client.post("/api/symbols/888804/orders", json=_order("sell", 4, "perf-part")).status_code == 200
            final = client.get("/api/performance").json()
            assert final["realized_pnl"] == 5_960
            assert final["unrealized_pnl"] == -6_000
            assert final["total_pnl"] == -40
            assert final["equity"] == 9_999_960
            assert final["closed_trades"] == 3
            assert final["wins"] == 1
            assert final["losses"] == 2
            assert final["trades"][0]["symbol_code"] == "888804"
            assert final["trades"][0]["realized_pnl"] == -4_000
            assert final["days"][0]["buy_count"] == 3
            assert final["days"][0]["sell_count"] == 3
            assert final["days"][0]["buy_amount"] == 200_120
            assert final["days"][0]["sell_amount"] == 146_080
            direct = next(item for item in final["strategies"] if item["name"] == "직접 주문")
            assert direct["realized_pnl"] == 6_000
            assert direct["wins"] == 1
            assert direct["losses"] == 1
        finally:
            client.post("/api/trading/stop")
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            _reset(hidden)


def _symbol(client: TestClient, code: str, name: str, closes: list[int]) -> None:
    assert client.post("/api/symbols", json={"code": code, "name": name}).status_code == 201
    candles = []
    for offset, close in enumerate(closes):
        day = offset + 2
        candles.append(
            {
                "timestamp": f"2024-12-0{day}T15:30:00+09:00",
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


def _order(side: str, quantity: int, key: str) -> dict:
    return {"side": side, "quantity": quantity, "idempotency_key": key}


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
