"""골든크로스와 RSI, 거래량 필터가 신호를 만들고 같은 봉을 중복 저장하지 않는지 확인한다."""

from datetime import datetime, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.tests.auth_client import auth_client
from backend.main import app
from backend.services.strategy import StrategyParams, find_signals


def _frame(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def test_filters_accept_or_skip_crosses():
    accepted = find_signals(
        _frame(
            [
                {"timestamp": _time(1), "close": 10, "ma_short": 9, "ma_long": 10, "rsi": 20, "volume_ratio": 1.2},
                {"timestamp": _time(2), "close": 12, "ma_short": 11, "ma_long": 10, "rsi": 25, "volume_ratio": 1.4},
            ]
        ),
        StrategyParams(use_rsi_filter=True, rsi_oversold=30, use_volume_filter=True, volume_ratio_min=1),
    )
    assert len(accepted) == 1
    assert accepted[0].accepted is True
    assert accepted[0].side == "buy"
    assert "상향 돌파" in accepted[0].reason

    skipped = find_signals(
        _frame(
            [
                {"timestamp": _time(1), "close": 10, "ma_short": 9, "ma_long": 10, "rsi": 20, "volume_ratio": 1.2},
                {"timestamp": _time(2), "close": 12, "ma_short": 11, "ma_long": 10, "rsi": 55, "volume_ratio": 0.4},
            ]
        ),
        StrategyParams(use_rsi_filter=True, rsi_oversold=30, use_volume_filter=True, volume_ratio_min=1),
    )
    assert skipped[0].accepted is False
    assert "과매도" in skipped[0].reason
    assert "0.40배" in skipped[0].reason

    sell = find_signals(
        _frame(
            [
                {"timestamp": _time(1), "close": 16, "ma_short": 15, "ma_long": 13, "rsi": 80, "volume_ratio": 2},
                {"timestamp": _time(2), "close": 12, "ma_short": 12, "ma_long": 13, "rsi": 75, "volume_ratio": 1.2},
            ]
        ),
        StrategyParams(use_rsi_filter=True, rsi_overbought=70, use_volume_filter=False),
    )
    assert sell[0].accepted is True
    assert sell[0].side == "sell"


def test_strategy_api_saves_cross_once_and_keeps_it_when_disabled():
    with auth_client() as client:
        assert client.get("/api/strategy").json()["name"] == "골든크로스"
        created = client.post("/api/symbols", json={"code": "555555", "name": "전략종목"})
        assert created.status_code == 201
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
        assert client.post("/api/symbols/555555/candles", json={"timeframe": "1d", "candles": candles}).status_code == 200

        blocked = client.put(
            "/api/strategy",
            json=_params(use_rsi_filter=True, ma_short=2, ma_long=3, rsi_period=2),
        )
        assert blocked.status_code == 200
        first = client.post("/api/symbols/555555/signals")
        assert first.status_code == 200
        assert first.json()["saved"] == 0
        assert "과매도" in first.json()["skipped"][0]["reason"]

        opened = client.put(
            "/api/strategy",
            json=_params(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2),
        )
        assert opened.status_code == 200
        saved = client.post("/api/symbols/555555/signals")
        assert saved.json()["saved"] == 1
        assert saved.json()["signals"][0]["side"] == "buy"
        assert saved.json()["signals"][0]["price"] == 12
        again = client.post("/api/symbols/555555/signals")
        assert again.json()["saved"] == 1
        listed = client.get("/api/symbols/555555/signals")
        assert len(listed.json()) == 1

        invalid = client.put("/api/strategy", json=_params(rsi_oversold=80, rsi_overbought=70))
        assert invalid.status_code == 422
        assert "과매도" in invalid.json()["detail"]

        disabled = client.put("/api/strategy", json=_params(enabled=False, use_rsi_filter=False, ma_short=2, ma_long=3))
        assert disabled.status_code == 200
        refused = client.post("/api/symbols/555555/signals")
        assert refused.status_code == 409
        assert len(client.get("/api/symbols/555555/signals").json()) == 1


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


def _time(day: int) -> datetime:
    return datetime(2024, 12, day, 6, 30, tzinfo=timezone.utc)
