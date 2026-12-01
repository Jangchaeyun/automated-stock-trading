"""실주문 문. .env 스위치, 실전 키, 화면 승인 세 가지가 모두 있어야 열린다. 승인은 그날(한국 시각)만 유효하다.

실전 자동매매는 그 위에 두 번째 확인(LIVE_AUTO_CONFIRM_TEXT)을 따로 받는다. 오늘 실주문 승인 뒤에 받은 확인만 유효하고,
실주문 승인이 해제되거나 날이 바뀌면 함께 꺼진다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Account, Approval
from backend.services.kis_keys import credentials_for_account
from backend.services.market_data import KST, MarketError, from_storage_utc
from backend.utils.config import get_settings

LIVE_ACTION = "live_trading"
LIVE_CONFIRM_TEXT = "실주문을 승인합니다"
LIVE_AUTO_ACTION = "live_auto"
LIVE_AUTO_CONFIRM_TEXT = "실전 자동매매를 시작합니다"


@dataclass(frozen=True)
class LiveStatus:
    switch_on: bool
    keys_ready: bool
    approved: bool
    approved_at: datetime | None
    expires_at: datetime | None


def live_status(db: Session, account: Account) -> LiveStatus:
    settings = get_settings()
    switch_on = settings.effective_trading_mode == "live"
    keys_ready = credentials_for_account(db, account, "live") is not None
    latest = _latest_approval(db, account.id)
    approved_at = from_storage_utc(latest.created_at) if latest is not None and latest.approved else None
    expires_at = _day_end(approved_at) if approved_at is not None else None
    approved = (
        switch_on
        and keys_ready
        and account.live_trading_enabled
        and expires_at is not None
        and datetime.now(timezone.utc) < expires_at
    )
    return LiveStatus(switch_on, keys_ready, approved, approved_at if approved else None, expires_at if approved else None)


def sync_live_flag(db: Session, account: Account) -> LiveStatus:
    status = live_status(db, account)
    if account.live_trading_enabled and not status.approved:
        account.live_trading_enabled = False
        db.commit()
    return status


def approve_live(db: Session, account: Account, confirm: str) -> LiveStatus:
    status = live_status(db, account)
    if not status.switch_on:
        raise MarketError("실주문 스위치가 꺼져 있습니다. .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾼 뒤 서버를 다시 켜야 합니다.", 409)
    if not status.keys_ready:
        raise MarketError("실전 KIS 키가 없습니다. .env의 KIS_LIVE_APP_KEY, KIS_LIVE_APP_SECRET, KIS_LIVE_ACCOUNT_NO를 채워 주세요.", 409)
    if confirm.strip() != LIVE_CONFIRM_TEXT:
        raise MarketError(f"확인 문구가 다릅니다. '{LIVE_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
    account.live_trading_enabled = True
    db.add(Approval(account_id=account.id, action=LIVE_ACTION, approved=True, note="화면에서 실주문 승인"))
    db.commit()
    return live_status(db, account)


def revoke_live(db: Session, account: Account) -> LiveStatus:
    account.live_trading_enabled = False
    db.add(Approval(account_id=account.id, action=LIVE_ACTION, approved=False, note="화면에서 실주문 해제"))
    if live_auto_requested(db, account):
        db.add(Approval(account_id=account.id, action=LIVE_AUTO_ACTION, approved=False, note="실주문 해제로 실전 자동매매 중지"))
    db.commit()
    return live_status(db, account)


def live_auto_requested(db: Session, account: Account) -> bool:
    """마지막 실전 자동매매 기록이 켜짐인지. 실주문 승인이 끝났는지는 보지 않는다."""
    latest = _latest_approval(db, account.id, LIVE_AUTO_ACTION)
    return latest is not None and latest.approved


def live_auto_active(db: Session, account: Account) -> bool:
    status = live_status(db, account)
    if not status.approved or status.approved_at is None:
        return False
    latest = _latest_approval(db, account.id, LIVE_AUTO_ACTION)
    return latest is not None and latest.approved and from_storage_utc(latest.created_at) >= status.approved_at


def enable_live_auto(db: Session, account: Account, confirm: str | None, note: str) -> None:
    require_live(db, account)
    if (confirm or "").strip() != LIVE_AUTO_CONFIRM_TEXT:
        raise MarketError(f"실전 자동매매 확인 문구가 다릅니다. '{LIVE_AUTO_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
    db.add(Approval(account_id=account.id, action=LIVE_AUTO_ACTION, approved=True, note=note[:1000]))
    db.commit()


def disable_live_auto(db: Session, account: Account, note: str) -> None:
    db.add(Approval(account_id=account.id, action=LIVE_AUTO_ACTION, approved=False, note=note[:1000]))
    db.commit()


def require_live(db: Session, account: Account) -> None:
    status = sync_live_flag(db, account)
    if not status.switch_on:
        raise MarketError("실주문 스위치가 꺼져 있습니다.", 409)
    if not status.keys_ready:
        raise MarketError("실전 KIS 키가 없어 실주문을 보낼 수 없습니다.", 409)
    if not status.approved:
        raise MarketError("실주문 승인이 없습니다. 계좌 화면에서 오늘 승인한 뒤에만 주문이 나갑니다.", 409)


def _latest_approval(db: Session, account_id: int, action: str = LIVE_ACTION) -> Approval | None:
    return db.scalars(
        select(Approval)
        .where(Approval.account_id == account_id, Approval.action == action)
        .order_by(Approval.id.desc())
    ).first()


def _day_end(moment: datetime) -> datetime:
    local = moment.astimezone(KST)
    end = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return end.astimezone(timezone.utc)
