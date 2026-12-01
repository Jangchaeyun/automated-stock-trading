"""종목과 봉 저장. 가격 샘플은 로컬에서만 만들며 증권사 API를 호출하지 않는다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.models.tables import Candle, Symbol

KST = ZoneInfo("Asia/Seoul")
TIMEFRAMES = {"1d", "1m"}
MARKETS = {"KRX", "KOSPI", "KOSDAQ"}
MINUTE_COUNT = 390
SAMPLE_SYMBOLS = (
    ("005930", "삼성전자", "KOSPI"),
    ("000660", "SK하이닉스", "KOSPI"),
)
SAMPLE_NOTE = "샘플 봉입니다. 한국투자증권 시세가 아니며 실제 체결가가 아닙니다."


class MarketError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class CandleBar:
    timestamp: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class SymbolView:
    code: str
    name: str
    market: str
    is_active: bool
    daily_count: int
    minute_count: int


@dataclass(frozen=True)
class CandlePage:
    symbol_code: str
    timeframe: str
    total: int
    items: list[Candle]


@dataclass(frozen=True)
class SampleResult:
    symbol_code: str
    source: str
    daily_upserted: int
    minute_upserted: int
    daily_stored: int
    minute_stored: int
    note: str


def normalize_code(value: str) -> str:
    code = value.strip().upper()
    if code.isdigit() and 1 <= len(code) <= 6:
        code = code.zfill(6)
    if len(code) == 7 and code[0] == "Q" and code[1:].isdigit():
        return code
    if len(code) != 6 or not code.isascii() or not code.isalnum():
        raise MarketError("종목코드는 6자리(숫자, 신규 종목은 영문 포함)이고, ETN은 Q로 시작하는 7자리입니다.", 422)
    return code


def normalize_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 100:
        raise MarketError("종목명을 1자 이상 100자 이하로 입력해 주세요.", 422)
    return name


def normalize_market(value: str | None) -> str:
    market = (value or "KRX").strip().upper() or "KRX"
    if market not in MARKETS:
        raise MarketError("시장은 KRX, KOSPI, KOSDAQ 중 하나입니다.", 422)
    return market


def normalize_timeframe(value: str) -> str:
    timeframe = value.strip().lower()
    if timeframe not in TIMEFRAMES:
        raise MarketError("주기는 일봉(1d) 또는 분봉(1m)입니다.", 422)
    return timeframe


def to_storage_utc(timestamp: datetime, *, source: str = "kst") -> datetime:
    """SQLite에는 시간대 없는 UTC로 저장한다. 입력에 시간대가 없으면 한국 시각으로 본다."""
    if timestamp.tzinfo is None:
        if source == "utc":
            return timestamp.replace(microsecond=0)
        timestamp = timestamp.replace(tzinfo=KST)
    return timestamp.astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)


def from_storage_utc(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None:
        return timestamp.replace(tzinfo=timezone.utc)
    return timestamp.astimezone(timezone.utc).replace(microsecond=0)


def kst_today() -> date:
    return datetime.now(KST).date()


def register_symbol(db: Session, code: str, name: str, market: str | None = None, *, commit: bool = True) -> Symbol:
    normalized_code = normalize_code(code)
    normalized_name = normalize_name(name)
    normalized_market = normalize_market(market)
    symbol = db.get(Symbol, normalized_code)
    if symbol is not None and symbol.is_active:
        raise MarketError("이미 등록된 종목입니다.", 409)
    if symbol is None:
        symbol = Symbol(code=normalized_code, name=normalized_name, market=normalized_market, is_active=True)
        db.add(symbol)
    else:
        symbol.name = normalized_name
        symbol.market = normalized_market
        symbol.is_active = True
    if commit:
        db.commit()
    return symbol


def update_symbol(db: Session, code: str, name: str | None = None, market: str | None = None) -> SymbolView:
    if name is None and market is None:
        raise MarketError("변경할 내용이 없습니다.", 422)
    symbol = _active_symbol(db, code)
    if name is not None:
        symbol.name = normalize_name(name)
    if market is not None:
        symbol.market = normalize_market(market)
    db.commit()
    return _view(db, symbol)


def deactivate_symbol(db: Session, code: str) -> None:
    symbol = _active_symbol(db, code)
    symbol.is_active = False
    db.commit()


def list_symbols(db: Session) -> list[SymbolView]:
    symbols = db.scalars(select(Symbol).where(Symbol.is_active.is_(True)).order_by(Symbol.code)).all()
    counts = _candle_counts(db)
    return [_view(db, symbol, counts) for symbol in symbols]


def get_symbol(db: Session, code: str) -> SymbolView:
    return _view(db, _active_symbol(db, code))


def save_candles(db: Session, code: str, timeframe: str, bars: list[CandleBar], *, commit: bool = True) -> int:
    normalized_timeframe = normalize_timeframe(timeframe)
    if not bars:
        raise MarketError("저장할 봉이 없습니다.", 422)
    if len(bars) > 2000:
        raise MarketError("한 번에 2000개까지만 저장할 수 있습니다.", 422)
    symbol = _active_symbol(db, code)
    checked = [_checked_bar(bar) for bar in bars]
    existing = db.scalars(
        select(Candle).where(Candle.symbol_code == symbol.code, Candle.timeframe == normalized_timeframe)
    ).all()
    by_timestamp = {to_storage_utc(row.timestamp, source="utc"): row for row in existing}
    for bar in checked:
        current = by_timestamp.get(bar.timestamp)
        if current is None:
            current = Candle(
                symbol_code=symbol.code,
                timeframe=normalized_timeframe,
                timestamp=bar.timestamp,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
            db.add(current)
            by_timestamp[bar.timestamp] = current
        else:
            current.open = bar.open
            current.high = bar.high
            current.low = bar.low
            current.close = bar.close
            current.volume = bar.volume
    db.flush()
    if commit:
        db.commit()
    return len(checked)


def list_candles(
    db: Session,
    code: str,
    timeframe: str,
    *,
    limit: int = 100,
    start: datetime | None = None,
    end: datetime | None = None,
) -> CandlePage:
    symbol = _active_symbol(db, code)
    normalized_timeframe = normalize_timeframe(timeframe)
    if limit < 1 or limit > 2000:
        raise MarketError("조회 개수는 1개 이상 2000개 이하입니다.", 422)
    start_utc = to_storage_utc(start) if start is not None else None
    end_utc = to_storage_utc(end) if end is not None else None
    if start_utc is not None and end_utc is not None and start_utc > end_utc:
        raise MarketError("시작 시각이 종료 시각보다 늦습니다.", 422)

    filters = [Candle.symbol_code == symbol.code, Candle.timeframe == normalized_timeframe]
    if start_utc is not None:
        filters.append(Candle.timestamp >= start_utc)
    if end_utc is not None:
        filters.append(Candle.timestamp <= end_utc)
    total = db.scalar(select(func.count()).select_from(Candle).where(*filters)) or 0
    rows = db.scalars(select(Candle).where(*filters).order_by(Candle.timestamp.desc()).limit(limit)).all()
    return CandlePage(
        symbol_code=symbol.code,
        timeframe=normalized_timeframe,
        total=total,
        items=list(reversed(rows)),
    )


def generate_sample_candles(
    db: Session,
    code: str,
    *,
    as_of: date | None = None,
    daily_count: int = 120,
    commit: bool = True,
) -> SampleResult:
    if daily_count < 20 or daily_count > 400:
        raise MarketError("일봉 개수는 20개 이상 400개 이하입니다.", 422)
    resolved_day = _resolve_as_of(as_of)
    symbol = _active_symbol(db, code)
    daily, minutes = build_sample_bars(symbol.code, resolved_day, daily_count)
    save_candles(db, symbol.code, "1d", daily, commit=False)
    save_candles(db, symbol.code, "1m", minutes, commit=False)
    if commit:
        db.commit()
    counts = _candle_counts(db, symbol.code)
    return SampleResult(
        symbol_code=symbol.code,
        source="sample",
        daily_upserted=len(daily),
        minute_upserted=len(minutes),
        daily_stored=counts.get("1d", 0),
        minute_stored=counts.get("1m", 0),
        note=SAMPLE_NOTE,
    )


def generate_sample_symbols(db: Session, *, as_of: date | None = None, daily_count: int = 120) -> list[SampleResult]:
    resolved_day = _resolve_as_of(as_of)
    if daily_count < 20 or daily_count > 400:
        raise MarketError("일봉 개수는 20개 이상 400개 이하입니다.", 422)
    results: list[SampleResult] = []
    for code, name, market in SAMPLE_SYMBOLS:
        symbol = db.get(Symbol, code)
        if symbol is None:
            symbol = Symbol(code=code, name=name, market=market, is_active=True)
            db.add(symbol)
        else:
            symbol.is_active = True
            if not symbol.name:
                symbol.name = name
        db.flush()
        daily, minutes = build_sample_bars(code, resolved_day, daily_count)
        save_candles(db, code, "1d", daily, commit=False)
        save_candles(db, code, "1m", minutes, commit=False)
        counts = _candle_counts(db, code)
        results.append(
            SampleResult(
                symbol_code=code,
                source="sample",
                daily_upserted=len(daily),
                minute_upserted=len(minutes),
                daily_stored=counts.get("1d", 0),
                minute_stored=counts.get("1m", 0),
                note=SAMPLE_NOTE,
            )
        )
    db.commit()
    return results


def build_sample_bars(code: str, as_of: date, daily_count: int = 120) -> tuple[list[CandleBar], list[CandleBar]]:
    """종목코드와 기준일이 같으면 항상 같은 봉을 만든다."""
    rng = np.random.default_rng(int(code))
    days = _weekdays_ending(as_of, daily_count)
    previous = 10_000 + (int(code) % 800) * 100
    daily: list[CandleBar] = []
    for day in days:
        open_, high, low, close, volume = _next_ohlc(rng, previous, 0.012)
        previous = close
        daily.append(CandleBar(_daily_timestamp(day), open_, high, low, close, volume))
    minutes = _minute_session(rng, days[-1], daily[-1])
    return daily, minutes


def _resolve_as_of(as_of: date | None) -> date:
    resolved = as_of or kst_today()
    if resolved > kst_today():
        raise MarketError("기준일은 오늘보다 늦을 수 없습니다.", 422)
    return resolved


def _weekdays_ending(as_of: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = as_of
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor -= timedelta(days=1)
    days.reverse()
    return days


def _daily_timestamp(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, 15, 30, tzinfo=KST).astimezone(timezone.utc)


def _minute_session(rng: np.random.Generator, day: date, daily: CandleBar) -> list[CandleBar]:
    start = datetime(day.year, day.month, day.day, 9, 0, tzinfo=KST)
    steps = MINUTE_COUNT + 1
    grid = np.linspace(0, 1, steps)
    span = max(daily.high - daily.low, 1)
    path = daily.open + (daily.close - daily.open) * grid
    path = path + rng.normal(0, span * 0.08, steps)
    path = np.clip(np.rint(path), daily.low, daily.high).astype(int)
    path[0] = daily.open
    path[-1] = daily.close
    weights = rng.integers(1, 1000, MINUTE_COUNT).astype(np.float64)
    volumes = np.maximum(1, np.rint(weights / weights.sum() * daily.volume)).astype(int)
    volumes[-1] = max(1, int(daily.volume) - int(volumes[:-1].sum()))
    bars: list[CandleBar] = []
    for index in range(MINUTE_COUNT):
        open_ = int(path[index])
        close = int(path[index + 1])
        room_up = daily.high - max(open_, close)
        room_down = min(open_, close) - daily.low
        wick = int(abs(rng.normal(0, max(span * 0.02, 1))))
        high = max(open_, close) + min(wick, max(room_up, 0))
        low = min(open_, close) - min(wick, max(room_down, 0))
        timestamp = (start + timedelta(minutes=index)).astimezone(timezone.utc)
        bars.append(CandleBar(timestamp, open_, int(high), int(low), close, int(volumes[index])))
    return bars


def _next_ohlc(rng: np.random.Generator, previous: int, scale: float) -> tuple[int, int, int, int, int]:
    open_ = max(1000, previous + int(rng.normal(0, previous * 0.004)))
    close = max(1000, open_ + int(rng.normal(0, previous * scale)))
    high = max(open_, close) + int(abs(rng.normal(0, previous * 0.004)))
    low = max(1000, min(open_, close) - int(abs(rng.normal(0, previous * 0.004))))
    if low > min(open_, close):
        low = min(open_, close)
    volume = int(rng.integers(100_000, 2_000_000))
    return open_, high, low, close, volume


def _checked_bar(bar: CandleBar) -> CandleBar:
    if min(bar.open, bar.high, bar.low, bar.close) < 1:
        raise MarketError("가격은 1원 이상이어야 합니다.", 422)
    if bar.volume < 0:
        raise MarketError("거래량은 0 이상이어야 합니다.", 422)
    if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close):
        raise MarketError("고가와 저가가 시가, 종가와 맞지 않습니다.", 422)
    return CandleBar(to_storage_utc(bar.timestamp), bar.open, bar.high, bar.low, bar.close, bar.volume)


def _active_symbol(db: Session, code: str) -> Symbol:
    symbol = db.get(Symbol, normalize_code(code))
    if symbol is None or not symbol.is_active:
        raise MarketError("등록된 종목이 없습니다.", 404)
    return symbol


def _candle_counts(db: Session, code: str | None = None) -> dict[tuple[str, str] | str, int]:
    filters = []
    if code is not None:
        filters.append(Candle.symbol_code == code)
    rows = db.execute(
        select(Candle.symbol_code, Candle.timeframe, func.count())
        .where(*filters)
        .group_by(Candle.symbol_code, Candle.timeframe)
    ).all()
    if code is None:
        return {(row[0], row[1]): row[2] for row in rows}
    return {row[1]: row[2] for row in rows}


def _view(db: Session, symbol: Symbol, counts: dict | None = None) -> SymbolView:
    resolved = _candle_counts(db) if counts is None else counts
    if any(isinstance(key, tuple) for key in resolved):
        daily = resolved.get((symbol.code, "1d"), 0)
        minute = resolved.get((symbol.code, "1m"), 0)
    else:
        daily = resolved.get("1d", 0)
        minute = resolved.get("1m", 0)
    return SymbolView(symbol.code, symbol.name, symbol.market, symbol.is_active, daily, minute)
