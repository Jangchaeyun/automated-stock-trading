"""KIS 시세를 받아 저장한다. 키마다 자기 도메인만 쓴다(모의 키는 모의, 실전 키는 실전)."""

from __future__ import annotations

import threading
import time as clock
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.brokers.base import BrokerService
from backend.brokers.kis import DAILY_MAX_BARS, KisApiError, KisBalance
from backend.models.tables import Candle, Signal
from backend.services.kis_keys import current_credentials
from backend.services.market_data import KST, CandleBar, MarketError, _active_symbol, kst_today, save_candles
from backend.utils.config import get_settings

KIS_DAILY_NOTE = (
    "한국투자증권 일봉(수정주가)입니다. 이 종목의 기존 일봉과 저장된 신호는 지우고 새로 저장했습니다. "
    "한 번에 최근 100거래일까지만 받습니다."
)
LOOKBACK_DAYS = 150


@dataclass(frozen=True)
class KisQuote:
    symbol_code: str
    price: int
    mode: str
    fetched_at: datetime


@dataclass(frozen=True)
class KisDailyResult:
    symbol_code: str
    stored: int
    first_day: date | None
    last_day: date | None
    mode: str
    note: str


def market_mode() -> str:
    """시세는 모의 키가 있으면 모의 도메인으로 받고, 없을 때만 켜진 실전 키를 쓴다."""
    settings = get_settings()
    if current_credentials("paper") is None and settings.live_switch_on and current_credentials("live"):
        return "live"
    return "paper"


def kis_client(mode: str) -> BrokerService:
    from backend.services.broker_service import get_broker

    return get_broker(mode)


def fetch_balance(mode: str) -> KisBalance:
    client = kis_client(mode)
    try:
        return client.balance()
    except KisApiError as error:
        raise MarketError(f"KIS 잔고를 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error


def fetch_quote(db: Session, code: str) -> KisQuote:
    symbol = _active_symbol(db, code)
    mode = market_mode()
    client = kis_client(mode)
    try:
        price = client.quote(symbol.code)
    except KisApiError as error:
        raise MarketError(f"KIS 현재가를 받지 못했습니다. {error.message}", 502) from error
    return KisQuote(symbol.code, price, mode, datetime.now(KST))


def refresh_daily(db: Session, code: str, *, today: date | None = None) -> int:
    """자동매매 실행 전에 최근 KIS 일봉을 덮어쓴다. 기존 봉과 신호는 지우지 않는다. 장중이면 마지막 봉은 오늘 진행 중인 봉이다."""
    symbol = _active_symbol(db, code)
    client = kis_client(market_mode())
    end = today or kst_today()
    try:
        bars = client.daily_bars(symbol.code, end - timedelta(days=LOOKBACK_DAYS), end)
    except KisApiError as error:
        raise MarketError(f"KIS 일봉을 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error
    if not bars:
        return 0
    return save_candles(
        db,
        symbol.code,
        "1d",
        [
            CandleBar(datetime.combine(bar.day, time(15, 30), tzinfo=KST), bar.open, bar.high, bar.low, bar.close, bar.volume)
            for bar in bars[-DAILY_MAX_BARS:]
        ],
    )


# 차트를 열 때마다 증권사를 부르지 않도록, 같은 종목의 일봉은 이 시간 안에는 다시 받지 않는다.
FRESH_SECONDS = 1800
_last_fetch: dict[tuple[str, str], float] = {}
_fetch_lock = threading.Lock()


def ensure_fresh_daily(db: Session, code: str, *, force: bool = False) -> str | None:
    """버튼 없이 KIS 일봉을 맞춘다. 키가 없으면 아무것도 하지 않는다.

    받지 못해도 예외를 던지지 않고 이유만 돌려준다. 이미 저장된 봉과 신호는 그대로 둔다(refresh_daily는 덮어쓰기만 한다)."""
    try:
        mode = market_mode()
    except Exception:  # 설정 파일 문제 등: 조회 자체를 막지 않는다
        return None
    if current_credentials(mode) is None:
        return None
    key = (mode, code)
    now = clock.monotonic()
    with _fetch_lock:
        last = _last_fetch.get(key)
        if not force and last is not None and now - last < FRESH_SECONDS:
            return None
        _last_fetch[key] = now
    try:
        refresh_daily(db, code)
    except MarketError as error:
        with _fetch_lock:
            _last_fetch.pop(key, None)  # 실패했으면 다음 요청에 다시 시도한다
        return error.message
    return None


def import_daily(db: Session, code: str, *, today: date | None = None) -> KisDailyResult:
    symbol = _active_symbol(db, code)
    mode = market_mode()
    client = kis_client(mode)
    end = today or kst_today()
    start = end - timedelta(days=LOOKBACK_DAYS)
    try:
        bars = client.daily_bars(symbol.code, start, end)
    except KisApiError as error:
        raise MarketError(f"KIS 일봉을 받지 못했습니다. {error.message}", 502) from error
    if not bars:
        raise MarketError("KIS 일봉 응답이 비어 있습니다. 기존 봉은 그대로 둡니다.", 502)
    bars = bars[-DAILY_MAX_BARS:]
    try:
        db.execute(delete(Candle).where(Candle.symbol_code == symbol.code, Candle.timeframe == "1d"))
        db.execute(delete(Signal).where(Signal.symbol_code == symbol.code))
        stored = save_candles(
            db,
            symbol.code,
            "1d",
            [
                CandleBar(datetime.combine(bar.day, time(15, 30), tzinfo=KST), bar.open, bar.high, bar.low, bar.close, bar.volume)
                for bar in bars
            ],
            commit=False,
        )
        db.commit()
    except MarketError:
        db.rollback()
        raise
    return KisDailyResult(symbol.code, stored, bars[0].day, bars[-1].day, mode, KIS_DAILY_NOTE)
