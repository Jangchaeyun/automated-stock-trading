"""계좌(paper·live)별 자동매매 설정과 실행 기록.

주문 한도(1회 금액·최대 수량·손절·익절·하루 매수)는 기존 risk_limits를 그대로 쓰고,
여기서는 최대 투자 금액, 최대 보유 종목 수, 매매 가능 시간, 실행 간격, 중지 때 미체결 정책, 종목별 금액·비중을 다룬다."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from backend.models.tables import Account, AppLog, Symbol, TradingSetting, TradingSymbol
from backend.services.current_user import current_account_id
from backend.services.live_gate import live_auto_active
from backend.services.market_data import KST, MarketError, from_storage_utc
from backend.services.paper_orders import (
    TARGET_LIVE,
    TARGET_PAPER,
    _account,
    get_risk_limit,
    max_invest_for,
    normalize_target,
    update_risk_limit,
)
from backend.services.strategy import build_strategy_params, get_strategy, update_strategy
from backend.utils.config import get_settings

SESSION_OPEN = time(9, 0)
SESSION_CLOSE = time(15, 30)
STOP_POLICIES = {
    "cancel_all": "자동매매가 낸 미체결 주문을 모두 취소",
    "keep": "미체결 주문은 그대로 두기",
}
AUTO_KEY_PREFIXES = ("auto-", "exit-")
_CLOCK = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


@dataclass(frozen=True)
class SymbolSetting:
    code: str
    name: str
    enabled: bool
    order_amount: int | None
    weight_percent: float | None


@dataclass(frozen=True)
class TradingSettingsView:
    target: str
    strategy_enabled: bool
    buy_rule: str
    sell_rule: str
    timeframe: str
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
    symbols: list[SymbolSetting]
    configured_symbols: bool
    auto_pick: bool = False
    pick_count: int = 30
    balance_sized: bool = False


def now_kst() -> datetime:
    return datetime.now(KST)


def ensure_settings(db: Session, target: str) -> TradingSetting:
    """현재 계정의 해당 구분(paper·live) 설정. 없으면 기본값으로 만든다."""
    target = normalize_target(target)
    account = _account(db)
    row = db.get(TradingSetting, (account.id, target))
    if row is None:
        row = TradingSetting(account_id=account.id, target=target)
        db.add(row)
        db.flush()
    return row


def read_settings(db: Session, target: str = "paper") -> TradingSettingsView:
    target = normalize_target(target)
    account = _account(db)
    row = ensure_settings(db, target)
    risk = get_risk_limit(db, target)
    strategy, params = get_strategy(db, target)
    configured = _configured_rows(db, target)
    by_code = {item.symbol_code: item for item in configured}
    symbols = []
    for symbol in db.scalars(select(Symbol).where(Symbol.is_active.is_(True)).order_by(Symbol.code)).all():
        item = by_code.get(symbol.code)
        symbols.append(
            SymbolSetting(
                code=symbol.code,
                name=symbol.name,
                enabled=item.enabled if item is not None else not configured,
                order_amount=item.order_amount if item is not None else None,
                weight_percent=float(item.weight_percent) if item is not None and item.weight_percent is not None else None,
            )
        )
    cap = get_settings().live_max_invest_amount if target == TARGET_LIVE else None
    view = TradingSettingsView(
        target=target,
        strategy_enabled=strategy.enabled,
        buy_rule=params.buy_rule,
        sell_rule=params.sell_rule,
        timeframe=params.timeframe,
        order_amount=risk.order_amount or 0,
        max_quantity=risk.max_quantity,
        stop_loss_percent=float(risk.stop_loss_percent or 0),
        take_profit_percent=float(risk.take_profit_percent or 0),
        max_daily_buys=risk.max_daily_buys or 0,
        max_invest_amount=max_invest_amount(db, target, account),
        max_invest_cap=cap,
        max_holdings=row.max_holdings,
        window_start=row.window_start,
        window_end=row.window_end,
        interval_seconds=row.interval_seconds,
        stop_policy=row.stop_policy,
        symbols=symbols,
        configured_symbols=bool(configured),
        auto_pick=bool(row.auto_pick),
        pick_count=row.pick_count or 30,
        balance_sized=bool(row.balance_sized),
    )
    db.commit()
    return view


def _target_running(db: Session, target: str) -> bool:
    """그 계좌(모의·실전) 자동매매가 켜져 있는지."""
    account = _account(db)
    target = normalize_target(target)
    if target == TARGET_PAPER:
        return bool(account.auto_trading_enabled)
    return live_auto_active(db, account)


def update_settings(
    db: Session,
    target: str,
    *,
    buy_rule: str,
    sell_rule: str,
    order_amount: int,
    max_quantity: int | None,
    stop_loss_percent: float,
    take_profit_percent: float,
    max_daily_buys: int,
    max_invest_amount: int,
    max_holdings: int,
    window_start: str,
    window_end: str,
    interval_seconds: int,
    stop_policy: str,
    symbols: list[dict],
    auto_pick: bool = False,
    pick_count: int = 30,
    balance_sized: bool = False,
) -> TradingSettingsView:
    target = normalize_target(target)
    account = _account(db)
    label = "실전" if target == TARGET_LIVE else "모의투자"
    if _target_running(db, target):
        raise MarketError(
            f"{label} 자동매매가 도는 중에는 이 계좌 설정을 바꾸지 않습니다. 먼저 중지해 주세요.",
            409,
        )
    start, end = _window(window_start, window_end)
    holdings = _int_range("최대 보유 종목 수", max_holdings, 1, 50)
    interval = _int_range("실행 간격(초)", interval_seconds, 30, 3600)
    if stop_policy not in STOP_POLICIES:
        raise MarketError("중지 때 미체결 정책은 cancel_all 또는 keep입니다.", 422)
    invest = _int_range("최대 투자 금액", max_invest_amount, 1, 10_000_000_000)
    from backend.services.auto_pick import check_count

    picks = check_count(pick_count)
    if not isinstance(auto_pick, bool):
        raise MarketError("종목 자동 선정 사용 여부는 참 또는 거짓이어야 합니다.", 422)
    cap = get_settings().live_max_invest_amount
    if target == TARGET_LIVE and invest > cap:
        raise MarketError(f"실전 최대 투자 금액은 .env의 LIVE_MAX_INVEST_AMOUNT {cap:,}원을 넘을 수 없습니다.", 422)
    rows = [_symbol_row(db, target, item) for item in symbols]
    if len({row.symbol_code for row in rows}) != len(rows):
        raise MarketError("같은 종목이 두 번 들어 있습니다.", 422)
    strategy, params = get_strategy(db, target)
    values = {key: getattr(params, key) for key in params.__dataclass_fields__}
    values.update(buy_rule=buy_rule, sell_rule=sell_rule)
    checked = build_strategy_params(**values)

    update_risk_limit(
        db,
        order_amount=order_amount,
        max_quantity=max_quantity,
        stop_loss_percent=stop_loss_percent,
        take_profit_percent=take_profit_percent,
        max_daily_buys=max_daily_buys,
        target=target,
    )
    update_strategy(db, enabled=strategy.enabled, params=checked, target=target)
    row = ensure_settings(db, target)
    row.window_start, row.window_end = start, end
    row.max_holdings = holdings
    row.interval_seconds = interval
    row.stop_policy = stop_policy
    row.auto_pick = auto_pick
    row.pick_count = picks
    row.balance_sized = bool(balance_sized)
    if target == TARGET_LIVE:
        row.max_invest_amount = invest
    else:
        _account(db).max_invest_amount = invest
    db.execute(delete(TradingSymbol).where(TradingSymbol.account_id == account.id, TradingSymbol.target == target))
    db.flush()
    for item in rows:
        db.add(item)
    db.commit()
    return read_settings(db, target)


def max_invest_amount(db: Session, target: str, account=None) -> int:
    """paper는 계좌의 최대 투자 금액, live는 설정값과 .env 상한 중 작은 값."""
    return max_invest_for(account or _account(db), normalize_target(target))


def trading_universe(db: Session, target: str) -> list[SymbolSetting]:
    return [item for item in read_settings(db, target).symbols if item.enabled]


def window_state(row: TradingSetting | TradingSettingsView, now: datetime) -> tuple[bool, str]:
    local = now.astimezone(KST)
    text = f"평일 {row.window_start}~{row.window_end}"
    if local.weekday() >= 5:
        return False, f"주말이라 매매하지 않습니다. 매매 가능 시간은 {text}입니다."
    start = _clock(row.window_start)
    end = _clock(row.window_end)
    if not start <= local.time().replace(second=0, microsecond=0) < end:
        return False, f"지금({local:%H:%M})은 매매 가능 시간({text})이 아닙니다."
    return True, f"매매 가능 시간({text})입니다. 거래소 휴장일은 따로 확인하지 않으니 KIS 거절 메시지를 확인해 주세요."


def is_auto_order(key: str) -> bool:
    return key.startswith(AUTO_KEY_PREFIXES)


def log_event(
    db: Session,
    level: str,
    category: str,
    message: str,
    detail: str | None = None,
    *,
    notify: str | None = None,
) -> None:
    """기록을 남기고, 알림 설정이 있으면 텔레그램·웹 알림으로도 알린다.

    기본은 매수·매도(category=order)만 알린다.
    복구·백업 실패 등 중요 안내는 호출측에서 notify='alert'로 지정한다.
    장 마감 요약·리포트는 notify='daily' / 'report' 로 지정한다."""
    account_id = current_account_id(db)
    db.add(
        AppLog(
            account_id=account_id,
            level=level,
            category=category,
            message=message[:2000],
            detail=detail,
        )
    )
    db.commit()
    kind = notify or ("order" if category == "order" else None)
    if kind is not None:
        from backend.services import notifier

        notifier.dispatch(db, account_id, kind, message)


def recent_logs(db: Session, *, limit: int = 50, category: str | None = None) -> list[AppLog]:
    """현재 계정의 기록만 돌려준다. 다른 사용자의 기록은 보이지 않는다."""
    if limit < 1 or limit > 200:
        raise MarketError("기록 개수는 1개 이상 200개 이하입니다.", 422)
    account_id = current_account_id(db)
    scope = AppLog.account_id == account_id
    first = db.scalars(select(Account.id).order_by(Account.id)).first()
    if account_id == first:
        # 계정 번호가 생기기 전의 기록은 첫 번째 계정(운영자)에만 보인다.
        scope = or_(scope, AppLog.account_id.is_(None))
    query = select(AppLog).where(scope)
    if category:
        query = query.where(AppLog.category == category)
    rows = list(db.scalars(query.order_by(AppLog.id.desc()).limit(limit)).all())
    db.commit()
    return rows


def log_time(row: AppLog) -> datetime:
    return from_storage_utc(row.created_at)


def _configured_rows(db: Session, target: str) -> list[TradingSymbol]:
    account = _account(db)
    return list(
        db.scalars(
            select(TradingSymbol).where(TradingSymbol.account_id == account.id, TradingSymbol.target == target)
        ).all()
    )


def _symbol_row(db: Session, target: str, item: dict) -> TradingSymbol:
    code = str(item.get("code") or "").strip().upper()
    symbol = db.get(Symbol, code)
    if symbol is None or not symbol.is_active:
        raise MarketError(f"등록된 종목이 아닙니다: {code or '(빈 코드)'}", 422)
    amount = item.get("order_amount")
    if amount is not None:
        amount = _int_range(f"{symbol.name} 투자 금액", amount, 1, 1_000_000_000)
    weight = item.get("weight_percent")
    if weight is not None:
        if isinstance(weight, bool) or not isinstance(weight, (int, float)):
            raise MarketError(f"{symbol.name} 비중은 0.1% 이상 100% 이하입니다.", 422)
        weight = Decimal(str(weight)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        if weight < Decimal("0.1") or weight > 100:
            raise MarketError(f"{symbol.name} 비중은 0.1% 이상 100% 이하입니다.", 422)
    return TradingSymbol(
        account_id=_account(db).id,
        target=target,
        symbol_code=symbol.code,
        enabled=bool(item.get("enabled", True)),
        order_amount=amount,
        weight_percent=weight,
    )


def _window(start: str, end: str) -> tuple[str, str]:
    opened, closed = _clock(start), _clock(end)
    if opened >= closed:
        raise MarketError("매매 시작 시각은 끝 시각보다 빨라야 합니다.", 422)
    if opened < SESSION_OPEN or closed > SESSION_CLOSE:
        raise MarketError("매매 가능 시간은 정규장 09:00~15:30 안에서 정해 주세요.", 422)
    return start, end


def _clock(value: str) -> time:
    matched = _CLOCK.match(str(value or ""))
    if matched is None:
        raise MarketError("시각은 HH:MM(예: 09:05) 형식입니다.", 422)
    return time(int(matched.group(1)), int(matched.group(2)))


def _int_range(name: str, value: object, low: int, high: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or value > high:
        raise MarketError(f"{name}은(는) {low:,} 이상 {high:,} 이하입니다.", 422)
    return value
