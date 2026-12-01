"""실전 수동 주문의 두 번째 확인.

「주문 확인」이 막힘 없이 통과하면 잠깐(CONFIRM_TTL_SECONDS) 유효한 확인 번호를 준다. 실전 주문은 이 번호를 내야 하고,
번호를 받을 때와 종목·방향·수량·주문 방식·지정가가 모두 같아야 나간다. 번호는 한 번 쓰면 없어지고, 서버를 다시 켜도 없어진다.
자동매매와 손절·익절 주문은 실전 자동매매 시작 때 따로 확인을 받으므로 여기를 거치지 않는다."""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from backend.services.market_data import MarketError

CONFIRM_TTL_SECONDS = 90


@dataclass(frozen=True)
class _Pending:
    code: str
    side: str
    quantity: int
    order_type: str
    limit_price: int | None
    deadline: float


_pending: dict[str, _Pending] = {}
_lock = threading.Lock()


def issue_confirmation(*, code: str, side: str, quantity: int, order_type: str, limit_price: int | None) -> tuple[str, datetime]:
    token = secrets.token_urlsafe(16)
    now = time.monotonic()
    with _lock:
        for key in [key for key, item in _pending.items() if item.deadline <= now]:
            del _pending[key]
        _pending[token] = _Pending(code, side, quantity, order_type, limit_price, now + CONFIRM_TTL_SECONDS)
    return token, datetime.now(timezone.utc) + timedelta(seconds=CONFIRM_TTL_SECONDS)


def consume_confirmation(
    token: str | None,
    *,
    code: str,
    side: str,
    quantity: int | None,
    order_type: str,
    limit_price: int | None,
) -> int:
    """맞는 확인 번호면 없애고 확인 때의 수량을 돌려준다."""
    if not token:
        raise MarketError(
            "실전 주문은 먼저 「주문 확인」으로 점검한 뒤, 확인 결과에서 「이대로 실전 주문」을 눌러야 나갑니다.",
            409,
        )
    with _lock:
        pending = _pending.pop(token, None)
    if pending is None or pending.deadline <= time.monotonic():
        raise MarketError(
            f"실전 주문 확인이 없거나 {CONFIRM_TTL_SECONDS}초가 지났습니다. 「주문 확인」을 다시 눌러 주세요.", 409
        )
    same = (
        pending.code == code
        and pending.side == side
        and pending.order_type == order_type
        and pending.limit_price == limit_price
        and (quantity is None or pending.quantity == quantity)
    )
    if not same:
        raise MarketError("확인한 주문과 내용(종목·방향·수량·주문 방식·가격)이 달라 실전 주문을 내지 않았습니다. 다시 확인해 주세요.", 409)
    return pending.quantity


def clear_confirmations() -> None:
    with _lock:
        _pending.clear()
