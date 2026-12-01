"""저장된 봉으로 기술적 지표를 계산한다. 주문이나 증권사 API와는 분리되어 있다."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sqlalchemy.orm import Session

from backend.services.market_data import MarketError, from_storage_utc, list_candles

CALCULATION_BARS = 2000


@dataclass(frozen=True)
class IndicatorParams:
    ma_short: int = 5
    ma_long: int = 20
    rsi_period: int = 14
    macd_fast: int = 12
    macd_slow: int = 26
    macd_signal: int = 9
    bb_period: int = 20
    bb_std: float = 2.0
    volume_period: int = 20


@dataclass(frozen=True)
class IndicatorPoint:
    timestamp: object
    close: int
    volume: int
    ma_short: float | None
    ma_long: float | None
    rsi: float | None
    macd: float | None
    macd_signal: float | None
    macd_histogram: float | None
    bb_middle: float | None
    bb_upper: float | None
    bb_lower: float | None
    volume_ma: float | None
    volume_ratio: float | None
    volume_change: float | None


@dataclass(frozen=True)
class IndicatorResult:
    symbol_code: str
    timeframe: str
    params: IndicatorParams
    bars_used: int
    latest: IndicatorPoint | None
    items: list[IndicatorPoint]


def build_indicator_params(
    *,
    ma_short: int = 5,
    ma_long: int = 20,
    rsi_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
    bb_period: int = 20,
    bb_std: float = 2.0,
    volume_period: int = 20,
) -> IndicatorParams:
    short = _period("단기 이동평균", ma_short)
    long = _period("장기 이동평균", ma_long)
    rsi = _period("RSI", rsi_period)
    fast = _period("MACD 단기", macd_fast)
    slow = _period("MACD 장기", macd_slow)
    signal = _period("MACD 시그널", macd_signal)
    bands = _period("볼린저 밴드", bb_period)
    volume = _period("거래량", volume_period)
    if short >= long:
        raise MarketError("단기 이동평균 기간은 장기보다 짧아야 합니다.", 422)
    if fast >= slow:
        raise MarketError("MACD 단기 기간은 장기보다 짧아야 합니다.", 422)
    if isinstance(bb_std, bool) or not isinstance(bb_std, (int, float)) or not math.isfinite(bb_std):
        raise MarketError("볼린저 밴드 표준편차 배수는 0보다 크고 5 이하입니다.", 422)
    if bb_std <= 0 or bb_std > 5:
        raise MarketError("볼린저 밴드 표준편차 배수는 0보다 크고 5 이하입니다.", 422)
    return IndicatorParams(short, long, rsi, fast, slow, signal, bands, float(bb_std), volume)


def add_indicators(frame: pd.DataFrame, params: IndicatorParams) -> pd.DataFrame:
    """종가와 거래량 열을 가진 표를 받아 지표 열을 붙인다. 앞구간은 비어 있다."""
    result = frame.copy()
    close = result["close"].astype(float)
    volume = result["volume"].astype(float)
    result["ma_short"] = close.rolling(params.ma_short, min_periods=params.ma_short).mean()
    result["ma_long"] = close.rolling(params.ma_long, min_periods=params.ma_long).mean()
    result["rsi"] = _wilder_rsi(close, params.rsi_period)
    macd, signal, histogram = _macd(close, params.macd_fast, params.macd_slow, params.macd_signal)
    result["macd"] = macd
    result["macd_signal"] = signal
    result["macd_histogram"] = histogram
    middle = close.rolling(params.bb_period, min_periods=params.bb_period).mean()
    deviation = close.rolling(params.bb_period, min_periods=params.bb_period).std(ddof=0)
    result["bb_middle"] = middle
    result["bb_upper"] = middle + params.bb_std * deviation
    result["bb_lower"] = middle - params.bb_std * deviation
    volume_ma = volume.rolling(params.volume_period, min_periods=params.volume_period).mean()
    result["volume_ma"] = volume_ma
    result["volume_ratio"] = volume / volume_ma.replace(0, np.nan)
    previous = volume.shift(1)
    result["volume_change"] = (volume - previous) / previous.where(previous > 0)
    return result


def calculate_indicators(
    db: Session,
    code: str,
    timeframe: str,
    params: IndicatorParams,
    *,
    limit: int = 30,
) -> IndicatorResult:
    if limit < 1 or limit > 500:
        raise MarketError("지표 조회 개수는 1개 이상 500개 이하입니다.", 422)
    page = list_candles(db, code, timeframe, limit=CALCULATION_BARS)
    if not page.items:
        return IndicatorResult(page.symbol_code, page.timeframe, params, 0, None, [])
    frame = pd.DataFrame(
        {
            "timestamp": [item.timestamp for item in page.items],
            "close": [item.close for item in page.items],
            "volume": [item.volume for item in page.items],
        }
    )
    calculated = add_indicators(frame, params).tail(limit)
    items = [_point(row) for _, row in calculated.iterrows()]
    return IndicatorResult(page.symbol_code, page.timeframe, params, len(page.items), items[-1], items)


def _period(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 2 or value > 200:
        raise MarketError(f"{name} 기간은 2 이상 200 이하입니다.", 422)
    return value


def _wilder_rsi(close: pd.Series, period: int) -> pd.Series:
    """첫 평균은 기간만큼의 단순평균이고, 이후는 Wilder 평활이다."""
    delta = close.diff()
    gains = delta.clip(lower=0.0).to_numpy(dtype=float)
    losses = (-delta).clip(lower=0.0).to_numpy(dtype=float)
    rsi = np.full(len(close), np.nan)
    if len(close) <= period:
        return pd.Series(rsi, index=close.index)
    avg_gain = float(np.mean(gains[1 : period + 1]))
    avg_loss = float(np.mean(losses[1 : period + 1]))
    rsi[period] = _rsi_from_averages(avg_gain, avg_loss)
    for index in range(period + 1, len(close)):
        avg_gain = ((avg_gain * (period - 1)) + gains[index]) / period
        avg_loss = ((avg_loss * (period - 1)) + losses[index]) / period
        rsi[index] = _rsi_from_averages(avg_gain, avg_loss)
    return pd.Series(rsi, index=close.index)


def _rsi_from_averages(avg_gain: float, avg_loss: float) -> float:
    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    relative_strength = avg_gain / avg_loss
    return 100 - (100 / (1 + relative_strength))


def _macd(close: pd.Series, fast: int, slow: int, signal: int) -> tuple[pd.Series, pd.Series, pd.Series]:
    """지수이동평균은 첫 종가에서 시작하고 가중치는 2/(기간+1)이다."""
    macd = _ema(close, fast) - _ema(close, slow)
    signal_line = _ema(macd, signal)
    return macd, signal_line, macd - signal_line


def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.astype(float).ewm(span=period, adjust=False).mean()


def _point(row: pd.Series) -> IndicatorPoint:
    return IndicatorPoint(
        timestamp=from_storage_utc(row["timestamp"].to_pydatetime()),
        close=int(row["close"]),
        volume=int(row["volume"]),
        ma_short=_number(row["ma_short"]),
        ma_long=_number(row["ma_long"]),
        rsi=_number(row["rsi"]),
        macd=_number(row["macd"]),
        macd_signal=_number(row["macd_signal"]),
        macd_histogram=_number(row["macd_histogram"]),
        bb_middle=_number(row["bb_middle"]),
        bb_upper=_number(row["bb_upper"]),
        bb_lower=_number(row["bb_lower"]),
        volume_ma=_number(row["volume_ma"]),
        volume_ratio=_number(row["volume_ratio"]),
        volume_change=_number(row["volume_change"]),
    )


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number
