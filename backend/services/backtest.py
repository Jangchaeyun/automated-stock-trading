"""저장된 봉과 같은 골든크로스 규칙으로 손익을 계산한다. 주문은 내지 않는다."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from backend.services.costs import costs_for
from backend.services.indicators import CALCULATION_BARS
from backend.services.market_data import MarketError, list_candles
from backend.services.strategy import (
    BUY_RULES,
    SELL_RULES,
    StrategyDecision,
    StrategyParams,
    build_strategy_params,
    decisions_for_candles,
    get_strategy,
)

BACKTEST_NOTE = (
    "모의계좌 현금과 최대 투자 금액 중 작은 금액을 배정합니다. "
    "매수는 남은 현금으로 살 수 있는 최대 수량이고, 매도는 보유 수량을 모두 팝니다. "
    "신호 봉의 종가로 체결했다고 가정합니다. 손익 숫자에는 수수료와 세금을 빼지 않았고, 예상 비용과 비용을 뺀 손익은 따로 보여 줍니다. 주문은 나가지 않습니다."
)


@dataclass(frozen=True)
class BacktestFill:
    timestamp: object
    side: str
    price: int
    quantity: int
    pnl: int | None
    reason: str


@dataclass(frozen=True)
class BacktestResult:
    symbol_code: str
    timeframe: str
    starting_cash: int
    ending_cash: int
    ending_equity: int
    last_price: int | None
    open_quantity: int
    open_price: int
    realized_pnl: int
    unrealized_pnl: int
    total_pnl: int
    return_percent: float
    closed_trades: int
    wins: int
    losses: int
    skipped_buys_holding: int
    skipped_buys_cash: int
    skipped_sells_flat: int
    note: str
    fills: list[BacktestFill]
    fees: int = 0
    taxes: int = 0
    net_pnl: int = 0
    net_return_percent: float = 0.0


def simulate_trades(
    decisions: list[StrategyDecision],
    *,
    starting_cash: int,
    last_price: int | None,
) -> BacktestResult:
    """통과한 매수·매도만 현금과 보유 수량에 반영한다."""
    if starting_cash < 0:
        raise MarketError("시작 현금은 0원 이상이어야 합니다.", 422)
    cash = starting_cash
    quantity = 0
    open_price = 0
    realized = 0
    closed = 0
    wins = 0
    losses = 0
    skipped_holding = 0
    skipped_cash = 0
    skipped_flat = 0
    fills: list[BacktestFill] = []

    for decision in decisions:
        if not decision.accepted or decision.price <= 0:
            if decision.side == "buy" and decision.accepted and decision.price <= 0:
                skipped_cash += 1
            continue
        if decision.side == "buy":
            if quantity > 0:
                skipped_holding += 1
                continue
            bought = cash // decision.price
            if bought < 1:
                skipped_cash += 1
                continue
            cash -= bought * decision.price
            quantity = bought
            open_price = decision.price
            fills.append(
                BacktestFill(
                    timestamp=decision.timestamp,
                    side="buy",
                    price=decision.price,
                    quantity=bought,
                    pnl=None,
                    reason=decision.reason,
                )
            )
            continue
        if quantity < 1:
            skipped_flat += 1
            continue
        pnl = (decision.price - open_price) * quantity
        cash += decision.price * quantity
        realized += pnl
        closed += 1
        if pnl > 0:
            wins += 1
        elif pnl < 0:
            losses += 1
        fills.append(
            BacktestFill(
                timestamp=decision.timestamp,
                side="sell",
                price=decision.price,
                quantity=quantity,
                pnl=pnl,
                reason=decision.reason,
            )
        )
        quantity = 0
        open_price = 0

    mark = last_price if last_price is not None and quantity > 0 else 0
    unrealized = (mark - open_price) * quantity if quantity > 0 and last_price is not None else 0
    ending_equity = cash + (quantity * last_price if last_price is not None else 0)
    total = ending_equity - starting_cash
    fees = 0
    taxes = 0
    for fill in fills:
        fee, tax = costs_for(fill.side, fill.price, fill.quantity)
        fees += fee
        taxes += tax
    net = total - fees - taxes
    return BacktestResult(
        symbol_code="",
        timeframe="",
        starting_cash=starting_cash,
        ending_cash=cash,
        ending_equity=ending_equity,
        last_price=last_price,
        open_quantity=quantity,
        open_price=open_price,
        realized_pnl=realized,
        unrealized_pnl=unrealized,
        total_pnl=total,
        return_percent=_return_percent(total, starting_cash),
        closed_trades=closed,
        wins=wins,
        losses=losses,
        skipped_buys_holding=skipped_holding,
        skipped_buys_cash=skipped_cash,
        skipped_sells_flat=skipped_flat,
        note=BACKTEST_NOTE,
        fills=fills,
        fees=fees,
        taxes=taxes,
        net_pnl=net,
        net_return_percent=_return_percent(net, starting_cash),
    )


def run_backtest(db: Session, code: str) -> BacktestResult:
    row, params = get_strategy(db)
    if not row.enabled:
        raise MarketError("전략이 꺼져 있어 백테스트를 하지 않습니다.", 409)
    page = list_candles(db, code, params.timeframe, limit=CALCULATION_BARS)
    from backend.services.paper_orders import current_account

    account = current_account(db)
    if account is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    starting_cash = min(account.cash, account.max_invest_amount)
    decisions = decisions_for_candles(page.items, params)
    last_price = int(page.items[-1].close) if page.items else None
    result = simulate_trades(decisions, starting_cash=starting_cash, last_price=last_price)
    return BacktestResult(
        symbol_code=page.symbol_code,
        timeframe=page.timeframe,
        starting_cash=result.starting_cash,
        ending_cash=result.ending_cash,
        ending_equity=result.ending_equity,
        last_price=result.last_price,
        open_quantity=result.open_quantity,
        open_price=result.open_price,
        realized_pnl=result.realized_pnl,
        unrealized_pnl=result.unrealized_pnl,
        total_pnl=result.total_pnl,
        return_percent=result.return_percent,
        closed_trades=result.closed_trades,
        wins=result.wins,
        losses=result.losses,
        skipped_buys_holding=result.skipped_buys_holding,
        skipped_buys_cash=result.skipped_buys_cash,
        skipped_sells_flat=result.skipped_sells_flat,
        note=result.note,
        fills=result.fills,
        fees=result.fees,
        taxes=result.taxes,
        net_pnl=result.net_pnl,
        net_return_percent=result.net_return_percent,
    )


def _return_percent(total: int, starting_cash: int) -> float:
    if starting_cash == 0:
        return 0.0
    return round(total / starting_cash * 100, 2)


MAX_CANDIDATES = 6
BUY_AND_HOLD_LABEL = "그냥 사서 보유"
COMPARE_NOTE = (
    "같은 종목·같은 기간(저장된 봉 전체)에 설정만 바꿔 돌려 본 결과입니다. 비용을 뺀 수익률로 견줍니다. "
    "과거 결과가 좋았다고 앞으로도 좋다는 보장은 없습니다. 주문은 나가지 않습니다."
)


@dataclass(frozen=True)
class Candidate:
    label: str
    buy_rule: str | None = None
    sell_rule: str | None = None
    ma_short: int | None = None
    ma_long: int | None = None


@dataclass(frozen=True)
class CompareRow:
    label: str
    description: str
    closed_trades: int
    wins: int
    losses: int
    total_pnl: int
    fees: int
    taxes: int
    net_pnl: int
    return_percent: float
    net_return_percent: float
    open_quantity: int
    baseline: bool = False
    buy_rule: str | None = None
    sell_rule: str | None = None
    ma_short: int | None = None
    ma_long: int | None = None


@dataclass(frozen=True)
class CompareResult:
    symbol_code: str
    timeframe: str
    starting_cash: int
    bars: int
    rows: list[CompareRow]
    best_label: str | None
    note: str


def default_candidates(params: StrategyParams) -> list[Candidate]:
    """이동평균 기간을 바꿔 보는 기본 후보. 현재 설정이 가장 먼저 온다."""
    presets = [(3, 10), (5, 20), (10, 30), (20, 60)]
    items = [Candidate(label="현재 설정")]
    for short, long in presets:
        if (short, long) == (params.ma_short, params.ma_long) and params.buy_rule == "ma_cross":
            continue
        items.append(Candidate(label=f"이평 {short}/{long}", buy_rule="ma_cross", sell_rule="ma_cross", ma_short=short, ma_long=long))
    return items


def default_buy_rule_candidates(params: StrategyParams) -> list[Candidate]:
    """매수 규칙만 바꿔 보는 후보. 매도 규칙은 현재 설정을 유지한다."""
    items = [Candidate(label="현재 설정")]
    for key, label in BUY_RULES.items():
        if key == params.buy_rule:
            continue
        items.append(Candidate(label=label, buy_rule=key, sell_rule=params.sell_rule))
    return items[:MAX_CANDIDATES]


def describe(params: StrategyParams) -> str:
    buy = BUY_RULES.get(params.buy_rule, params.buy_rule)
    sell = SELL_RULES.get(params.sell_rule, params.sell_rule)
    parts = [f"매수: {buy}", f"매도: {sell}"]
    if "ma_cross" in (params.buy_rule, params.sell_rule):
        parts.append(f"이동평균 {params.ma_short}/{params.ma_long}")
    return " · ".join(parts)


def _candidate_params(base: StrategyParams, item: Candidate) -> StrategyParams:
    values = dict(base.__dict__)
    values["auto_select"] = False  # 후보 설정 자체는 고정된 값으로 시험한다
    for key in ("buy_rule", "sell_rule", "ma_short", "ma_long"):
        override = getattr(item, key)
        if override is not None:
            values[key] = override
    return build_strategy_params(**values)


def compare_backtests(db: Session, code: str, candidates: list[Candidate] | None = None) -> CompareResult:
    row, base = get_strategy(db)
    if not row.enabled:
        raise MarketError("전략이 꺼져 있어 백테스트를 하지 않습니다.", 409)
    items = candidates or default_candidates(base)
    if len(items) > MAX_CANDIDATES:
        raise MarketError(f"비교할 설정은 최대 {MAX_CANDIDATES}개입니다.", 422)
    if len({item.label.strip() for item in items}) != len(items) or any(not item.label.strip() for item in items):
        raise MarketError("비교할 설정마다 서로 다른 이름이 필요합니다.", 422)
    page = list_candles(db, code, base.timeframe, limit=CALCULATION_BARS)
    from backend.services.paper_orders import current_account

    account = current_account(db)
    if account is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    starting_cash = min(account.cash, account.max_invest_amount)
    last_price = int(page.items[-1].close) if page.items else None
    rows: list[CompareRow] = []
    for item in items:
        params = _candidate_params(base, item)
        decisions = decisions_for_candles(page.items, params)
        result = simulate_trades(decisions, starting_cash=starting_cash, last_price=last_price)
        rows.append(
            CompareRow(
                label=item.label.strip(),
                description=describe(params),
                closed_trades=result.closed_trades,
                wins=result.wins,
                losses=result.losses,
                total_pnl=result.total_pnl,
                fees=result.fees,
                taxes=result.taxes,
                net_pnl=result.net_pnl,
                return_percent=result.return_percent,
                net_return_percent=result.net_return_percent,
                open_quantity=result.open_quantity,
                buy_rule=params.buy_rule,
                sell_rule=params.sell_rule,
                ma_short=params.ma_short,
                ma_long=params.ma_long,
            )
        )
    rows.append(_buy_and_hold(page.items, starting_cash, last_price))
    contenders = [item for item in rows if not item.baseline and item.closed_trades > 0]
    best = max(contenders, key=lambda item: item.net_return_percent).label if contenders else None
    return CompareResult(
        symbol_code=page.symbol_code,
        timeframe=page.timeframe,
        starting_cash=starting_cash,
        bars=len(page.items),
        rows=rows,
        best_label=best,
        note=COMPARE_NOTE,
    )


def _buy_and_hold(candles: list, starting_cash: int, last_price: int | None) -> CompareRow:
    """첫 봉 종가에 살 수 있는 만큼 사서 끝까지 들고 있었다면. 전략이 이 기준보다 나은지 보기 위한 비교 대상."""
    description = "첫 봉 종가에 한 번 사서 계속 보유(전략 없음)"
    if not candles or last_price is None:
        return CompareRow(BUY_AND_HOLD_LABEL, description, 0, 0, 0, 0, 0, 0, 0, 0.0, 0.0, 0, baseline=True)
    first = int(candles[0].close)
    quantity = starting_cash // first if first > 0 else 0
    total = quantity * (last_price - first)
    fee, _ = costs_for("buy", first, quantity)
    net = total - fee
    return CompareRow(
        label=BUY_AND_HOLD_LABEL,
        description=description,
        closed_trades=0,
        wins=0,
        losses=0,
        total_pnl=total,
        fees=fee,
        taxes=0,
        net_pnl=net,
        return_percent=_return_percent(total, starting_cash),
        net_return_percent=_return_percent(net, starting_cash),
        open_quantity=quantity,
        baseline=True,
    )
