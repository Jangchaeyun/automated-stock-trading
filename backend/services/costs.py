"""매매 비용(수수료·세금) 추정. 실제 청구액과는 조금 다를 수 있어 '예상'으로만 보여 준다."""

from __future__ import annotations

from decimal import Decimal

from backend.utils.config import get_settings

COST_NOTE = (
    "수수료와 세금은 설정한 비율로 계산한 예상값입니다. 실제 청구액은 증권사·이벤트·세법에 따라 달라질 수 있습니다. "
    "비율은 .env의 FEE_RATE_PERCENT, SELL_TAX_RATE_PERCENT로 바꿀 수 있습니다."
)


def fee_for(amount: int, rate_percent: float | None = None) -> int:
    """거래 금액에 수수료율을 곱해 원 단위로 버린다. 수수료는 사고팔 때 모두 낸다."""
    if amount <= 0:
        return 0
    rate = get_settings().fee_rate_percent if rate_percent is None else rate_percent
    return _percent_of(amount, rate)


def tax_for(side: str, amount: int, rate_percent: float | None = None) -> int:
    """증권거래세(농어촌특별세 포함). 파는 거래에만 붙는다."""
    if side != "sell" or amount <= 0:
        return 0
    rate = get_settings().sell_tax_rate_percent if rate_percent is None else rate_percent
    return _percent_of(amount, rate)


def costs_for(side: str, price: int, quantity: int) -> tuple[int, int]:
    """(수수료, 세금)을 돌려준다."""
    amount = int(price) * int(quantity)
    return fee_for(amount), tax_for(side, amount)


def _percent_of(amount: int, rate_percent: float) -> int:
    """소수 오차 없이 계산해 원 단위로 버린다."""
    return max(int(Decimal(int(amount)) * Decimal(str(rate_percent)) / Decimal(100)), 0)
