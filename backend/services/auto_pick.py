"""종목 자동 선정. 사용자가 고른 종목 말고도, 시가총액 상위 종목 중 매수 신호가 뜬 종목을 앱이 골라 준다.

안전 장치
- 후보는 코스피·코스닥 일반 주식 중 거래정지·관리·정리매매·시장경고 종목을 뺀 시가총액 상위 N개(기본 30)뿐이다.
- 종목당 쓸 금액(max_price)이 있으면 그 가격 이하인 종목만 후보로 두어, 잔고로 1주도 못 사는 고가주는 처음부터 빼 둔다.
- 자동매매는 최신 봉에 막 뜬 매수 신호만 고르고, 잔고 추천은 최근 며칠 신호도 보여 준다.
- 신호가 뜬 종목만 관심종목에 등록하고, 주문은 기존 자동매매와 똑같은 한도(1회 금액, 최대 보유 종목 수, 하루 매수 횟수,
  최대 투자 금액, 손절·익절)와 주문 직전 확인(거래정지·가격 급변 등)을 모두 거친다.
- 일봉은 로컬·메모리 캐시를 먼저 쓰고, 후보 조회 결과는 10분 동안 재사용해 KIS 호출을 줄인다.
- 실전은 기존과 같이 오늘 실주문 승인과 두 번째 확인 문구가 있어야 켜진다."""

from __future__ import annotations

import time as clock
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import NamedTuple

import pandas as pd
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.brokers.kis import DAILY_MAX_BARS, KisApiError
from backend.models.tables import Candle, StockMaster, Symbol
from backend.services.kis_market import LOOKBACK_DAYS, ensure_fresh_daily, kis_client, market_mode
from backend.services.market_data import KST, MarketError, from_storage_utc, kst_today, list_candles, register_symbol
from backend.services.stock_master import ensure_master, warning_label
from backend.services.strategy import StrategyParams, decisions_for_candles, resolve_for_candles

MIN_CANDIDATES = 5
MAX_CANDIDATES = 50
DEFAULT_CANDIDATES = 30
SCAN_TTL_SECONDS = 600
FAILED_TTL_SECONDS = 120
MAX_CONSECUTIVE_FAILURES = 3
MAX_TOTAL_FAILURES = 6
RECOMMEND_BUDGET_SECONDS = 90.0
RECOMMEND_SIGNAL_AGE_BARS = 5
CYCLE_BUDGET_SECONDS = 120.0
BAR_CACHE_TTL_SECONDS = 1800
LOCAL_BAR_MAX_AGE_DAYS = 3
MIN_LOCAL_BARS = 40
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
    pool_codes: list[str] = field(default_factory=list)
    checked_codes: list[str] = field(default_factory=list)


_cache: dict[tuple[int, str, int, int], tuple[float, float, ScanResult]] = {}
_bar_cache: dict[str, tuple[float, list[_Bar]]] = {}


def check_count(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_CANDIDATES <= value <= MAX_CANDIDATES:
        raise MarketError(f"자동 선정 후보 수는 {MIN_CANDIDATES}~{MAX_CANDIDATES}개입니다.", 422)
    return value


def candidates(db: Session, count: int, max_price: int | None = None) -> list[StockMaster]:
    """시가총액 상위 일반 주식. 거래정지·관리·정리매매·시장경고 종목은 후보에서 뺀다.

    max_price가 있으면 기준가(base_price)가 그 이하인 종목만 고른다. 잔고로 1주도 못 사는 고가주를 후보에서 빼기 위함이다.
    이미 로컬 일봉이 있는 종목을 앞에 두어, 증권사 조회 없이 빨리 확인할 수 있게 한다."""
    filters = [
        StockMaster.market.in_(MARKETS),
        StockMaster.group_code == STOCK_GROUP,
        StockMaster.halted.is_(False),
        StockMaster.administrative.is_(False),
        StockMaster.liquidation.is_(False),
        StockMaster.market_cap > 0,
        StockMaster.base_price > 0,
    ]
    if max_price is not None and max_price > 0:
        filters.append(StockMaster.base_price <= max_price)
    rows = db.scalars(
        select(StockMaster).where(*filters).order_by(StockMaster.market_cap.desc()).limit(count * 3)
    ).all()
    clean = [row for row in rows if not warning_label(row.warning_code)][:count]
    if not clean:
        return clean
    local_counts = db.execute(
        select(Candle.symbol_code, func.count())
        .where(Candle.timeframe == "1d", Candle.symbol_code.in_([row.code for row in clean]))
        .group_by(Candle.symbol_code)
    ).all()
    local_codes = {code for code, total in local_counts if total >= MIN_LOCAL_BARS}
    if not local_codes:
        return clean
    return sorted(clean, key=lambda row: (0 if row.code in local_codes else 1, -row.market_cap))


def scan(
    db: Session,
    account_id: int,
    target: str,
    params: StrategyParams,
    count: int,
    *,
    force: bool = False,
    budget: float | None = CYCLE_BUDGET_SECONDS,
    max_price: int | None = None,
    max_signal_age_bars: int = 0,
) -> ScanResult:
    """후보 일봉으로 매수 신호가 있는 종목을 찾는다. 주문은 내지 않는다.

    budget초를 넘기거나 일봉 오류가 여러 번 나면 거기까지 확인한 결과만 돌려준다(오래 매달리지 않는다).
    max_signal_age_bars>0이면 최신 봉뿐 아니라 최근 N거래일 안의 매수 신호도 고른다(잔고 추천용).
    force=True인데 직전 결과가 일부만 확인된 상태면, 이미 본 종목은 건너뛰고 나머지를 이어서 확인한다."""
    price_key = int(max_price) if max_price is not None and max_price > 0 else 0
    age_key = max(int(max_signal_age_bars), 0)
    key = (account_id, target, price_key, age_key)
    cached = _cache.get(key)
    now = clock.monotonic()
    if cached is not None and not force and now - cached[0] < cached[1]:
        result = cached[2]
        return _copy_result(result, cached=True)
    prior = cached[2] if cached is not None else None
    resume = bool(
        force
        and prior is not None
        and prior.partial
        and prior.pool_codes
        and prior.checked_codes
        and len(prior.checked_codes) < len(prior.pool_codes)
    )
    if force and not resume:
        _bar_cache.clear()  # 처음부터 다시 볼 때만 일봉 캐시를 비운다
    result = _scan(
        db,
        params,
        count,
        budget,
        max_price=max_price,
        max_signal_age_bars=age_key,
        skip_codes=set(prior.checked_codes) if resume and prior is not None else set(),
        seed_picks=list(prior.picks) if resume and prior is not None else None,
        resumed=resume,
    )
    ttl = SCAN_TTL_SECONDS if result.scanned and not result.partial and not result.errors else FAILED_TTL_SECONDS
    _cache[key] = (now, ttl, result)
    return result


def forget(account_id: int, target: str) -> None:
    for key in [item for item in _cache if item[0] == account_id and item[1] == target]:
        _cache.pop(key, None)
    _bar_cache.clear()


def _copy_result(result: ScanResult, *, cached: bool) -> ScanResult:
    return ScanResult(
        result.scanned,
        list(result.picks),
        list(result.notes),
        cached,
        result.candidates,
        result.errors,
        result.partial,
        list(result.pool_codes),
        list(result.checked_codes),
    )


def _scan(
    db: Session,
    params: StrategyParams,
    count: int,
    budget: float | None = None,
    *,
    max_price: int | None = None,
    max_signal_age_bars: int = 0,
    skip_codes: set[str] | None = None,
    seed_picks: list[Pick] | None = None,
    resumed: bool = False,
) -> ScanResult:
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
    pool = candidates(db, count, max_price=max_price)
    if not pool:
        if max_price is not None and max_price > 0:
            result.notes.append(
                f"종목당 쓸 금액 {max_price:,}원 이하인 자동 선정 후보가 없습니다. 현금을 더 넣거나 종목 마스터를 새로 받아 주세요."
            )
        else:
            result.notes.append("자동 선정 후보가 없습니다. 종목 찾기 화면에서 종목 마스터를 새로 받아 주세요.")
        return result
    try:
        client = kis_client(market_mode())
    except MarketError as error:
        result.notes.append(f"종목 자동 선정을 건너뜁니다. {error.message}")
        return result
    result.pool_codes = [row.code for row in pool]
    pool_set = set(result.pool_codes)
    skip = {code for code in (skip_codes or set()) if code in pool_set}
    if seed_picks:
        result.picks = [pick for pick in seed_picks if pick.code in pool_set]
    result.candidates = len(pool)
    end = kst_today()
    started = clock.monotonic()
    failures = 0
    last_error = ""
    used_local = 0
    newly = 0
    checked: list[str] = []
    for row in pool:
        if row.code in skip:
            checked.append(row.code)
            result.scanned += 1
            continue
        if budget is not None and clock.monotonic() - started >= budget:
            result.partial = True
            result.notes.append(f"시간 제한 {budget:g}초에 닿아 {result.scanned}개까지만 확인했습니다.")
            break
        try:
            series, from_local = _series_for(db, client, row.code, end)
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
        newly += 1
        checked.append(row.code)
        if from_local:
            used_local += 1
        pick = _buy_pick(row, series, params, max_age_bars=max_signal_age_bars)
        if pick is not None:
            result.picks = [item for item in result.picks if item.code != pick.code]
            result.picks.append(pick)
    result.checked_codes = checked
    if result.errors and not result.partial:
        result.notes.append(f"일봉 조회 오류 {result.errors}건은 건너뛰었습니다. 마지막 오류: {last_error}")
    if used_local:
        result.notes.append(f"저장된 일봉으로 {used_local}개를 먼저 확인해 증권사 조회를 줄였습니다.")
    if resumed:
        result.notes.append(f"이전 확인에 이어 {newly}개를 더 확인했습니다.")
    scope = (
        f"종목당 {max_price:,}원 이하 시가총액 상위 {len(pool)}개"
        if max_price is not None and max_price > 0
        else f"시가총액 상위 {len(pool)}개"
    )
    age_text = f", 최근 {max_signal_age_bars}거래일 신호 포함" if max_signal_age_bars > 0 else ""
    result.notes.append(
        f"종목 자동 선정: {scope} 중 {result.scanned}개를 확인해 매수 신호 {len(result.picks)}개를 찾았습니다{age_text}."
        + (f" ({', '.join(item.name for item in result.picks)})" if result.picks else "")
    )
    return result


def _series_for(db: Session, client, code: str, end) -> tuple[list[_Bar], bool]:
    """메모리 캐시 → 로컬 일봉 → KIS 순으로 일봉을 가져온다."""
    cached = _bar_cache.get(code)
    now = clock.monotonic()
    if cached is not None and now - cached[0] < BAR_CACHE_TTL_SECONDS:
        return cached[1], False
    local = _local_series(db, code, end)
    if local is not None:
        _bar_cache[code] = (now, local)
        return local, True
    bars = client.daily_bars(code, end - timedelta(days=LOOKBACK_DAYS), end)
    series = [
        _Bar(datetime.combine(bar.day, time(15, 30), tzinfo=KST), bar.open, bar.high, bar.low, bar.close, bar.volume)
        for bar in bars[-DAILY_MAX_BARS:]
    ]
    if not series:
        raise MarketError(f"{code} 일봉이 비어 있습니다.", 502)
    _bar_cache[code] = (now, series)
    return series, False


def _local_series(db: Session, code: str, end) -> list[_Bar] | None:
    symbol = db.get(Symbol, code)
    if symbol is None or not symbol.is_active:
        return None
    try:
        page = list_candles(db, code, "1d", limit=DAILY_MAX_BARS)
    except MarketError:
        return None
    if len(page.items) < MIN_LOCAL_BARS:
        return None
    last = from_storage_utc(page.items[-1].timestamp)
    if last.date() < end - timedelta(days=LOCAL_BAR_MAX_AGE_DAYS):
        return None
    return [
        _Bar(
            from_storage_utc(item.timestamp),
            int(item.open),
            int(item.high),
            int(item.low),
            int(item.close),
            int(item.volume),
        )
        for item in page.items
    ]


def _reason(error: Exception) -> str:
    text = getattr(error, "message", "") or str(error) or error.__class__.__name__
    return text[:200]


def _buy_pick(row: StockMaster, series: list[_Bar], params: StrategyParams, *, max_age_bars: int = 0) -> Pick | None:
    if len(series) < 2:
        return None
    params, _chosen = resolve_for_candles(params, series)  # 자동 선택이 켜져 있으면 이 종목에 맞는 설정으로 본다
    decisions = decisions_for_candles(series, params)
    accepted = [item for item in decisions if item.accepted and item.side == "buy"]
    if not accepted:
        return None
    last = accepted[-1]
    last_ts = pd.Timestamp(last.timestamp)
    age = None
    for index, bar in enumerate(reversed(series)):
        if pd.Timestamp(bar.timestamp) == last_ts:
            age = index
            break
    if age is None or age > max(max_age_bars, 0):
        return None
    reason = last.reason if age == 0 else f"{age}거래일 전 신호 · {last.reason}"
    return Pick(row.code, row.name, row.market, int(series[-1].close), reason)


def _fresh_buy(row: StockMaster, series: list[_Bar], params: StrategyParams) -> Pick | None:
    """최신 봉에 막 뜬 매수 신호만 고른다(자동매매·기존 테스트용)."""
    return _buy_pick(row, series, params, max_age_bars=0)


def register_pick(db: Session, pick: Pick) -> bool:
    """신호가 뜬 종목만 관심종목에 넣는다. 이미 등록돼 있으면 건드리지 않는다."""
    symbol = db.get(Symbol, pick.code)
    if symbol is not None and symbol.is_active:
        return False
    register_symbol(db, pick.code, pick.name, pick.market)
    ensure_fresh_daily(db, pick.code, force=True)  # 새로 올린 종목은 차트가 바로 보이도록 일봉부터 채운다
    return True
