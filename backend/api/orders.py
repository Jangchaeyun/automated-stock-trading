"""주문. target=paper는 모의투자(로컬 모의체결 또는 KIS 모의), target=live는 승인된 KIS 실전 계좌로 보낸다.
시장가(market)와 지정가(limit, price 필요)를 받고, KIS 주문은 남은 수량을 정정·취소할 수 있다."""

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.exits import apply_exits
from backend.models.tables import Order, StockMaster, Symbol
from backend.services.kis_account import cancel_order, get_order, modify_order
from backend.services.market_data import MarketError, from_storage_utc, normalize_code
from backend.services.live_gate import require_live
from backend.services.order_confirm import CONFIRM_TTL_SECONDS, consume_confirmation, issue_confirmation
from backend.services.paper_orders import (
    TARGET_LIVE,
    _account,
    check_order,
    get_risk_limit,
    list_orders,
    list_positions,
    normalize_target,
    place_order,
    resume_orders,
    update_risk_limit,
)

router = APIRouter(tags=["orders"])


class OrderBody(BaseModel):
    side: str
    quantity: int | None = None
    amount: int | None = None
    idempotency_key: str
    target: str = "paper"
    order_type: str = "market"
    price: int | None = None
    confirm_token: str | None = None


class TradeBody(BaseModel):
    code: str
    quantity: int | None = None
    amount: int | None = None
    idempotency_key: str
    target: str = "paper"
    order_type: str = "market"
    price: int | None = None
    confirm_token: str | None = None


class CheckBody(BaseModel):
    code: str
    side: str
    quantity: int | None = None
    amount: int | None = None
    target: str = "paper"
    order_type: str = "market"
    price: int | None = None


class OrderCheckResponse(BaseModel):
    ok: bool
    blocks: list[str]
    mode: str
    route: str
    code: str
    name: str
    side: str
    order_type: str
    limit_price: int | None
    price: int
    basis_price: int
    quantity: int
    order_amount: int
    change_rate: float | None
    upper_limit: int | None
    lower_limit: int | None
    orderable_cash: int | None
    buyable_quantity: int | None
    sellable: int | None
    invested: int | None
    max_invest: int | None
    confirm_token: str | None = None
    confirm_expires_at: datetime | None = None
    confirm_seconds: int | None = None


class ModifyBody(BaseModel):
    price: int


class OrderResponse(BaseModel):
    id: int
    symbol_code: str
    symbol_name: str | None = None
    side: str
    quantity: int
    price: int
    status: str
    mode: str
    order_type: str
    limit_price: int | None = None
    broker_order_id: str | None = None
    message: str
    created_at: datetime
    duplicate: bool = False
    cash: int | None = None
    position_quantity: int | None = None
    source: str = "manual"


class RiskResponse(BaseModel):
    order_amount: int
    max_quantity: int | None
    stop_loss_percent: float
    take_profit_percent: float
    max_daily_buys: int


class RiskBody(RiskResponse):
    pass


class PositionResponse(BaseModel):
    symbol_code: str
    quantity: int
    avg_price: int
    last_price: int | None
    unrealized_pnl: int | None


class ExitResponse(BaseModel):
    orders: list[OrderResponse]
    notes: list[str] = []


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _percent(value: Decimal | None) -> float:
    if value is None:
        return 0
    return float(value)


def _symbol_names(db: Session, codes: list[str]) -> dict[str, str]:
    unique = [code for code in dict.fromkeys(codes) if code]
    if not unique:
        return {}
    names = {
        row.code: row.name
        for row in db.scalars(select(Symbol).where(Symbol.code.in_(unique))).all()
        if row.name
    }
    missing = [code for code in unique if code not in names]
    if missing:
        for row in db.scalars(select(StockMaster).where(StockMaster.code.in_(missing))).all():
            if row.name:
                names[row.code] = row.name
    return names


def _order_response(
    order,
    *,
    duplicate: bool = False,
    cash: int | None = None,
    position_quantity: int | None = None,
    symbol_name: str | None = None,
) -> OrderResponse:
    return OrderResponse(
        id=order.id,
        symbol_code=order.symbol_code,
        symbol_name=symbol_name,
        side=order.side,
        quantity=order.quantity,
        price=order.price or 0,
        status=order.status,
        mode=order.mode,
        order_type=order.order_type,
        limit_price=order.limit_price,
        broker_order_id=order.broker_order_id,
        message=order.message,
        created_at=from_storage_utc(order.created_at),
        duplicate=duplicate,
        cash=cash,
        position_quantity=position_quantity,
        source=_source(order.idempotency_key),
    )


def _respond_order(db: Session, order, **kwargs) -> OrderResponse:
    names = _symbol_names(db, [order.symbol_code])
    return _order_response(order, symbol_name=names.get(order.symbol_code), **kwargs)


def _source(key: str) -> str:
    if key.startswith("auto-"):
        return "auto"
    if key.startswith("exit-"):
        return "exit"
    return "manual"


def _risk_response(row) -> RiskResponse:
    return RiskResponse(
        order_amount=row.order_amount or 0,
        max_quantity=row.max_quantity,
        stop_loss_percent=_percent(row.stop_loss_percent),
        take_profit_percent=_percent(row.take_profit_percent),
        max_daily_buys=row.max_daily_buys or 0,
    )


@router.get("/risk", response_model=RiskResponse)
def read_risk(target: str = "paper", db: Session = Depends(get_db)) -> RiskResponse:
    try:
        return _risk_response(get_risk_limit(db, target))
    except MarketError as error:
        raise _http(error) from error


@router.put("/risk", response_model=RiskResponse)
def put_risk(body: RiskBody, target: str = "paper", db: Session = Depends(get_db)) -> RiskResponse:
    try:
        row = update_risk_limit(db, **body.model_dump(), target=target)
    except MarketError as error:
        raise _http(error) from error
    return _risk_response(row)


@router.get("/orders", response_model=list[OrderResponse])
def get_orders(target: str | None = None, db: Session = Depends(get_db)) -> list[OrderResponse]:
    try:
        orders = list_orders(db, target=target)
        names = _symbol_names(db, [item.symbol_code for item in orders])
        return [_order_response(item, symbol_name=names.get(item.symbol_code)) for item in orders]
    except MarketError as error:
        raise _http(error) from error


@router.get("/positions", response_model=list[PositionResponse])
def get_positions(db: Session = Depends(get_db)) -> list[PositionResponse]:
    try:
        return [
            PositionResponse(
                symbol_code=item.symbol_code,
                quantity=item.quantity,
                avg_price=item.avg_price,
                last_price=item.last_price,
                unrealized_pnl=item.unrealized_pnl,
            )
            for item in list_positions(db)
        ]
    except MarketError as error:
        raise _http(error) from error


@router.post("/symbols/{code}/orders", response_model=OrderResponse)
def post_order(code: str, body: OrderBody, db: Session = Depends(get_db)) -> OrderResponse:
    quantity, amount = body.quantity, body.amount
    try:
        target = normalize_target(body.target)
        repeated = db.scalars(select(Order.id).where(Order.idempotency_key == body.idempotency_key.strip())).first()
        if target == TARGET_LIVE and repeated is None:
            side = body.side.strip().lower()
            require_live(db, _account(db), side)
            order_type = body.order_type.strip().lower()
            quantity = consume_confirmation(
                body.confirm_token,
                code=normalize_code(code),
                side=side,
                quantity=body.quantity,
                order_type=order_type,
                limit_price=body.price if order_type == "limit" else None,
            )
            amount = None
        view = place_order(
            db,
            code,
            side=body.side,
            quantity=quantity,
            amount=amount,
            idempotency_key=body.idempotency_key,
            target=normalize_target(body.target),
            order_type=body.order_type,
            limit_price=body.price,
        )
    except MarketError as error:
        raise _http(error) from error
    return _respond_order(db, view.order, duplicate=view.duplicate, cash=view.cash, position_quantity=view.position_quantity)


@router.post("/orders/check", response_model=OrderCheckResponse)
def post_check(body: CheckBody, db: Session = Depends(get_db)) -> OrderCheckResponse:
    try:
        plan = check_order(
            db,
            body.code,
            side=body.side,
            quantity=body.quantity,
            amount=body.amount,
            target=normalize_target(body.target),
            order_type=body.order_type,
            limit_price=body.price,
        )
    except MarketError as error:
        raise _http(error) from error
    detail = plan.detail
    power = plan.buying_power
    ok = not plan.blocks and plan.quantity > 0
    token, expires = (None, None)
    if ok and plan.mode == TARGET_LIVE:
        token, expires = issue_confirmation(
            code=plan.code, side=plan.side, quantity=plan.quantity, order_type=plan.order_type, limit_price=plan.limit_price
        )
    return OrderCheckResponse(
        confirm_token=token,
        confirm_expires_at=expires,
        confirm_seconds=CONFIRM_TTL_SECONDS if token else None,
        ok=ok,
        blocks=plan.blocks,
        mode=plan.mode,
        route=plan.route,
        code=plan.code,
        name=plan.name,
        side=plan.side,
        order_type=plan.order_type,
        limit_price=plan.limit_price,
        price=plan.price,
        basis_price=plan.basis,
        quantity=plan.quantity,
        order_amount=plan.basis * plan.quantity,
        change_rate=detail.change_rate if detail else None,
        upper_limit=detail.upper_limit if detail else None,
        lower_limit=detail.lower_limit if detail else None,
        orderable_cash=power.cash if power else None,
        buyable_quantity=power.quantity if power else None,
        sellable=plan.sellable,
        invested=plan.invested,
        max_invest=plan.max_invest,
    )


def _trade(side: str, body: TradeBody, db: Session) -> OrderResponse:
    return post_order(
        body.code,
        OrderBody(
            side=side,
            quantity=body.quantity,
            amount=body.amount,
            idempotency_key=body.idempotency_key,
            target=body.target,
            order_type=body.order_type,
            price=body.price,
            confirm_token=body.confirm_token,
        ),
        db,
    )


@router.post("/orders/buy", response_model=OrderResponse)
def post_buy(body: TradeBody, db: Session = Depends(get_db)) -> OrderResponse:
    return _trade("buy", body, db)


@router.post("/orders/sell", response_model=OrderResponse)
def post_sell(body: TradeBody, db: Session = Depends(get_db)) -> OrderResponse:
    return _trade("sell", body, db)


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order_detail(order_id: int, db: Session = Depends(get_db)) -> OrderResponse:
    try:
        return _respond_order(db, get_order(db, order_id))
    except MarketError as error:
        raise _http(error) from error


@router.post("/orders/{order_id}/cancel", response_model=OrderResponse)
def post_cancel(order_id: int, db: Session = Depends(get_db)) -> OrderResponse:
    try:
        return _respond_order(db, cancel_order(db, order_id))
    except MarketError as error:
        raise _http(error) from error


@router.post("/orders/{order_id}/modify", response_model=OrderResponse)
def post_modify(order_id: int, body: ModifyBody, db: Session = Depends(get_db)) -> OrderResponse:
    try:
        return _respond_order(db, modify_order(db, order_id, body.price))
    except MarketError as error:
        raise _http(error) from error


@router.post("/orders/exits", response_model=ExitResponse)
def post_exits(target: str = "paper", db: Session = Depends(get_db)) -> ExitResponse:
    try:
        if normalize_target(target) == TARGET_LIVE:
            raise MarketError(
                "실전 손절·익절은 실전 자동매매가 켜져 있을 때만 자동으로 냅니다. 직접 팔려면 실전 매도 주문을 확인한 뒤 내 주세요.",
                409,
            )
        run = apply_exits(db, normalize_target(target))
    except MarketError as error:
        raise _http(error) from error
    names = _symbol_names(db, [item.order.symbol_code for item in run.placed])
    return ExitResponse(
        orders=[
            _order_response(
                item.order,
                cash=item.cash,
                position_quantity=item.position_quantity,
                symbol_name=names.get(item.order.symbol_code),
            )
            for item in run.placed
        ],
        notes=run.notes,
    )


@router.post("/orders/resume")
def post_resume(db: Session = Depends(get_db)) -> dict[str, bool]:
    try:
        account = resume_orders(db)
    except MarketError as error:
        raise _http(error) from error
    return {"new_orders_allowed": account.new_orders_allowed}
