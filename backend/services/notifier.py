"""텔레그램 알림. 자동매매가 주문을 내거나 오류로 멈추면, 화면을 열어 두지 않아도 휴대폰으로 알려 준다.

- 알림은 계정마다 따로 설정한다. 봇 토큰과 채팅 ID는 CREDENTIAL_KEY로 암호화해 저장하고, 화면에는 끝 몇 자리만 보낸다.
- 종류는 두 가지다. "주문"(자동매매·손절·익절로 낸 주문)과 "알림"(자동 실행 오류, 예상 밖 중지, 서버 재시작).
  같은 알림이 30분 안에 되풀이되면 한 번만 보낸다(1분마다 같은 오류가 나도 메시지가 쏟아지지 않게).
- 알림은 부가 기능이다. 보내다 실패해도 자동매매는 멈추지 않고, 실패 이유는 설정 화면의 '마지막 전송 결과'에만 남긴다.
- 텔레그램 주소에는 봇 토큰이 들어 있어서, 오류 메시지나 로그에 요청 주소를 절대 그대로 쓰지 않는다."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone

import httpx
from sqlalchemy.orm import Session

from backend.database.session import SessionLocal
from backend.models.tables import Account, NotificationSetting
from backend.services import kis_keys
from backend.services.market_data import MarketError

logger = logging.getLogger(__name__)

KIND_ORDER = "order"
KIND_DAILY = "daily"
KIND_REPORT = "report"
# 예전 이름. 장 마감 전 성과 요약과 분석 리포트도 이 스위치(notify_alerts)를 쓴다.
KIND_ALERT = "alert"
KIND_TITLES = {
    KIND_ORDER: "매수·매도",
    KIND_DAILY: "오늘 성과",
    KIND_REPORT: "분석 리포트",
    KIND_ALERT: "알림",
}

TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
SEND_TIMEOUT_SECONDS = 8.0
MAX_TEXT_LENGTH = 1000
ALERT_REPEAT_SECONDS = 30 * 60
TOKEN_PATTERN = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{20,}$")
CHAT_PATTERN = re.compile(r"^(-?\d{3,}|@[A-Za-z][A-Za-z0-9_]{4,})$")

_transport: httpx.BaseTransport | None = None
_recent_alerts: dict[tuple[int, str], float] = {}
_recent_lock = threading.Lock()


def set_transport(transport: httpx.BaseTransport | None) -> None:
    """테스트에서 실제 텔레그램으로 나가지 않게 가짜 전송 계층을 끼운다."""
    global _transport
    _transport = transport


def reset_repeats() -> None:
    with _recent_lock:
        _recent_alerts.clear()


def _spawn(function: Callable[..., None], *args: object) -> None:
    """보내는 동안 자동매매가 기다리지 않게 따로 스레드에서 보낸다(테스트에서는 바로 실행하도록 바꾼다)."""
    threading.Thread(target=function, args=args, daemon=True).start()


def _tail(text: str, keep: int = 4) -> str:
    return f"****{text[-keep:]}" if len(text) > keep else "****"


def _reason(status: int) -> str:
    if status in (401, 404):
        return "봇 토큰이 맞지 않습니다. BotFather에서 받은 토큰을 다시 확인해 주세요."
    if status == 400:
        return "채팅 ID가 맞지 않거나, 내 봇에게 먼저 말을 걸지 않았습니다. 텔레그램에서 내 봇에게 아무 말이나 보낸 뒤 다시 시도해 주세요."
    if status == 403:
        return "봇이 차단되었거나 대화에 들어와 있지 않습니다."
    if status == 429:
        return "텔레그램이 잠시 전송을 막았습니다. 잠시 뒤에 다시 시도해 주세요."
    return f"텔레그램이 오류로 답했습니다(코드 {status})."


def send(token: str, chat_id: str, text: str) -> str | None:
    """텔레그램으로 한 번 보낸다. 성공하면 None, 실패하면 화면에 보여 줄 이유(한국어)를 돌려준다."""
    try:
        with httpx.Client(timeout=SEND_TIMEOUT_SECONDS, transport=_transport) as client:
            response = client.post(
                TELEGRAM_URL.format(token=token),
                json={"chat_id": chat_id, "text": text[:MAX_TEXT_LENGTH], "disable_web_page_preview": True},
            )
    except httpx.HTTPError:
        return "텔레그램 서버에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요."
    if response.status_code == 200:
        return None
    return _reason(response.status_code)


def _format(kind: str, message: str) -> str:
    return f"[국내 주식 자동매매 · {KIND_TITLES.get(kind, '알림')}]\n{message}"


def _repeated(account_id: int, message: str) -> bool:
    now = time.monotonic()
    key = (account_id, message[:200])
    with _recent_lock:
        for old in [item for item, moment in _recent_alerts.items() if now - moment >= ALERT_REPEAT_SECONDS]:
            del _recent_alerts[old]
        if key in _recent_alerts:
            return True
        _recent_alerts[key] = now
        return False


def _record(account_id: int, status: str) -> None:
    db = SessionLocal()
    try:
        row = db.get(NotificationSetting, account_id)
        if row is not None:
            row.last_status = status[:200]
            row.last_sent_at = datetime.now(timezone.utc)
            db.commit()
    except Exception as error:  # 결과 기록 실패가 자동매매에 번지지 않게 한다.
        db.rollback()
        logger.warning("알림 전송 결과를 기록하지 못했습니다(%s).", type(error).__name__)
    finally:
        db.close()


def _deliver(account_id: int, token: str, chat_id: str, text: str) -> None:
    error = send(token, chat_id, text)
    if error is not None:
        logger.warning("텔레그램 알림 전송 실패(계정 %s): %s", account_id, error)
    _record(account_id, f"실패: {error}" if error else "전송했습니다.")


def dispatch(db: Session, account_id: int | None, kind: str, message: str) -> None:
    """이 계정의 알림 설정에 맞으면 메시지를 보낸다. 어떤 문제가 있어도 예외를 밖으로 내지 않는다."""
    if account_id is None:
        return
    try:
        row = db.get(NotificationSetting, account_id)
        if row is None or not row.enabled:
            return
        if kind == KIND_ORDER and not row.notify_orders:
            return
        if kind in {KIND_DAILY, KIND_REPORT, KIND_ALERT} and not row.notify_alerts:
            return
        if kind == KIND_ALERT and _repeated(account_id, message):
            return
        token = kis_keys.decrypt_text(row.bot_token_enc)
        chat_id = kis_keys.decrypt_text(row.chat_id_enc)
        _spawn(_deliver, account_id, token, chat_id, _format(kind, message))
    except Exception as error:
        logger.warning("알림을 준비하지 못했습니다(%s).", type(error).__name__)


def _validate(token: str, chat_id: str) -> None:
    if not TOKEN_PATTERN.match(token):
        raise MarketError("봇 토큰 형식이 맞지 않습니다. BotFather가 준 '123456789:ABC...' 모양 그대로 붙여 넣어 주세요.", 422)
    if not CHAT_PATTERN.match(chat_id):
        raise MarketError("채팅 ID는 숫자(예: 123456789)이거나 @로 시작하는 채널 이름이어야 합니다.", 422)


def get_row(db: Session, account: Account) -> NotificationSetting | None:
    return db.get(NotificationSetting, account.id)


def masked(db: Session, account: Account) -> dict:
    """화면용 요약. 토큰과 채팅 ID 전체는 돌려주지 않는다."""
    row = get_row(db, account)
    return {
        "encryption_ready": kis_keys.encryption_ready(),
        "configured": row is not None,
        "enabled": row.enabled if row is not None else False,
        "notify_orders": row.notify_orders if row is not None else True,
        "notify_alerts": row.notify_alerts if row is not None else True,
        "token_hint": row.token_hint if row is not None else None,
        "chat_hint": row.chat_hint if row is not None else None,
        "last_status": row.last_status if row is not None and row.last_status else None,
        "last_sent_at": row.last_sent_at if row is not None else None,
    }


def save(
    db: Session,
    account: Account,
    *,
    bot_token: str | None,
    chat_id: str | None,
    enabled: bool,
    notify_orders: bool,
    notify_alerts: bool,
) -> NotificationSetting:
    """토큰과 채팅 ID를 비워 보내면 저장된 값을 그대로 두고 스위치만 바꾼다."""
    row = get_row(db, account)
    token = (bot_token or "").strip()
    chat = (chat_id or "").strip()
    if token or chat or row is None:
        if row is not None and not (token and chat):
            raise MarketError("봇 토큰과 채팅 ID를 둘 다 입력해 주세요. 바꾸지 않으려면 둘 다 비워 두세요.", 422)
        _validate(token, chat)
        if row is None:
            row = NotificationSetting(account_id=account.id)
            db.add(row)
        row.bot_token_enc = kis_keys.encrypt_text(token)
        row.chat_id_enc = kis_keys.encrypt_text(chat)
        row.token_hint = _tail(token)
        row.chat_hint = _tail(chat)
        row.last_status = ""
        row.last_sent_at = None
    row.enabled = enabled
    row.notify_orders = notify_orders
    row.notify_alerts = notify_alerts
    db.commit()
    return row


def remove(db: Session, account: Account) -> None:
    row = get_row(db, account)
    if row is not None:
        db.delete(row)
        db.commit()


def send_test(db: Session, account: Account) -> str:
    """저장된 설정으로 시험 메시지를 바로 보내고 결과를 돌려준다. 실패하면 MarketError."""
    row = get_row(db, account)
    if row is None:
        raise MarketError("먼저 봇 토큰과 채팅 ID를 저장해 주세요.", 409)
    token = kis_keys.decrypt_text(row.bot_token_enc)
    chat_id = kis_keys.decrypt_text(row.chat_id_enc)
    error = send(token, chat_id, _format(KIND_ALERT, "시험 메시지입니다. 이 메시지가 보이면 알림이 잘 연결된 것입니다."))
    row.last_status = f"실패: {error}" if error else "시험 메시지를 보냈습니다."
    row.last_sent_at = datetime.now(timezone.utc)
    db.commit()
    if error is not None:
        raise MarketError(error, 502)
    return "시험 메시지를 보냈습니다. 텔레그램을 확인해 주세요."
