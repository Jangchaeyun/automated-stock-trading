"""내 잔고 기준 종목 추천. 주문은 내지 않고, 종목당 쓸 금액으로 살 수 있는 시가총액 상위 종목 중 매수 신호가 뜬 것만 보여 준다."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.orm import Session

from backend.services import auto_pick, balance_plan, trading_settings
from backend.services.kis_market import fetch_balance
from backend.services.paper_orders import (
    DEFAULT_ORDER_AMOUNT,
    ROUTE_LOCAL,
    _account,
    ensure_risk_limit,
    normalize_target,
    read_route,
    route_mode,
)
from backend.services.strategy import get_strategy
from backend.services.trading import _Book, _book
from backend.services.trading_settings import ensure_settings, max_invest_amount


@dataclass(frozen=True)
class RecommendedStock:
    code: str
    name: str
    market: str
    price: int
    reason: str
    quantity: int
    cost: int
    held: bool
    affordable: bool
    note: str


@dataclass
class RecommendationReport:
    target: str
    cash: int
    reserve_percent: int
    max_invest_amount: int
    invested: int
    usable: int
    free_slots: int
    per_order: int
    scanned: int
    candidates: int = 0
    errors: int = 0
    partial: bool = False
    items: list[RecommendedStock] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    cached: bool = False
    checked_at: datetime | None = None
    empty_reason: str | None = None
    empty_message: str | None = None


def _book_and_cash(db: Session, route: str, mode: str) -> tuple[_Book, int]:
    """보유 현황과 예수금. 증권사 경로는 잔고를 한 번만 조회하고, 오류가 나도 신규 주문을 멈추지 않는다(조회 전용)."""
    if route == ROUTE_LOCAL:
        return _book(db, route, mode), balance_plan.cash_for(db, route, mode)
    balance = fetch_balance(mode)
    holdings = [item for item in balance.holdings if item.quantity > 0]
    book = _Book(
        sellable={item.code: item.orderable for item in holdings},
        value={item.code: item.eval_amount or item.quantity * item.last_price for item in holdings},
    )
    return book, max(balance.cash, 0)


def _empty_status(
    *,
    items: list[RecommendedStock],
    free_slots: int,
    candidates: int,
    scanned: int,
    picks: int,
    partial: bool,
    notes: list[str],
) -> tuple[str | None, str | None]:
    """추천 목록이 비었을 때 화면에 쓸 사유 코드와 한 줄 설명."""
    if items:
        return None, None
    joined = " ".join(notes)
    if free_slots < 1:
        return "no_slots", "이미 최대 보유 종목 수에 닿아 새로 살 자리가 없습니다. 최대 보유 수를 늘리거나 보유 종목을 정리해 주세요."
    if "일봉 전략에서만" in joined:
        return "wrong_timeframe", "종목 추천은 일봉 전략에서만 동작합니다. 신호·전략 화면에서 봉 단위를 일봉으로 바꿔 주세요."
    if candidates < 1 or "자동 선정 후보가 없습니다" in joined:
        return (
            "no_candidates",
            "지금 종목당 쓸 금액으로 살 수 있는 후보가 없습니다. 현금을 더 넣거나 종목당 금액을 늘리고, 필요하면 종목 마스터를 새로 받아 주세요.",
        )
    if partial and scanned > 0:
        return (
            "partial_empty",
            f"후보 일부({scanned}/{candidates or scanned}개)만 확인했고 아직 살 수 있는 신호가 없습니다. 「다시 조회」로 남은 종목부터 이어서 확인하세요.",
        )
    if scanned > 0 and picks < 1:
        return "no_signals", "확인한 후보 가운데 지금 매수 신호가 막 뜬 종목이 없습니다. 잠시 뒤 다시 조회하거나 전략 규칙을 점검해 주세요."
    if picks > 0:
        return "unaffordable", "매수 신호는 있었지만, 지금 예수금·종목당 금액으로는 살 수 있는 종목이 없었습니다."
    if scanned < 1:
        return "not_scanned", "후보를 아직 확인하지 못했습니다. 「다시 조회」를 눌러 주세요."
    return "empty", "지금 잔고로 살 수 있는 매수 신호 종목이 없습니다."


def recommend(db: Session, target: str, *, force: bool = False) -> RecommendationReport:
    target = normalize_target(target)
    account = _account(db)
    route = read_route(target)
    mode = route_mode(route)
    setting = ensure_settings(db, target)
    _row, params = get_strategy(db, target)
    risk = ensure_risk_limit(db, target)
    base_amount = (risk.order_amount if risk is not None else None) or DEFAULT_ORDER_AMOUNT
    book, cash = _book_and_cash(db, route, mode)
    invested = sum(book.value.values())
    budget = balance_plan.compute(
        cash, invested, max_invest_amount(db, target), setting.max_holdings, len(book.held_codes()), base_amount
    )
    # 종목당 예산으로 살 수 있는 종목만 후보로 두고, 최근 며칠 매수 신호까지 본다(자동매매보다 조금 넓게).
    result = auto_pick.scan(
        db,
        account.id,
        target,
        params,
        setting.pick_count or auto_pick.DEFAULT_CANDIDATES,
        force=force,
        budget=auto_pick.RECOMMEND_BUDGET_SECONDS,
        max_price=budget.per_order if budget.per_order > 0 else None,
        max_signal_age_bars=auto_pick.RECOMMEND_SIGNAL_AGE_BARS,
    )
    report = RecommendationReport(
        target=target,
        cash=budget.cash,
        reserve_percent=balance_plan.RESERVE_PERCENT,
        max_invest_amount=budget.max_invest,
        invested=invested,
        usable=budget.usable,
        free_slots=budget.free_slots,
        per_order=budget.per_order,
        scanned=result.scanned,
        candidates=result.candidates,
        errors=result.errors,
        partial=result.partial,
        notes=list(result.notes),
        cached=result.cached,
        checked_at=trading_settings.now_kst(),
    )
    if result.cached:
        report.notes.append("조금 전 확인한 결과를 다시 보여 줍니다. 최신이 필요하면 「다시 조회」를 누르세요.")
    if route == ROUTE_LOCAL:
        report.notes.append("로컬 모의 계좌의 예수금을 기준으로 계산했습니다.")
    if budget.free_slots < 1:
        report.notes.append(f"이미 최대 보유 종목 수 {setting.max_holdings}개라 새 종목을 살 자리가 없습니다.")
    held = book.held_codes()
    skipped_expensive = 0
    skipped_held = 0
    for pick in result.picks:
        quantity = budget.per_order // pick.price if pick.price > 0 else 0
        is_held = pick.code in held
        # 이미 보유 중이거나, 종목당 예산으로 1주도 못 사는 종목은 추천 목록에 넣지 않는다.
        if is_held:
            skipped_held += 1
            continue
        if quantity < 1 or budget.free_slots < 1:
            skipped_expensive += 1
            continue
        report.items.append(
            RecommendedStock(
                code=pick.code,
                name=pick.name,
                market=pick.market,
                price=pick.price,
                reason=pick.reason,
                quantity=quantity,
                cost=quantity * pick.price,
                held=False,
                affordable=True,
                note=f"{quantity:,}주, 약 {quantity * pick.price:,}원",
            )
        )
    if skipped_expensive:
        report.notes.append(
            f"종목당 쓸 금액 {budget.per_order:,}원으로 1주도 살 수 없는 종목 {skipped_expensive}개는 추천에서 뺐습니다."
        )
    if skipped_held:
        report.notes.append(f"이미 보유 중인 종목 {skipped_held}개는 추천에서 뺐습니다.")
    if not result.picks and result.scanned:
        report.notes.append("지금 매수 신호가 막 뜬 종목이 없습니다.")
    elif result.picks and not report.items and result.scanned:
        report.notes.append("매수 신호는 있었지만, 지금 예수금으로 살 수 있는 종목은 없었습니다.")
    report.empty_reason, report.empty_message = _empty_status(
        items=report.items,
        free_slots=budget.free_slots,
        candidates=result.candidates,
        scanned=result.scanned,
        picks=len(result.picks),
        partial=result.partial,
        notes=report.notes,
    )
    return report
