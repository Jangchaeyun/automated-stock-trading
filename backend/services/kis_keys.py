"""계정별 KIS 키. 사용자가 화면에서 입력한 앱 키·시크릿·계좌번호는 CREDENTIAL_KEY로 암호화해 kis_credentials에 저장한다.

키를 찾는 순서: 그 계정이 직접 저장한 키 → (첫 번째 계정인 운영자만) .env의 KIS 키.
.env 키는 운영자 계정에만 붙는다. 다른 계정은 자기 키를 넣기 전까지 주문과 시세 조회를 하지 못한다.
키 값은 로그나 응답에 그대로 나가지 않는다. 화면에는 끝 몇 자리만 보낸다."""

from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.brokers.kis import KisCredentials, _split_account, credentials_for
from backend.database.session import SessionLocal
from backend.models.tables import Account, KisCredential
from backend.services.current_user import current_account_id
from backend.services.market_data import MarketError
from backend.utils.config import KIS_LIVE_BASE_URL, KIS_PAPER_BASE_URL, get_settings

MODES = ("paper", "live")


def _check_mode(mode: str) -> str:
    if mode not in MODES:
        raise MarketError("KIS 키 구분은 paper 또는 live입니다.", 422)
    return mode


def encryption_ready() -> bool:
    key = get_settings().credential_key.strip()
    if not key:
        return False
    try:
        Fernet(key.encode())
    except (ValueError, TypeError):
        return False
    return True


def _fernet() -> Fernet:
    key = get_settings().credential_key.strip()
    if not key:
        raise MarketError("CREDENTIAL_KEY가 .env에 없어 KIS 키를 저장하거나 읽을 수 없습니다. 암호화 키를 넣고 서버를 다시 켜 주세요.", 409)
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as error:
        raise MarketError("CREDENTIAL_KEY 형식이 올바르지 않습니다. Fernet 키(base64 44자)를 넣어 주세요.", 500) from error


def encrypt_text(text: str) -> str:
    """KIS 키와 같은 암호화 키(CREDENTIAL_KEY)로 문자열을 암호화한다. 알림용 봇 토큰 등에도 쓴다."""
    return _fernet().encrypt(text.encode("utf-8")).decode("ascii")


def decrypt_text(token: str) -> str:
    return _fernet().decrypt(token.encode("ascii")).decode("utf-8")


def _tail(text: str, keep: int = 4) -> str:
    return f"****{text[-keep:]}" if len(text) > keep else "****"


def _row(db: Session, account: Account, mode: str) -> KisCredential | None:
    return db.scalars(
        select(KisCredential).where(KisCredential.account_id == account.id, KisCredential.mode == mode)
    ).first()


def _guard_change(db: Session, account: Account, mode: str, new_account: tuple[str, str] | None) -> None:
    """자동매매가 돌거나 미체결 주문이 남은 채로 증권 계좌를 바꾸거나 키를 지우지 못하게 막는다.

    주문과 체결 확인이 서로 다른 계좌를 보게 되면 이미 낸 주문을 찾지 못하거나 엉뚱한 계좌로 주문이 나갈 수 있다.
    같은 계좌의 앱 키·시크릿만 새로 바꾸는 것(키 교체)은 켜 둔 채로도 된다."""
    from backend.models.tables import Order
    from backend.services.live_gate import live_auto_requested

    current = credentials_for_account(db, account, mode)
    if current is None:
        return
    if new_account is not None and new_account == (current.account_no, current.product_code):
        return
    label = "실전" if mode == "live" else "모의투자"
    running = live_auto_requested(db, account) if mode == "live" else bool(account.auto_trading_enabled)
    if running:
        raise MarketError(
            f"{label} 자동매매가 켜져 있어 KIS 계좌를 바꾸거나 키를 지울 수 없습니다. 자동매매를 먼저 중지해 주세요. "
            "(같은 계좌의 앱 키·시크릿만 새로 바꾸는 것은 켜 둔 채로도 됩니다.)",
            409,
        )
    open_states = ("sending", "submitted", "partial", "unknown", "cancel_requested")
    waiting = len(
        db.scalars(
            select(Order.id).where(Order.account_id == account.id, Order.mode == mode, Order.status.in_(open_states))
        ).all()
    )
    if waiting:
        raise MarketError(
            f"{label} 주문 중 끝나지 않은 것이 {waiting}건 있습니다. 지금 쓰는 계좌에서 낸 주문이라, 체결을 확인하거나 취소한 뒤에 "
            "계좌를 바꾸거나 키를 지워 주세요.",
            409,
        )


def store(
    db: Session,
    account: Account,
    mode: str,
    *,
    app_key: str,
    app_secret: str,
    account_no: str,
    product_code: str = "01",
) -> KisCredential:
    mode = _check_mode(mode)
    key, secret = app_key.strip(), app_secret.strip()
    if not key or not secret:
        raise MarketError("앱 키와 앱 시크릿을 모두 입력해 주세요.", 422)
    cano, product = _split_account(account_no, product_code)
    if not cano:
        raise MarketError("계좌번호는 숫자 8자리(상품코드 2자리를 붙이면 10자리)로 입력해 주세요.", 422)
    _guard_change(db, account, mode, (cano, product))
    fernet = _fernet()
    row = _row(db, account, mode)
    if row is None:
        row = KisCredential(account_id=account.id, mode=mode)
        db.add(row)
    row.app_key_enc = fernet.encrypt(key.encode("utf-8")).decode("ascii")
    row.app_secret_enc = fernet.encrypt(secret.encode("utf-8")).decode("ascii")
    row.account_no_enc = fernet.encrypt(cano.encode("utf-8")).decode("ascii")
    row.product_code = product
    row.key_hint = _tail(key)
    row.account_hint = _tail(cano, keep=2)
    db.commit()
    return row


def remove(db: Session, account: Account, mode: str) -> None:
    mode = _check_mode(mode)
    row = _row(db, account, mode)
    if row is not None:
        _guard_change(db, account, mode, None)
        db.delete(row)
        db.commit()


def is_operator(db: Session, account: Account) -> bool:
    """첫 번째 계정(처음 쓰던 계좌)은 운영자 계정이라 .env의 KIS 키를 쓸 수 있다."""
    first = db.scalars(select(Account.id).order_by(Account.id)).first()
    return account.id == first


def _stored(db: Session, account: Account, mode: str) -> KisCredentials | None:
    row = _row(db, account, mode)
    if row is None:
        return None
    # 상태 조회·자동매매 루프에서 키가 없어도 서버 전체가 500으로 죽지 않게 한다.
    if not encryption_ready():
        return None
    fernet = _fernet()
    base_url = KIS_PAPER_BASE_URL if mode == "paper" else KIS_LIVE_BASE_URL
    try:
        return KisCredentials(
            mode=mode,
            base_url=base_url,
            app_key=fernet.decrypt(row.app_key_enc.encode("ascii")).decode("utf-8"),
            app_secret=fernet.decrypt(row.app_secret_enc.encode("ascii")).decode("utf-8"),
            account_no=fernet.decrypt(row.account_no_enc.encode("ascii")).decode("utf-8"),
            product_code=row.product_code,
        )
    except InvalidToken:
        # CREDENTIAL_KEY가 바뀌어 예전 암호문을 못 읽는 경우. 상태 API는 깨지지 않게 None으로 둔다.
        return None


def credentials_for_account(db: Session, account: Account, mode: str) -> KisCredentials | None:
    stored = _stored(db, account, _check_mode(mode))
    if stored is not None:
        return stored
    if is_operator(db, account):
        return credentials_for(get_settings(), mode)
    return None


def source_for_account(db: Session, account: Account, mode: str) -> str | None:
    if _row(db, account, _check_mode(mode)) is not None:
        return "account"
    if is_operator(db, account) and credentials_for(get_settings(), mode) is not None:
        return "env"
    return None


def current_credentials(mode: str) -> KisCredentials | None:
    """요청(또는 자동매매 실행기)이 정한 계정의 KIS 키. 계정이 없으면 None."""
    db = SessionLocal()
    try:
        account_id = current_account_id(db)
        account = db.get(Account, account_id) if account_id is not None else None
        if account is None:
            return None
        return credentials_for_account(db, account, mode)
    finally:
        db.close()


def masked(db: Session, account: Account, mode: str) -> dict:
    """화면용 요약. 키 값과 계좌번호 전체는 돌려주지 않는다."""
    row = _row(db, account, _check_mode(mode))
    source = source_for_account(db, account, mode)
    return {
        "mode": mode,
        "configured": source is not None,
        "source": source,
        "key_hint": row.key_hint if row is not None else None,
        "account_hint": row.account_hint if row is not None else None,
        "product_code": row.product_code if row is not None else None,
    }
