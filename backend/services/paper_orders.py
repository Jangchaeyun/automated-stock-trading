"""주문 접수·한도·체결 경로.

경로
  local-paper  저장된 종가로 즉시 모의 체결
  kis-paper    한국투자증권 모의투자
  kis-live     실전 — place 직전 live_gate.require_live(side) 필수

공통 안전: 1회 금액·하루 매수·최대 투자·거래정지·가격 급변·idempotency_key.
금액은 원 단위 정수. 상태 머신은 sending → submitted/partial/filled/… 또는 unknown.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, object_session

from backend.brokers.kis import KisApiError, KisBalance
from backend.brokers.types import BuyingPower, QuoteDetail
from backend.models.tables import Account, Fill, Order, Position, RiskLimit, TradingSetting
from backend.services.current_user import CURRENT_ACCOUNT_ID
from backend.services.kis_market import fetch_balance, kis_client
from backend.services.kis_keys import credentials_for_account, current_credentials
from backend.services.live_gate import require_live, sync_live_flag
from backend.services.market_data import KST, MarketError, _active_symbol, from_storage_utc, list_candles
from backend.services.stocks import order_block
from backend.utils.config import get_settings

ACCOUNT_RISK_SYMBOL = ""
LIVE_RISK_SYMBOL = "@live"
TARGET_PAPER = "paper"
TARGET_LIVE = "live"
TARGETS = (TARGET_PAPER, TARGET_LIVE)
ROUTE_LOCAL = "local-paper"
ROUTE_KIS_PAPER = "kis-paper"
ROUTE_KIS_LIVE = "kis-live"
COUNTED_BUY_STATUSES = ("filled", "partial", "sending", "submitted", "unknown", "cancel_requested")
KIS_PENDING_STATUSES = ("submitted", "partial", "cancel_requested")
OPEN_STATUSES = ("sending", "submitted", "partial", "unknown", "cancel_requested")
OPEN_STATUS_LABELS = {
    "sending": "보내는 중",
    "submitted": "접수",
    "partial": "일부 체결",
    "unknown": "결과 확인 필요",
    "cancel_requested": "취소 요청",
}
ORDER_TYPES = ("market", "limit")
DEFAULT_ORDER_AMOUNT = 1_000_000
DEFAULT_STOP_LOSS_PERCENT = Decimal("5")
DEFAULT_TAKE_PROFIT_PERCENT = Decimal("10")
DEFAULT_MAX_DAILY_BUYS = 3
LIVE_DEFAULTS = {
    "order_amount": 200_000,
    "max_quantity": 1,
    "stop_loss_percent": DEFAULT_STOP_LOSS_PERCENT,
    "take_profit_percent": DEFAULT_TAKE_PROFIT_PERCENT,
    "max_daily_buys": 1,
}


@dataclass(frozen=True)
class PaperOrderView:
    order: Order
    duplicate: bool
    cash: int
    position_quantity: int


@dataclass(frozen=True)
class PositionView:
    symbol_code: str
    quantity: int
    avg_price: int
    last_price: int | None
    unrealized_pnl: int | None


def current_account(db: Session) -> Account | None:
    """요청한 사용자의 계정. 요청 밖(자동매매 실행기 등)에서는 첫 번째 계정을 쓴다."""
    account_id = CURRENT_ACCOUNT_ID.get()
    if account_id is not None:
        return db.get(Account, account_id)
    return db.scalars(select(Account).order_by(Account.id)).first()


def ensure_risk_limit(db: Session, target: str = TARGET_PAPER, account: Account | None = None) -> RiskLimit | None:
    db.flush()
    account = account or current_account(db)
    if account is None:
        return None
    row = _risk_row(db, account.id, target)
    if row is None:
        if target == TARGET_LIVE:
            row = RiskLimit(account_id=account.id, symbol_code=LIVE_RISK_SYMBOL, **LIVE_DEFAULTS)
        else:
            row = RiskLimit(
                account_id=account.id,
                symbol_code=ACCOUNT_RISK_SYMBOL,
                order_amount=DEFAULT_ORDER_AMOUNT,
                max_quantity=None,
                stop_loss_percent=DEFAULT_STOP_LOSS_PERCENT,
                take_profit_percent=DEFAULT_TAKE_PROFIT_PERCENT,
                max_daily_buys=DEFAULT_MAX_DAILY_BUYS,
            )
        db.add(row)
        db.flush()
    return row


def get_risk_limit(db: Session, target: str = TARGET_PAPER) -> RiskLimit:
    _account(db)
    row = ensure_risk_limit(db, normalize_target(target))
    if row is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    db.commit()
    return row


def update_risk_limit(
    db: Session,
    *,
    order_amount: int,
    max_quantity: int | None,
    stop_loss_percent: float,
    take_profit_percent: float,
    max_daily_buys: int,
    target: str = TARGET_PAPER,
) -> RiskLimit:
    _account(db)
    row = ensure_risk_limit(db, normalize_target(target))
    if row is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    row.order_amount = _order_amount(order_amount)
    row.max_quantity = _max_quantity(max_quantity)
    row.stop_loss_percent = _percent("손절", stop_loss_percent, maximum=Decimal("50"))
    row.take_profit_percent = _percent("익절", take_profit_percent, maximum=Decimal("200"))
    row.max_daily_buys = _daily_buys(max_daily_buys)
    db.commit()
    return row


def notify_trade(
    db: Session,
    order: Order,
    *,
    event: str,
    quote_price: int | None = None,
    fill_quantity: int | None = None,
    fill_price: int | None = None,
) -> None:
    """매수·매도 주문/체결을 알림으로 남긴다. 실패해도 주문 자체는 막지 않는다."""
    from backend.services.trading_settings import log_event

    try:
        action = "매수" if order.side == "buy" else "매도"
        mode_label = "실전" if order.mode == "live" else "모의투자"
        try:
            name = _active_symbol(db, order.symbol_code).name
        except MarketError:
            name = order.symbol_code
        qty = fill_quantity if fill_quantity is not None else order.quantity
        price = fill_price if fill_price is not None else (order.price or quote_price)
        price_text = f"{price:,}원" if price else "가격 확인 중"
        if event == "filled":
            message = f"{mode_label} {action} 체결 · {name}({order.symbol_code}) {qty}주 · {price_text}"
        elif event == "partial":
            message = f"{mode_label} {action} 일부 체결 · {name}({order.symbol_code}) {qty}주 · {price_text}"
        else:
            order_type = "지정가" if order.order_type == "limit" else "시장가"
            message = f"{mode_label} {action} 주문 · {name}({order.symbol_code}) {qty}주 · {order_type} · 기준가 {price_text}"
        log_event(db, "info", "order", message)
    except Exception:
        # 알림 실패가 주문을 되돌리면 안 된다.
        return


def place_order(
    db: Session,
    code: str,
    *,
    side: str,
    quantity: int | None,
    idempotency_key: str,
    message_prefix: str = "",
    allow_when_halted: bool = False,
    strategy_id: int | None = None,
    target: str = TARGET_PAPER,
    order_type: str = "market",
    limit_price: int | None = None,
    amount: int | None = None,
) -> PaperOrderView:
    """quantity가 없으면 amount를 기준 가격(지정가 또는 주문 직전 현재가)으로 나눠 수량을 정한다."""
    account = _account(db)
    route = order_route(db, account, target)
    if not allow_when_halted and not account.new_orders_allowed:
        raise MarketError("새 주문이 중지되어 있습니다. 주문 재개를 눌러 주세요.", 409)
    normalized_side = _side(side)
    if normalize_target(target) == TARGET_LIVE:
        require_live(db, account, normalized_side)
    normalized_quantity = _quantity_or_amount(quantity, amount, normalized_side)
    normalized_type, normalized_limit = _order_type(order_type, limit_price)
    key = _idempotency_key(idempotency_key)
    existing = db.scalars(select(Order).where(Order.idempotency_key == key)).first()
    if existing is not None:
        return _view(db, existing, account, duplicate=True)
    if route != ROUTE_LOCAL:
        return _submit_kis(
            db,
            account,
            route,
            code,
            side=normalized_side,
            quantity=normalized_quantity,
            key=key,
            message_prefix=message_prefix,
            strategy_id=strategy_id,
            limit_price=normalized_limit,
            amount=amount,
        )
    if normalized_type == "limit":
        raise MarketError("로컬 모의체결은 시장가만 됩니다. 지정가는 ORDER_BROKER=kis(KIS 모의투자)나 실전 계좌에서 낼 수 있습니다.", 409)

    price, _bar_time = _latest_close(db, code)
    if normalized_quantity is None:
        normalized_quantity = quantity_for_amount(amount, price)
    risk = ensure_risk_limit(db)
    position = _position(db, account.id, code, create=False)
    held = position.quantity if position is not None else 0
    if normalized_side == "buy":
        _check_buy(db, account, risk, price, normalized_quantity)
        pnl = None
    else:
        if held < normalized_quantity:
            raise MarketError(f"보유 수량이 {held}주라 {normalized_quantity}주를 팔 수 없습니다.", 409)
        pnl = (price - position.avg_price) * normalized_quantity

    order = Order(
        account_id=account.id,
        symbol_code=_latest_symbol_code(db, code),
        side=normalized_side,
        order_type="market",
        quantity=normalized_quantity,
        price=price,
        status="filled",
        idempotency_key=key,
        broker_order_id=None,
        mode="paper",
        strategy_id=strategy_id,
        message=_fill_message(normalized_side, price, pnl, message_prefix),
    )
    db.add(order)
    db.flush()
    db.add(Fill(order_id=order.id, price=price, quantity=normalized_quantity, filled_at=datetime.now(timezone.utc)))
    _apply_fill(db, account, code, normalized_side, price, normalized_quantity)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raced = db.scalars(select(Order).where(Order.idempotency_key == key)).first()
        if raced is not None:
            fresh = _account(db)
            return _view(db, raced, fresh, duplicate=True)
        _halt_new_orders(db)
        raise MarketError("모의 체결을 저장하지 못했습니다. 새 주문을 중지했습니다.", 409) from None
    view = _view(db, order, account, duplicate=False)
    notify_trade(db, order, event="filled")
    return view


def route_mode(route: str) -> str:
    return "live" if route == ROUTE_KIS_LIVE else "paper"


def broker_route(target: str = TARGET_PAPER) -> str:
    """승인 여부와 상관없이 그 계좌가 가리키는 경로. 조회 화면에서만 쓴다."""
    settings = get_settings()
    if normalize_target(target) == TARGET_LIVE:
        return ROUTE_KIS_LIVE
    if settings.broker == "kis" and current_credentials("paper") is not None:
        return ROUTE_KIS_PAPER
    return ROUTE_LOCAL


def read_route(target: str = TARGET_PAPER) -> str:
    """조회용 경로. 실전은 승인 없이 읽을 수 있지만 스위치는 켜져 있어야 한다."""
    route = broker_route(target)
    if route == ROUTE_KIS_LIVE and not get_settings().live_switch_on:
        raise MarketError(
            "실전 계좌가 꺼져 있습니다. .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾸고 서버를 다시 켜 주세요.",
            409,
        )
    return route


def kis_balance(db: Session | None, mode: str) -> KisBalance:
    """잔고 조회는 주문을 내지 않는다. 실패해도 신규 주문을 멈추지 않고, 호출한 자동매매 실행만 건너뛴다.
    (예전에는 5xx면 계좌 전체 신규 주문을 멈췄는데, 초당 호출 제한도 5xx로 와서 멀쩡한 계좌가 멈추는 문제가 있었다.)"""
    return fetch_balance(mode)


def kis_orderable(db: Session, mode: str) -> dict[str, int]:
    return {item.code: item.orderable for item in kis_balance(db, mode).holdings}


def order_route(db: Session, account: Account, target: str = TARGET_PAPER) -> str:
    settings = get_settings()
    if normalize_target(target) == TARGET_LIVE:
        require_live(db, account)
        return ROUTE_KIS_LIVE
    sync_live_flag(db, account)
    if account.mode != "paper":
        raise MarketError("모의계좌가 아니어서 주문하지 않습니다.", 409)
    if settings.broker == "kis":
        if credentials_for_account(db, account, "paper") is None:
            raise MarketError(
                "ORDER_BROKER=kis인데 이 계정의 KIS 모의투자 키가 없습니다. 계좌 화면의 「KIS 키」에서 모의투자 키를 저장해 주세요.",
                409,
            )
        return ROUTE_KIS_PAPER
    return ROUTE_LOCAL


@dataclass
class PreparedOrder:
    route: str
    mode: str
    code: str
    name: str
    side: str
    order_type: str
    limit_price: int | None
    price: int
    basis: int
    quantity: int
    detail: QuoteDetail | None = None
    buying_power: BuyingPower | None = None
    sellable: int | None = None
    invested: int | None = None
    max_invest: int | None = None
    blocks: list[str] = field(default_factory=list)


def prepare_kis_order(
    db: Session,
    account: Account,
    route: str,
    code: str,
    *,
    side: str,
    quantity: int | None,
    amount: int | None = None,
    limit_price: int | None = None,
    collect: bool = False,
) -> PreparedOrder:
    """KIS 주문 전 확인. collect=False면 첫 문제에서 멈추고, True면 주문 확인 화면용으로 모두 모은다.
    KIS 연결 실패(5xx)는 collect여도 바로 올린다."""
    symbol = _active_symbol(db, code)
    mode = route_mode(route)
    label = "실전" if mode == "live" else "모의투자"
    client = kis_client(mode)
    try:
        detail = client.quote_detail(symbol.code)
    except KisApiError as error:
        if not error.rejected:
            _halt_new_orders(db)
            raise MarketError(f"KIS 현재가를 받지 못해 주문하지 않았습니다. 새 주문을 중지했습니다. {error.message}", 502) from error
        raise MarketError(f"KIS 현재가 조회가 거절되어 주문하지 않았습니다. {error.message}", 409) from error
    basis = detail.price if limit_price is None else limit_price
    plan = PreparedOrder(
        route=route,
        mode=mode,
        code=symbol.code,
        name=symbol.name,
        side=side,
        order_type="market" if limit_price is None else "limit",
        limit_price=limit_price,
        price=detail.price,
        basis=basis,
        quantity=quantity or 0,
        detail=detail,
        max_invest=max_invest_for(account, mode),
    )

    def check(step) -> None:
        try:
            step()
        except MarketError as error:
            if not collect or error.status_code >= 500:
                raise
            plan.blocks.append(error.message)

    def tradable() -> None:
        blocked = order_block(db, detail, side)
        if blocked:
            raise MarketError(f"주문하지 않았습니다. {blocked}", 409)

    def resolve_quantity() -> None:
        plan.quantity = quantity_for_amount(amount, basis)

    check(tradable)
    if limit_price is not None:
        check(lambda: _check_limit_range(detail, limit_price))
    if quantity is None:
        check(resolve_quantity)
    count = plan.quantity
    if side == "buy" and count > 0:
        check(lambda: _check_kis_buy(db, account, ensure_risk_limit(db, mode), basis, count, mode))
    check(lambda: _wait_for_previous(db, account, mode, symbol.code, side))
    if count < 1:
        return plan
    if side == "buy":

        def invest_limit() -> None:
            plan.invested = kis_balance(db, mode).stock_value
            if plan.invested + basis * count > plan.max_invest:
                raise MarketError(
                    f"{label} 최대 투자 금액 {plan.max_invest:,}원을 넘습니다. "
                    f"KIS {label} 주식 평가금액 {plan.invested:,}원에 이번 주문 {basis * count:,}원을 더하면 초과합니다.",
                    409,
                )

        def power() -> None:
            plan.buying_power = _buying_power(db, client, symbol.code, basis, plan.order_type)
            if plan.buying_power.quantity < count:
                raise MarketError(
                    f"KIS {label} 주문 가능 금액이 부족합니다. 미수 없이 {plan.buying_power.quantity:,}주"
                    f"(주문가능현금 {plan.buying_power.cash:,}원)까지 살 수 있는데 {count:,}주를 주문했습니다.",
                    409,
                )

        check(invest_limit)
        check(power)
    else:

        def sellable() -> None:
            plan.sellable = kis_orderable(db, mode).get(symbol.code, 0)
            if plan.sellable < count:
                raise MarketError(f"KIS {label} 주문가능 수량이 {plan.sellable}주라 {count}주를 팔 수 없습니다.", 409)

        check(sellable)
    return plan


def check_order(
    db: Session,
    code: str,
    *,
    side: str,
    quantity: int | None,
    amount: int | None = None,
    target: str = TARGET_PAPER,
    order_type: str = "market",
    limit_price: int | None = None,
) -> PreparedOrder:
    """주문을 내지 않고 같은 확인만 돌려 막히는 이유를 모두 모은다."""
    account = _account(db)
    route = order_route(db, account, target)
    normalized_side = _side(side)
    if normalize_target(target) == TARGET_LIVE:
        require_live(db, account, normalized_side)
    normalized_quantity = _quantity_or_amount(quantity, amount, normalized_side)
    normalized_type, normalized_limit = _order_type(order_type, limit_price)
    halted = [] if account.new_orders_allowed else ["새 주문이 중지되어 있습니다. 주문 재개를 눌러 주세요."]
    if route != ROUTE_LOCAL:
        plan = prepare_kis_order(
            db,
            account,
            route,
            code,
            side=normalized_side,
            quantity=normalized_quantity,
            amount=amount,
            limit_price=normalized_limit,
            collect=True,
        )
        plan.blocks[:0] = halted
        db.commit()
        return plan
    if normalized_type == "limit":
        raise MarketError("로컬 모의체결은 시장가만 됩니다. 지정가는 ORDER_BROKER=kis(KIS 모의투자)나 실전 계좌에서 낼 수 있습니다.", 409)
    symbol = _active_symbol(db, code)
    price, _bar_time = _latest_close(db, symbol.code)
    plan = PreparedOrder(
        route=route,
        mode="paper",
        code=symbol.code,
        name=symbol.name,
        side=normalized_side,
        order_type="market",
        limit_price=None,
        price=price,
        basis=price,
        quantity=normalized_quantity or 0,
        max_invest=account.max_invest_amount,
        blocks=halted,
    )
    try:
        if normalized_quantity is None:
            plan.quantity = quantity_for_amount(amount, price)
        position = _position(db, account.id, symbol.code, create=False)
        plan.sellable = position.quantity if position is not None else 0
        plan.invested = _invested(db, account.id)
        if normalized_side == "buy":
            _check_buy(db, account, ensure_risk_limit(db), price, plan.quantity)
        elif plan.sellable < plan.quantity:
            raise MarketError(f"보유 수량이 {plan.sellable}주라 {plan.quantity}주를 팔 수 없습니다.", 409)
    except MarketError as error:
        if error.status_code >= 500:
            raise
        plan.blocks.append(error.message)
    db.commit()
    return plan


def quantity_for_amount(amount: int | None, price: int) -> int:
    if amount is None:
        raise MarketError("수량이나 주문 금액 중 하나를 넣어 주세요.", 422)
    if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1 or amount > 1_000_000_000:
        raise MarketError("주문 금액은 1원 이상 10억원 이하입니다.", 422)
    if price < 1:
        raise MarketError("기준 가격이 없어 수량을 계산하지 못했습니다.", 409)
    quantity = amount // price
    if quantity < 1:
        raise MarketError(f"주문 금액 {amount:,}원으로는 1주({price:,}원)도 살 수 없습니다.", 409)
    return min(quantity, 1_000_000)


def _check_limit_range(detail: QuoteDetail, limit_price: int) -> None:
    if detail.upper_limit > 0 and limit_price > detail.upper_limit:
        raise MarketError(f"지정가 {limit_price:,}원이 오늘 상한가 {detail.upper_limit:,}원보다 높습니다.", 409)
    if detail.lower_limit > 0 and limit_price < detail.lower_limit:
        raise MarketError(f"지정가 {limit_price:,}원이 오늘 하한가 {detail.lower_limit:,}원보다 낮습니다.", 409)


def open_orders_today(db: Session, account_id: int, mode: str, code: str, side: str) -> list[Order]:
    start = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    rows = db.scalars(
        select(Order)
        .where(
            Order.account_id == account_id,
            Order.mode == mode,
            Order.symbol_code == code,
            Order.side == side,
            Order.status.in_(OPEN_STATUSES),
        )
        .order_by(Order.id)
    ).all()
    return [row for row in rows if from_storage_utc(row.created_at) >= start]


def _wait_for_previous(db: Session, account: Account, mode: str, code: str, side: str) -> None:
    """같은 종목·같은 방향의 오늘 주문이 체결 확인 전이면 KIS 체결을 한 번 맞춰 보고, 그래도 남아 있으면 막는다.
    정규장 주문은 그날 끝나므로 어제 이전 주문은 보지 않는다."""
    waiting = open_orders_today(db, account.id, mode, code, side)
    if not waiting:
        return
    action = "매수" if side == "buy" else "매도"
    if any(row.broker_order_id for row in waiting):
        from backend.services.kis_account import sync_kis_orders

        try:
            sync_kis_orders(db, target=mode)
        except MarketError as error:
            raise MarketError(f"이전 {action} 주문의 체결을 확인하지 못해 주문하지 않았습니다. {error.message}", 409) from error
        waiting = open_orders_today(db, account.id, mode, code, side)
    if waiting:
        first = waiting[0]
        raise MarketError(
            f"이 종목에 체결 확인 전인 {action} 주문(#{first.id}, {OPEN_STATUS_LABELS.get(first.status, first.status)})이 있어 "
            "주문하지 않았습니다. 체결되거나 취소된 뒤 다시 주문해 주세요.",
            409,
        )


def _submit_kis(
    db: Session,
    account: Account,
    route: str,
    code: str,
    *,
    side: str,
    quantity: int | None,
    key: str,
    message_prefix: str,
    strategy_id: int | None,
    limit_price: int | None = None,
    amount: int | None = None,
) -> PaperOrderView:
    plan = prepare_kis_order(
        db, account, route, code, side=side, quantity=quantity, amount=amount, limit_price=limit_price
    )
    mode = plan.mode
    label = "실전" if mode == "live" else "모의투자"
    client = kis_client(mode)
    symbol = _active_symbol(db, plan.code)
    quantity = plan.quantity
    price = plan.price
    basis = plan.basis
    order_type = plan.order_type

    order = Order(
        account_id=account.id,
        symbol_code=symbol.code,
        side=side,
        order_type=order_type,
        quantity=quantity,
        price=basis,
        limit_price=limit_price,
        status="sending",
        idempotency_key=key,
        broker_order_id=None,
        mode=mode,
        strategy_id=strategy_id,
        message=f"KIS {label}로 보내는 중입니다.",
    )
    db.add(order)
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raced = db.scalars(select(Order).where(Order.idempotency_key == key)).first()
        if raced is not None:
            return _view(db, raced, _account(db), duplicate=True)
        _halt_new_orders(db)
        raise MarketError("주문 기록을 저장하지 못해 KIS로 보내지 않았습니다. 새 주문을 중지했습니다.", 409) from None

    action = "매수" if side == "buy" else "매도"
    prefix = f"{message_prefix} " if message_prefix else ""
    try:
        receipt = client.order_cash(side, symbol.code, quantity, limit_price)
    except KisApiError as error:
        if error.rejected:
            order.status = "rejected"
            order.message = f"{prefix}KIS {label}가 {action} 주문을 거절했습니다. {error.message}".strip()
            db.commit()
            raise MarketError(order.message, 409) from error
        order.status = "unknown"
        order.message = (
            f"{prefix}KIS {label} {action} 주문의 결과를 받지 못했습니다. 접수됐을 수 있으니 KIS에서 확인해 주세요. "
            f"새 주문을 중지했습니다. {error.message}"
        )
        account.new_orders_allowed = False
        db.commit()
        raise MarketError(order.message, 502) from error

    order.status = "submitted"
    order.broker_order_id = receipt.order_no
    order.broker_org_no = receipt.org_no or None
    if limit_price is None:
        order.message = (
            f"{prefix}KIS {label} 시장가 {action} 주문 접수. 주문번호 {receipt.order_no}. "
            f"체결가는 거래소에서 정해지며, 기준 현재가는 {price:,}원입니다. 로컬 현금과 보유 수량은 바꾸지 않았습니다."
        )
    else:
        order.message = (
            f"{prefix}KIS {label} 지정가 {limit_price:,}원 {action} 주문 접수. 주문번호 {receipt.order_no}. "
            f"주문 때 현재가는 {price:,}원입니다. 체결되지 않은 수량은 정정하거나 취소할 수 있습니다."
        )
    db.commit()
    view = _view(db, order, account, duplicate=False)
    notify_trade(db, order, event="submitted", quote_price=price)
    return view


def _buying_power(db: Session, client, code: str, price: int, order_type: str) -> BuyingPower:
    try:
        return client.buying_power(code, price, order_type)
    except KisApiError as error:
        if not error.rejected:
            _halt_new_orders(db)
            raise MarketError(f"KIS 매수가능금액을 확인하지 못해 주문하지 않았습니다. 새 주문을 중지했습니다. {error.message}", 502) from error
        raise MarketError(f"KIS 매수가능조회가 거절되어 주문하지 않았습니다. {error.message}", 409) from error


def _check_kis_buy(db: Session, account: Account, risk: RiskLimit | None, price: int, quantity: int, mode: str) -> None:
    cost = price * quantity
    if risk is not None and risk.max_quantity is not None and quantity > risk.max_quantity:
        raise MarketError(f"주문 수량이 최대 수량 {risk.max_quantity}주를 넘습니다.", 409)
    if risk is not None and risk.order_amount is not None and cost > risk.order_amount:
        raise MarketError(f"1회 주문 금액 {risk.order_amount:,}원을 넘습니다. 현재가 기준 {cost:,}원입니다.", 409)
    if cost > max_invest_for(account, mode):
        raise MarketError("최대 투자 금액을 넘습니다.", 409)
    if risk is not None and risk.max_daily_buys is not None and _buys_today(db, account.id, mode) >= risk.max_daily_buys:
        raise MarketError(f"오늘 매수 횟수가 한도 {risk.max_daily_buys}회에 도달했습니다.", 409)


def resume_orders(db: Session) -> Account:
    account = _account(db)
    account.new_orders_allowed = True
    db.commit()
    return account


def list_orders(db: Session, *, limit: int = 50, target: str | None = None) -> list[Order]:
    account = _account(db)
    if limit < 1 or limit > 200:
        raise MarketError("조회 개수는 1개 이상 200개 이하입니다.", 422)
    query = select(Order).where(Order.account_id == account.id)
    if target is not None:
        query = query.where(Order.mode == normalize_target(target))
    db.commit()
    return list(db.scalars(query.order_by(Order.id.desc()).limit(limit)).all())


def list_positions(db: Session) -> list[PositionView]:
    account = _account(db)
    rows = list(
        db.scalars(
            select(Position).where(Position.account_id == account.id, Position.quantity > 0).order_by(Position.symbol_code)
        ).all()
    )
    views: list[PositionView] = []
    for row in rows:
        try:
            last_price, _bar_time = _latest_close(db, row.symbol_code)
        except MarketError:
            last_price = None
        unrealized = None if last_price is None else (last_price - row.avg_price) * row.quantity
        views.append(
            PositionView(
                symbol_code=row.symbol_code,
                quantity=row.quantity,
                avg_price=row.avg_price,
                last_price=last_price,
                unrealized_pnl=unrealized,
            )
        )
    db.commit()
    return views


def _check_buy(db: Session, account: Account, risk: RiskLimit | None, price: int, quantity: int) -> None:
    cost = price * quantity
    if risk is not None and risk.max_quantity is not None and quantity > risk.max_quantity:
        raise MarketError(f"주문 수량이 최대 수량 {risk.max_quantity}주를 넘습니다.", 409)
    if risk is not None and risk.order_amount is not None and cost > risk.order_amount:
        raise MarketError(f"1회 주문 금액 {risk.order_amount:,}원을 넘습니다.", 409)
    if cost > account.cash:
        raise MarketError(f"현금이 부족합니다. 필요 금액은 {cost:,}원이고 보유 현금은 {account.cash:,}원입니다.", 409)
    invested = _invested(db, account.id)
    if invested + cost > account.max_invest_amount:
        raise MarketError("최대 투자 금액을 넘습니다.", 409)
    if risk is not None and risk.max_daily_buys is not None and _buys_today(db, account.id, "paper") >= risk.max_daily_buys:
        raise MarketError(f"오늘 매수 횟수가 한도 {risk.max_daily_buys}회에 도달했습니다.", 409)


def _apply_fill(db: Session, account: Account, code: str, side: str, price: int, quantity: int) -> None:
    position = _position(db, account.id, code, create=True)
    if side == "buy":
        total_cost = position.avg_price * position.quantity + price * quantity
        position.quantity += quantity
        position.avg_price = total_cost // position.quantity
        account.cash -= price * quantity
        return
    position.quantity -= quantity
    account.cash += price * quantity
    if position.quantity == 0:
        position.avg_price = 0


def _buys_today(db: Session, account_id: int, mode: str) -> int:
    start = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    rows = db.scalars(
        select(Order).where(
            Order.account_id == account_id,
            Order.mode == mode,
            Order.side == "buy",
            Order.status.in_(COUNTED_BUY_STATUSES),
        )
    ).all()
    return sum(1 for row in rows if from_storage_utc(row.created_at) >= start)


def _invested(db: Session, account_id: int) -> int:
    rows = db.scalars(select(Position).where(Position.account_id == account_id)).all()
    return sum(row.quantity * row.avg_price for row in rows)


def _latest_close(db: Session, code: str) -> tuple[int, datetime]:
    for timeframe in ("1d", "1m"):
        page = list_candles(db, code, timeframe, limit=1)
        if page.items:
            bar = page.items[-1]
            return int(bar.close), from_storage_utc(bar.timestamp)
    raise MarketError("저장된 봉이 없어 모의 체결할 가격이 없습니다.", 409)


def _latest_symbol_code(db: Session, code: str) -> str:
    page = list_candles(db, code, "1d", limit=1)
    if page.total == 0:
        page = list_candles(db, code, "1m", limit=1)
    return page.symbol_code


def _position(db: Session, account_id: int, code: str, *, create: bool) -> Position | None:
    symbol_code = _latest_symbol_code(db, code)
    row = db.scalars(
        select(Position).where(Position.account_id == account_id, Position.symbol_code == symbol_code)
    ).first()
    if row is None and create:
        row = Position(account_id=account_id, symbol_code=symbol_code, quantity=0, avg_price=0)
        db.add(row)
        db.flush()
    return row


def _view(db: Session, order: Order, account: Account, *, duplicate: bool) -> PaperOrderView:
    position = db.scalars(
        select(Position).where(Position.account_id == account.id, Position.symbol_code == order.symbol_code)
    ).first()
    return PaperOrderView(
        order=order,
        duplicate=duplicate,
        cash=account.cash,
        position_quantity=position.quantity if position is not None else 0,
    )


def _halt_new_orders(db: Session) -> None:
    account = current_account(db)
    if account is None:
        return
    account.new_orders_allowed = False
    db.commit()


def _account(db: Session) -> Account:
    account = current_account(db)
    if account is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    return account


def _risk_row(db: Session, account_id: int, target: str = TARGET_PAPER) -> RiskLimit | None:
    symbol = LIVE_RISK_SYMBOL if target == TARGET_LIVE else ACCOUNT_RISK_SYMBOL
    return db.scalars(
        select(RiskLimit).where(RiskLimit.account_id == account_id, RiskLimit.symbol_code == symbol)
    ).first()


def normalize_target(value: str | None) -> str:
    target = (value or TARGET_PAPER).strip().lower()
    if target not in TARGETS:
        raise MarketError("계좌 구분은 모의투자(paper) 또는 실전(live)입니다.", 422)
    return target


def max_invest_for(account: Account, mode: str) -> int:
    """실전은 .env 상한과 자동매매 설정의 실전 최대 투자 금액 중 작은 값."""
    if mode != "live":
        return account.max_invest_amount
    cap = get_settings().live_max_invest_amount
    session = object_session(account)
    row = session.get(TradingSetting, (account.id, TARGET_LIVE)) if session is not None else None
    if row is None or row.max_invest_amount is None:
        return cap
    return min(cap, row.max_invest_amount)


def _require_paper(account: Account) -> None:
    if account.mode != "paper":
        raise MarketError("모의계좌가 아니어서 모의 체결을 하지 않습니다.", 409)


def _order_type(value: str | None, limit_price: int | None) -> tuple[str, int | None]:
    kind = (value or "market").strip().lower()
    if kind not in ORDER_TYPES:
        raise MarketError("주문 방식은 시장가(market) 또는 지정가(limit)입니다.", 422)
    if kind == "market":
        if limit_price is not None:
            raise MarketError("시장가 주문에는 가격을 넣지 않습니다.", 422)
        return kind, None
    if limit_price is None or limit_price < 1:
        raise MarketError("지정가 주문은 1원 이상의 가격이 필요합니다.", 422)
    return kind, int(limit_price)


def _side(value: str) -> str:
    side = value.strip().lower()
    if side not in {"buy", "sell"}:
        raise MarketError("주문 구분은 매수(buy) 또는 매도(sell)입니다.", 422)
    return side


def _quantity_or_amount(quantity: int | None, amount: int | None, side: str) -> int | None:
    if quantity is not None:
        if amount is not None:
            raise MarketError("수량과 주문 금액 중 하나만 넣어 주세요.", 422)
        return _quantity(quantity)
    if side != "buy":
        raise MarketError("매도는 수량으로 주문합니다.", 422)
    if amount is None:
        raise MarketError("수량이나 주문 금액 중 하나를 넣어 주세요.", 422)
    return None


def _quantity(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 1_000_000:
        raise MarketError("주문 수량은 1주 이상 1,000,000주 이하입니다.", 422)
    return value


def _idempotency_key(value: str) -> str:
    key = value.strip()
    if not key or len(key) > 80:
        raise MarketError("중복 방지 키는 1자 이상 80자 이하입니다.", 422)
    return key


def _order_amount(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 1_000_000_000:
        raise MarketError("1회 주문 금액은 1원 이상 10억원 이하입니다.", 422)
    return value


def _max_quantity(value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 1_000_000:
        raise MarketError("최대 수량은 1주 이상 1,000,000주 이하입니다.", 422)
    return value


def _daily_buys(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > 100:
        raise MarketError("하루 매수 횟수는 1회 이상 100회 이하입니다.", 422)
    return value


def _percent(name: str, value: float, *, maximum: Decimal) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MarketError(f"{name} 비율은 0.1 이상 {maximum} 이하입니다.", 422)
    quantized = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if quantized < Decimal("0.1") or quantized > maximum:
        raise MarketError(f"{name} 비율은 0.1 이상 {maximum} 이하입니다.", 422)
    return quantized


def _plain_percent(value: Decimal | None) -> str:
    if value is None:
        return "0"
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _fill_message(side: str, price: int, pnl: int | None, prefix: str) -> str:
    action = "매수" if side == "buy" else "매도"
    text = f"모의 체결 {action}. 저장된 종가 {price:,}원."
    if pnl is not None:
        text += f" 실현 손익 {pnl:,}원."
    if prefix:
        text = f"{prefix} {text}"
    return text + " 증권사 주문은 나가지 않았습니다."
