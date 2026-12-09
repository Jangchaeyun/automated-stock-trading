"""아이디·비밀번호 로그인과 세션.

- 비밀번호는 PBKDF2-SHA256 해시(무작위 소금, 반복 310,000회)로만 저장한다.
- 로그인하면 임의 토큰을 쿠키로 주고, DB에는 토큰의 해시만 둔다. 세션은 7일 뒤 만료된다.
- 한 아이디에 15분 안 5번 틀리면 15분 동안 로그인을 막는다(무작위 대입 방지).
- 새 사용자는 자기 계정을 받는다. 계정 주인이 없는 첫 계정(원래 쓰던 모의계좌)은 가장 먼저 가입한 사용자가 가져간다."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.models.tables import Account, User, UserSession
from backend.services.market_data import from_storage_utc
from backend.services.market_data import MarketError

SESSION_COOKIE = "trader_session"
SESSION_DAYS = 7
PBKDF2_ITERATIONS = 310_000
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 200
MAX_FAILURES = 5
FAILURE_WINDOW_SECONDS = 15 * 60
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,32}$")

_failures: dict[str, list[float]] = {}
_failures_lock = threading.Lock()
_DUMMY_HASH = None


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algorithm, iterations, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    if algorithm != "pbkdf2_sha256":
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
    return hmac.compare_digest(digest.hex(), digest_hex)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def check_password_rules(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH or len(password) > MAX_PASSWORD_LENGTH:
        raise MarketError(f"비밀번호는 {MIN_PASSWORD_LENGTH}자 이상 {MAX_PASSWORD_LENGTH}자 이하로 정해 주세요.", 422)


def register(db: Session, username: str, password: str) -> User:
    name = (username or "").strip()
    if not USERNAME_PATTERN.match(name):
        raise MarketError("아이디는 영문·숫자·밑줄(_)만 써서 3~32자로 정해 주세요.", 422)
    check_password_rules(password)
    if db.scalar(select(User.id).where(User.username == name)) is not None:
        raise MarketError("이미 있는 아이디입니다. 다른 아이디를 써 주세요.", 409)
    user = User(username=name, password_hash=hash_password(password))
    db.add(user)
    db.flush()
    account = _unclaimed_account(db)
    if account is None:
        account = _new_account(db, user, name)
    account.user_id = user.id
    db.commit()
    return user


def login(db: Session, username: str, password: str) -> str:
    name = (username or "").strip()
    _check_throttle(name)
    user = db.scalar(select(User).where(User.username == name))
    if user is None:
        _dummy_verify(password)
        _record_failure(name)
        raise MarketError("아이디 또는 비밀번호가 맞지 않습니다.", 401)
    if not user.is_active or not verify_password(password or "", user.password_hash):
        _record_failure(name)
        raise MarketError("아이디 또는 비밀번호가 맞지 않습니다.", 401)
    _clear_failures(name)
    token = secrets.token_urlsafe(32)
    db.add(UserSession(user_id=user.id, token_hash=_token_hash(token), expires_at=_now() + timedelta(days=SESSION_DAYS)))
    db.commit()
    return token


def confirm_password(user: User, password: str) -> None:
    """로그인한 사용자가 중요한 작업(비밀번호 변경, 탈퇴) 전에 현재 비밀번호를 다시 입력했는지 확인한다.
    훔친 세션으로 비밀번호를 무작위로 대입하지 못하게, 로그인과 별도로 5번 틀리면 15분 막는다."""
    key = f"confirm:{user.username}"
    _check_throttle(key)
    if not verify_password(password or "", user.password_hash):
        _record_failure(key)
        raise MarketError("현재 비밀번호가 맞지 않습니다.", 403)
    _clear_failures(key)


def change_password(db: Session, user: User, current_password: str, new_password: str, keep_token: str | None) -> None:
    """비밀번호를 바꾸고, 지금 쓰는 세션 말고 다른 기기의 로그인은 모두 끊는다."""
    confirm_password(user, current_password)
    check_password_rules(new_password)
    if new_password == current_password:
        raise MarketError("새 비밀번호가 현재 비밀번호와 같습니다. 다른 비밀번호를 정해 주세요.", 422)
    user.password_hash = hash_password(new_password)
    user.must_change_password = False
    drop = delete(UserSession).where(UserSession.user_id == user.id)
    if keep_token:
        drop = drop.where(UserSession.token_hash != _token_hash(keep_token))
    db.execute(drop)
    db.commit()


def is_locked(name: str) -> bool:
    """로그인을 여러 번 틀려 지금 잠겨 있는지."""
    now = time.monotonic()
    with _failures_lock:
        recent = [moment for moment in _failures.get(name, []) if now - moment < FAILURE_WINDOW_SECONDS]
    return len(recent) >= MAX_FAILURES


def clear_login_failures(name: str) -> None:
    """관리자가 잠금을 풀 때 쓴다(로그인 잠금과 비밀번호 확인 잠금을 모두 푼다)."""
    _clear_failures(name)
    _clear_failures(f"confirm:{name}")


def logout(db: Session, token: str | None) -> None:
    if not token:
        return
    db.execute(delete(UserSession).where(UserSession.token_hash == _token_hash(token)))
    db.commit()


def user_for_token(db: Session, token: str | None) -> User | None:
    if not token:
        return None
    row = db.scalar(select(UserSession).where(UserSession.token_hash == _token_hash(token)))
    if row is None:
        return None
    if from_storage_utc(row.expires_at) <= _now():
        db.delete(row)
        db.commit()
        return None
    user = db.get(User, row.user_id)
    return user if user is not None and user.is_active else None


def account_of(db: Session, user: User) -> Account | None:
    return db.scalar(select(Account).where(Account.user_id == user.id))


def _unclaimed_account(db: Session) -> Account | None:
    return db.scalars(select(Account).where(Account.user_id.is_(None)).order_by(Account.id)).first()


def _new_account(db: Session, user: User, name: str) -> Account:
    from backend.services.paper_orders import ensure_risk_limit
    from backend.utils.config import get_settings

    settings = get_settings()
    account = Account(
        name=f"{name} 모의계좌",
        mode="paper",
        cash=settings.paper_initial_cash,
        max_invest_amount=settings.max_invest_amount,
        auto_trading_enabled=False,
        live_trading_enabled=False,
        new_orders_allowed=True,
        user_id=user.id,
    )
    db.add(account)
    db.flush()
    ensure_risk_limit(db, "paper", account=account)
    ensure_risk_limit(db, "live", account=account)
    return account


def _dummy_verify(password: str) -> None:
    """없는 아이디도 같은 시간만큼 계산해서, 아이디가 있는지 시간으로 알아내지 못하게 한다."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password("dummy-password-for-timing")
    verify_password(password or "", _DUMMY_HASH)


def _check_throttle(name: str) -> None:
    now = time.monotonic()
    with _failures_lock:
        recent = [moment for moment in _failures.get(name, []) if now - moment < FAILURE_WINDOW_SECONDS]
        _failures[name] = recent
        if len(recent) >= MAX_FAILURES:
            raise MarketError("로그인을 여러 번 틀렸습니다. 15분 뒤에 다시 시도해 주세요.", 429)


def _record_failure(name: str) -> None:
    with _failures_lock:
        _failures.setdefault(name, []).append(time.monotonic())


def _clear_failures(name: str) -> None:
    with _failures_lock:
        _failures.pop(name, None)


def reset_throttle() -> None:
    with _failures_lock:
        _failures.clear()
