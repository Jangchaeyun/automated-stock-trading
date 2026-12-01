"""이동평균, RSI, MACD, 볼린저 밴드, 거래량 변화의 계산값과 조회 API를 확인한다."""

import math

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from backend.tests.auth_client import auth_client
from backend.main import app
from backend.services.indicators import IndicatorParams, add_indicators

AS_OF = "2024-12-02"


def _frame(closes: list[float], volumes: list[int] | None = None) -> pd.DataFrame:
    if volumes is None:
        volumes = [100] * len(closes)
    return pd.DataFrame({"close": closes, "volume": volumes})


def test_indicators_match_hand_calculation():
    params = IndicatorParams(
        ma_short=3,
        ma_long=5,
        rsi_period=2,
        macd_fast=2,
        macd_slow=3,
        macd_signal=2,
        bb_period=3,
        bb_std=2,
        volume_period=2,
    )
    result = add_indicators(_frame([10, 12, 11, 13, 13], [100, 200, 300, 300, 150]), params)

    assert result["ma_short"].iloc[2] == pytest.approx(11)
    assert result["ma_short"].iloc[-1] == pytest.approx(37 / 3)
    assert result["ma_long"].iloc[-1] == pytest.approx(11.8)
    assert math.isnan(result["ma_long"].iloc[2])

    assert result["rsi"].iloc[2] == pytest.approx(100 - 100 / 3)
    assert result["rsi"].iloc[3] == pytest.approx(100 - 100 / 7)
    assert result["rsi"].iloc[4] == pytest.approx(100 - 100 / 7)

    assert result["macd"].iloc[0] == pytest.approx(0)
    assert result["macd"].iloc[1] == pytest.approx(1 / 3)
    assert result["macd_histogram"].iloc[-1] == pytest.approx(result["macd"].iloc[-1] - result["macd_signal"].iloc[-1])

    deviation = math.sqrt(((10 - 11) ** 2 + (12 - 11) ** 2 + (11 - 11) ** 2) / 3)
    assert result["bb_middle"].iloc[2] == pytest.approx(11)
    assert result["bb_upper"].iloc[2] == pytest.approx(11 + 2 * deviation)
    assert result["bb_lower"].iloc[2] == pytest.approx(11 - 2 * deviation)

    assert result["volume_ma"].iloc[1] == pytest.approx(150)
    assert result["volume_ratio"].iloc[1] == pytest.approx(200 / 150)
    assert result["volume_change"].iloc[1] == pytest.approx(1)
    assert math.isnan(result["volume_change"].iloc[0])


def test_flat_prices_keep_rsi_neutral():
    result = add_indicators(_frame([10, 10, 10, 10]), IndicatorParams(rsi_period=2, ma_short=2, ma_long=3))
    assert result["rsi"].iloc[2] == pytest.approx(50)
    assert result["rsi"].iloc[-1] == pytest.approx(50)


def test_indicator_api_uses_stored_closes_and_rejects_bad_periods():
    with auth_client() as client:
        assert client.post("/api/symbols", json={"code": "222222", "name": "지표종목"}).status_code == 201
        candles = []
        for offset, close in enumerate([10, 11, 12, 13, 14]):
            candles.append(
                {
                    "timestamp": f"2024-12-0{offset + 2}T15:30:00+09:00",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000 + offset,
                }
            )
        saved = client.post("/api/symbols/222222/candles", json={"timeframe": "1d", "candles": candles})
        assert saved.status_code == 200

        indicators = client.get(
            "/api/symbols/222222/indicators",
            params={"timeframe": "1d", "ma_short": 3, "ma_long": 5, "limit": 5},
        )
        assert indicators.status_code == 200
        latest = indicators.json()["latest"]
        assert latest["ma_short"] == pytest.approx(13)
        assert latest["ma_long"] == pytest.approx(12)
        assert latest["rsi"] is None
        assert indicators.json()["bars_used"] == 5

        invalid = client.get("/api/symbols/222222/indicators", params={"ma_short": 20, "ma_long": 5})
        assert invalid.status_code == 422
        assert "단기 이동평균" in invalid.json()["detail"]

        empty = client.post("/api/symbols", json={"code": "333333", "name": "빈종목"})
        assert empty.status_code == 201
        no_bars = client.get("/api/symbols/333333/indicators")
        assert no_bars.status_code == 200
        assert no_bars.json()["latest"] is None
        assert no_bars.json()["items"] == []


def test_sample_indicators_cover_latest_bar():
    with auth_client() as client:
        created = client.post("/api/symbols", json={"code": "444444", "name": "샘플지표"})
        assert created.status_code == 201
        sample = client.post("/api/symbols/444444/sample-candles", json={"as_of": AS_OF, "daily_count": 40})
        assert sample.status_code == 200
        candles = client.get("/api/symbols/444444/candles", params={"timeframe": "1d", "limit": 2000})
        closes = [row["close"] for row in candles.json()["items"]]
        indicators = client.get(
            "/api/symbols/444444/indicators",
            params={"timeframe": "1d", "ma_short": 3, "ma_long": 10, "limit": 40},
        )
        assert indicators.status_code == 200
        latest = indicators.json()["latest"]
        assert latest["ma_short"] == pytest.approx(sum(closes[-3:]) / 3)
        assert latest["rsi"] is not None
        assert latest["macd_histogram"] == pytest.approx(latest["macd"] - latest["macd_signal"])
        assert latest["bb_lower"] <= latest["bb_middle"] <= latest["bb_upper"]
        assert latest["volume_ratio"] > 0
