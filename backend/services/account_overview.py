"""KIS 잔고를 대시보드용 숫자로 묶는다. 값마다 어디서 왔는지 같이 돌려준다.

- 예수금·D+1·D+2·총평가·매입합계·평가손익·순자산·전일 대비: 주식잔고조회(output2)
- 주문가능현금: 매수가능조회(inquire-psbl-order)의 ord_psbl_cash. 종목과 무관한 계좌 값이라 대표 종목으로 묻는다
- 실현손익: 실전은 KIS 기간별매매손익(TTTC8715R), 모의는 KIS가 지원하지 않아 앱에 기록된 KIS 체결로 계산
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from backend.brokers.base import ORDER_MARKET
from backend.brokers.types import BrokerError, Holding
from backend.services.daily_summary import filled_side_names
from backend.services.kis_market import kis_client
from backend.services.market_data import KST, MarketError, kst_today
from backend.services.paper_orders import (
    ROUTE_LOCAL,
    TARGET_PAPER,
    _account,
    kis_balance,
    normalize_target,
    read_route,
    route_mode,
)
from backend.services.performance import realized_between

ORDERABLE_PROBE_CODE = "005930"
REALIZED_DAYS = 30


@dataclass(frozen=True)
class HoldingView:
    code: str
    name: str
    quantity: int
    orderable: int
    avg_price: int
    last_price: int
    purchase_amount: int
    eval_amount: int
    pnl: int
    pnl_rate: float
    change_rate: float
    weight: float
    today_buy_qty: int
    today_sell_qty: int


@dataclass(frozen=True)
class AccountOverview:
    target: str
    mode: str
    account: str
    fetched_at: datetime
    total_asset: int
    net_asset: int
    deposit: int
    next_day_cash: int
    settlement_cash: int
    orderable_cash: int | None
    purchase_amount: int
    eval_amount: int
    eval_pnl: int
    eval_return_rate: float
    realized_pnl: int | None
    realized_rate: float | None
    realized_source: str
    realized_start: date
    realized_end: date
    previous_total: int
    asset_change: int
    asset_change_rate: float
    today_buy_amount: int
    today_sell_amount: int
    today_cost: int
    today_buy_names: list[str]
    today_sell_names: list[str]
    holding_count: int
    holdings: list[HoldingView]
    notes: list[str]


def account_overview(
    db: Session,
    target: str = TARGET_PAPER,
    *,
    realized_days: int = REALIZED_DAYS,
    summary: bool = True,
) -> AccountOverview:
    """summary=False면 잔고 한 번만 묻고 주문가능현금·실현손익은 비워 둔다(보유 종목만 필요할 때)."""
    normalized = normalize_target(target)
    route = read_route(normalized)
    if route == ROUTE_LOCAL:
        raise MarketError("KIS 브로커가 아니어서 증권사 잔고가 없습니다. 로컬 모의 보유는 주문 화면에서 확인해 주세요.", 409)
    if realized_days < 1 or realized_days > 365:
        raise MarketError("실현손익 기간은 1~365일입니다.", 422)
    mode = route_mode(route)
    client = kis_client(mode)
    balance = kis_balance(db, mode)
    fetched_at = datetime.now(KST)
    notes: list[str] = []

    end = kst_today()
    start = end - timedelta(days=realized_days - 1)
    orderable: int | None = None
    realized: int | None = None
    rate: float | None = None
    source = ""
    if summary:
        if mode == "live":
            try:
                profit = client.realized_profit(start, end)
                realized, rate = profit.realized, profit.rate
                source = "KIS 기간별매매손익(수수료·세금 반영)"
            except BrokerError as error:
                source = "KIS 실현손익 조회 실패"
                notes.append(f"실현손익을 받지 못했습니다. {error.message}")
        else:
            realized = realized_between(db, normalized, start, end)
            source = "앱에 기록된 KIS 모의 체결 기준(KIS 모의투자는 실현손익 조회를 지원하지 않음, 수수료·세금 제외)"
        probe = balance.holdings[0].code if balance.holdings else ORDERABLE_PROBE_CODE
        try:
            orderable = client.buying_power(probe, 0, ORDER_MARKET).cash
        except BrokerError as error:
            notes.append(f"주문가능현금을 받지 못했습니다. {error.message}")

    eval_total = sum(item.eval_amount for item in balance.holdings)
    holdings = [_holding_view(item, eval_total) for item in balance.holdings]
    holdings.sort(key=lambda item: item.eval_amount, reverse=True)
    # 전량 매도된 종목도 보이도록 앱 체결 기록으로 오늘 매수·매도 이름을 붙인다.
    buy_names, sell_names = filled_side_names(db, _account(db).id, mode, kst_today())
    return AccountOverview(
        target=normalized,
        mode=mode,
        account=client.account_label(),
        fetched_at=fetched_at,
        total_asset=balance.total_value,
        net_asset=balance.net_asset,
        deposit=balance.cash,
        next_day_cash=balance.next_day_cash,
        settlement_cash=balance.settlement_cash,
        orderable_cash=orderable,
        purchase_amount=balance.purchase_amount,
        eval_amount=balance.stock_value,
        eval_pnl=balance.pnl,
        eval_return_rate=round(balance.pnl / balance.purchase_amount * 100, 2) if balance.purchase_amount else 0.0,
        realized_pnl=realized,
        realized_rate=rate,
        realized_source=source,
        realized_start=start,
        realized_end=end,
        previous_total=balance.previous_total,
        asset_change=balance.asset_change,
        asset_change_rate=balance.asset_change_rate,
        today_buy_amount=balance.today_buy_amount,
        today_sell_amount=balance.today_sell_amount,
        today_cost=balance.today_cost,
        today_buy_names=buy_names,
        today_sell_names=sell_names,
        holding_count=len(holdings),
        holdings=holdings,
        notes=notes,
    )


def _holding_view(item: Holding, eval_total: int) -> HoldingView:
    purchase = item.purchase_amount or item.avg_price * item.quantity
    return HoldingView(
        code=item.code,
        name=item.name,
        quantity=item.quantity,
        orderable=item.orderable,
        avg_price=item.avg_price,
        last_price=item.last_price,
        purchase_amount=purchase,
        eval_amount=item.eval_amount,
        pnl=item.pnl,
        pnl_rate=item.pnl_rate if item.pnl_rate else (round(item.pnl / purchase * 100, 2) if purchase else 0.0),
        change_rate=item.change_rate,
        weight=round(item.eval_amount / eval_total * 100, 2) if eval_total else 0.0,
        today_buy_qty=item.today_buy_qty,
        today_sell_qty=item.today_sell_qty,
    )
