"""잔고로 살 수 있는 후보 종목에서 매수 규칙·손절익절을 견줘 본다. 주문은 내지 않는다."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from backend.services import auto_pick, balance_plan, recommend
from backend.services.backtest import Candidate, _candidate_params, describe, simulate_trades
from backend.services.indicators import CALCULATION_BARS
from backend.services.market_data import MarketError, list_candles
from backend.services.paper_orders import DEFAULT_ORDER_AMOUNT, ensure_risk_limit, normalize_target, read_route, route_mode
from backend.services.strategy import BUY_RULES, decisions_for_candles, get_strategy
from backend.services.trading_settings import ensure_settings, max_invest_amount

RULE_COMPARE_NOTE = (
    "종목당 쓸 금액으로 살 수 있는 시가총액 상위 후보에서, 저장된 일봉으로 규칙만 바꿔 본 가상 결과입니다. "
    "과거가 좋다고 앞으로도 좋다는 보장은 없습니다. 주문은 나가지 않습니다."
)
EXIT_COMPARE_NOTE = (
    "같은 매수·매도 규칙으로 손절·익절만 바꿔 본 가상 결과입니다. "
    "봉 종가에 손절·익절이 닿았다고 가정하며, 실제 체결·갭과는 다를 수 있습니다."
)
MAX_SYMBOLS = 12
EXIT_GRID = ((3, 8), (5, 10), (7, 15))


@dataclass(frozen=True)
class RuleScore:
    buy_rule: str
    label: str
    description: str
    symbols_scanned: int
    symbols_with_signal: int
    buy_signals: int
    closed_trades: int
    net_pnl: int
    avg_net_return_percent: float


@dataclass
class RuleCompareReport:
    target: str
    per_order: int
    symbols: list[str] = field(default_factory=list)
    rows: list[RuleScore] = field(default_factory=list)
    best_buy_rule: str | None = None
    note: str = RULE_COMPARE_NOTE


@dataclass(frozen=True)
class ExitScore:
    label: str
    stop_loss_percent: int
    take_profit_percent: int
    closed_trades: int
    net_pnl: int
    net_return_percent: float


@dataclass
class ExitCompareReport:
    symbol_code: str
    starting_cash: int
    bars: int
    rows: list[ExitScore] = field(default_factory=list)
    best_label: str | None = None
    note: str = EXIT_COMPARE_NOTE


def _affordable_codes(db: Session, target: str) -> tuple[list[str], int]:
    """추천과 같은 예산으로 살 수 있는 후보 코드와 종목당 금액."""
    target = normalize_target(target)
    book, cash = recommend._book_and_cash(db, read_route(target), route_mode(read_route(target)))
    setting = ensure_settings(db, target)
    risk = ensure_risk_limit(db, target)
    base_amount = (risk.order_amount if risk is not None else None) or DEFAULT_ORDER_AMOUNT
    budget = balance_plan.compute(
        cash,
        sum(book.value.values()),
        max_invest_amount(db, target),
        setting.max_holdings,
        len(book.held_codes()),
        base_amount,
    )
    pool = auto_pick.candidates(db, setting.pick_count or auto_pick.DEFAULT_CANDIDATES, max_price=budget.per_order or None)
    held = book.held_codes()
    codes = [row.code for row in pool if row.code not in held][:MAX_SYMBOLS]
    return codes, budget.per_order


def compare_buy_rules(db: Session, target: str = "paper") -> RuleCompareReport:
    target = normalize_target(target)
    _row, base = get_strategy(db, target)
    if not _row.enabled:
        raise MarketError("전략이 꺼져 있어 규칙 비교를 하지 않습니다.", 409)
    codes, per_order = _affordable_codes(db, target)
    report = RuleCompareReport(target=target, per_order=per_order, symbols=codes)
    if not codes:
        report.note = "지금 종목당 금액으로 살 수 있는 후보가 없어 규칙 비교를 건너뜁니다."
        return report
    starting = max(per_order, 100_000)
    totals: dict[str, dict] = {
        key: {
            "label": label,
            "description": "",
            "scanned": 0,
            "hit": 0,
            "signals": 0,
            "closed": 0,
            "net": 0,
            "returns": [],
        }
        for key, label in BUY_RULES.items()
    }
    for code in codes:
        try:
            page = list_candles(db, code, base.timeframe, limit=CALCULATION_BARS)
        except MarketError:
            continue
        if len(page.items) < 30:
            continue
        last_price = int(page.items[-1].close)
        for key in BUY_RULES:
            params = _candidate_params(base, Candidate(label=key, buy_rule=key, sell_rule=base.sell_rule))
            totals[key]["description"] = describe(params)
            decisions = decisions_for_candles(page.items, params)
            buys = sum(1 for item in decisions if item.accepted and item.side == "buy")
            result = simulate_trades(decisions, starting_cash=starting, last_price=last_price)
            bucket = totals[key]
            bucket["scanned"] += 1
            if buys:
                bucket["hit"] += 1
            bucket["signals"] += buys
            bucket["closed"] += result.closed_trades
            bucket["net"] += result.net_pnl
            bucket["returns"].append(result.net_return_percent)
    rows: list[RuleScore] = []
    for key, bucket in totals.items():
        if bucket["scanned"] < 1:
            continue
        avg = round(sum(bucket["returns"]) / len(bucket["returns"]), 2) if bucket["returns"] else 0.0
        rows.append(
            RuleScore(
                buy_rule=key,
                label=bucket["label"],
                description=bucket["description"],
                symbols_scanned=bucket["scanned"],
                symbols_with_signal=bucket["hit"],
                buy_signals=bucket["signals"],
                closed_trades=bucket["closed"],
                net_pnl=bucket["net"],
                avg_net_return_percent=avg,
            )
        )
    rows.sort(key=lambda item: (item.avg_net_return_percent, item.buy_signals), reverse=True)
    report.rows = rows
    if rows:
        report.best_buy_rule = rows[0].buy_rule
    return report


def _apply_exits(decisions, *, stop_loss_percent: int, take_profit_percent: int, starting_cash: int, last_price: int | None):
    """신호 매수 후 손절·익절 종가 터치 시 강제 매도하는 단순 시뮬."""
    from backend.services.strategy import StrategyDecision

    augmented: list[StrategyDecision] = []
    open_price = 0
    holding = False
    for decision in decisions:
        if holding and open_price > 0 and decision.price > 0:
            change = (decision.price - open_price) / open_price * 100
            if change <= -stop_loss_percent:
                augmented.append(
                    StrategyDecision(
                        timestamp=decision.timestamp,
                        side="sell",
                        price=decision.price,
                        accepted=True,
                        reason=f"손절 {stop_loss_percent}%",
                    )
                )
                holding = False
                open_price = 0
            elif change >= take_profit_percent:
                augmented.append(
                    StrategyDecision(
                        timestamp=decision.timestamp,
                        side="sell",
                        price=decision.price,
                        accepted=True,
                        reason=f"익절 {take_profit_percent}%",
                    )
                )
                holding = False
                open_price = 0
        if decision.accepted and decision.side == "buy" and not holding:
            augmented.append(decision)
            holding = True
            open_price = decision.price
        elif decision.accepted and decision.side == "sell" and holding:
            augmented.append(decision)
            holding = False
            open_price = 0
    return simulate_trades(augmented, starting_cash=starting_cash, last_price=last_price)


def compare_exits(db: Session, code: str, target: str = "paper") -> ExitCompareReport:
    target = normalize_target(target)
    _row, base = get_strategy(db, target)
    if not _row.enabled:
        raise MarketError("전략이 꺼져 있어 손절·익절 비교를 하지 않습니다.", 409)
    page = list_candles(db, code, base.timeframe, limit=CALCULATION_BARS)
    from backend.services.paper_orders import current_account

    account = current_account(db)
    if account is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    starting = min(account.cash, account.max_invest_amount)
    last_price = int(page.items[-1].close) if page.items else None
    decisions = decisions_for_candles(page.items, base)
    rows: list[ExitScore] = []
    for stop, take in EXIT_GRID:
        result = _apply_exits(
            decisions,
            stop_loss_percent=stop,
            take_profit_percent=take,
            starting_cash=starting,
            last_price=last_price,
        )
        rows.append(
            ExitScore(
                label=f"손절 {stop}% / 익절 {take}%",
                stop_loss_percent=stop,
                take_profit_percent=take,
                closed_trades=result.closed_trades,
                net_pnl=result.net_pnl,
                net_return_percent=result.net_return_percent,
            )
        )
    contenders = [item for item in rows if item.closed_trades > 0]
    best = max(contenders, key=lambda item: item.net_return_percent).label if contenders else None
    return ExitCompareReport(
        symbol_code=page.symbol_code,
        starting_cash=starting,
        bars=len(page.items),
        rows=rows,
        best_label=best,
    )
