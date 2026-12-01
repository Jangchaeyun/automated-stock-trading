"""계좌 연결 상태. 기본은 저장된 정보만 보고, check=True일 때만 증권사에 잔고를 한 번 물어 연결을 확인한다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from backend.brokers.kis import KisApiError
from backend.services.broker_service import broker_configured, get_broker
from backend.services.live_gate import live_status
from backend.services.market_data import KST, MarketError
from backend.services.paper_orders import ROUTE_LOCAL, TARGET_LIVE, _account, broker_route, normalize_target
from backend.utils.config import get_settings


@dataclass(frozen=True)
class AccountStatus:
    target: str
    provider: str
    route: str
    configured: bool
    account: str | None
    enabled: bool
    approved: bool
    token_valid: bool
    token_expires_at: datetime | None
    checked: bool
    connected: bool | None
    message: str
    checked_at: datetime


def account_status(db: Session, target: str, *, check: bool = False) -> AccountStatus:
    target = normalize_target(target)
    settings = get_settings()
    route = broker_route(target)
    now = datetime.now(KST)
    approved = target == TARGET_LIVE and live_status(db, _account(db)).approved
    enabled = settings.live_switch_on if target == TARGET_LIVE else True
    if route == ROUTE_LOCAL:
        return AccountStatus(
            target, "local", route, True, None, True, False, False, None, False, None,
            "로컬 모의체결입니다. 증권사에 연결하지 않고 저장된 종가로 체결합니다.", now,
        )
    mode = "live" if target == TARGET_LIVE else "paper"
    if not broker_configured(mode):
        return AccountStatus(
            target, settings.broker_provider, route, False, None, enabled, approved, False, None, False, False,
            "계좌 키가 .env에 없습니다.", now,
        )
    broker = get_broker(mode)
    token = broker.token_status()
    connected: bool | None = None
    message = "저장된 정보만 확인했습니다. 「연결 확인」을 누르면 증권사에 잔고를 한 번 물어봅니다."
    if target == TARGET_LIVE and not enabled:
        message = "실전 스위치가 꺼져 있어 연결하지 않습니다."
    elif check:
        try:
            broker.balance()
        except KisApiError as error:
            connected = False
            message = f"연결하지 못했습니다. {error.message}"
        except MarketError as error:
            connected = False
            message = f"연결하지 못했습니다. {error.message}"
        else:
            connected = True
            message = "증권사 잔고 조회에 성공했습니다."
        token = broker.token_status()
    return AccountStatus(
        target=target,
        provider=broker.provider,
        route=route,
        configured=True,
        account=broker.account_label(),
        enabled=enabled,
        approved=approved,
        token_valid=token.issued,
        token_expires_at=token.expires_at,
        checked=check and enabled,
        connected=connected,
        message=message,
        checked_at=now,
    )
