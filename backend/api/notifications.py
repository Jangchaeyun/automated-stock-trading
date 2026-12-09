"""텔레그램 알림 설정. 봇 토큰과 채팅 ID는 저장할 때만 받고, 응답에는 끝 몇 자리만 보낸다."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import Account
from backend.services import notifier
from backend.services.current_user import current_account_id
from backend.services.market_data import MarketError
from backend.services.trading_settings import log_time, recent_logs

router = APIRouter(tags=["notifications"])


class NotificationBody(BaseModel):
    # 비워 보내면 저장된 값을 그대로 두고 아래 스위치만 바꾼다.
    bot_token: str | None = Field(default=None, max_length=200)
    chat_id: str | None = Field(default=None, max_length=100)
    enabled: bool = True
    notify_orders: bool = True
    notify_alerts: bool = True


class NotificationStatus(BaseModel):
    encryption_ready: bool
    configured: bool
    enabled: bool
    notify_orders: bool
    notify_alerts: bool
    token_hint: str | None
    chat_hint: str | None
    last_status: str | None
    last_sent_at: datetime | None


class TestResponse(BaseModel):
    ok: bool
    message: str


class RecentNotification(BaseModel):
    id: int
    kind: str
    level: str
    category: str
    message: str
    created_at: datetime


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _kind_for_log(level: str, category: str) -> str | None:
    if category == "order":
        return "order"
    if category == "daily":
        return "daily"
    if category == "report":
        return "report"
    return None


def _account(db: Session) -> Account:
    account_id = current_account_id(db)
    account = db.get(Account, account_id) if account_id is not None else None
    if account is None:
        raise HTTPException(status_code=503, detail="계좌가 초기화되지 않았습니다.")
    return account


@router.get("/notifications", response_model=NotificationStatus)
def get_notifications(db: Session = Depends(get_db)) -> NotificationStatus:
    return NotificationStatus(**notifier.masked(db, _account(db)))


@router.put("/notifications", response_model=NotificationStatus)
def put_notifications(body: NotificationBody, db: Session = Depends(get_db)) -> NotificationStatus:
    account = _account(db)
    try:
        notifier.save(
            db,
            account,
            bot_token=body.bot_token,
            chat_id=body.chat_id,
            enabled=body.enabled,
            notify_orders=body.notify_orders,
            notify_alerts=body.notify_alerts,
        )
    except MarketError as error:
        raise _http(error) from error
    return NotificationStatus(**notifier.masked(db, account))


@router.delete("/notifications", response_model=NotificationStatus)
def delete_notifications(db: Session = Depends(get_db)) -> NotificationStatus:
    account = _account(db)
    notifier.remove(db, account)
    return NotificationStatus(**notifier.masked(db, account))


@router.post("/notifications/test", response_model=TestResponse)
def post_test(db: Session = Depends(get_db)) -> TestResponse:
    account = _account(db)
    try:
        message = notifier.send_test(db, account)
    except MarketError as error:
        raise _http(error) from error
    return TestResponse(ok=True, message=message)


@router.get("/notifications/recent", response_model=list[RecentNotification])
def get_recent_notifications(
    db: Session = Depends(get_db),
    limit: int = Query(default=20, ge=1, le=50),
) -> list[RecentNotification]:
    """텔레그램으로 나갔거나 나갈 수 있는 최근 기록을 화면에 보여 준다."""
    _account(db)
    items: list[RecentNotification] = []
    for row in recent_logs(db, limit=max(limit * 3, 30)):
        kind = _kind_for_log(row.level, row.category)
        if kind is None:
            continue
        items.append(
            RecentNotification(
                id=row.id,
                kind=kind,
                level=row.level,
                category=row.category,
                message=row.message,
                created_at=log_time(row),
            )
        )
        if len(items) >= limit:
            break
    return items
