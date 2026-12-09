"""골든크로스 백테스트. 저장된 봉으로 손익만 계산하고 주문은 내지 않는다."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.backtest import (
    Candidate,
    compare_backtests,
    default_buy_rule_candidates,
    default_candidates,
    run_backtest,
)
from backend.services.market_data import MarketError
from backend.services.strategy import get_strategy

router = APIRouter(tags=["backtest"])


class FillResponse(BaseModel):
    timestamp: datetime
    side: str
    price: int
    quantity: int
    pnl: int | None
    reason: str


class BacktestResponse(BaseModel):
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
    fills: list[FillResponse]
    fees: int = 0
    taxes: int = 0
    net_pnl: int = 0
    net_return_percent: float = 0.0


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


@router.post("/symbols/{code}/backtest", response_model=BacktestResponse)
def post_backtest(code: str, db: Session = Depends(get_db)) -> BacktestResponse:
    try:
        result = run_backtest(db, code)
    except MarketError as error:
        raise _http(error) from error
    return BacktestResponse(
        symbol_code=result.symbol_code,
        timeframe=result.timeframe,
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
        fees=result.fees,
        taxes=result.taxes,
        net_pnl=result.net_pnl,
        net_return_percent=result.net_return_percent,
        fills=[
            FillResponse(
                timestamp=item.timestamp,
                side=item.side,
                price=item.price,
                quantity=item.quantity,
                pnl=item.pnl,
                reason=item.reason,
            )
            for item in result.fills
        ],
    )


class CandidateBody(BaseModel):
    label: str = Field(min_length=1, max_length=30)
    buy_rule: str | None = None
    sell_rule: str | None = None
    ma_short: int | None = Field(default=None, ge=1, le=500)
    ma_long: int | None = Field(default=None, ge=1, le=500)


class CompareBody(BaseModel):
    candidates: list[CandidateBody] = Field(default_factory=list, max_length=6)


class CompareRowResponse(BaseModel):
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
    baseline: bool
    buy_rule: str | None = None
    sell_rule: str | None = None
    ma_short: int | None = None
    ma_long: int | None = None


class CompareResponse(BaseModel):
    symbol_code: str
    timeframe: str
    starting_cash: int
    bars: int
    best_label: str | None
    note: str
    rows: list[CompareRowResponse]


class CompareBodyExt(CompareBody):
    mode: str | None = None  # "ma" | "buy_rules" — candidates가 비었을 때 기본 후보 종류


@router.post("/symbols/{code}/backtest/compare", response_model=CompareResponse)
def post_backtest_compare(code: str, body: CompareBodyExt | None = None, db: Session = Depends(get_db)) -> CompareResponse:
    """설정 몇 가지(비우면 이동평균 또는 매수 규칙 기본 후보)를 같은 봉으로 돌려 비용 뺀 수익률을 견준다."""
    items = [Candidate(**item.model_dump()) for item in body.candidates] if body and body.candidates else []
    if not items:
        _row, params = get_strategy(db)
        mode = (body.mode if body else None) or "ma"
        items = default_buy_rule_candidates(params) if mode == "buy_rules" else default_candidates(params)
    try:
        result = compare_backtests(db, code, items)
    except MarketError as error:
        raise _http(error) from error
    return CompareResponse(
        symbol_code=result.symbol_code,
        timeframe=result.timeframe,
        starting_cash=result.starting_cash,
        bars=result.bars,
        best_label=result.best_label,
        note=result.note,
        rows=[CompareRowResponse(**item.__dict__) for item in result.rows],
    )
