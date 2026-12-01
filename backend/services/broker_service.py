"""설정에 맞는 증권사 구현을 고른다. 지금 확인된 구현은 한국투자증권(kis) 하나다."""

from __future__ import annotations

from backend.brokers.base import BrokerService
from backend.brokers.kis import KisClient
from backend.services.kis_keys import current_credentials
from backend.services.market_data import MarketError
from backend.utils.config import get_settings

PROVIDERS = ("kis",)


def get_broker(mode: str) -> BrokerService:
    """요청(또는 자동매매 실행기)이 정한 계정의 KIS 키로 클라이언트를 만든다."""
    settings = get_settings()
    provider = settings.broker_provider.strip().lower()
    if provider not in PROVIDERS:
        raise MarketError(f"지원하지 않는 증권사입니다: {provider}. 지금은 kis(한국투자증권)만 연결되어 있습니다.", 409)
    credentials = current_credentials(mode)
    if credentials is None:
        if mode == "live":
            raise MarketError("이 계정의 실전 KIS 키가 없습니다. 계좌 화면의 「KIS 키」에서 실전 키를 저장해 주세요.", 409)
        raise MarketError("이 계정의 모의투자 KIS 키가 없습니다. 계좌 화면의 「KIS 키」에서 모의투자 키를 저장해 주세요.", 409)
    return KisClient(credentials, token_dir=settings.token_dir)


def broker_configured(mode: str) -> bool:
    return current_credentials(mode) is not None
