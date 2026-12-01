"""종목 검색, 현재가·주문 가능 여부, 일봉, 관심종목."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import StockMaster, Symbol
from backend.services.indicators import build_indicator_params
from backend.services.market_data import MarketError
from backend.services.stock_master import (
    ensure_master,
    group_label,
    master_updated_at,
    refresh_master,
    search_master,
    warning_label,
)
from backend.services.stocks import add_watch, remove_watch, stock_candles, stock_chart, stock_quote, watchlist

router = APIRouter(prefix="/stocks", tags=["stocks"])


class StockItem(BaseModel):
    code: str
    name: str
    market: str
    kind: str
    base_price: int
    previous_volume: int
    market_cap: int
    halted: bool
    liquidation: bool
    administrative: bool
    warning: str
    watchlisted: bool


class SearchResponse(BaseModel):
    items: list[StockItem]
    master_updated_at: datetime | None
    note: str


class MasterResponse(BaseModel):
    counts: dict[str, int]
    updated_at: datetime | None


class TradabilityResponse(BaseModel):
    can_buy: bool
    can_sell: bool
    blocks: list[str]
    notices: list[str]


class QuoteResponse(BaseModel):
    code: str
    name: str
    market: str
    kind: str
    price: int
    change: int
    change_rate: float
    volume: int
    trade_amount: int
    open: int
    high: int
    low: int
    upper_limit: int
    lower_limit: int
    base_price: int
    tick_size: int
    warning_code: str
    status_code: str
    tradability: TradabilityResponse
    watchlisted: bool
    mode: str
    fetched_at: datetime


class BarResponse(BaseModel):
    timestamp: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


class CandlesResponse(BaseModel):
    code: str
    source: str
    note: str
    items: list[BarResponse]


class ChartBar(BarResponse):
    ma_short: float | None
    ma_long: float | None
    rsi: float | None
    macd: float | None
    macd_signal: float | None
    macd_histogram: float | None
    bb_middle: float | None
    bb_upper: float | None
    bb_lower: float | None


class MarkerResponse(BaseModel):
    timestamp: datetime
    kind: str
    side: str
    price: int
    quantity: int
    text: str


class ChartResponse(BaseModel):
    code: str
    source: str
    note: str
    params: dict
    bars: list[ChartBar]
    markers: list[MarkerResponse]


class WatchBody(BaseModel):
    code: str


class WatchItem(BaseModel):
    code: str
    name: str
    market: str
    kind: str
    daily_count: int
    in_master: bool


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _item(row: StockMaster, watched: set[str]) -> StockItem:
    return StockItem(
        code=row.code,
        name=row.name,
        market=row.market,
        kind=group_label(row.group_code),
        base_price=row.base_price,
        previous_volume=row.previous_volume,
        market_cap=row.market_cap,
        halted=row.halted,
        liquidation=row.liquidation,
        administrative=row.administrative,
        warning=warning_label(row.warning_code),
        watchlisted=row.code in watched,
    )


def _watch_item(symbol: Symbol, master: StockMaster | None, daily: int) -> WatchItem:
    return WatchItem(
        code=symbol.code,
        name=master.name if master else symbol.name,
        market=master.market if master else symbol.market,
        kind=group_label(master.group_code) if master else "",
        daily_count=daily,
        in_master=master is not None,
    )


@router.get("/search", response_model=SearchResponse)
def search(
    q: str = Query(min_length=1, max_length=40),
    market: str | None = None,
    limit: int = 20,
    db: Session = Depends(get_db),
) -> SearchResponse:
    try:
        note = ensure_master(db)
        rows = search_master(db, q, market, limit)
    except MarketError as error:
        raise _http(error) from error
    watched = {symbol.code for symbol, _, _ in watchlist(db)}
    return SearchResponse(items=[_item(row, watched) for row in rows], master_updated_at=master_updated_at(db), note=note)


@router.post("/master/refresh", response_model=MasterResponse)
def post_master_refresh(db: Session = Depends(get_db)) -> MasterResponse:
    try:
        result = refresh_master(db)
    except MarketError as error:
        db.rollback()
        raise _http(error) from error
    return MasterResponse(counts=result.counts, updated_at=result.updated_at)


@router.get("/watchlist", response_model=list[WatchItem])
def get_watchlist(db: Session = Depends(get_db)) -> list[WatchItem]:
    return [_watch_item(*row) for row in watchlist(db)]


@router.post("/watchlist", response_model=WatchItem, status_code=201)
def post_watchlist(body: WatchBody, db: Session = Depends(get_db)) -> WatchItem:
    try:
        symbol = add_watch(db, body.code)
    except MarketError as error:
        raise _http(error) from error
    for row in watchlist(db):
        if row[0].code == symbol.code:
            return _watch_item(*row)
    raise HTTPException(status_code=500, detail="관심종목을 다시 읽지 못했습니다.")


@router.delete("/watchlist/{code}", status_code=204)
def delete_watchlist(code: str, db: Session = Depends(get_db)) -> None:
    try:
        remove_watch(db, code)
    except MarketError as error:
        raise _http(error) from error


@router.get("/{code}/quote", response_model=QuoteResponse)
def get_quote(code: str, db: Session = Depends(get_db)) -> QuoteResponse:
    try:
        result = stock_quote(db, code)
    except MarketError as error:
        raise _http(error) from error
    quote = result.quote
    return QuoteResponse(
        code=result.code,
        name=result.name,
        market=result.market,
        kind=result.kind,
        price=quote.price,
        change=quote.change,
        change_rate=quote.change_rate,
        volume=quote.volume,
        trade_amount=quote.trade_amount,
        open=quote.open,
        high=quote.high,
        low=quote.low,
        upper_limit=quote.upper_limit,
        lower_limit=quote.lower_limit,
        base_price=quote.base_price,
        tick_size=quote.tick_size,
        warning_code=quote.warning_code,
        status_code=quote.status_code,
        tradability=TradabilityResponse(**result.tradability.__dict__),
        watchlisted=result.watchlisted,
        mode=result.mode,
        fetched_at=result.fetched_at,
    )


@router.get("/{code}/chart", response_model=ChartResponse)
def get_stock_chart(
    code: str,
    ma_short: int = 5,
    ma_long: int = 20,
    rsi_period: int = 14,
    macd_fast: int = 12,
    macd_slow: int = 26,
    macd_signal: int = 9,
    bb_period: int = 20,
    bb_std: float = 2.0,
    db: Session = Depends(get_db),
) -> ChartResponse:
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
        )
        result = stock_chart(db, code, params)
    except MarketError as error:
        raise _http(error) from error
    return ChartResponse(
        code=result.code,
        source=result.source,
        note=result.note,
        params=result.params.__dict__,
        bars=[ChartBar(**bar) for bar in result.bars],
        markers=[MarkerResponse(**marker.__dict__) for marker in result.markers],
    )


@router.get("/{code}/candles", response_model=CandlesResponse)
def get_stock_candles(code: str, limit: int = Query(default=100, ge=1, le=100), db: Session = Depends(get_db)) -> CandlesResponse:
    try:
        result = stock_candles(db, code, limit=limit)
    except MarketError as error:
        raise _http(error) from error
    return CandlesResponse(
        code=result.code,
        source=result.source,
        note=result.note,
        items=[BarResponse(**bar.__dict__) for bar in result.items],
    )
