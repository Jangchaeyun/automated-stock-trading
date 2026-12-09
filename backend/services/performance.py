"""저장된 모의 체결로 실현·평가 손익과 기간·전략 통계를 만든다. 주문은 내지 않는다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Fill, Order, StockMaster, Symbol
from backend.services.costs import COST_NOTE, costs_for
from backend.services.kis_market import fetch_balance
from backend.services.market_data import KST, MarketError, from_storage_utc
from backend.services.paper_orders import ROUTE_LOCAL, TARGET_PAPER, _account, broker_route, list_positions, route_mode

MANUAL_STRATEGY = "직접 주문"
FILLED_STATUSES = ("filled", "partial")
KIS_PERFORMANCE_NOTE = (
    "KIS 주문 중 체결 확인으로 맞춘 체결만 셉니다. 실현 손익은 이 앱이 낸 주문의 평균 매입가로 계산하므로, "
    "앱 밖에서 산 수량을 팔면 그 수량은 손익에서 빠져 증권사 손익과 다를 수 있습니다. 현금은 KIS 예수금, 평가 손익은 KIS 잔고 값입니다. "
    "실현 손익에는 수수료와 세금을 빼지 않았고, 예상 비용은 따로 보여 줍니다."
)
HISTORY_LIMIT = 200
PERFORMANCE_NOTE = (
    "실현 손익은 매도 시점의 평균 매입가와 체결가 차이입니다. "
    "평가 손익은 보유 수량에 저장된 마지막 종가를 적용한 값입니다. "
    "전략별 실현 손익은 그 전략이 낸 매도에만 넣습니다. "
    "실현 손익에는 수수료와 세금을 빼지 않았고(예상 비용은 따로 보여 줍니다), 증권사 잔고와는 별개입니다."
)


@dataclass(frozen=True)
class TradeRecord:
    id: int
    symbol_code: str
    symbol_name: str
    side: str
    quantity: int
    price: int
    realized_pnl: int | None
    strategy_name: str
    filled_at: datetime
    message: str
    fee: int = 0
    tax: int = 0


@dataclass(frozen=True)
class PeriodStat:
    period: str
    buy_count: int
    sell_count: int
    buy_amount: int
    sell_amount: int
    realized_pnl: int


@dataclass(frozen=True)
class StrategyStat:
    name: str
    buy_count: int
    sell_count: int
    realized_pnl: int
    wins: int
    losses: int


@dataclass(frozen=True)
class PerformanceReport:
    cash: int
    equity: int
    realized_pnl: int
    unrealized_pnl: int
    total_pnl: int
    return_percent: float
    closed_trades: int
    wins: int
    losses: int
    trade_count: int
    note: str
    strategies: list[StrategyStat]
    months: list[PeriodStat]
    days: list[PeriodStat]
    trades: list[TradeRecord]
    estimated_fees: int = 0
    estimated_taxes: int = 0
    net_realized_pnl: int = 0
    cost_note: str = COST_NOTE


def realized_between(db: Session, target: str, start: date, end: date) -> int:
    """성과 화면과 같은 평균단가 방식으로, 한국 날짜 start~end에 체결된 매도의 실현손익만 더한다."""
    account = _account(db)
    route = broker_route(target)
    if route == ROUTE_LOCAL:
        scope = Order.broker_order_id.is_(None)
    else:
        scope = Order.broker_order_id.is_not(None) & (Order.mode == route_mode(route))
    rows = db.execute(
        select(Fill, Order)
        .join(Order, Fill.order_id == Order.id)
        .where(Order.account_id == account.id, Order.status.in_(FILLED_STATUSES), scope)
        .order_by(Fill.filled_at, Fill.id)
    ).all()
    books: dict[str, tuple[int, int]] = {}
    realized = 0
    for fill, order in rows:
        quantity = int(fill.quantity)
        price = int(fill.price)
        held, average = books.get(order.symbol_code, (0, 0))
        if order.side == "sell":
            day = from_storage_utc(fill.filled_at).astimezone(KST).date()
            if start <= day <= end:
                realized += (price - average) * min(quantity, held)
            held = max(held - quantity, 0)
            average = average if held else 0
        else:
            total_cost = average * held + price * quantity
            held += quantity
            average = total_cost // held if held else 0
        books[order.symbol_code] = (held, average)
    return realized


def build_performance(
    db: Session,
    target: str = TARGET_PAPER,
    *,
    history_limit: int | None = HISTORY_LIMIT,
    with_balance: bool = True,
) -> PerformanceReport:
    account = _account(db)
    route = broker_route(target)
    names = {row.code: row.name for row in db.scalars(select(Symbol)).all() if row.name}
    strategy_names = _strategy_names(db)
    if route == ROUTE_LOCAL:
        scope = Order.broker_order_id.is_(None)
    else:
        scope = Order.broker_order_id.is_not(None) & (Order.mode == route_mode(route))
    rows = db.execute(
        select(Fill, Order)
        .join(Order, Fill.order_id == Order.id)
        .where(Order.account_id == account.id, Order.status.in_(FILLED_STATUSES), scope)
        .order_by(Fill.filled_at, Fill.id)
    ).all()
    # 관심종목에서 빠져도 과거 체결 이름이 남도록 종목 마스터를 보조로 본다.
    missing = [code for code in {order.symbol_code for _, order in rows} if code not in names]
    if missing:
        names.update(
            {
                row.code: row.name
                for row in db.scalars(select(StockMaster).where(StockMaster.code.in_(missing))).all()
                if row.name
            }
        )

    books: dict[str, tuple[int, int]] = {}
    strategies: dict[str, list[int]] = {}
    days: dict[str, list[int]] = {}
    months: dict[str, list[int]] = {}
    trades: list[TradeRecord] = []
    realized = 0
    wins = 0
    losses = 0
    total_fees = 0
    total_taxes = 0

    for fill, order in rows:
        quantity = int(fill.quantity)
        price = int(fill.price)
        held, average = books.get(order.symbol_code, (0, 0))
        pnl: int | None = None
        fee, tax = costs_for(order.side, price, quantity)
        total_fees += fee
        total_taxes += tax
        if order.side == "sell":
            pnl = (price - average) * min(quantity, held)
            held -= quantity
            if held <= 0:
                held = 0
                average = 0
            realized += pnl
            if pnl > 0:
                wins += 1
            elif pnl < 0:
                losses += 1
        else:
            total_cost = average * held + price * quantity
            held += quantity
            average = total_cost // held if held else 0
        books[order.symbol_code] = (held, average)

        strategy_name = strategy_names.get(order.strategy_id, MANUAL_STRATEGY)
        _add_strategy(strategies, strategy_name, order.side, pnl)
        filled_at = from_storage_utc(fill.filled_at)
        local = filled_at.astimezone(KST)
        _add_period(days, local.strftime("%Y-%m-%d"), order.side, quantity, price, pnl)
        _add_period(months, local.strftime("%Y-%m"), order.side, quantity, price, pnl)
        trades.append(
            TradeRecord(
                id=fill.id,
                symbol_code=order.symbol_code,
                symbol_name=names.get(order.symbol_code, order.symbol_code),
                side=order.side,
                quantity=quantity,
                price=price,
                realized_pnl=pnl,
                strategy_name=strategy_name,
                filled_at=filled_at,
                message=order.message,
                fee=fee,
                tax=tax,
            )
        )

    note = PERFORMANCE_NOTE
    if route == ROUTE_LOCAL:
        positions = list_positions(db)
        unrealized = sum(item.unrealized_pnl or 0 for item in positions)
        cash = account.cash
        equity = cash + sum((item.last_price or 0) * item.quantity for item in positions)
    elif not with_balance:
        cash = equity = unrealized = 0
    else:
        try:
            balance = fetch_balance(route_mode(route))
        except MarketError as error:
            cash = equity = unrealized = 0
            note = f"{KIS_PERFORMANCE_NOTE} {error.message} 현금·평가금액·평가 손익은 0으로 표시합니다."
        else:
            cash = balance.cash
            equity = balance.total_value
            unrealized = balance.pnl
            note = KIS_PERFORMANCE_NOTE
    total = realized + unrealized
    basis = equity - total
    return PerformanceReport(
        cash=cash,
        equity=equity,
        realized_pnl=realized,
        unrealized_pnl=unrealized,
        total_pnl=total,
        return_percent=round(total / basis * 100, 2) if basis > 0 else 0.0,
        closed_trades=sum(1 for item in trades if item.side == "sell"),
        wins=wins,
        losses=losses,
        trade_count=len(trades),
        note=note,
        strategies=_strategy_rows(strategies),
        months=_period_rows(months),
        days=_period_rows(days),
        trades=list(reversed(trades))[:history_limit] if history_limit is not None else list(reversed(trades)),
        estimated_fees=total_fees,
        estimated_taxes=total_taxes,
        net_realized_pnl=realized - total_fees - total_taxes,
    )


def _strategy_names(db: Session) -> dict[int, str]:
    from backend.models.tables import StrategyConfig
    from backend.services.current_user import current_account_id
    from backend.services.strategy import STRATEGY_NAME

    account_id = current_account_id(db)
    names: dict[int, str] = {}
    for row in db.scalars(select(StrategyConfig).where(StrategyConfig.account_id == account_id)).all():
        # 저장명은 "골든크로스:paper" 형태. 성과 화면에는 공통 전략 이름으로 보여 준다.
        label = STRATEGY_NAME if row.name.startswith(f"{STRATEGY_NAME}:") else row.name
        names[row.id] = label
    return names


def _add_strategy(bucket: dict[str, list[int]], name: str, side: str, pnl: int | None) -> None:
    stats = bucket.setdefault(name, [0, 0, 0, 0, 0])
    if side == "buy":
        stats[0] += 1
        return
    stats[1] += 1
    stats[2] += pnl or 0
    if pnl is not None and pnl > 0:
        stats[3] += 1
    elif pnl is not None and pnl < 0:
        stats[4] += 1


def _add_period(
    bucket: dict[str, list[int]],
    period: str,
    side: str,
    quantity: int,
    price: int,
    pnl: int | None,
) -> None:
    stats = bucket.setdefault(period, [0, 0, 0, 0, 0])
    amount = price * quantity
    if side == "buy":
        stats[0] += 1
        stats[2] += amount
        return
    stats[1] += 1
    stats[3] += amount
    stats[4] += pnl or 0


def _strategy_rows(bucket: dict[str, list[int]]) -> list[StrategyStat]:
    names = sorted(bucket, key=lambda name: (name == MANUAL_STRATEGY, name))
    return [
        StrategyStat(
            name=name,
            buy_count=bucket[name][0],
            sell_count=bucket[name][1],
            realized_pnl=bucket[name][2],
            wins=bucket[name][3],
            losses=bucket[name][4],
        )
        for name in names
    ]


def _period_rows(bucket: dict[str, list[int]]) -> list[PeriodStat]:
    return [
        PeriodStat(
            period=period,
            buy_count=bucket[period][0],
            sell_count=bucket[period][1],
            buy_amount=bucket[period][2],
            sell_amount=bucket[period][3],
            realized_pnl=bucket[period][4],
        )
        for period in sorted(bucket, reverse=True)
    ]

