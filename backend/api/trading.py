"""자동매매 시작·중지·상태·설정·기록."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services import trading_settings
from backend.services.auto_trader import auto_trader
from backend.services.exits import STATE_LABELS, exit_watch
from backend.services.live_gate import LIVE_AUTO_CONFIRM_TEXT, live_status
from backend.services.market_data import MarketError
from backend.services.paper_orders import TARGET_LIVE, _account, normalize_target
from backend.services.recommend import recommend
from backend.services.strategy import BUY_RULES, SELL_RULES, get_strategy
from backend.services.trading import TradingCycle, auto_enabled, emergency_stop, start_trading, stop_trading
from backend.services.trading_settings import (
    STOP_POLICIES,
    ensure_settings,
    log_event,
    log_time,
    read_settings,
    recent_logs,
    update_settings,
    window_state,
)

router = APIRouter(tags=["trading"])


class PlacedOrder(BaseModel):
    symbol_code: str
    side: str
    quantity: int
    price: int
    duplicate: bool
    message: str


class TradingResponse(BaseModel):
    target: str = "paper"
    auto_trading_enabled: bool
    cash: int
    placed: list[PlacedOrder]
    notes: list[str]
    cancelled_order_ids: list[int] = []


class CycleView(BaseModel):
    started_at: datetime
    finished_at: datetime | None
    source: str
    placed: list[str]
    notes: list[str]
    error: str | None


class StatusResponse(BaseModel):
    target: str
    enabled: bool
    loop_running: bool
    cycle_running: bool
    in_window: bool
    window_note: str
    interval_seconds: int
    next_run_at: datetime | None
    last_cycle: CycleView | None
    new_orders_allowed: bool
    strategy_enabled: bool
    strategy_text: str
    live_available: bool
    live_approved_until: datetime | None
    live_auto_confirm_text: str
    checked_at: datetime


class StartBody(BaseModel):
    confirm: str | None = None


class EmergencyResponse(BaseModel):
    notes: list[str]


class SymbolSettingBody(BaseModel):
    code: str
    enabled: bool = True
    order_amount: int | None = None
    weight_percent: float | None = None


class SymbolSettingResponse(SymbolSettingBody):
    name: str


class SettingsBody(BaseModel):
    buy_rule: str
    sell_rule: str
    order_amount: int
    max_quantity: int | None = None
    stop_loss_percent: float
    take_profit_percent: float
    max_daily_buys: int
    max_invest_amount: int
    max_holdings: int
    window_start: str
    window_end: str
    interval_seconds: int
    stop_policy: str
    symbols: list[SymbolSettingBody] = []
    auto_pick: bool = False
    pick_count: int = 30
    balance_sized: bool = False


class SettingsResponse(BaseModel):
    target: str
    strategy_enabled: bool
    timeframe: str
    buy_rule: str
    sell_rule: str
    order_amount: int
    max_quantity: int | None
    stop_loss_percent: float
    take_profit_percent: float
    max_daily_buys: int
    max_invest_amount: int
    max_invest_cap: int | None
    max_holdings: int
    window_start: str
    window_end: str
    interval_seconds: int
    stop_policy: str
    symbols: list[SymbolSettingResponse]
    configured_symbols: bool
    auto_pick: bool = False
    pick_count: int = 30
    balance_sized: bool = False
    buy_rules: dict[str, str] = BUY_RULES
    sell_rules: dict[str, str] = SELL_RULES
    stop_policies: dict[str, str] = STOP_POLICIES


class LogResponse(BaseModel):
    id: int
    level: str
    category: str
    message: str
    detail: str | None
    created_at: datetime


class ExitOrderResponse(BaseModel):
    id: int
    status: str
    quantity: int
    message: str
    created_at: datetime


class ExitItemResponse(BaseModel):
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
    state_label: str
    note: str
    last_exit: ExitOrderResponse | None


class ExitWatchResponse(BaseModel):
    target: str
    route: str
    stop_loss_percent: float | None
    take_profit_percent: float | None
    items: list[ExitItemResponse]
    notes: list[str]
    fetched_at: datetime


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _response(cycle: TradingCycle) -> TradingResponse:
    return TradingResponse(
        target=cycle.target,
        auto_trading_enabled=cycle.auto_trading_enabled,
        cash=cycle.cash,
        placed=[
            PlacedOrder(
                symbol_code=item.order.symbol_code,
                side=item.order.side,
                quantity=item.order.quantity,
                price=item.order.price,
                duplicate=item.duplicate,
                message=item.order.message,
            )
            for item in cycle.placed
        ],
        notes=cycle.notes,
        cancelled_order_ids=[item.id for item in cycle.cancelled],
    )


def _settings_response(view) -> SettingsResponse:
    values = dict(view.__dict__)
    values["symbols"] = [SymbolSettingResponse(**item.__dict__) for item in view.symbols]
    return SettingsResponse(**values)


@router.post("/trading/start", response_model=TradingResponse)
def post_start(target: str = "paper", body: StartBody | None = None, db: Session = Depends(get_db)) -> TradingResponse:
    started = trading_settings.now_kst()
    try:
        cycle = start_trading(db, target, body.confirm if body is not None else None)
    except MarketError as error:
        raise _http(error) from error
    interval = ensure_settings(db, cycle.target).interval_seconds
    db.commit()
    auto_trader.record(cycle.target, cycle, started, "start", interval)
    if cycle.placed:
        log_event(db, "info", "order", " / ".join(view.order.message for view in cycle.placed))
    return _response(cycle)


@router.post("/trading/stop", response_model=TradingResponse)
def post_stop(target: str = "paper", pending: str | None = None, db: Session = Depends(get_db)) -> TradingResponse:
    try:
        cycle = stop_trading(db, target, pending)
    except MarketError as error:
        raise _http(error) from error
    auto_trader.forget(cycle.target)
    return _response(cycle)


@router.post("/trading/emergency-stop", response_model=EmergencyResponse)
def post_emergency_stop(db: Session = Depends(get_db)) -> EmergencyResponse:
    try:
        notes = emergency_stop(db)
    except MarketError as error:
        raise _http(error) from error
    for target in ("paper", "live"):
        auto_trader.forget(target)
    return EmergencyResponse(notes=notes)


@router.get("/trading/status", response_model=StatusResponse)
def get_status(target: str = "paper", db: Session = Depends(get_db)) -> StatusResponse:
    try:
        target = normalize_target(target)
        account = _account(db)
        setting = ensure_settings(db, target)
        strategy, params = get_strategy(db)
    except MarketError as error:
        raise _http(error) from error
    now = trading_settings.now_kst()
    in_window, note = window_state(setting, now)
    enabled = auto_enabled(db, target)
    live = live_status(db, account)
    last = auto_trader.last(target)
    response = StatusResponse(
        target=target,
        enabled=enabled,
        loop_running=auto_trader.loop_running,
        cycle_running=auto_trader.busy(target),
        in_window=in_window,
        window_note=note,
        interval_seconds=setting.interval_seconds,
        next_run_at=auto_trader.next_run(target) if enabled else None,
        last_cycle=CycleView(**last.__dict__) if last is not None else None,
        new_orders_allowed=account.new_orders_allowed,
        strategy_enabled=strategy.enabled,
        strategy_text=f"매수 {BUY_RULES[params.buy_rule]} · 매도 {SELL_RULES[params.sell_rule]} · "
        + ("일봉" if params.timeframe == "1d" else "분봉"),
        live_available=live.approved,
        live_approved_until=live.expires_at,
        live_auto_confirm_text=LIVE_AUTO_CONFIRM_TEXT,
        checked_at=now,
    )
    db.commit()
    return response


@router.get("/trading/settings", response_model=SettingsResponse)
def get_settings_view(target: str = "paper", db: Session = Depends(get_db)) -> SettingsResponse:
    try:
        return _settings_response(read_settings(db, target))
    except MarketError as error:
        raise _http(error) from error


@router.put("/trading/settings", response_model=SettingsResponse)
def put_settings(body: SettingsBody, target: str = "paper", db: Session = Depends(get_db)) -> SettingsResponse:
    try:
        values = body.model_dump()
        values["symbols"] = [item.model_dump() for item in body.symbols]
        view = update_settings(db, target, **values)
    except MarketError as error:
        raise _http(error) from error
    log_event(db, "info", "settings", f"{'실전' if view.target == 'live' else '모의투자'} 자동매매 설정을 저장했습니다.")
    return _settings_response(view)


class RecommendedStockResponse(BaseModel):
    code: str
    name: str
    market: str
    price: int
    reason: str
    quantity: int
    cost: int
    held: bool
    affordable: bool
    note: str


class RecommendationResponse(BaseModel):
    target: str
    cash: int
    reserve_percent: int
    max_invest_amount: int
    invested: int
    usable: int
    free_slots: int
    per_order: int
    scanned: int
    candidates: int = 0
    errors: int = 0
    partial: bool = False
    items: list[RecommendedStockResponse]
    notes: list[str]
    cached: bool
    checked_at: datetime | None


@router.get("/trading/recommendations", response_model=RecommendationResponse)
def get_recommendations(target: str = "paper", refresh: bool = False, db: Session = Depends(get_db)) -> RecommendationResponse:
    """내 주문 가능 현금 기준 종목 추천. 주문은 내지 않는다. 결과는 10분 재사용하고, refresh=true면 다시 조회한다."""
    try:
        report = recommend(db, target, force=refresh)
    except MarketError as error:
        raise _http(error) from error
    db.commit()
    return RecommendationResponse(
        **{key: value for key, value in report.__dict__.items() if key != "items"},
        items=[RecommendedStockResponse(**item.__dict__) for item in report.items],
    )


@router.get("/trading/exits", response_model=ExitWatchResponse)
def get_exits(target: str = "paper", db: Session = Depends(get_db)) -> ExitWatchResponse:
    try:
        watch = exit_watch(db, target)
    except MarketError as error:
        raise _http(error) from error
    return ExitWatchResponse(
        target=watch.target,
        route=watch.route,
        stop_loss_percent=watch.stop_loss_percent,
        take_profit_percent=watch.take_profit_percent,
        items=[
            ExitItemResponse(
                **{key: value for key, value in item.__dict__.items() if key != "last_exit"},
                state_label=STATE_LABELS[item.state],
                last_exit=ExitOrderResponse(**item.last_exit.__dict__) if item.last_exit is not None else None,
            )
            for item in watch.items
        ],
        notes=watch.notes,
        fetched_at=watch.fetched_at,
    )


@router.get("/trading/logs", response_model=list[LogResponse])
def get_logs(limit: int = 50, category: str | None = None, db: Session = Depends(get_db)) -> list[LogResponse]:
    try:
        rows = recent_logs(db, limit=limit, category=category)
    except MarketError as error:
        raise _http(error) from error
    return [
        LogResponse(
            id=row.id,
            level=row.level,
            category=row.category,
            message=row.message,
            detail=row.detail,
            created_at=log_time(row),
        )
        for row in rows
    ]
