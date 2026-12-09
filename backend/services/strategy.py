"""매매 전략. 매수 규칙과 매도 규칙을 따로 고르고, 신호만 만들 뿐 주문은 내지 않는다.

- ma_cross: 단기 이평이 장기 이평을 상향(매수)·하향(매도) 돌파
- macd_cross: MACD선이 시그널선을 상향(매수)·하향(매도) 돌파
- rsi_reversal: RSI가 과매도선을 아래에서 위로(매수), 과매수선을 위에서 아래로(매도) 지남
- bollinger: 종가가 하단 밴드 아래에서 다시 위로(매수), 상단 밴드 위에서 다시 아래로(매도) 들어옴
- none(매도만): 매도 신호를 만들지 않고 손절·익절에 맡김
RSI 필터는 이평·MACD 돌파에만 붙고, 거래량 필터는 모든 규칙에 붙는다."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass

import pandas as pd
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from backend.models.tables import Signal, StrategyConfig
from backend.services.current_user import current_account_id
from backend.services.indicators import add_indicators, build_indicator_params
from backend.services.market_data import (
    MarketError,
    from_storage_utc,
    list_candles,
    normalize_code,
    to_storage_utc,
)

STRATEGY_NAME = "골든크로스"
STRATEGY_TARGETS = ("paper", "live")


def _normalize_target(target: str | None) -> str:
    value = (target or "paper").strip().lower()
    if value not in STRATEGY_TARGETS:
        raise MarketError("전략 대상은 paper 또는 live입니다.", 422)
    return value


def _storage_name(target: str) -> str:
    return f"{STRATEGY_NAME}:{_normalize_target(target)}"
BUY_RULES = {
    "ma_cross": "이평 골든크로스",
    "macd_cross": "MACD 상향 돌파",
    "rsi_reversal": "RSI 과매도 탈출",
    "bollinger": "볼린저 하단 복귀",
}
SELL_RULES = {
    "ma_cross": "이평 데드크로스",
    "macd_cross": "MACD 하향 돌파",
    "rsi_reversal": "RSI 과매수 이탈",
    "bollinger": "볼린저 상단 이탈",
    "none": "매도 신호 없음(손절·익절만)",
}


@dataclass(frozen=True)
class StrategyParams:
    buy_rule: str = "ma_cross"
    sell_rule: str = "ma_cross"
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
    auto_select: bool = False  # 켜면 종목마다 과거 봉으로 설정을 골라 쓴다

    def indicator_params(self):
        return build_indicator_params(
            ma_short=self.ma_short,
            ma_long=self.ma_long,
            rsi_period=self.rsi_period,
            volume_period=self.volume_period,
        )


@dataclass(frozen=True)
class StrategyDecision:
    timestamp: object
    side: str
    price: int
    accepted: bool
    reason: str


def default_strategy_params() -> StrategyParams:
    return StrategyParams()


def build_strategy_params(
    *,
    buy_rule: str = "ma_cross",
    sell_rule: str = "ma_cross",
    timeframe: str = "1d",
    ma_short: int = 5,
    ma_long: int = 20,
    rsi_period: int = 14,
    rsi_oversold: float = 30,
    rsi_overbought: float = 70,
    use_rsi_filter: bool = True,
    volume_period: int = 20,
    volume_ratio_min: float = 1,
    use_volume_filter: bool = False,
    auto_select: bool = False,
) -> StrategyParams:
    if timeframe not in {"1d", "1m"}:
        raise MarketError("주기는 일봉(1d) 또는 분봉(1m)입니다.", 422)
    if buy_rule not in BUY_RULES:
        raise MarketError(f"매수 규칙은 {', '.join(BUY_RULES)} 중 하나입니다.", 422)
    if sell_rule not in SELL_RULES:
        raise MarketError(f"매도 규칙은 {', '.join(SELL_RULES)} 중 하나입니다.", 422)
    indicators = build_indicator_params(
        ma_short=ma_short,
        ma_long=ma_long,
        rsi_period=rsi_period,
        volume_period=volume_period,
    )
    oversold = _threshold("RSI 과매도", rsi_oversold)
    overbought = _threshold("RSI 과매수", rsi_overbought)
    if oversold >= overbought:
        raise MarketError("RSI 과매도 기준은 과매수 기준보다 낮아야 합니다.", 422)
    if isinstance(volume_ratio_min, bool) or not isinstance(volume_ratio_min, (int, float)):
        raise MarketError("거래량 배수는 0.1 이상 10 이하입니다.", 422)
    if volume_ratio_min < 0.1 or volume_ratio_min > 10:
        raise MarketError("거래량 배수는 0.1 이상 10 이하입니다.", 422)
    if not isinstance(auto_select, bool):
        raise MarketError("자동 선택 여부는 참 또는 거짓이어야 합니다.", 422)
    if not isinstance(use_rsi_filter, bool) or not isinstance(use_volume_filter, bool):
        raise MarketError("필터 사용 여부는 참 또는 거짓이어야 합니다.", 422)
    return StrategyParams(
        buy_rule=buy_rule,
        sell_rule=sell_rule,
        timeframe=timeframe,
        ma_short=indicators.ma_short,
        ma_long=indicators.ma_long,
        rsi_period=indicators.rsi_period,
        rsi_oversold=oversold,
        rsi_overbought=overbought,
        use_rsi_filter=use_rsi_filter,
        volume_period=indicators.volume_period,
        volume_ratio_min=float(volume_ratio_min),
        use_volume_filter=use_volume_filter,
        auto_select=auto_select,
    )


def decisions_for_candles(candles: list, params: StrategyParams) -> list[StrategyDecision]:
    return find_signals(_indicator_frame(candles, params), params)


def find_signals(frame: pd.DataFrame, params: StrategyParams) -> list[StrategyDecision]:
    """단기 이평 돌파를 후보로 보고, 켜 둔 필터를 통과한 것만 신호로 인정한다."""
    if len(frame) < 2:
        return []
    rows = frame.reset_index(drop=True)
    decisions: list[StrategyDecision] = []
    for index in range(1, len(rows)):
        decision = _decision(rows.iloc[index - 1], rows.iloc[index], params)
        if decision is not None:
            decisions.append(decision)
    return decisions


def ensure_strategy(db: Session, target: str = "paper") -> StrategyConfig:
    """계좌(모의/실전)별 전략 설정. 없으면 만들고, 예전 공유 전략이 있으면 그대로 복사한다."""
    account_id = current_account_id(db)
    target = _normalize_target(target)
    name = _storage_name(target)
    row = db.scalars(
        select(StrategyConfig).where(StrategyConfig.account_id == account_id, StrategyConfig.name == name)
    ).first()
    if row is not None:
        return row
    legacy = db.scalars(
        select(StrategyConfig).where(StrategyConfig.account_id == account_id, StrategyConfig.name == STRATEGY_NAME)
    ).first()
    row = StrategyConfig(
        account_id=account_id,
        name=name,
        enabled=True if legacy is None else bool(legacy.enabled),
        params_json=(
            json.dumps(asdict(default_strategy_params()), ensure_ascii=False)
            if legacy is None
            else legacy.params_json
        ),
    )
    db.add(row)
    db.flush()
    return row


def get_strategy(db: Session, target: str = "paper") -> tuple[StrategyConfig, StrategyParams]:
    row = ensure_strategy(db, target)
    db.commit()
    return row, _params_from_row(row)


def update_strategy(
    db: Session, *, enabled: bool, params: StrategyParams, target: str = "paper"
) -> tuple[StrategyConfig, StrategyParams]:
    row = ensure_strategy(db, target)
    row.enabled = enabled
    row.params_json = json.dumps(asdict(params), ensure_ascii=False)
    db.commit()
    return row, params


def resolve_for_candles(params: StrategyParams, candles: list) -> tuple[StrategyParams, str]:
    """자동 선택이 켜져 있으면 이 종목의 과거 봉으로 설정을 고른다. 꺼져 있으면 그대로 둔다."""
    if not params.auto_select:
        return params, ""
    from backend.services.auto_strategy import pick_params  # 순환 import를 피하려고 여기서 불러온다

    return pick_params(params, candles)


def generate_signals(db: Session, code: str, target: str = "paper") -> tuple[str, list[Signal], list[StrategyDecision]]:
    row, params = get_strategy(db, target)
    if not row.enabled:
        raise MarketError("전략이 꺼져 있어 신호를 만들지 않습니다.", 409)
    page = list_candles(db, code, params.timeframe, limit=2000)
    params, chosen = resolve_for_candles(params, page.items)
    decisions = find_signals(_indicator_frame(page.items, params), params)
    accepted = [item for item in decisions if item.accepted]
    db.execute(delete(Signal).where(Signal.strategy_id == row.id, Signal.symbol_code == page.symbol_code))
    saved: list[Signal] = []
    for item in accepted:
        signal = Signal(
            symbol_code=page.symbol_code,
            strategy_id=row.id,
            side=item.side,
            timestamp=to_storage_utc(item.timestamp, source="utc"),
            price=item.price,
            reason=f"자동 선택 {chosen} · {item.reason}" if chosen else item.reason,
        )
        db.add(signal)
        saved.append(signal)
    db.commit()
    return page.symbol_code, saved, [item for item in decisions if not item.accepted]


def list_signals(db: Session, code: str, target: str = "paper") -> list[Signal]:
    row = ensure_strategy(db, target)
    symbol = normalize_code(code)
    db.commit()
    return list(
        db.scalars(
            select(Signal)
            .where(Signal.strategy_id == row.id, Signal.symbol_code == symbol)
            .order_by(Signal.timestamp)
        ).all()
    )


def signal_timestamp(signal: Signal):
    return from_storage_utc(signal.timestamp)


def _indicator_frame(candles: list, params: StrategyParams) -> pd.DataFrame:
    columns = ["timestamp", "close", "volume", "ma_short", "ma_long", "rsi", "volume_ratio"]
    if not candles:
        return pd.DataFrame(columns=columns)
    frame = pd.DataFrame(
        {
            "timestamp": [item.timestamp for item in candles],
            "close": [item.close for item in candles],
            "volume": [item.volume for item in candles],
        }
    )
    return add_indicators(frame, params.indicator_params())


def _decision(previous: pd.Series, current: pd.Series, params: StrategyParams) -> StrategyDecision | None:
    side, rule, reason = None, "", ""
    sell = _rule_side(params.sell_rule, previous, current, params) if params.sell_rule != "none" else None
    if sell == "sell":
        side, rule = "sell", params.sell_rule
    elif _rule_side(params.buy_rule, previous, current, params) == "buy":
        side, rule = "buy", params.buy_rule
    if side is None:
        return None
    failures: list[str] = []
    rsi = _optional_float(current.get("rsi"))
    ratio = _optional_float(current.get("volume_ratio"))
    if params.use_rsi_filter and rule in {"ma_cross", "macd_cross"}:
        if rsi is None:
            failures.append("RSI를 계산할 수 없습니다.")
        elif side == "buy" and rsi > params.rsi_oversold:
            failures.append(f"RSI {rsi:.1f}로 과매도 {params.rsi_oversold:g} 이하가 아닙니다.")
        elif side == "sell" and rsi < params.rsi_overbought:
            failures.append(f"RSI {rsi:.1f}로 과매수 {params.rsi_overbought:g} 이상이 아닙니다.")
    if params.use_volume_filter:
        if ratio is None:
            failures.append("거래량 평균을 계산할 수 없습니다.")
        elif ratio < params.volume_ratio_min:
            failures.append(f"거래량이 평균 대비 {ratio:.2f}배로 {params.volume_ratio_min:g}배 미만입니다.")
    reason = _rule_reason(rule, side, params)
    if rsi is not None:
        reason += f" RSI {rsi:.1f}."
    if ratio is not None:
        reason += f" 거래량 평균 대비 {ratio:.2f}배."
    if failures:
        reason += f" {' '.join(failures)}"
    timestamp = current["timestamp"]
    if hasattr(timestamp, "to_pydatetime"):
        timestamp = timestamp.to_pydatetime()
    return StrategyDecision(
        timestamp=from_storage_utc(timestamp),
        side=side,
        price=int(current["close"]),
        accepted=not failures,
        reason=reason,
    )


def _rule_side(rule: str, previous: pd.Series, current: pd.Series, params: StrategyParams) -> str | None:
    if rule == "ma_cross":
        return _cross(previous, current, "ma_short", "ma_long")
    if rule == "macd_cross":
        return _cross(previous, current, "macd", "macd_signal")
    if rule == "rsi_reversal":
        values = [previous.get("rsi"), current.get("rsi")]
        if any(value is None or pd.isna(value) for value in values):
            return None
        before, now = float(values[0]), float(values[1])
        if before <= params.rsi_oversold < now:
            return "buy"
        if before >= params.rsi_overbought > now:
            return "sell"
        return None
    if rule == "bollinger":
        values = [previous.get(key) for key in ("close", "bb_lower", "bb_upper")]
        values += [current.get(key) for key in ("close", "bb_lower", "bb_upper")]
        if any(value is None or pd.isna(value) for value in values):
            return None
        close_before, lower_before, upper_before, close_now, lower_now, upper_now = (float(value) for value in values)
        if close_before <= lower_before and close_now > lower_now:
            return "buy"
        if close_before >= upper_before and close_now < upper_now:
            return "sell"
        return None
    return None


def _rule_reason(rule: str, side: str, params: StrategyParams) -> str:
    up = side == "buy"
    if rule == "macd_cross":
        return f"MACD선이 시그널선을 {'상향' if up else '하향'} 돌파했습니다."
    if rule == "rsi_reversal":
        if up:
            return f"RSI가 과매도 {params.rsi_oversold:g} 아래에서 위로 올라왔습니다."
        return f"RSI가 과매수 {params.rsi_overbought:g} 위에서 아래로 내려왔습니다."
    if rule == "bollinger":
        return "종가가 볼린저 하단 밴드 아래에서 다시 위로 올라왔습니다." if up else "종가가 볼린저 상단 밴드 위에서 다시 아래로 내려왔습니다."
    return f"단기 이평이 장기 이평을 {'상향' if up else '하향'} 돌파했습니다."


def _cross(previous: pd.Series, current: pd.Series, fast: str, slow: str) -> str | None:
    values = [previous.get(fast), previous.get(slow), current.get(fast), current.get(slow)]
    if any(value is None or pd.isna(value) for value in values):
        return None
    previous_fast = float(previous[fast])
    previous_slow = float(previous[slow])
    now_fast = float(current[fast])
    now_slow = float(current[slow])
    if previous_fast <= previous_slow and now_fast > now_slow:
        return "buy"
    if previous_fast >= previous_slow and now_fast < now_slow:
        return "sell"
    return None


def _params_from_row(row: StrategyConfig) -> StrategyParams:
    stored = json.loads(row.params_json or "{}")
    defaults = asdict(default_strategy_params())
    defaults.update({key: stored[key] for key in defaults if key in stored})
    return build_strategy_params(**defaults)


def _threshold(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MarketError(f"{name} 기준은 0 이상 100 이하입니다.", 422)
    if value < 0 or value > 100:
        raise MarketError(f"{name} 기준은 0 이상 100 이하입니다.", 422)
    return float(value)


def _optional_float(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
