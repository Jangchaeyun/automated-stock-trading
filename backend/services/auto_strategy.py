"""자동 선택: 종목마다 저장된 봉으로 후보 설정을 시험해, 과거 성적이 가장 좋은 설정을 고른다.

과거 결과일 뿐이라 앞으로의 수익을 보장하지 않는다. 이 모듈은 주문을 내지 않는다."""

from __future__ import annotations

from dataclasses import replace

from backend.services.backtest import _candidate_params, default_candidates, simulate_trades
from backend.services.strategy import StrategyParams, decisions_for_candles

# 거래가 너무 적으면 우연일 수 있어서, 이만큼 이상 청산된 설정만 후보로 인정한다.
MIN_CLOSED_TRADES = 2
# 설정끼리 견주려고 같은 시작 현금으로 시험한다.
SELECTION_CASH = 1_000_000


def pick_params(base: StrategyParams, candles: list) -> tuple[StrategyParams, str]:
    """(고른 설정, 설명). 고른 설정은 자동 선택이 꺼진 상태라 다시 고르는 일이 없다."""
    manual = replace(base, auto_select=False)
    if len(candles) < 2:
        return manual, "봉이 부족해 현재 설정을 씁니다"
    last_price = int(candles[-1].close)
    best: tuple[float, StrategyParams, str] | None = None
    for item in default_candidates(manual):
        params = _candidate_params(manual, item)
        result = simulate_trades(
            decisions_for_candles(candles, params), starting_cash=SELECTION_CASH, last_price=last_price
        )
        if result.closed_trades < MIN_CLOSED_TRADES:
            continue
        if best is None or result.net_return_percent > best[0]:
            best = (result.net_return_percent, params, item.label)
    if best is None or best[0] <= 0:
        return manual, "과거 성적이 괜찮은 설정이 없어 현재 설정을 씁니다"
    score, params, label = best
    return params, f"{label} (과거 순수익률 {score:.1f}%)"
