"""운영자 기능: 사용자 목록, 로그인 잠금 해제, 계정 끄기·켜기, 임시 비밀번호 발급.

운영자(처음 만든 계정의 주인)만 쓸 수 있다. 다른 사용자의 주문, 키, 잔고, 설정은 여기서도 볼 수 없다."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import User
from backend.services import account_lifecycle, auth, maintenance
from backend.services.market_data import MarketError
from backend.utils.config import get_settings

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminUser(BaseModel):
    id: int
    username: str
    created_at: datetime
    is_active: bool
    is_admin: bool
    account_id: int | None
    auto_trading: bool
    locked: bool
    last_login_at: datetime | None


class ActiveBody(BaseModel):
    active: bool


class ResetResponse(BaseModel):
    username: str
    temporary_password: str


class BackupItem(BaseModel):
    name: str
    size_bytes: int
    created_at: datetime


class MaintenanceResponse(BaseModel):
    supported: bool
    backups: list[BackupItem]
    keep: int
    interval_hours: int
    log_retention_days: int
    backup_folder: str


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def require_admin(request: Request, db: Session = Depends(get_db)) -> User:
    user = auth.user_for_token(db, request.cookies.get(auth.SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    if not account_lifecycle.is_admin(db, user):
        raise HTTPException(status_code=403, detail="운영자만 쓸 수 있는 기능입니다.")
    return user


def _row(db: Session, user_id: int) -> AdminUser:
    for item in account_lifecycle.list_users(db):
        if item.id == user_id:
            return AdminUser(**item.__dict__)
    raise HTTPException(status_code=404, detail="없는 사용자입니다.")


@router.get("/users", response_model=list[AdminUser])
def get_users(_admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> list[AdminUser]:
    return [AdminUser(**item.__dict__) for item in account_lifecycle.list_users(db)]


@router.post("/users/{user_id}/unlock", response_model=AdminUser)
def post_unlock(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> AdminUser:
    try:
        account_lifecycle.unlock(db, admin, user_id)
    except MarketError as error:
        raise _http(error) from error
    return _row(db, user_id)


@router.post("/users/{user_id}/active", response_model=AdminUser)
def post_active(
    user_id: int, body: ActiveBody, admin: User = Depends(require_admin), db: Session = Depends(get_db)
) -> AdminUser:
    try:
        account_lifecycle.set_active(db, admin, user_id, body.active)
    except MarketError as error:
        raise _http(error) from error
    return _row(db, user_id)


@router.get("/maintenance", response_model=MaintenanceResponse)
def get_maintenance(_admin: User = Depends(require_admin)) -> MaintenanceResponse:
    settings = get_settings()
    return MaintenanceResponse(
        supported=maintenance.backups_supported(),
        backups=[BackupItem(**item.__dict__) for item in maintenance.list_backups()],
        keep=settings.backup_keep,
        interval_hours=settings.backup_interval_hours,
        log_retention_days=settings.log_retention_days,
        backup_folder=str(settings.backup_path),
    )


@router.post("/backups", response_model=BackupItem)
def post_backup(_admin: User = Depends(require_admin)) -> BackupItem:
    try:
        return BackupItem(**maintenance.backup_database().__dict__)
    except MarketError as error:
        raise _http(error) from error


@router.post("/users/{user_id}/reset-password", response_model=ResetResponse)
def post_reset_password(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)) -> ResetResponse:
    try:
        target, temporary = account_lifecycle.reset_password(db, admin, user_id)
    except MarketError as error:
        raise _http(error) from error
    return ResetResponse(username=target.username, temporary_password=temporary)
