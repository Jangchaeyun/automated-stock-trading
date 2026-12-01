"""증권사와 상관없는 공통 결과 형식. 금액은 원 단위 정수다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime


class BrokerError(Exception):
    """증권사 호출 실패. rejected는 증권사가 응답으로 거절한 경우, uncertain은 결과를 알 수 없는 경우다."""

    def __init__(self, message: str, *, code: str = "", rejected: bool = False, uncertain: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.rejected = rejected
        self.uncertain = uncertain


@dataclass(frozen=True)
class DailyBar:
    day: date
    open: int
    high: int
    low: int
    close: int
    volume: int


@dataclass(frozen=True)
class OrderReceipt:
    order_no: str
    org_no: str
    ordered_at: str
    message: str


@dataclass(frozen=True)
class Holding:
    code: str
    name: str
    quantity: int
    orderable: int
    avg_price: int
    last_price: int
    eval_amount: int
    pnl: int
    purchase_amount: int = 0
    pnl_rate: float = 0.0
    change_rate: float = 0.0
    today_buy_qty: int = 0
    today_sell_qty: int = 0


@dataclass(frozen=True)
class Balance:
    cash: int
    stock_value: int
    total_value: int
    pnl: int
    holdings: list[Holding]
    next_day_cash: int = 0
    settlement_cash: int = 0
    purchase_amount: int = 0
    net_asset: int = 0
    previous_total: int = 0
    asset_change: int = 0
    asset_change_rate: float = 0.0
    today_buy_amount: int = 0
    today_sell_amount: int = 0
    today_cost: int = 0


@dataclass(frozen=True)
class RealizedProfit:
    start: date
    end: date
    realized: int
    rate: float
    buy_amount: int
    sell_amount: int
    fee: int
    tax: int
    trades: int


@dataclass(frozen=True)
class OrderFill:
    order_no: str
    order_day: date
    order_time: str
    code: str
    name: str
    side: str
    ordered: int
    filled: int
    filled_amount: int
    avg_price: int
    remaining: int | None
    rejected: int
    cancelled: bool
    org_no: str = ""
    original_order_no: str = ""
    order_price: int = 0
    order_kind: str = ""
    cancel_confirmed: int = 0


@dataclass(frozen=True)
class BuyingPower:
    cash: int
    amount: int
    quantity: int
    unit_price: int


@dataclass(frozen=True)
class QuoteDetail:
    code: str
    price: int
    change: int
    change_rate: float
    volume: int
    trade_amount: int
    open: int
    high: int
    low: int
    upper_limit: int
    lower_limit: int
    base_price: int
    tick_size: int
    market_name: str
    halted: bool
    liquidation: bool
    administrative: bool
    caution: bool
    short_overheat: bool
    warning_code: str
    status_code: str


@dataclass(frozen=True)
class TokenStatus:
    issued: bool
    expires_at: datetime | None
