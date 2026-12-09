"""손절·익절. 평균 매입가와 현재가를 비교해 기준에 닿은 보유 종목을 시장가로 판다.

KIS 계좌는 KIS 잔고의 평균 매입가·현재가·주문가능 수량을 쓰고, 로컬 모의계좌는 저장된 종가를 쓴다.
같은 종목에 체결 확인 전 매도 주문이 있으면 새로 내지 않고, 거절되면 하루 MAX_FAILED_EXITS번까지만 다시 낸다.
한 종목이 막혀도 나머지 종목은 계속 확인하지만, 주문 결과를 모르는 오류(5xx)는 바로 멈춘다."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Order, Position, Symbol
from backend.services import trading_settings
from backend.services.kis_market import fetch_balance
from backend.services.market_data import KST, MarketError, from_storage_utc
from backend.services.paper_orders import (
    OPEN_STATUS_LABELS,
    OPEN_STATUSES,
    ROUTE_LOCAL,
    TARGET_PAPER,
    PaperOrderView,
    _account,
    _latest_close,
    _plain_percent,
    _require_paper,
    broker_route,
    ensure_risk_limit,
    kis_balance,
    normalize_target,
    order_route,
    place_order,
    read_route,
    route_mode,
)

EXIT_PREFIX = "exit-"
MAX_FAILED_EXITS = 3
FAILED_STATUSES = ("rejected", "cancelled")
KIND_LABELS = {"stop": "손절", "take": "익절"}
STATE_LABELS = {
    "watching": "감시 중",
    "stop": "손절 기준 도달",
    "take": "익절 기준 도달",
    "selling": "매도 체결 확인 중",
    "locked": "주문가능 수량 없음",
    "gave_up": "오늘은 더 내지 않음",
    "unregistered": "등록 안 된 종목",
    "no_price": "현재가 없음",
}


@dataclass(frozen=True)
class ExitOrderInfo:
    id: int
    status: str
    quantity: int
    message: str
    created_at: datetime


@dataclass(frozen=True)
class ExitWatchItem:
    code: str
    name: str
    quantity: int
    orderable: int
    avg_price: int
    last_price: int
    pnl_rate: float | None
    stop_price: int | None
    take_price: int | None
    state: str
    note: str
    last_exit: ExitOrderInfo | None


@dataclass(frozen=True)
class ExitWatch:
    target: str
    route: str
    stop_loss_percent: float | None
    take_profit_percent: float | None
    items: list[ExitWatchItem]
    notes: list[str]
    fetched_at: datetime


@dataclass
class ExitRun:
    placed: list[PaperOrderView] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    busy_codes: set[str] = field(default_factory=set)


def exit_levels(avg_price: int, stop: Decimal | None, take: Decimal | None) -> tuple[int | None, int | None]:
    if avg_price <= 0:
        return None, None
    stop_price = int(Decimal(avg_price) * (Decimal(100) - Decimal(stop)) / Decimal(100)) if stop is not None else None
    take_price = int(Decimal(avg_price) * (Decimal(100) + Decimal(take)) / Decimal(100)) if take is not None else None
    return stop_price, take_price


def exit_kind(avg_price: int, last_price: int, stop: Decimal | None, take: Decimal | None) -> str | None:
    if last_price < 1:
        return None
    stop_price, take_price = exit_levels(avg_price, stop, take)
    if stop_price is not None and last_price <= stop_price:
        return "stop"
    if take_price is not None and last_price >= take_price:
        return "take"
    return None


def apply_exits(db: Session, target: str = TARGET_PAPER) -> ExitRun:
    target = normalize_target(target)
    account = _account(db)
    route = order_route(db, account, target)
    if route == ROUTE_LOCAL:
        _require_paper(account)
        run = _apply_local_exits(db)
    else:
        setting = trading_settings.ensure_settings(db, target)
        open_now, note = trading_settings.window_state(setting, trading_settings.now_kst())
        if not open_now:
            raise MarketError(f"{note} 손절·익절 주문은 매매 가능 시간에만 냅니다.", 409)
        run = _apply_kis_exits(db, route)
    return run


def exit_watch(db: Session, target: str = TARGET_PAPER) -> ExitWatch:
    """주문 없이 보유 종목별 손절가·익절가와 지금 상태를 보여 준다."""
    target = normalize_target(target)
    account = _account(db)
    route = broker_route(target)
    risk = ensure_risk_limit(db, target)
    stop = risk.stop_loss_percent if risk is not None else None
    take = risk.take_profit_percent if risk is not None else None
    notes: list[str] = []
    items: list[ExitWatchItem] = []
    if route == ROUTE_LOCAL:
        for position in _local_positions(db, account.id):
            try:
                price, _bar_time = _latest_close(db, position.symbol_code)
            except MarketError:
                price = 0
            items.append(
                _watch_item(db, account.id, "paper", position.symbol_code, _symbol_name(db, position.symbol_code),
                            position.quantity, position.quantity, position.avg_price, price, stop, take, registered=True)
            )
        notes.append("로컬 모의계좌라 저장된 마지막 종가로 손절·익절을 판단합니다.")
    else:
        read_route(target)
        mode = route_mode(route)
        registered = _registered(db)
        for holding in fetch_balance(mode).holdings:
            if holding.quantity < 1:
                continue
            items.append(
                _watch_item(db, account.id, mode, holding.code, holding.name, holding.quantity, holding.orderable,
                            holding.avg_price, holding.last_price, stop, take, registered=holding.code in registered)
            )
        notes.append("KIS 잔고의 평균 매입가와 현재가로 판단합니다. 손절·익절 주문은 주문가능 수량 전부를 시장가로 냅니다.")
    db.commit()
    return ExitWatch(
        target=target,
        route=route,
        stop_loss_percent=float(stop) if stop is not None else None,
        take_profit_percent=float(take) if take is not None else None,
        items=items,
        notes=notes,
        fetched_at=datetime.now(timezone.utc),
    )


def _apply_kis_exits(db: Session, route: str) -> ExitRun:
    mode = route_mode(route)
    account = _account(db)
    risk = ensure_risk_limit(db, mode)
    if risk is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    registered = _registered(db)
    day = datetime.now(KST).strftime("%Y%m%d")
    run = ExitRun()
    for holding in kis_balance(db, mode).holdings:
        if holding.quantity < 1:
            continue
        kind = exit_kind(holding.avg_price, holding.last_price, risk.stop_loss_percent, risk.take_profit_percent)
        if kind is None:
            continue
        label = KIND_LABELS[kind]
        name = holding.name or holding.code
        if holding.code not in registered:
            run.notes.append(f"{name} {label} 기준에 닿았지만 등록되지 않은 종목이라 팔지 않았습니다. 종목 화면에서 등록해 주세요.")
            continue
        today = _exit_orders_today(db, account.id, mode, holding.code)
        waiting = [row for row in today if row.status in OPEN_STATUSES]
        if waiting:
            run.busy_codes.add(holding.code)
            run.notes.append(
                f"{name} {label} 매도 주문 #{waiting[0].id}({OPEN_STATUS_LABELS.get(waiting[0].status, waiting[0].status)})의 "
                "체결을 기다리고 있어 새로 내지 않았습니다."
            )
            continue
        failed = [row for row in today if row.status in FAILED_STATUSES]
        if len(failed) >= MAX_FAILED_EXITS:
            run.notes.append(
                f"{name} 오늘 {label} 매도가 {len(failed)}번 거절·취소되어 더 내지 않습니다. 주문 화면에서 직접 확인해 주세요."
            )
            continue
        if holding.orderable < 1:
            run.busy_codes.add(holding.code)
            run.notes.append(f"{name} {label} 기준에 닿았지만 주문가능 수량이 0주입니다. 이미 걸린 매도 주문이 있는지 확인해 주세요.")
            continue
        percent = risk.stop_loss_percent if kind == "stop" else risk.take_profit_percent
        try:
            view = place_order(
                db,
                holding.code,
                side="sell",
                quantity=holding.orderable,
                idempotency_key=f"{EXIT_PREFIX}{route}-{holding.code}-{day}-{kind}-{len(today) + 1}"[:80],
                message_prefix=(
                    f"KIS 평균 매입가 {holding.avg_price:,}원, 현재가 {holding.last_price:,}원으로 "
                    f"{label} 기준 {_plain_percent(percent)}%에 도달해 주문가능 수량을 전량 매도합니다."
                ),
                allow_when_halted=True,
                target=mode,
            )
        except MarketError as error:
            if error.status_code >= 500:
                raise
            run.notes.append(f"{name} {label} 매도를 내지 못했습니다. {error.message}")
            continue
        run.busy_codes.add(holding.code)
        if not view.duplicate:
            run.placed.append(view)
    return run


def _apply_local_exits(db: Session) -> ExitRun:
    account = _account(db)
    risk = ensure_risk_limit(db)
    if risk is None:
        raise MarketError("모의계좌가 없습니다.", 409)
    run = ExitRun()
    for position in _local_positions(db, account.id):
        try:
            price, bar_time = _latest_close(db, position.symbol_code)
        except MarketError as error:
            run.notes.append(f"{position.symbol_code} {error.message}")
            continue
        kind = exit_kind(position.avg_price, price, risk.stop_loss_percent, risk.take_profit_percent)
        if kind is None:
            continue
        percent = risk.stop_loss_percent if kind == "stop" else risk.take_profit_percent
        stamp = bar_time.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")
        try:
            view = place_order(
                db,
                position.symbol_code,
                side="sell",
                quantity=position.quantity,
                idempotency_key=f"{EXIT_PREFIX}{position.symbol_code}-{stamp}-{kind}"[:80],
                message_prefix=f"{KIND_LABELS[kind]} 기준 {_plain_percent(percent)}%에 도달해 전량 매도했습니다.",
                allow_when_halted=True,
            )
        except MarketError as error:
            if error.status_code >= 500:
                raise
            run.notes.append(f"{position.symbol_code} {KIND_LABELS[kind]} 매도를 내지 못했습니다. {error.message}")
            continue
        run.busy_codes.add(position.symbol_code)
        if not view.duplicate:
            run.placed.append(view)
    return run


def _watch_item(
    db: Session,
    account_id: int,
    mode: str,
    code: str,
    name: str,
    quantity: int,
    orderable: int,
    avg_price: int,
    last_price: int,
    stop: Decimal | None,
    take: Decimal | None,
    *,
    registered: bool,
) -> ExitWatchItem:
    stop_price, take_price = exit_levels(avg_price, stop, take)
    today = _exit_orders_today(db, account_id, mode, code)
    last = today[-1] if today else None
    kind = exit_kind(avg_price, last_price, stop, take)
    waiting = [row for row in today if row.status in OPEN_STATUSES]
    failed = [row for row in today if row.status in FAILED_STATUSES]
    if last_price < 1:
        state, note = "no_price", "현재가가 없어 판단하지 않습니다."
    elif waiting:
        state, note = "selling", f"손절·익절 매도 주문 #{waiting[0].id}의 체결을 기다리고 있습니다."
    elif kind is None:
        state, note = "watching", ""
    elif not registered:
        state, note = "unregistered", "기준에 닿았지만 등록되지 않은 종목이라 자동으로 팔지 않습니다."
    elif len(failed) >= MAX_FAILED_EXITS:
        state, note = "gave_up", f"오늘 {len(failed)}번 거절·취소되어 더 내지 않습니다."
    elif orderable < 1:
        state, note = "locked", "기준에 닿았지만 주문가능 수량이 0주입니다."
    else:
        state = kind
        note = "다음 자동매매 실행이나 「지금 손절·익절 확인」에서 주문가능 수량 전부를 시장가로 팝니다."
    return ExitWatchItem(
        code=code,
        name=name or code,
        quantity=quantity,
        orderable=orderable,
        avg_price=avg_price,
        last_price=last_price,
        pnl_rate=round((last_price - avg_price) / avg_price * 100, 2) if avg_price > 0 and last_price > 0 else None,
        stop_price=stop_price,
        take_price=take_price,
        state=state,
        note=note,
        last_exit=(
            ExitOrderInfo(last.id, last.status, last.quantity, last.message or "", from_storage_utc(last.created_at))
            if last is not None
            else None
        ),
    )


def _exit_orders_today(db: Session, account_id: int, mode: str, code: str) -> list[Order]:
    start = datetime.now(KST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    rows = db.scalars(
        select(Order)
        .where(
            Order.account_id == account_id,
            Order.mode == mode,
            Order.symbol_code == code,
            Order.side == "sell",
            Order.idempotency_key.like(f"{EXIT_PREFIX}%"),
        )
        .order_by(Order.id)
    ).all()
    return [row for row in rows if from_storage_utc(row.created_at) >= start]


def _local_positions(db: Session, account_id: int) -> list[Position]:
    return list(
        db.scalars(
            select(Position).where(Position.account_id == account_id, Position.quantity > 0).order_by(Position.symbol_code)
        ).all()
    )


def _registered(db: Session) -> set[str]:
    return set(db.scalars(select(Symbol.code).where(Symbol.is_active.is_(True))).all())


def _symbol_name(db: Session, code: str) -> str:
    row = db.get(Symbol, code)
    return row.name if row is not None else code
