"""내 잔고 기준 종목 추천. 주문은 내지 않고, 지금 매수 신호가 뜬 시가총액 상위 종목을 내 돈으로 몇 주 살 수 있는지 보여 준다."""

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


def _book_and_cash(db: Session, route: str, mode: str) -> tuple[_Book, int]:
    """보유 현황과 주문 가능 현금. 증권사 경로는 잔고를 한 번만 조회하고, 오류가 나도 신규 주문을 멈추지 않는다(조회 전용)."""
    if route == ROUTE_LOCAL:
        return _book(db, route, mode), balance_plan.cash_for(db, route, mode)
    balance = fetch_balance(mode)
    holdings = [item for item in balance.holdings if item.quantity > 0]
    book = _Book(
        sellable={item.code: item.orderable for item in holdings},
        value={item.code: item.eval_amount or item.quantity * item.last_price for item in holdings},
    )
    return book, max(balance.cash, 0)


def recommend(db: Session, target: str, *, force: bool = False) -> RecommendationReport:
    target = normalize_target(target)
    account = _account(db)
    route = read_route(target)
    mode = route_mode(route)
    setting = ensure_settings(db, target)
    _row, params = get_strategy(db)
    risk = ensure_risk_limit(db, target)
    base_amount = (risk.order_amount if risk is not None else None) or DEFAULT_ORDER_AMOUNT
    book, cash = _book_and_cash(db, route, mode)
    invested = sum(book.value.values())
    budget = balance_plan.compute(
        cash, invested, max_invest_amount(db, target), setting.max_holdings, len(book.held_codes()), base_amount
    )
    result = auto_pick.scan(
        db,
        account.id,
        target,
        params,
        setting.pick_count or auto_pick.DEFAULT_CANDIDATES,
        force=force,
        budget=auto_pick.RECOMMEND_BUDGET_SECONDS,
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
        notes=[] if result.cached else list(result.notes),
        cached=result.cached,
        checked_at=trading_settings.now_kst(),
    )
    if route == ROUTE_LOCAL:
        report.notes.append("로컬 모의 계좌의 현금을 기준으로 계산했습니다.")
    if budget.free_slots < 1:
        report.notes.append(f"이미 최대 보유 종목 수 {setting.max_holdings}개라 새 종목을 살 자리가 없습니다.")
    held = book.held_codes()
    for pick in result.picks:
        quantity = budget.per_order // pick.price if pick.price > 0 else 0
        is_held = pick.code in held
        affordable = quantity >= 1 and budget.free_slots >= 1 and not is_held
        if is_held:
            note = "이미 보유 중입니다."
        elif budget.free_slots < 1:
            note = "새로 살 자리가 없습니다."
        elif quantity < 1:
            note = f"종목당 쓸 금액 {budget.per_order:,}원으로 1주도 살 수 없습니다."
        else:
            note = f"{quantity:,}주, 약 {quantity * pick.price:,}원"
        report.items.append(
            RecommendedStock(
                code=pick.code,
                name=pick.name,
                market=pick.market,
                price=pick.price,
                reason=pick.reason,
                quantity=quantity if affordable else 0,
                cost=quantity * pick.price if affordable else 0,
                held=is_held,
                affordable=affordable,
                note=note,
            )
        )
    report.items.sort(key=lambda item: not item.affordable)
    if not result.picks and result.scanned:
        report.notes.append("지금 매수 신호가 막 뜬 종목이 없습니다.")
    return report
