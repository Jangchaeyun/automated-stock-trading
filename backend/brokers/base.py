"""증권사 연결 규약. 다른 증권사를 붙일 때는 이 메서드만 구현하면 서비스 코드를 바꾸지 않아도 된다."""

from __future__ import annotations

from datetime import date
from typing import Protocol

from backend.brokers.types import (
    Balance,
    BuyingPower,
    DailyBar,
    OrderFill,
    OrderReceipt,
    QuoteDetail,
    RealizedProfit,
    TokenStatus,
)

ORDER_MARKET = "market"
ORDER_LIMIT = "limit"


class BrokerService(Protocol):
    provider: str
    mode: str

    def token_status(self) -> TokenStatus: ...

    def access_token(self) -> str: ...

    def quote(self, code: str) -> int: ...

    def quote_detail(self, code: str) -> QuoteDetail: ...

    def approval_key(self) -> str: ...

    def realized_profit(self, start: date, end: date) -> RealizedProfit: ...

    def daily_bars(self, code: str, start: date, end: date) -> list[DailyBar]: ...

    def balance(self) -> Balance: ...

    def order_fills(self, start: date, end: date) -> list[OrderFill]: ...

    def buying_power(self, code: str, price: int, order_type: str = ORDER_MARKET) -> BuyingPower: ...

    def order_cash(self, side: str, code: str, quantity: int, price: int | None = None) -> OrderReceipt: ...

    def cancel_order(self, org_no: str, order_no: str, quantity: int, order_type: str) -> OrderReceipt: ...

    def modify_order(self, org_no: str, order_no: str, quantity: int, price: int) -> OrderReceipt: ...

    def account_label(self) -> str: ...
