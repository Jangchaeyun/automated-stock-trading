"""종목 자동 선정. 사용자가 고른 종목 말고도, 시가총액 상위 종목 중 지금 매수 신호가 막 뜬 종목을 앱이 골라 준다.

안전 장치
- 후보는 코스피·코스닥 일반 주식 중 거래정지·관리·정리매매·시장경고 종목을 뺀 시가총액 상위 N개(기본 30)뿐이다.
- 신호가 뜬 종목만 관심종목에 등록하고, 주문은 기존 자동매매와 똑같은 한도(1회 금액, 최대 보유 종목 수, 하루 매수 횟수,
  최대 투자 금액, 손절·익절)와 주문 직전 확인(거래정지·가격 급변 등)을 모두 거친다.
- 일봉 전략에서만 동작하고, 후보 조회 결과는 10분 동안 재사용해 KIS 호출을 줄인다.
- 실전은 기존과 같이 오늘 실주문 승인과 두 번째 확인 문구가 있어야 켜진다."""

from __future__ import annotations

import time as clock
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import NamedTuple

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.brokers.kis import DAILY_MAX_BARS, KisApiError
from backend.models.tables import StockMaster, Symbol
from backend.services.kis_market import LOOKBACK_DAYS, ensure_fresh_daily, kis_client, market_mode
from backend.services.strategy import resolve_for_candles
from backend.services.market_data import KST, MarketError, kst_today, register_symbol
from backend.services.stock_master import ensure_master, warning_label
from backend.services.strategy import StrategyParams, decisions_for_candles

MIN_CANDIDATES = 5
MAX_CANDIDATES = 50
DEFAULT_CANDIDATES = 30
SCAN_TTL_SECONDS = 600
FAILED_TTL_SECONDS = 120
MAX_CONSECUTIVE_FAILURES = 3
MAX_TOTAL_FAILURES = 6
RECOMMEND_BUDGET_SECONDS = 60.0
CYCLE_BUDGET_SECONDS = 120.0
STOCK_GROUP = "ST"
MARKETS = ("KOSPI", "KOSDAQ")


class _Bar(NamedTuple):
    timestamp: datetime
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class Pick:
    code: str
    name: str
    market: str
    price: int
    reason: str


@dataclass
class ScanResult:
    scanned: int = 0
    picks: list[Pick] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cached: bool = False
    candidates: int = 0
    errors: int = 0
    partial: bool = False


_cache: dict[tuple[int, str], tuple[float, float, ScanResult]] = {}


def check_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_CANDIDATES <= value <= MAX_CANDIDATES:
        raise MarketError(f"자동 선정 후보 수는 {MIN_CANDIDATES}~{MAX_CANDIDATES}개입니다.", 422)
    return value


def candidates(db: Session, count: int) -> list[StockMaster]:
    """시가총액 상위 일반 주식. 거래정지·관리·정리매매·시장경고 종목은 후보에서 뺀다."""
    rows = db.scalars(
        select(StockMaster)
        .where(
            StockMaster.market.in_(MARKETS),
            StockMaster.group_code == STOCK_GROUP,
            StockMaster.halted.is_(False),
            StockMaster.administrative.is_(False),
            StockMaster.liquidation.is_(False),
            StockMaster.market_cap > 0,
            StockMaster.base_price > 0,
        )
        .order_by(StockMaster.market_cap.desc())
        .limit(count * 3)
    ).all()
    clean = [row for row in rows if not warning_label(row.warning_code)]
    return clean[:count]


def scan(
    db: Session,
    account_id: int,
    target: str,
    params: StrategyParams,
    count: int,
    *,
    force: bool = False,
    budget: float | None = CYCLE_BUDGET_SECONDS,
) -> ScanResult:
    """후보의 KIS 일봉을 받아 최신 봉에 새 매수 신호가 있는 종목을 찾는다. 주문은 내지 않는다.

    budget초를 넘기거나 일봉 오류가 여러 번 나면 거기까지 확인한 결과만 돌려준다(오래 매달리지 않는다)."""
    key = (account_id, target)
    cached = _cache.get(key)
    now = clock.monotonic()
    if cached is not None and not force and now - cached[0] < cached[1]:
        result = cached[2]
        return ScanResult(
            result.scanned, list(result.picks), list(result.notes), True, result.candidates, result.errors, result.partial
        )
    result = _scan(db, params, count, budget)
    ttl = SCAN_TTL_SECONDS if result.scanned and not result.partial and not result.errors else FAILED_TTL_SECONDS
    _cache[key] = (now, ttl, result)
    return result


def forget(account_id: int, target: str) -> None:
    _cache.pop((account_id, target), None)


def _scan(db: Session, params: StrategyParams, count: int, budget: float | None = None) -> ScanResult:
    result = ScanResult()
    if params.timeframe != "1d":
        result.notes.append("종목 자동 선정은 일봉 전략에서만 동작합니다.")
        return result
    try:
        count = check_count(count)
        warning = ensure_master(db)
    except MarketError as error:
        result.notes.append(f"종목 자동 선정을 건너뜁니다. {error.message}")
        return result
    if warning:
        result.notes.append(warning)
    pool = candidates(db, count)
    if not pool:
        result.notes.append("자동 선정 후보가 없습니다. 종목 찾기 화면에서 종목 마스터를 새로 받아 주세요.")
        return result
    try:
        client = kis_client(market_mode())
    except MarketError as error:
        result.notes.append(f"종목 자동 선정을 건너뜁니다. {error.message}")
        return result
    result.candidates = len(pool)
    end = kst_today()
    started = clock.monotonic()
    failures = 0
    last_error = ""
    for row in pool:
        if budget is not None and clock.monotonic() - started >= budget:
            result.partial = True
            result.notes.append(f"시간 제한 {budget:g}초에 닿아 {result.scanned}개까지만 확인했습니다.")
            break
        try:
            bars = client.daily_bars(row.code, end - timedelta(days=LOOKBACK_DAYS), end)
        except (KisApiError, MarketError) as error:
            failures += 1
            result.errors += 1
            last_error = _reason(error)
            if failures >= MAX_CONSECUTIVE_FAILURES or result.errors >= MAX_TOTAL_FAILURES:
                result.partial = True
                result.notes.append(
                    f"KIS 일봉 조회 오류가 {result.errors}번 나서 {result.scanned}개까지만 확인하고 멈췄습니다. 마지막 오류: {last_error}"
                )
                break
            continue
        failures = 0
        result.scanned += 1
        series = [
            _Bar(datetime.combine(bar.day, time(15, 30), tzinfo=KST), bar.open, bar.high, bar.low, bar.close, bar.volume)
            for bar in bars[-DAILY_MAX_BARS:]
        ]
        pick = _fresh_buy(row, series, params)
        if pick is not None:
            result.picks.append(pick)
    if result.errors and not result.partial:
        result.notes.append(f"일봉 조회 오류 {result.errors}건은 건너뛰었습니다. 마지막 오류: {last_error}")
    result.notes.append(
        f"종목 자동 선정: 시가총액 상위 {len(pool)}개 중 {result.scanned}개를 확인해 매수 신호 {len(result.picks)}개를 찾았습니다."
        + (f" ({', '.join(item.name for item in result.picks)})" if result.picks else "")
    )
    return result


def _reason(error: Exception) -> str:
    text = getattr(error, "message", "") or str(error) or error.__class__.__name__
    return text[:200]


def _fresh_buy(row: StockMaster, series: list[_Bar], params: StrategyParams) -> Pick | None:
    if len(series) < 2:
        return None
    params, _chosen = resolve_for_candles(params, series)  # 자동 선택이 켜져 있으면 이 종목에 맞는 설정으로 본다
    decisions = decisions_for_candles(series, params)
    accepted = [item for item in decisions if item.accepted]
    if not accepted:
        return None
    last = accepted[-1]
    if last.side != "buy" or pd.Timestamp(last.timestamp) != pd.Timestamp(series[-1].timestamp):
        return None
    return Pick(row.code, row.name, row.market, int(series[-1].close), last.reason)


def register_pick(db: Session, pick: Pick) -> bool:
    """신호가 뜬 종목만 관심종목에 넣는다. 이미 등록돼 있으면 건드리지 않는다."""
    symbol = db.get(Symbol, pick.code)
    if symbol is not None and symbol.is_active:
        return False
    register_symbol(db, pick.code, pick.name, pick.market)
    ensure_fresh_daily(db, pick.code, force=True)  # 새로 올린 종목은 차트가 바로 보이도록 일봉부터 채운다
    return True
