"""계정 수명 관리: 회원 탈퇴와 운영자(관리자) 기능.

- 운영자는 처음 만든 계정의 주인이다. 이 계정은 .env의 KIS 키도 쓰는 계정이라, 같은 기준으로 관리자도 맡는다.
- 운영자 계정은 탈퇴할 수 없다. 지우면 다음 계정이 운영자가 되어 .env의 KIS 키를 물려받기 때문이다.
- 탈퇴는 비밀번호를 다시 확인하고, 자동매매가 꺼져 있고 미체결 주문이 없을 때만 된다. 증권사에 남은 주문을 모른 채
  계정이 사라지는 일을 막는다. 탈퇴하면 그 계정의 키·알림·설정·주문 기록이 모두 지워진다(시세·종목 데이터는 공용이라 남는다).
- 관리자는 사용자 목록을 보고, 로그인 잠금을 풀고, 계정을 끄고 켜고, 임시 비밀번호를 발급한다. 다른 사람의 주문, 키, 잔고는 볼 수 없다.
  계정을 끄면 그 사용자의 로그인이 끊기고 자동매매도 꺼진다(그 사람의 키로 계속 주문이 나가지 않게)."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from backend.models.tables import (
    Account,
    AppLog,
    Approval,
    Fill,
    KisCredential,
    NotificationSetting,
    Order,
    Position,
    RiskLimit,
    Signal,
    StrategyConfig,
    TradingSetting,
    TradingSymbol,
    User,
    UserSession,
)
from backend.services import auth
from backend.services.auto_trader import as_account
from backend.services.kis_keys import is_operator
from backend.services.live_gate import disable_live_auto, live_auto_active, live_auto_requested
from backend.services.market_data import MarketError, from_storage_utc
from backend.services.paper_orders import OPEN_STATUSES
from backend.services.trading_settings import log_event


@dataclass(frozen=True)
class UserRow:
    id: int
    username: str
    created_at: datetime
    is_active: bool
    is_admin: bool
    account_id: int | None
    auto_trading: bool
    locked: bool
    last_login_at: datetime | None


def is_admin(db: Session, user: User) -> bool:
    account = auth.account_of(db, user)
    return account is not None and is_operator(db, account)


def _auto_on(db: Session, account: Account) -> bool:
    return bool(account.auto_trading_enabled) or live_auto_active(db, account)


# ---- 회원 탈퇴 ----


def delete_account(db: Session, user: User, password: str) -> None:
    auth.confirm_password(user, password)
    account = auth.account_of(db, user)
    if account is not None:
        if is_operator(db, account):
            raise MarketError(
                "처음 만든 운영자 계정은 탈퇴할 수 없습니다. 이 계정은 서버의 KIS 키(.env)와 묶여 있어, 지우면 다른 계정이 그 키를 물려받게 됩니다.",
                409,
            )
        if _auto_on(db, account):
            raise MarketError("자동매매가 켜져 있습니다. 자동매매 화면에서 모의투자·실전을 모두 중지한 뒤 탈퇴해 주세요.", 409)
        waiting = db.scalar(
            select(func.count()).select_from(Order).where(Order.account_id == account.id, Order.status.in_(OPEN_STATUSES))
        )
        if waiting:
            raise MarketError(
                f"아직 끝나지 않은 주문이 {waiting}건 있습니다. 주문 화면에서 체결을 확인하거나 취소한 뒤 탈퇴해 주세요.",
                409,
            )
    erase_user(db, user)
    auth.clear_login_failures(user.username)


def erase_user(db: Session, user: User) -> None:
    """사용자와 그 계정의 모든 기록을 지운다. 한 트랜잭션이라 중간에 실패하면 아무것도 지워지지 않는다."""
    account = auth.account_of(db, user)
    try:
        if account is not None:
            order_ids = select(Order.id).where(Order.account_id == account.id)
            strategy_ids = select(StrategyConfig.id).where(StrategyConfig.account_id == account.id)
            db.execute(delete(Fill).where(Fill.order_id.in_(order_ids)))
            db.execute(delete(Order).where(Order.account_id == account.id))
            db.execute(delete(Signal).where(Signal.strategy_id.in_(strategy_ids)))
            db.execute(delete(StrategyConfig).where(StrategyConfig.account_id == account.id))
            for model in (Position, RiskLimit, Approval, TradingSetting, TradingSymbol, AppLog, KisCredential, NotificationSetting):
                db.execute(delete(model).where(model.account_id == account.id))
            db.execute(delete(Account).where(Account.id == account.id))
        db.execute(delete(UserSession).where(UserSession.user_id == user.id))
        db.execute(delete(User).where(User.id == user.id))
        db.commit()
    except Exception:
        db.rollback()
        raise


# ---- 운영자 기능 ----


def list_users(db: Session) -> list[UserRow]:
    rows: list[UserRow] = []
    for user in db.scalars(select(User).order_by(User.id)).all():
        account = auth.account_of(db, user)
        last = db.scalar(select(func.max(UserSession.created_at)).where(UserSession.user_id == user.id))
        rows.append(
            UserRow(
                id=user.id,
                username=user.username,
                created_at=user.created_at,
                is_active=user.is_active,
                is_admin=account is not None and is_operator(db, account),
                account_id=account.id if account is not None else None,
                auto_trading=account is not None and _auto_on(db, account),
                locked=auth.is_locked(user.username) or auth.is_locked(f"confirm:{user.username}"),
                last_login_at=from_storage_utc(last) if last is not None else None,
            )
        )
    return rows


def _target(db: Session, admin: User, user_id: int) -> User:
    target = db.get(User, user_id)
    if target is None:
        raise MarketError("없는 사용자입니다.", 404)
    if target.id == admin.id:
        raise MarketError("자기 자신에게는 쓸 수 없습니다. 비밀번호는 내 계정 화면에서 바꿔 주세요.", 409)
    return target


def unlock(db: Session, admin: User, user_id: int) -> User:
    target = _target(db, admin, user_id)
    auth.clear_login_failures(target.username)
    return target


def set_active(db: Session, admin: User, user_id: int, active: bool) -> User:
    target = _target(db, admin, user_id)
    if target.is_active == active:
        return target
    target.is_active = active
    account = auth.account_of(db, target)
    if not active:
        db.execute(delete(UserSession).where(UserSession.user_id == target.id))
    db.commit()
    if account is not None:
        with as_account(account.id):
            if not active:
                _stop_auto(db, account)
                log_event(
                    db,
                    "info",
                    "auto",
                    "운영자가 이 계정을 비활성화했습니다. 로그인이 끊기고 자동매매를 껐습니다. 미체결 주문은 그대로 남아 있습니다.",
                    notify="alert",
                )
            else:
                log_event(db, "info", "auto", "운영자가 이 계정을 다시 활성화했습니다. 자동매매는 꺼진 상태이니 필요하면 직접 켜 주세요.")
    return target


def _stop_auto(db: Session, account: Account) -> None:
    account.auto_trading_enabled = False
    db.commit()
    if live_auto_requested(db, account):
        disable_live_auto(db, account, "운영자가 계정을 비활성화해 실전 자동매매를 멈췄습니다.")


def reset_password(db: Session, admin: User, user_id: int) -> tuple[User, str]:
    """임시 비밀번호를 만들어 한 번만 돌려준다. 그 사용자의 로그인은 모두 끊기고, 로그인 잠금도 풀린다."""
    target = _target(db, admin, user_id)
    temporary = secrets.token_urlsafe(9)
    target.password_hash = auth.hash_password(temporary)
    db.execute(delete(UserSession).where(UserSession.user_id == target.id))
    db.commit()
    auth.clear_login_failures(target.username)
    account = auth.account_of(db, target)
    if account is not None:
        with as_account(account.id):
            log_event(
                db,
                "info",
                "settings",
                "운영자가 비밀번호를 임시 비밀번호로 바꿨습니다. 로그인한 뒤 바로 내 계정 화면에서 비밀번호를 바꿔 주세요.",
                notify="alert",
            )
    return target, temporary
