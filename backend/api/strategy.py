"""골든크로스 전략 설정과 신호 조회."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.services.market_data import MarketError
from backend.services.strategy import (
    BUY_RULES,
    SELL_RULES,
    StrategyParams,
    build_strategy_params,
    generate_signals,
    get_strategy,
    list_signals,
    signal_timestamp,
    update_strategy,
)

router = APIRouter(tags=["strategy"])


class StrategyBody(BaseModel):
    enabled: bool = True
    buy_rule: str | None = None
    sell_rule: str | None = None
    timeframe: str = "1d"
    ma_short: int = 5
    ma_long: int = 20
    rsi_period: int = 14
    rsi_oversold: float = 30
    rsi_overbought: float = 70
    use_rsi_filter: bool = True
    volume_period: int = 20
    volume_ratio_min: float = 1
    use_volume_filter: bool = False
    auto_select: bool = False


class StrategyResponse(StrategyBody):
    name: str
    buy_rule: str
    sell_rule: str
    buy_rules: dict[str, str] = BUY_RULES
    sell_rules: dict[str, str] = SELL_RULES


class SignalResponse(BaseModel):
    id: int
    symbol_code: str
    side: str
    timestamp: object
    price: int
    reason: str


class SkippedSignalResponse(BaseModel):
    side: str
    timestamp: object
    price: int
    reason: str


class GenerateResponse(BaseModel):
    symbol_code: str
    saved: int
    signals: list[SignalResponse]
    skipped: list[SkippedSignalResponse]


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _strategy_response(row, params: StrategyParams) -> StrategyResponse:
    from backend.services.strategy import STRATEGY_NAME

    # 저장 이름은 계좌별로 다르지만, 화면에는 공통 전략 이름을 보여 준다.
    return StrategyResponse(name=STRATEGY_NAME, enabled=row.enabled, **params.__dict__)


def _saved_response(signal) -> SignalResponse:
    return SignalResponse(
        id=signal.id,
        symbol_code=signal.symbol_code,
        side=signal.side,
        timestamp=signal_timestamp(signal),
        price=signal.price,
        reason=signal.reason,
    )


@router.get("/strategy", response_model=StrategyResponse)
def read_strategy(target: str = "paper", db: Session = Depends(get_db)) -> StrategyResponse:
    try:
        row, params = get_strategy(db, target)
    except MarketError as error:
        raise _http(error) from error
    return _strategy_response(row, params)


@router.put("/strategy", response_model=StrategyResponse)
def put_strategy(body: StrategyBody, target: str = "paper", db: Session = Depends(get_db)) -> StrategyResponse:
    try:
        from backend.services.trading_settings import _target_running

        if _target_running(db, target):
            label = "실전" if target == "live" else "모의투자"
            raise MarketError(
                f"{label} 자동매매가 도는 중에는 이 계좌 전략을 바꾸지 않습니다. 먼저 중지해 주세요.",
                409,
            )
        _row, current = get_strategy(db, target)
        values = body.model_dump(exclude={"enabled"})
        values["buy_rule"] = body.buy_rule or current.buy_rule
        values["sell_rule"] = body.sell_rule or current.sell_rule
        params = build_strategy_params(**values)
        row, saved = update_strategy(db, enabled=body.enabled, params=params, target=target)
    except MarketError as error:
        raise _http(error) from error
    return _strategy_response(row, saved)


@router.post("/symbols/{code}/signals", response_model=GenerateResponse)
def post_signals(code: str, db: Session = Depends(get_db)) -> GenerateResponse:
    try:
        symbol_code, saved, skipped = generate_signals(db, code)
    except MarketError as error:
        raise _http(error) from error
    return GenerateResponse(
        symbol_code=symbol_code,
        saved=len(saved),
        signals=[_saved_response(item) for item in saved],
        skipped=[
            SkippedSignalResponse(side=item.side, timestamp=item.timestamp, price=item.price, reason=item.reason)
            for item in skipped
        ],
    )


@router.get("/symbols/{code}/signals", response_model=list[SignalResponse])
def get_signals(code: str, db: Session = Depends(get_db)) -> list[SignalResponse]:
    try:
        return [_saved_response(item) for item in list_signals(db, code)]
    except MarketError as error:
        raise _http(error) from error
