"""KIS 시세·잔고·체결 확인과 실주문/무인 승인 API.

승인·해제·무인 ON/OFF는 모두 live_gate 서비스에 위임한다.
"""

from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.kis_account import current_balance, sync_kis_orders
from backend.services.kis_market import fetch_quote, import_daily
from backend.services.live_gate import (
    HANDS_FREE_CONFIRM_TEXT,
    LIVE_BUY_CONFIRM_TEXT,
    LIVE_CONFIRM_TEXT,
    LIVE_SELL_CONFIRM_TEXT,
    LiveStatus,
    approve_live,
    disable_hands_free,
    enable_hands_free,
    revoke_live,
)
from backend.services.market_data import KST, MarketError
from backend.services.paper_orders import _account, normalize_target

router = APIRouter(tags=["kis"])


class QuoteResponse(BaseModel):
    symbol_code: str
    price: int
    mode: str
    fetched_at: datetime


class DailyResponse(BaseModel):
    symbol_code: str
    stored: int
    first_day: date | None
    last_day: date | None
    mode: str
    note: str


class ApproveBody(BaseModel):
    confirm: str = ""
    side: str | None = None


class RevokeBody(BaseModel):
    side: str | None = None


class LiveResponse(BaseModel):
    switch_on: bool
    keys_ready: bool
    approved: bool
    approved_at: datetime | None
    expires_at: datetime | None
    confirm_text: str
    sell_approved: bool = False
    buy_approved: bool = False
    sell_approved_until: datetime | None = None
    buy_approved_until: datetime | None = None
    sell_confirm_text: str = LIVE_SELL_CONFIRM_TEXT
    buy_confirm_text: str = LIVE_BUY_CONFIRM_TEXT
    hands_free: bool = False
    hands_free_confirm_text: str = HANDS_FREE_CONFIRM_TEXT


class HandsFreeBody(BaseModel):
    confirm: str = ""


class HoldingItem(BaseModel):
    code: str
    name: str
    quantity: int
    orderable: int
    avg_price: int
    last_price: int
    eval_amount: int
    pnl: int


class BalanceResponse(BaseModel):
    mode: str
    cash: int
    stock_value: int
    total_value: int
    pnl: int
    holdings: list[HoldingItem]
    fetched_at: datetime


class BrokerOrderItem(BaseModel):
    order_no: str
    order_day: date
    order_time: str
    code: str
    name: str
    side: str
    ordered: int
    filled: int
    filled_amount: int
    avg_price: int
    remaining: int | None
    rejected: int
    cancelled: bool


class SyncResponse(BaseModel):
    mode: str
    checked: int
    filled: int
    partial: int
    closed: int
    waiting: int
    note: str
    broker_orders: list[BrokerOrderItem]


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def live_response(status: LiveStatus) -> LiveResponse:
    return LiveResponse(
        switch_on=status.switch_on,
        keys_ready=status.keys_ready,
        approved=status.approved,
        approved_at=status.approved_at,
        expires_at=status.expires_at,
        confirm_text=LIVE_CONFIRM_TEXT,
        sell_approved=status.sell.approved,
        buy_approved=status.buy.approved,
        sell_approved_until=status.sell.expires_at,
        buy_approved_until=status.buy.expires_at,
        sell_confirm_text=status.sell_confirm_text,
        buy_confirm_text=status.buy_confirm_text,
        hands_free=status.hands_free,
        hands_free_confirm_text=status.hands_free_confirm_text,
    )


@router.get("/symbols/{code}/kis-quote", response_model=QuoteResponse)
def get_kis_quote(code: str, db: Session = Depends(get_db)) -> QuoteResponse:
    try:
        return QuoteResponse(**fetch_quote(db, code).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.post("/symbols/{code}/kis-daily", response_model=DailyResponse)
def post_kis_daily(code: str, db: Session = Depends(get_db)) -> DailyResponse:
    try:
        return DailyResponse(**import_daily(db, code).__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.get("/kis/balance", response_model=BalanceResponse)
def get_kis_balance(target: str = "paper", db: Session = Depends(get_db)) -> BalanceResponse:
    try:
        mode, balance = current_balance(db, normalize_target(target))
    except MarketError as error:
        raise _http(error) from error
    return BalanceResponse(
        mode=mode,
        cash=balance.cash,
        stock_value=balance.stock_value,
        total_value=balance.total_value,
        pnl=balance.pnl,
        holdings=[HoldingItem(**item.__dict__) for item in balance.holdings],
        fetched_at=datetime.now(KST),
    )


@router.post("/kis/sync", response_model=SyncResponse)
def post_kis_sync(target: str = "paper", db: Session = Depends(get_db)) -> SyncResponse:
    try:
        result = sync_kis_orders(db, target=normalize_target(target))
    except MarketError as error:
        raise _http(error) from error
    return SyncResponse(
        mode=result.mode,
        checked=result.checked,
        filled=result.filled,
        partial=result.partial,
        closed=result.closed,
        waiting=result.waiting,
        note=result.note,
        broker_orders=[BrokerOrderItem(**item.__dict__) for item in result.broker_orders],
    )


@router.post("/live/approve", response_model=LiveResponse)
def post_live_approve(body: ApproveBody, db: Session = Depends(get_db)) -> LiveResponse:
    try:
        return live_response(approve_live(db, _account(db), body.confirm, side=body.side))
    except MarketError as error:
        raise _http(error) from error


@router.post("/live/revoke", response_model=LiveResponse)
def post_live_revoke(body: RevokeBody | None = None, db: Session = Depends(get_db)) -> LiveResponse:
    try:
        return live_response(revoke_live(db, _account(db), side=body.side if body is not None else None))
    except MarketError as error:
        raise _http(error) from error


@router.post("/live/hands-free", response_model=LiveResponse)
def post_hands_free_on(body: HandsFreeBody, db: Session = Depends(get_db)) -> LiveResponse:
    try:
        return live_response(enable_hands_free(db, _account(db), body.confirm))
    except MarketError as error:
        raise _http(error) from error


@router.post("/live/hands-free/off", response_model=LiveResponse)
def post_hands_free_off(db: Session = Depends(get_db)) -> LiveResponse:
    try:
        return live_response(disable_hands_free(db, _account(db)))
    except MarketError as error:
        raise _http(error) from error
