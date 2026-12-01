"""종목별 기술적 지표 조회."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.indicators import IndicatorParams, IndicatorPoint, build_indicator_params, calculate_indicators
from backend.services.market_data import MarketError

router = APIRouter(tags=["indicators"])


class IndicatorParamsResponse(BaseModel):
    ma_short: int
    ma_long: int
    rsi_period: int
    macd_fast: int
    macd_slow: int
    macd_signal: int
    bb_period: int
    bb_std: float
    volume_period: int


class IndicatorPointResponse(BaseModel):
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


class IndicatorResponse(BaseModel):
    symbol_code: str
    timeframe: str
    params: IndicatorParamsResponse
    bars_used: int
    latest: IndicatorPointResponse | None
    items: list[IndicatorPointResponse]


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _params_response(params: IndicatorParams) -> IndicatorParamsResponse:
    return IndicatorParamsResponse(**params.__dict__)


def _point_response(point: IndicatorPoint) -> IndicatorPointResponse:
    return IndicatorPointResponse(**point.__dict__)


@router.get("/symbols/{code}/indicators", response_model=IndicatorResponse)
def get_indicators(
    code: str,
    timeframe: str = Query(default="1d"),
    limit: int = Query(default=30),
    ma_short: int = Query(default=5),
    ma_long: int = Query(default=20),
    rsi_period: int = Query(default=14),
    macd_fast: int = Query(default=12),
    macd_slow: int = Query(default=26),
    macd_signal: int = Query(default=9),
    bb_period: int = Query(default=20),
    bb_std: float = Query(default=2),
    volume_period: int = Query(default=20),
    db: Session = Depends(get_db),
) -> IndicatorResponse:
    try:
        params = build_indicator_params(
            ma_short=ma_short,
            ma_long=ma_long,
            rsi_period=rsi_period,
            macd_fast=macd_fast,
            macd_slow=macd_slow,
            macd_signal=macd_signal,
            bb_period=bb_period,
            bb_std=bb_std,
            volume_period=volume_period,
        )
        result = calculate_indicators(db, code, timeframe, params, limit=limit)
    except MarketError as error:
        raise _http(error) from error
    return IndicatorResponse(
        symbol_code=result.symbol_code,
        timeframe=result.timeframe,
        params=_params_response(result.params),
        bars_used=result.bars_used,
        latest=_point_response(result.latest) if result.latest is not None else None,
        items=[_point_response(item) for item in result.items],
    )
