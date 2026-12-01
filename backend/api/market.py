"""종목 등록과 일봉·분봉 조회."""

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import Candle
from backend.services.kis_market import ensure_fresh_daily
from backend.services.market_data import (
    CandleBar,
    MarketError,
    deactivate_symbol,
    from_storage_utc,
    generate_sample_candles,
    generate_sample_symbols,
    get_symbol,
    list_candles,
    list_symbols,
    register_symbol,
    save_candles,
    update_symbol,
)

router = APIRouter(tags=["market"])


class SymbolBody(BaseModel):
    code: str
    name: str
    market: str | None = None


class SymbolPatch(BaseModel):
    name: str | None = None
    market: str | None = None


class SymbolResponse(BaseModel):
    code: str
    name: str
    market: str
    is_active: bool
    daily_count: int
    minute_count: int


class CandleBody(BaseModel):
    timestamp: datetime
    open: int = Field(ge=1)
    high: int = Field(ge=1)
    low: int = Field(ge=1)
    close: int = Field(ge=1)
    volume: int = Field(ge=0)


class CandleBatchBody(BaseModel):
    timeframe: str
    candles: list[CandleBody]


class CandleResponse(BaseModel):
    symbol_code: str
    timeframe: str
    timestamp: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


class CandleListResponse(BaseModel):
    symbol_code: str
    timeframe: str
    total: int
    items: list[CandleResponse]


class CandleSaveResponse(BaseModel):
    symbol_code: str
    timeframe: str
    saved: int
    total: int


class SampleBody(BaseModel):
    as_of: date | None = None
    daily_count: int = 120


class SampleResponse(BaseModel):
    symbol_code: str
    source: str
    daily_upserted: int
    minute_upserted: int
    daily_stored: int
    minute_stored: int
    note: str


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _candle_response(row: Candle) -> CandleResponse:
    return CandleResponse(
        symbol_code=row.symbol_code,
        timeframe=row.timeframe,
        timestamp=from_storage_utc(row.timestamp),
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        volume=row.volume,
    )


@router.get("/symbols", response_model=list[SymbolResponse])
def get_symbols(db: Session = Depends(get_db)) -> list[SymbolResponse]:
    return [SymbolResponse(**item.__dict__) for item in list_symbols(db)]


@router.post("/symbols", response_model=SymbolResponse, status_code=201)
def post_symbol(body: SymbolBody, db: Session = Depends(get_db)) -> SymbolResponse:
    try:
        symbol = register_symbol(db, body.code, body.name, body.market)
        ensure_fresh_daily(db, symbol.code, force=True)  # 등록하면 일봉부터 채운다. 실패해도 등록은 그대로다
        return SymbolResponse(**get_symbol(db, symbol.code).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.get("/symbols/{code}", response_model=SymbolResponse)
def get_symbol_detail(code: str, db: Session = Depends(get_db)) -> SymbolResponse:
    try:
        return SymbolResponse(**get_symbol(db, code).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.patch("/symbols/{code}", response_model=SymbolResponse)
def patch_symbol(code: str, body: SymbolPatch, db: Session = Depends(get_db)) -> SymbolResponse:
    try:
        return SymbolResponse(**update_symbol(db, code, body.name, body.market).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.delete("/symbols/{code}", status_code=204)
def delete_symbol(code: str, db: Session = Depends(get_db)) -> None:
    try:
        deactivate_symbol(db, code)
    except MarketError as error:
        raise _http(error) from error


@router.get("/symbols/{code}/candles", response_model=CandleListResponse)
def get_candles(
    code: str,
    timeframe: str = Query(default="1d"),
    limit: int = Query(default=100),
    start: datetime | None = None,
    end: datetime | None = None,
    db: Session = Depends(get_db),
) -> CandleListResponse:
    if timeframe == "1d":
        ensure_fresh_daily(db, code)  # 30분이 지났을 때만 KIS에서 새로 받는다. 실패하면 저장된 봉을 그대로 보여 준다
    try:
        page = list_candles(db, code, timeframe, limit=limit, start=start, end=end)
    except MarketError as error:
        raise _http(error) from error
    return CandleListResponse(
        symbol_code=page.symbol_code,
        timeframe=page.timeframe,
        total=page.total,
        items=[_candle_response(row) for row in page.items],
    )


@router.post("/symbols/{code}/candles", response_model=CandleSaveResponse)
def post_candles(code: str, body: CandleBatchBody, db: Session = Depends(get_db)) -> CandleSaveResponse:
    bars = [
        CandleBar(item.timestamp, item.open, item.high, item.low, item.close, item.volume) for item in body.candles
    ]
    try:
        saved = save_candles(db, code, body.timeframe, bars)
        page = list_candles(db, code, body.timeframe, limit=1)
    except MarketError as error:
        raise _http(error) from error
    return CandleSaveResponse(
        symbol_code=page.symbol_code,
        timeframe=page.timeframe,
        saved=saved,
        total=page.total,
    )


@router.post("/symbols/{code}/sample-candles", response_model=SampleResponse)
def post_sample_candles(code: str, body: SampleBody, db: Session = Depends(get_db)) -> SampleResponse:
    try:
        result = generate_sample_candles(db, code, as_of=body.as_of, daily_count=body.daily_count)
    except MarketError as error:
        raise _http(error) from error
    return SampleResponse(**result.__dict__)


@router.post("/sample-symbols", response_model=list[SampleResponse])
def post_sample_symbols(body: SampleBody, db: Session = Depends(get_db)) -> list[SampleResponse]:
    try:
        results = generate_sample_symbols(db, as_of=body.as_of, daily_count=body.daily_count)
    except MarketError as error:
        raise _http(error) from error
    return [SampleResponse(**item.__dict__) for item in results]
