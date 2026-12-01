"""거래 내역과 손익 통계. 저장된 체결만 읽고 주문은 내지 않는다."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.market_data import MarketError
from backend.services.paper_orders import normalize_target
from backend.services.performance import PerformanceReport, build_performance
from backend.services.trade_export import build_trades_csv

router = APIRouter(tags=["performance"])


class TradeResponse(BaseModel):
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


class PeriodResponse(BaseModel):
    period: str
    buy_count: int
    sell_count: int
    buy_amount: int
    sell_amount: int
    realized_pnl: int


class StrategyResponse(BaseModel):
    name: str
    buy_count: int
    sell_count: int
    realized_pnl: int
    wins: int
    losses: int


class PerformanceResponse(BaseModel):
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
    strategies: list[StrategyResponse]
    months: list[PeriodResponse]
    days: list[PeriodResponse]
    trades: list[TradeResponse]
    estimated_fees: int = 0
    estimated_taxes: int = 0
    net_realized_pnl: int = 0
    cost_note: str = ""


def _response(report: PerformanceReport) -> PerformanceResponse:
    return PerformanceResponse(
        cash=report.cash,
        equity=report.equity,
        realized_pnl=report.realized_pnl,
        unrealized_pnl=report.unrealized_pnl,
        total_pnl=report.total_pnl,
        return_percent=report.return_percent,
        closed_trades=report.closed_trades,
        wins=report.wins,
        losses=report.losses,
        trade_count=report.trade_count,
        note=report.note,
        strategies=[StrategyResponse(**item.__dict__) for item in report.strategies],
        months=[PeriodResponse(**item.__dict__) for item in report.months],
        days=[PeriodResponse(**item.__dict__) for item in report.days],
        trades=[TradeResponse(**item.__dict__) for item in report.trades],
        estimated_fees=report.estimated_fees,
        estimated_taxes=report.estimated_taxes,
        net_realized_pnl=report.net_realized_pnl,
        cost_note=report.cost_note,
    )


@router.get("/performance", response_model=PerformanceResponse)
def get_performance(target: str = "paper", db: Session = Depends(get_db)) -> PerformanceResponse:
    try:
        return _response(build_performance(db, normalize_target(target)))
    except MarketError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from error


@router.get("/performance/export.csv")
def export_trades(target: str = "paper", db: Session = Depends(get_db)) -> Response:
    """체결 내역 전체를 CSV 파일로 내려받는다."""
    try:
        text = build_trades_csv(db, normalize_target(target))
    except MarketError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from error
    name = "trades_live.csv" if target == "live" else "trades_paper.csv"
    return Response(
        content=text.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )
