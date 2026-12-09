"""계좌 연결 상태, 잔고·보유 종목, 증권사 거래 내역. 주문은 내지 않는다."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.account_overview import account_overview
from backend.services.account_status import account_status
from backend.services.kis_account import broker_transactions
from backend.services.market_data import KST, MarketError, kst_today
from backend.services.paper_orders import normalize_target

router = APIRouter(tags=["account"])


class AccountStatusResponse(BaseModel):
    target: str
    provider: str
    route: str
    configured: bool
    account: str | None
    enabled: bool
    approved: bool
    token_valid: bool
    token_expires_at: datetime | None
    checked: bool
    connected: bool | None
    message: str
    checked_at: datetime


class TransactionItem(BaseModel):
    order_no: str
    original_order_no: str
    order_day: date
    order_time: str
    code: str
    name: str
    side: str
    order_kind: str
    order_price: int
    ordered: int
    filled: int
    filled_amount: int
    avg_price: int
    remaining: int | None
    rejected: int
    cancelled: bool


class TransactionsResponse(BaseModel):
    mode: str
    start: date
    end: date
    items: list[TransactionItem]
    fetched_at: datetime


class HoldingResponse(BaseModel):
    code: str
    name: str
    quantity: int
    orderable: int
    avg_price: int
    last_price: int
    purchase_amount: int
    eval_amount: int
    pnl: int
    pnl_rate: float
    change_rate: float
    weight: float
    today_buy_qty: int
    today_sell_qty: int


class BalanceOverviewResponse(BaseModel):
    target: str
    mode: str
    account: str
    fetched_at: datetime
    total_asset: int
    net_asset: int
    deposit: int
    next_day_cash: int
    settlement_cash: int
    orderable_cash: int | None
    purchase_amount: int
    eval_amount: int
    eval_pnl: int
    eval_return_rate: float
    realized_pnl: int | None
    realized_rate: float | None
    realized_source: str
    realized_start: date
    realized_end: date
    previous_total: int
    asset_change: int
    asset_change_rate: float
    today_buy_amount: int
    today_sell_amount: int
    today_cost: int
    today_buy_names: list[str] = []
    today_sell_names: list[str] = []
    holding_count: int
    holdings: list[HoldingResponse]
    notes: list[str]


class HoldingsResponse(BaseModel):
    target: str
    mode: str
    fetched_at: datetime
    items: list[HoldingResponse]


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _overview(db: Session, target: str, realized_days: int, summary: bool = True) -> BalanceOverviewResponse:
    try:
        result = account_overview(db, target, realized_days=realized_days, summary=summary)
    except MarketError as error:
        raise _http(error) from error
    data = dict(result.__dict__)
    data["holdings"] = [HoldingResponse(**item.__dict__) for item in result.holdings]
    return BalanceOverviewResponse(**data)


@router.get("/account/balance", response_model=BalanceOverviewResponse)
def get_balance(target: str = "paper", realized_days: int = 30, db: Session = Depends(get_db)) -> BalanceOverviewResponse:
    return _overview(db, target, realized_days)


@router.get("/account/holdings", response_model=HoldingsResponse)
def get_holdings(target: str = "paper", db: Session = Depends(get_db)) -> HoldingsResponse:
    overview = _overview(db, target, 1, summary=False)
    return HoldingsResponse(target=overview.target, mode=overview.mode, fetched_at=overview.fetched_at, items=overview.holdings)


@router.get("/account/status", response_model=AccountStatusResponse)
def get_account_status(target: str = "paper", check: bool = False, db: Session = Depends(get_db)) -> AccountStatusResponse:
    try:
        return AccountStatusResponse(**account_status(db, target, check=check).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.get("/account/transactions", response_model=TransactionsResponse)
def get_transactions(
    target: str = "paper",
    start: date | None = None,
    end: date | None = None,
    db: Session = Depends(get_db),
) -> TransactionsResponse:
    last = end or kst_today()
    first = start or last - timedelta(days=7)
    try:
        mode, rows = broker_transactions(db, normalize_target(target), first, last)
    except MarketError as error:
        raise _http(error) from error
    return TransactionsResponse(
        mode=mode,
        start=first,
        end=last,
        items=[
            TransactionItem(**{name: getattr(row, name) for name in TransactionItem.model_fields})
            for row in sorted(rows, key=lambda item: (item.order_day, item.order_time), reverse=True)
        ],
        fetched_at=datetime.now(KST),
    )
