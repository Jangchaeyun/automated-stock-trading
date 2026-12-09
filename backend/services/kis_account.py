"""KIS 잔고·주문체결 조회로 접수한 주문의 체결을 맞추고, 남은 수량을 정정·취소한다."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.brokers.kis import KisApiError, KisBalance, KisOrderFill
from backend.models.tables import Fill, Order
from backend.services.kis_market import kis_client
from backend.services.market_data import KST, MarketError, from_storage_utc, kst_today
from backend.services.paper_orders import (
    KIS_PENDING_STATUSES,
    ROUTE_LOCAL,
    TARGET_PAPER,
    _account,
    ensure_risk_limit,
    kis_balance,
    read_route,
    route_mode,
)
from backend.services.live_gate import require_live

SYNC_MARK = " | 체결 확인:"
KIS_SYNC_NOTE = (
    "주문번호로 KIS 주문체결 내역과 맞춥니다. 체결 시각은 KIS 주문 시각을 씁니다. "
    "결과를 모르는(확인 필요) 주문은 주문번호가 없어 자동으로 맞추지 않으니 아래 KIS 내역과 직접 비교해 주세요."
)


@dataclass(frozen=True)
class KisSyncResult:
    mode: str
    checked: int
    filled: int
    partial: int
    closed: int
    waiting: int
    note: str
    broker_orders: list[KisOrderFill]


def current_balance(db: Session, target: str = TARGET_PAPER) -> tuple[str, KisBalance]:
    route = read_route(target)
    if route == ROUTE_LOCAL:
        raise MarketError("KIS 브로커가 아니어서 증권사 잔고가 없습니다. 로컬 모의 보유는 주문 화면에서 확인해 주세요.", 409)
    mode = route_mode(route)
    return mode, kis_balance(db, mode)


def sync_kis_orders(db: Session, *, today: date | None = None, target: str = TARGET_PAPER) -> KisSyncResult:
    account = _account(db)
    route = read_route(target)
    if route == ROUTE_LOCAL:
        raise MarketError("KIS 브로커가 아니어서 체결을 맞출 주문이 없습니다.", 409)
    mode = route_mode(route)
    end = today or kst_today()
    pending = list(
        db.scalars(
            select(Order)
            .where(
                Order.account_id == account.id,
                Order.mode == mode,
                Order.broker_order_id.is_not(None),
                Order.status.in_(KIS_PENDING_STATUSES),
            )
            .order_by(Order.id)
        ).all()
    )
    start = min([_local_day(order) for order in pending] + [end])
    try:
        broker_orders = kis_client(mode).order_fills(start, end)
    except KisApiError as error:
        raise MarketError(f"KIS 주문체결 내역을 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error

    by_number = {_order_key(item.order_no): item for item in broker_orders}
    counts = {"filled": 0, "partial": 0, "closed": 0, "waiting": 0}
    for order in pending:
        row = by_number.get(_order_key(order.broker_order_id or ""))
        if row is None or row.code != order.symbol_code or row.side != order.side:
            counts["waiting"] += 1
            continue
        counts[_apply(db, order, row, mode)] += 1
    db.commit()
    today_orders = [item for item in broker_orders if item.order_day == end]
    return KisSyncResult(
        mode=mode,
        checked=len(pending),
        filled=counts["filled"],
        partial=counts["partial"],
        closed=counts["closed"],
        waiting=counts["waiting"],
        note=KIS_SYNC_NOTE,
        broker_orders=today_orders,
    )


def _apply(db: Session, order: Order, row: KisOrderFill, mode: str) -> str:
    from backend.services.paper_orders import notify_trade

    recorded = list(db.scalars(select(Fill).where(Fill.order_id == order.id)).all())
    recorded_quantity = sum(item.quantity for item in recorded)
    recorded_amount = sum(item.quantity * item.price for item in recorded)
    filled = min(row.filled, order.quantity)
    added = 0
    fill_price = row.avg_price
    if filled > recorded_quantity:
        added = filled - recorded_quantity
        amount = row.filled_amount - recorded_amount if row.filled_amount > recorded_amount else row.avg_price * added
        fill_price = round(amount / added) if added else row.avg_price
        db.add(Fill(order_id=order.id, price=fill_price, quantity=added, filled_at=_fill_time(row)))

    if filled >= order.quantity:
        outcome, status, text = "filled", "filled", "전량 체결"
    elif row.remaining == 0 or row.cancelled or filled + row.cancel_confirmed >= order.quantity:
        if filled > 0:
            outcome, status, text = "filled", "filled", f"{filled}주만 체결되고 나머지는 끝났습니다"
        else:
            outcome = "closed"
            status = "rejected" if row.rejected > 0 else "cancelled"
            text = "거부되어 체결 없이 끝났습니다" if row.rejected > 0 else "체결 없이 끝났습니다"
    elif filled > 0:
        outcome, status, text = "partial", "partial", f"{filled}/{order.quantity}주 체결, 나머지는 대기 중"
    else:
        return "waiting"

    order.status = status
    if filled > 0 and row.avg_price > 0:
        order.price = row.avg_price
    label = "실전" if mode == "live" else "모의투자"
    detail = f"{SYNC_MARK} KIS {label} {text}."
    if filled > 0:
        detail += f" 평균 체결가 {row.avg_price:,}원."
    order.message = order.message.split(SYNC_MARK)[0] + detail
    if added > 0:
        notify_trade(
            db,
            order,
            event="filled" if outcome == "filled" else "partial",
            fill_quantity=added,
            fill_price=fill_price or row.avg_price,
        )
    return outcome


def get_order(db: Session, order_id: int) -> Order:
    account = _account(db)
    order = db.get(Order, order_id)
    if order is None or order.account_id != account.id:
        raise MarketError("주문을 찾지 못했습니다.", 404)
    return order


def cancel_order(db: Session, order_id: int) -> Order:
    """남은 수량을 모두 취소한다. 실전도 위험을 줄이는 일이라 당일 승인 없이 되지만, 실전 스위치는 켜져 있어야 한다."""
    order, client, row, remaining, org_no = _prepare_revision(db, order_id, "취소")
    try:
        receipt = client.cancel_order(org_no, order.broker_order_id or "", remaining, order.order_type)
    except KisApiError as error:
        if error.rejected:
            raise MarketError(f"KIS가 취소를 거절했습니다. {error.message}", 409) from error
        _halt(db)
        raise MarketError(
            f"취소 결과를 받지 못했습니다. 취소됐을 수 있으니 「체결 확인」으로 확인해 주세요. 새 주문을 중지했습니다. {error.message}",
            502,
        ) from error
    order.status = "cancel_requested"
    _add_note(order, f" | 취소 접수: 취소주문번호 {receipt.order_no}, 남은 {remaining}주.")
    db.commit()
    return order


def modify_order(db: Session, order_id: int, price: int) -> Order:
    """남은 수량 전부를 새 지정가로 정정한다. 정정은 새 주문이라 실전은 당일 승인이 있어야 한다."""
    if price is None or price < 1:
        raise MarketError("정정 가격은 1원 이상이어야 합니다.", 422)
    order, client, row, remaining, org_no = _prepare_revision(db, order_id, "정정")
    account = _account(db)
    if order.mode == "live":
        require_live(db, account, order.side)
    risk = ensure_risk_limit(db, order.mode)
    if order.side == "buy" and risk is not None and risk.order_amount is not None and price * remaining > risk.order_amount:
        raise MarketError(f"정정 후 금액 {price * remaining:,}원이 1회 주문 금액 {risk.order_amount:,}원을 넘습니다.", 409)
    try:
        receipt = client.modify_order(org_no, order.broker_order_id or "", remaining, price)
    except KisApiError as error:
        if error.rejected:
            raise MarketError(f"KIS가 정정을 거절했습니다. {error.message}", 409) from error
        _halt(db)
        raise MarketError(
            f"정정 결과를 받지 못했습니다. 정정됐을 수 있으니 「체결 확인」으로 확인해 주세요. 새 주문을 중지했습니다. {error.message}",
            502,
        ) from error
    filled = order.quantity - remaining
    replacement = Order(
        account_id=order.account_id,
        symbol_code=order.symbol_code,
        side=order.side,
        order_type="limit",
        quantity=remaining,
        price=price,
        limit_price=price,
        status="submitted",
        idempotency_key=f"modify-{order.id}-{receipt.order_no}"[:80],
        broker_order_id=receipt.order_no,
        broker_org_no=receipt.org_no or org_no,
        mode=order.mode,
        strategy_id=order.strategy_id,
        message=f"주문 {order.id}번(주문번호 {order.broker_order_id})의 남은 {remaining}주를 지정가 {price:,}원으로 정정. 주문번호 {receipt.order_no}.",
    )
    db.add(replacement)
    if filled > 0:
        order.quantity = filled
        order.status = "filled"
    else:
        order.status = "replaced"
    _add_note(order, f" | 정정: 남은 {remaining}주를 새 주문번호 {receipt.order_no}(지정가 {price:,}원)로 옮겼습니다.")
    db.commit()
    return replacement


def broker_transactions(db: Session, target: str, start: date, end: date) -> tuple[str, list[KisOrderFill]]:
    route = read_route(target)
    if route == ROUTE_LOCAL:
        raise MarketError("로컬 모의체결은 증권사 거래 내역이 없습니다. 주문 화면의 주문 기록을 봐 주세요.", 409)
    if start > end:
        raise MarketError("시작일이 종료일보다 늦습니다.", 422)
    mode = route_mode(route)
    try:
        return mode, kis_client(mode).order_fills(start, end)
    except KisApiError as error:
        raise MarketError(f"KIS 거래 내역을 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error


def _prepare_revision(db: Session, order_id: int, action: str):
    order = get_order(db, order_id)
    if not order.broker_order_id:
        raise MarketError(f"증권사 주문번호가 없는 주문은 {action}할 수 없습니다. 로컬 모의체결은 바로 체결됩니다.", 409)
    if order.status not in ("submitted", "partial"):
        raise MarketError(f"접수 또는 일부 체결 상태인 주문만 {action}할 수 있습니다. 지금 상태: {order.status}", 409)
    read_route(order.mode)
    client = kis_client(order.mode)
    try:
        rows = client.order_fills(_local_day(order), kst_today())
    except KisApiError as error:
        raise MarketError(f"{action} 전에 KIS 주문체결 내역을 받지 못했습니다. {error.message}", 409 if error.rejected else 502) from error
    row = next((item for item in rows if _order_key(item.order_no) == _order_key(order.broker_order_id)), None)
    if row is None:
        raise MarketError(f"KIS 주문체결 내역에서 주문번호 {order.broker_order_id}를 찾지 못해 {action}하지 않았습니다.", 409)
    _apply(db, order, row, order.mode)
    db.commit()
    if order.status not in ("submitted", "partial"):
        raise MarketError(f"{action} 전에 확인해 보니 이미 끝난 주문입니다. {order.message}", 409)
    remaining = row.remaining if row.remaining is not None else order.quantity - min(row.filled, order.quantity)
    if remaining < 1:
        raise MarketError(f"남은 수량이 없어 {action}할 것이 없습니다.", 409)
    org_no = order.broker_org_no or row.org_no
    return order, client, row, remaining, org_no


def _add_note(order: Order, note: str) -> None:
    head, mark, tail = order.message.partition(SYNC_MARK)
    order.message = head + note + mark + tail


def _halt(db: Session) -> None:
    account = _account(db)
    account.new_orders_allowed = False
    db.commit()


def _fill_time(row: KisOrderFill) -> datetime:
    text = row.order_time.zfill(6)
    try:
        clock = time(int(text[:2]), int(text[2:4]), int(text[4:6]))
    except ValueError:
        clock = time(15, 30)
    return datetime.combine(row.order_day, clock, tzinfo=KST).astimezone(timezone.utc)


def _local_day(order: Order) -> date:
    return from_storage_utc(order.created_at).astimezone(KST).date()


def _order_key(value: str) -> str:
    return value.strip().lstrip("0") or "0"
