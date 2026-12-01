"""종목 검색 결과에 KIS 현재가와 주문 가능 여부를 붙이고, 관심종목(활성 종목)을 관리한다.

주문 가능 여부는 확인된 값만 쓴다.
- 거래정지: 현재가 temp_stop_yn(임시정지)·종목상태 58 또는 마스터 거래정지 → 매수·매도 모두 막음
- 종목정보 조회(search-stock-info, CTPF1002R)는 모의투자에서 지원하지 않아(EGW02006) 쓰지 않는다
- 정리매매(sltr_yn)·관리종목(mang_issu_cls_code) → 매수만 막음
- 마스터를 받은 뒤 마스터에 없는 종목(상장폐지 등) → 매수만 막음
- 시장경고(투자주의·경고·위험)·투자유의는 알리기만 한다
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.brokers.kis import DAILY_MAX_BARS
from backend.brokers.types import BrokerError as KisApiError
from backend.brokers.types import QuoteDetail
from backend.models.tables import Candle, Fill, Order, Signal, StockMaster, Symbol
from backend.services.indicators import IndicatorParams, add_indicators
from backend.services.kis_market import LOOKBACK_DAYS, kis_client, market_mode
from backend.services.market_data import (
    KST,
    MarketError,
    deactivate_symbol,
    from_storage_utc,
    kst_today,
    list_candles,
    normalize_code,
    register_symbol,
)
from backend.services.stock_master import ensure_master, group_label, master_row, warning_label
from backend.utils.config import get_settings

# 현재가 iscd_stat_cls_code. 실제 조회에서 마스터 거래정지 종목은 58, 관리종목 51, 일반 55였다.
HALTED_STATUS = "58"


@dataclass(frozen=True)
class Tradability:
    can_buy: bool
    can_sell: bool
    blocks: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class StockQuote:
    code: str
    name: str
    market: str
    kind: str
    quote: QuoteDetail
    tradability: Tradability
    watchlisted: bool
    mode: str
    fetched_at: datetime


@dataclass(frozen=True)
class StockBar:
    timestamp: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class StockCandles:
    code: str
    source: str
    note: str
    items: list[StockBar]


def master_loaded(db: Session) -> bool:
    return (db.scalar(select(func.count()).select_from(StockMaster)) or 0) > 0


def tradability(quote: QuoteDetail | None, master: StockMaster | None, loaded: bool) -> Tradability:
    both: list[str] = []
    buy_only: list[str] = []
    notices: list[str] = []
    if (quote and (quote.halted or quote.status_code == HALTED_STATUS)) or (master and master.halted):
        both.append("거래정지 종목입니다.")
    if (quote and quote.liquidation) or (master and master.liquidation):
        buy_only.append("정리매매 종목이라 매수하지 않습니다.")
    if (quote and quote.administrative) or (master and master.administrative):
        buy_only.append("관리종목이라 매수하지 않습니다.")
    limit = get_settings().price_move_limit_percent
    if quote and abs(quote.change_rate) >= limit:
        buy_only.append(f"전일 대비 {quote.change_rate:+.2f}%로 가격이 비정상적으로 움직여 신규 매수를 막습니다(기준 {limit:g}%).")
    if loaded and master is None:
        buy_only.append("KIS 종목 마스터에 없는 종목입니다(상장폐지 등).")
    warning = quote.warning_code if quote else (master.warning_code if master else "")
    if warning_label(warning):
        notices.append(f"시장경고: {warning_label(warning)}")
    if quote and quote.caution:
        notices.append("투자유의 종목입니다.")
    if quote and quote.short_overheat:
        notices.append("공매도 과열 종목입니다.")
    return Tradability(
        can_buy=not both and not buy_only,
        can_sell=not both,
        blocks=both + buy_only,
        notices=notices,
    )


def order_block(db: Session, quote: QuoteDetail, side: str) -> str | None:
    """주문 직전 확인. 마스터는 이미 받아 둔 것만 쓴다(주문 중에 내려받지 않는다)."""
    result = tradability(quote, master_row(db, quote.code), master_loaded(db))
    allowed = result.can_buy if side == "buy" else result.can_sell
    return None if allowed else " ".join(result.blocks)


def stock_quote(db: Session, code: str) -> StockQuote:
    normalized = normalize_code(code)
    ensure_master(db)
    master = master_row(db, normalized)
    mode = market_mode()
    client = kis_client(mode)
    try:
        detail = client.quote_detail(normalized)
    except KisApiError as error:
        raise MarketError(f"KIS 현재가를 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error
    symbol = db.get(Symbol, normalized)
    name = master.name if master else (symbol.name if symbol else normalized)
    market = master.market if master else (detail.market_name or "")
    return StockQuote(
        code=normalized,
        name=name,
        market=market,
        kind=group_label(master.group_code) if master else "",
        quote=detail,
        tradability=tradability(detail, master, master_loaded(db)),
        watchlisted=bool(symbol and symbol.is_active),
        mode=mode,
        fetched_at=datetime.now(KST),
    )


def stock_candles(db: Session, code: str, *, limit: int = 100, today: date | None = None) -> StockCandles:
    """관심종목에 저장된 일봉이 있으면 그것을, 없으면 KIS 일봉을 받아 저장하지 않고 돌려준다."""
    normalized = normalize_code(code)
    symbol = db.get(Symbol, normalized)
    if symbol is not None and symbol.is_active:
        page = list_candles(db, normalized, "1d", limit=limit)
        if page.items:
            return StockCandles(
                normalized,
                "stored",
                "저장된 일봉입니다. 시세 화면에서 KIS 일봉을 다시 받을 수 있습니다.",
                [
                    StockBar(from_storage_utc(row.timestamp), row.open, row.high, row.low, row.close, row.volume)
                    for row in page.items
                ],
            )
    end = today or kst_today()
    client = kis_client(market_mode())
    try:
        bars = client.daily_bars(normalized, end - timedelta(days=LOOKBACK_DAYS), end)
    except KisApiError as error:
        raise MarketError(f"KIS 일봉을 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error
    return StockCandles(
        normalized,
        "kis",
        "한국투자증권 일봉(수정주가)을 바로 받아 보여 줍니다. 저장하지 않았습니다.",
        [
            StockBar(datetime.combine(bar.day, time(15, 30), tzinfo=KST), bar.open, bar.high, bar.low, bar.close, bar.volume)
            for bar in bars[-limit:]
        ],
    )


@dataclass(frozen=True)
class ChartMarker:
    timestamp: datetime
    kind: str
    side: str
    price: int
    quantity: int
    text: str


@dataclass(frozen=True)
class StockChart:
    code: str
    source: str
    note: str
    params: IndicatorParams
    bars: list[dict]
    markers: list[ChartMarker]


def stock_chart(db: Session, code: str, params: IndicatorParams) -> StockChart:
    """일봉에 이동평균·RSI·MACD·볼린저 밴드를 붙이고, 이 종목의 체결과 신호를 표시용으로 모은다."""
    candles = stock_candles(db, code, limit=DAILY_MAX_BARS)
    bars: list[dict] = []
    if candles.items:
        frame = pd.DataFrame([bar.__dict__ for bar in candles.items])
        calculated = add_indicators(frame, params)
        for row in calculated.to_dict("records"):
            bars.append({key: _clean(value) for key, value in row.items()})
    markers: list[ChartMarker] = []
    fills = db.execute(
        select(Fill, Order).join(Order, Fill.order_id == Order.id).where(Order.symbol_code == candles.code)
    ).all()
    for fill, order in fills:
        label = "실전" if order.mode == "live" else "모의"
        markers.append(
            ChartMarker(
                from_storage_utc(fill.filled_at),
                "fill",
                order.side,
                fill.price,
                fill.quantity,
                f"{label} {'매수' if order.side == 'buy' else '매도'} {fill.quantity}주",
            )
        )
    for signal in db.scalars(select(Signal).where(Signal.symbol_code == candles.code)).all():
        markers.append(
            ChartMarker(
                from_storage_utc(signal.timestamp),
                "signal",
                signal.side,
                signal.price,
                0,
                f"{'매수' if signal.side == 'buy' else '매도'} 신호",
            )
        )
    markers.sort(key=lambda item: item.timestamp)
    return StockChart(candles.code, candles.source, candles.note, params, bars, markers)


def _clean(value: object) -> object:
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    return value


def watchlist(db: Session) -> list[tuple[Symbol, StockMaster | None, int]]:
    symbols = db.scalars(select(Symbol).where(Symbol.is_active.is_(True)).order_by(Symbol.code)).all()
    counts = dict(
        db.execute(
            select(Candle.symbol_code, func.count())
            .where(Candle.timeframe == "1d")
            .group_by(Candle.symbol_code)
        ).all()
    )
    return [(symbol, master_row(db, symbol.code), counts.get(symbol.code, 0)) for symbol in symbols]


def add_watch(db: Session, code: str) -> Symbol:
    normalized = normalize_code(code)
    ensure_master(db)
    master = master_row(db, normalized)
    if master is None:
        raise MarketError("KIS 종목 마스터에 없는 종목이라 관심종목에 넣지 않았습니다.", 404)
    return register_symbol(db, normalized, master.name, master.market)


def remove_watch(db: Session, code: str) -> None:
    deactivate_symbol(db, normalize_code(code))
