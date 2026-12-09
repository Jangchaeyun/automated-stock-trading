"""자동매매 HTTP API: 시작·중지·긴급중지·상태·설정·추천·실행 기록.

실전 시작 시 확인 문구·게이트는 services.trading / live_gate가 검사한다.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services import trading_settings
from backend.services.auto_trader import auto_trader
from backend.services.exits import STATE_LABELS, exit_watch
from backend.services.live_gate import (
    LIVE_AUTO_BUY_CONFIRM_TEXT,
    LIVE_AUTO_SELL_CONFIRM_TEXT,
    live_auto_active,
    live_status,
)
from backend.services.market_data import MarketError
from backend.services.paper_orders import TARGET_LIVE, _account, normalize_target
from backend.services.recommend import recommend
from backend.services.strategy import BUY_RULES, SELL_RULES, get_strategy
from backend.services.trading import LABELS, TradingCycle, auto_enabled, emergency_stop, start_trading, stop_trading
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
    live_sell_approved: bool = False
    live_buy_approved: bool = False
    live_sell_approved_until: datetime | None = None
    live_buy_approved_until: datetime | None = None
    live_auto_sell_enabled: bool = False
    live_auto_buy_enabled: bool = False
    live_auto_confirm_text: str
    live_auto_sell_confirm_text: str = LIVE_AUTO_SELL_CONFIRM_TEXT
    live_auto_buy_confirm_text: str = LIVE_AUTO_BUY_CONFIRM_TEXT
    hands_free: bool = False
    checked_at: datetime


class StartBody(BaseModel):
    confirm: str | None = None
    side: str | None = None


class StopBody(BaseModel):
    side: str | None = None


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
        cycle = start_trading(
            db,
            target,
            body.confirm if body is not None else None,
            side=body.side if body is not None else None,
        )
    except MarketError as error:
        raise _http(error) from error
    interval = ensure_settings(db, cycle.target).interval_seconds
    log_event(
        db,
        "info",
        "auto",
        f"{LABELS[cycle.target]} 자동 실행 완료. 새 주문 {len(cycle.placed)}건.",
        "\n".join(cycle.notes) or None,
    )
    db.commit()
    auto_trader.record(cycle.target, cycle, started, "start", interval)
    return _response(cycle)


@router.post("/trading/stop", response_model=TradingResponse)
def post_stop(
    target: str = "paper",
    pending: str | None = None,
    body: StopBody | None = None,
    db: Session = Depends(get_db),
) -> TradingResponse:
    try:
        cycle = stop_trading(db, target, pending, side=body.side if body is not None else None)
    except MarketError as error:
        raise _http(error) from error
    if not auto_enabled(db, cycle.target):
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
        strategy, params = get_strategy(db, target)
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
        live_sell_approved=live.sell.approved,
        live_buy_approved=live.buy.approved,
        live_sell_approved_until=live.sell.expires_at,
        live_buy_approved_until=live.buy.expires_at,
        live_auto_sell_enabled=live_auto_active(db, account, "sell") if target == TARGET_LIVE else False,
        live_auto_buy_enabled=live_auto_active(db, account, "buy") if target == TARGET_LIVE else False,
        live_auto_confirm_text=LIVE_AUTO_SELL_CONFIRM_TEXT,
        live_auto_sell_confirm_text=LIVE_AUTO_SELL_CONFIRM_TEXT,
        live_auto_buy_confirm_text=LIVE_AUTO_BUY_CONFIRM_TEXT,
        hands_free=live.hands_free,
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
    empty_reason: str | None = None
    empty_message: str | None = None


@router.get("/trading/recommendations", response_model=RecommendationResponse)
def get_recommendations(target: str = "paper", refresh: bool = False, db: Session = Depends(get_db)) -> RecommendationResponse:
    """내 예수금 기준 종목 추천. 주문은 내지 않는다. 결과는 10분 재사용하고, refresh=true면 다시 조회한다."""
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


class RuleScoreResponse(BaseModel):
    buy_rule: str
    label: str
    description: str
    symbols_scanned: int
    symbols_with_signal: int
    buy_signals: int
    closed_trades: int
    net_pnl: int
    avg_net_return_percent: float


class RuleCompareResponse(BaseModel):
    target: str
    per_order: int
    symbols: list[str]
    rows: list[RuleScoreResponse]
    best_buy_rule: str | None
    note: str


class ExitScoreResponse(BaseModel):
    label: str
    stop_loss_percent: int
    take_profit_percent: int
    closed_trades: int
    net_pnl: int
    net_return_percent: float


class ExitCompareResponse(BaseModel):
    symbol_code: str
    starting_cash: int
    bars: int
    rows: list[ExitScoreResponse]
    best_label: str | None
    note: str


@router.post("/trading/rule-compare", response_model=RuleCompareResponse)
def post_rule_compare(target: str = "paper", db: Session = Depends(get_db)) -> RuleCompareResponse:
    """잔고로 살 수 있는 후보에서 매수 규칙별 신호·가상 성과를 견준다. 주문은 내지 않는다."""
    from backend.services.rule_compare import compare_buy_rules

    try:
        report = compare_buy_rules(db, target)
    except MarketError as error:
        raise _http(error) from error
    return RuleCompareResponse(
        target=report.target,
        per_order=report.per_order,
        symbols=report.symbols,
        rows=[RuleScoreResponse(**item.__dict__) for item in report.rows],
        best_buy_rule=report.best_buy_rule,
        note=report.note,
    )


@router.post("/trading/exit-compare", response_model=ExitCompareResponse)
def post_exit_compare(code: str, target: str = "paper", db: Session = Depends(get_db)) -> ExitCompareResponse:
    """한 종목에서 손절·익절 조합을 견준다. 주문은 내지 않는다."""
    from backend.services.rule_compare import compare_exits

    try:
        report = compare_exits(db, code, target)
    except MarketError as error:
        raise _http(error) from error
    return ExitCompareResponse(
        symbol_code=report.symbol_code,
        starting_cash=report.starting_cash,
        bars=report.bars,
        rows=[ExitScoreResponse(**item.__dict__) for item in report.rows],
        best_label=report.best_label,
        note=report.note,
    )
