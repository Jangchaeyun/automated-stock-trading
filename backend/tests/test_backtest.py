"""같은 골든크로스로 과거 봉 손익을 내고, 계좌 현금과 주문은 건드리지 않는지 확인한다."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Fill, Order, Position
from backend.services.backtest import simulate_trades
from backend.services.strategy import StrategyDecision


def test_simulate_compounds_cash_and_ignores_impossible_trades():
    buy = _decision(1, "buy", 10)
    sell = _decision(2, "sell", 12)
    again_buy = _decision(3, "buy", 10)
    again_sell = _decision(4, "sell", 8)

    closed = simulate_trades([buy, sell], starting_cash=100, last_price=12)
    assert closed.fills[0].quantity == 10
    assert closed.realized_pnl == 20
    assert closed.ending_cash == 120
    assert closed.total_pnl == 20
    assert closed.wins == 1
    assert closed.return_percent == 20.0

    compounded = simulate_trades([buy, sell, again_buy, again_sell], starting_cash=100, last_price=8)
    assert compounded.fills[2].quantity == 12
    assert compounded.realized_pnl == -4
    assert compounded.ending_cash == 96
    assert compounded.wins == 1
    assert compounded.losses == 1

    held = simulate_trades([buy], starting_cash=100, last_price=15)
    assert held.open_quantity == 10
    assert held.open_price == 10
    assert held.unrealized_pnl == 50
    assert held.ending_equity == 150
    assert held.realized_pnl == 0

    ignored = simulate_trades([buy, buy, sell, sell], starting_cash=100, last_price=12)
    assert ignored.skipped_buys_holding == 1
    assert ignored.skipped_sells_flat == 1
    assert len(ignored.fills) == 2

    poor = simulate_trades([buy], starting_cash=9, last_price=10)
    assert poor.skipped_buys_cash == 1
    assert poor.total_pnl == 0

    rejected = simulate_trades([_decision(1, "buy", 10, accepted=False)], starting_cash=100, last_price=10)
    assert rejected.fills == []


def test_backtest_api_uses_closes_and_leaves_the_account_alone():
    with auth_client() as client:
        created = client.post("/api/symbols", json={"code": "666666", "name": "백테스트종목"})
        assert created.status_code == 201
        candles = []
        for offset, close in enumerate([10, 10, 10, 12, 12, 9]):
            candles.append(
                {
                    "timestamp": f"2024-11-0{offset + 1}T15:30:00+09:00",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                }
            )
        assert client.post("/api/symbols/666666/candles", json={"timeframe": "1d", "candles": candles}).status_code == 200
        saved = client.put("/api/strategy", json=_params(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2))
        assert saved.status_code == 200
        signals = client.post("/api/symbols/666666/signals")
        assert signals.status_code == 200
        assert signals.json()["saved"] == 2

        before = client.get("/api/status").json()["cash"]
        result = client.post("/api/symbols/666666/backtest")
        assert result.status_code == 200
        body = result.json()
        assert body["starting_cash"] == 10_000_000
        assert [item["price"] for item in body["fills"]] == [12, 9]
        buy = body["fills"][0]
        sell = body["fills"][1]
        assert buy["quantity"] == 10_000_000 // 12
        assert sell["pnl"] == (9 - 12) * buy["quantity"]
        assert body["realized_pnl"] == sell["pnl"]
        assert body["unrealized_pnl"] == 0
        assert body["open_quantity"] == 0
        assert body["ending_cash"] == 10_000_000 - buy["price"] * buy["quantity"] + sell["price"] * sell["quantity"]
        assert body["total_pnl"] == body["ending_equity"] - body["starting_cash"]
        assert body["losses"] == 1
        assert body["wins"] == 0
        assert "주문은 나가지 않습니다" in body["note"]
        assert client.get("/api/status").json()["cash"] == before
        assert len(client.get("/api/symbols/666666/signals").json()) == 2
        assert _broker_rows() == (0, 0, 0)

        empty = client.post("/api/symbols", json={"code": "666667", "name": "봉없음"})
        assert empty.status_code == 201
        no_bars = client.post("/api/symbols/666667/backtest")
        assert no_bars.status_code == 200
        assert no_bars.json()["fills"] == []
        assert no_bars.json()["last_price"] is None
        assert no_bars.json()["total_pnl"] == 0

        disabled = client.put("/api/strategy", json=_params(enabled=False, use_rsi_filter=False, ma_short=2, ma_long=3))
        assert disabled.status_code == 200
        refused = client.post("/api/symbols/666666/backtest")
        assert refused.status_code == 409
        assert client.get("/api/status").json()["cash"] == before
        assert len(client.get("/api/symbols/666666/signals").json()) == 2
        assert client.put("/api/strategy", json=_params()).status_code == 200


def _decision(day: int, side: str, price: int, accepted: bool = True) -> StrategyDecision:
    return StrategyDecision(
        timestamp=datetime(2024, 12, day, tzinfo=timezone.utc),
        side=side,
        price=price,
        accepted=accepted,
        reason="테스트",
    )


def _params(**overrides) -> dict:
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


def _broker_rows() -> tuple[int, int, int]:
    db = SessionLocal()
    try:
        return (
            db.scalar(select(func.count()).select_from(Order)) or 0,
            db.scalar(select(func.count()).select_from(Fill)) or 0,
            db.scalar(select(func.count()).select_from(Position)) or 0,
        )
    finally:
        db.close()
