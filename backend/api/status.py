"""서버, 모의계좌, 안전 스위치 상태."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.kis_keys import credentials_for_account
from backend.services.live_gate import (
    HANDS_FREE_CONFIRM_TEXT,
    LIVE_BUY_CONFIRM_TEXT,
    LIVE_CONFIRM_TEXT,
    LIVE_SELL_CONFIRM_TEXT,
    sync_live_flag,
)
from backend.services.paper_orders import current_account
from backend.utils.config import APP_VERSION, get_settings

router = APIRouter(tags=["status"])
# 상태 확인용이라 로그인 없이 열어 둔다. main.py에서 로그인 검사 없이 등록한다.
public_router = APIRouter(tags=["status"])


class HealthResponse(BaseModel):
    status: str


class StatusResponse(BaseModel):
    service: str
    version: str
    database: str
    broker: str
    trading_mode: str
    live_trading_enabled: bool
    live_switch_on: bool
    live_keys_ready: bool
    live_approved_until: datetime | None
    live_confirm_text: str
    live_sell_approved: bool = False
    live_buy_approved: bool = False
    live_sell_approved_until: datetime | None = None
    live_buy_approved_until: datetime | None = None
    live_sell_confirm_text: str = LIVE_SELL_CONFIRM_TEXT
    live_buy_confirm_text: str = LIVE_BUY_CONFIRM_TEXT
    hands_free: bool = False
    hands_free_confirm_text: str = HANDS_FREE_CONFIRM_TEXT
    kis_paper_ready: bool
    auto_trading_enabled: bool
    new_orders_allowed: bool
    account_name: str
    cash: int
    max_invest_amount: int
    live_max_invest_amount: int


@public_router.get("/health", response_model=HealthResponse)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/status", response_model=StatusResponse)
def status(db: Session = Depends(get_db)) -> StatusResponse:
    settings = get_settings()
    account = current_account(db)
    if account is None:
        raise HTTPException(status_code=503, detail="계좌가 초기화되지 않았습니다.")
    live = sync_live_flag(db, account)
    broker = "kis-paper" if settings.broker == "kis" else "local-paper"
    return StatusResponse(
        service="국내 주식 자동매매",
        version=APP_VERSION,
        database="connected",
        broker=broker,
        trading_mode=settings.effective_trading_mode,
        live_trading_enabled=live.approved,
        live_switch_on=live.switch_on,
        live_keys_ready=live.keys_ready,
        live_approved_until=live.expires_at,
        live_confirm_text=LIVE_CONFIRM_TEXT,
        live_sell_approved=live.sell.approved,
        live_buy_approved=live.buy.approved,
        live_sell_approved_until=live.sell.expires_at,
        live_buy_approved_until=live.buy.expires_at,
        live_sell_confirm_text=LIVE_SELL_CONFIRM_TEXT,
        live_buy_confirm_text=LIVE_BUY_CONFIRM_TEXT,
        hands_free=live.hands_free,
        hands_free_confirm_text=HANDS_FREE_CONFIRM_TEXT,
        kis_paper_ready=credentials_for_account(db, account, "paper") is not None,
        auto_trading_enabled=account.auto_trading_enabled,
        new_orders_allowed=account.new_orders_allowed,
        account_name=account.name,
        cash=account.cash,
        max_invest_amount=account.max_invest_amount,
        live_max_invest_amount=settings.live_max_invest_amount,
    )
