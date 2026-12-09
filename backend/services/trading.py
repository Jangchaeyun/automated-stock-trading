"""자동매매 실행·중지. 최신 봉 신호만 주문한다.

한 사이클(run_cycle) 순서
  KIS 체결 동기화 → 손절·익절 → 잔고 맞춤 → 자동 선정 → 일봉 갱신 → 신호 → 주문

모의: Account.auto_trading_enabled
실전: live_gate의 당일·자동(또는 무인) 게이트 + 종목/자동선정 설정
보유가 max_holdings에 꽉 차도 auto_pick이면 그 사이클만 자리 1개를 연다.
긴급 중지·전부 중지는 무인 모드도 함께 해제한다.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Order, Position, Symbol
from backend.services import auto_pick, balance_plan, trading_settings
from backend.services.exits import apply_exits
from backend.services.kis_account import cancel_order, sync_kis_orders
from backend.services.kis_market import refresh_daily
from backend.services.live_gate import (
    disable_hands_free,
    disable_live_auto,
    enable_live_auto,
    ensure_hands_free_gates,
    hands_free_active,
    live_auto_active,
    live_auto_requested,
)
from backend.services.market_data import MarketError, from_storage_utc, list_candles
from backend.services.paper_orders import (
    DEFAULT_ORDER_AMOUNT,
    ROUTE_LOCAL,
    TARGET_LIVE,
    TARGET_PAPER,
    PaperOrderView,
    _account,
    _latest_close,
    ensure_risk_limit,
    kis_balance,
    normalize_target,
    order_route,
    place_order,
    route_mode,
)
from backend.services.strategy import generate_signals, get_strategy, signal_timestamp
from backend.services.trading_settings import (
    STOP_POLICIES,
    SymbolSetting,
    ensure_settings,
    is_auto_order,
    log_event,
    max_invest_amount,
    read_settings,
    trading_universe,
    window_state,
)

_cycle_locks: dict[tuple[int, str], threading.Lock] = {}
_cycle_locks_guard = threading.Lock()


def _cycle_lock(account_id: int, target: str) -> threading.Lock:
    """계정·구분마다 따로 잠근다. 다른 사용자의 실행이 내 실행을 막지 않는다."""
    with _cycle_locks_guard:
        return _cycle_locks.setdefault((account_id, target), threading.Lock())


LABELS = {TARGET_PAPER: "모의투자", TARGET_LIVE: "실전"}


@dataclass(frozen=True)
class TradingCycle:
    auto_trading_enabled: bool
    cash: int
    placed: list[PaperOrderView]
    notes: list[str]
    target: str = TARGET_PAPER
    cancelled: list[Order] = field(default_factory=list)


@dataclass
class _Book:
    """이번 실행 동안의 보유 현황. 매수하면 바로 늘려 같은 실행 안의 한도 계산에 반영한다."""

    sellable: dict[str, int]
    value: dict[str, int]

    def held_codes(self) -> set[str]:
        return {code for code, amount in self.value.items() if amount > 0}


def auto_enabled(db: Session, target: str) -> bool:
    """그 계좌 자동매매가 켜져 있는지. 실전은 매도·매수 자동 중 하나라도 살아 있으면 True.
    무인 모드면 당일 게이트를 다시 연 뒤 True. 아니면 만료된 자동 기록을 끈다."""
    account = _account(db)
    if normalize_target(target) == TARGET_PAPER:
        return account.auto_trading_enabled
    if hands_free_active(db, account):
        notes = ensure_hands_free_gates(db, account)
        if notes:
            log_event(db, "info", "auto", " ".join(notes))
        return live_auto_active(db, account)
    if live_auto_active(db, account):
        return True
    changed = False
    for side in ("sell", "buy"):
        if live_auto_requested(db, account, side) and not live_auto_active(db, account, side):
            disable_live_auto(db, account, f"오늘 실전 {('매도' if side == 'sell' else '매수')} 승인이 없어 자동매매 {('매도' if side == 'sell' else '매수')}를 멈췄습니다.", side)
            changed = True
    if live_auto_requested(db, account, None) and not live_auto_active(db, account):
        disable_live_auto(db, account, "오늘 실주문 승인이 없어 실전 자동매매를 멈췄습니다.")
        changed = True
    if changed:
        log_event(
            db,
            "info",
            "auto",
            "오늘 실주문 승인이 없어(해제되었거나 날이 바뀜) 실전 자동매매를 멈췄습니다.",
        )
    return False


def start_trading(
    db: Session,
    target: str = TARGET_PAPER,
    confirm: str | None = None,
    side: str | None = None,
) -> TradingCycle:
    target = normalize_target(target)
    account = _account(db)
    order_route(db, account, target)
    if not account.new_orders_allowed:
        raise MarketError("새 주문이 중지되어 있습니다. 주문 재개를 눌러 주세요.", 409)
    row, _params = get_strategy(db, target)
    if not row.enabled:
        raise MarketError("전략이 꺼져 있어 자동매매를 시작하지 않습니다.", 409)
    if target == TARGET_LIVE:
        auto_side = (side or "sell").strip().lower()
        if auto_side not in ("sell", "buy"):
            raise MarketError("실전 자동매매 시작은 sell(매도) 또는 buy(매수)만 가능합니다.", 422)
        view = read_settings(db, TARGET_LIVE)
        chosen = [item for item in view.symbols if item.enabled] if view.configured_symbols else []
        if not view.auto_pick and not chosen:
            raise MarketError(
                "실전 자동매매할 종목을 자동매매 설정(실전)에서 직접 골라 저장하거나, 종목 자동 선정을 켜고 저장해 주세요. 저장하기 전에는 시작하지 않습니다.",
                409,
            )
        names = ", ".join(item.name for item in chosen) if chosen else "직접 고른 종목 없음"
        pick_text = f" 종목 자동 선정 켜짐(시가총액 상위 {view.pick_count}개 후보 중 신호가 뜬 종목)." if view.auto_pick else ""
        if view.balance_sized:
            pick_text += f" 잔고 맞춤 켜짐(주문 가능 현금의 {100 - balance_plan.RESERVE_PERCENT}%까지, 종목당 한도 안에서 나눠 씀)."
        side_label = "매도" if auto_side == "sell" else "매수"
        summary = (
            f"실전 자동매매 {side_label} 시작. 종목 {names}.{pick_text} 1회 {view.order_amount:,}원, "
            f"최대 투자 {view.max_invest_amount:,}원, 하루 매수 {view.max_daily_buys}회, "
            f"손절 {view.stop_loss_percent:g}% · 익절 {view.take_profit_percent:g}%, {view.window_start}~{view.window_end}."
        )
        enable_live_auto(db, account, confirm, summary, side=auto_side)
        log_event(db, "info", "auto", summary)
    else:
        account.auto_trading_enabled = True
        db.commit()
        log_event(db, "info", "auto", "모의투자 자동매매를 시작했습니다.")
    try:
        return run_cycle(db, target)
    except MarketError as error:
        db.rollback()
        _turn_off(db, target, f"첫 실행이 실패해 {LABELS[target]} 자동매매를 멈췄습니다. {error.message}", side=side)
        log_event(db, "error", "auto", f"첫 실행이 실패해 {LABELS[target]} 자동매매를 멈췄습니다. {error.message}")
        raise


def stop_trading(
    db: Session,
    target: str = TARGET_PAPER,
    pending: str | None = None,
    side: str | None = None,
) -> TradingCycle:
    target = normalize_target(target)
    policy = pending or ensure_settings(db, target).stop_policy
    if policy not in STOP_POLICIES:
        raise MarketError("미체결 정책은 cancel_all 또는 keep입니다.", 422)
    if target == TARGET_LIVE and side is None and hands_free_active(db, _account(db)):
        disable_hands_free(db, _account(db), "화면에서 자동매매 전부 중지로 무인 해제")
    _turn_off(db, target, "화면에서 실전 자동매매 중지", side=side)
    side_note = ""
    if target == TARGET_LIVE and side in ("sell", "buy"):
        side_note = f" ({'매도' if side == 'sell' else '매수'}만)"
    notes = [f"{LABELS[target]} 자동매매를 중지했습니다{side_note}. 보유 종목은 그대로 둡니다."]
    if target == TARGET_LIVE and side is None:
        notes.append("무인 자동매매가 켜져 있었다면 함께 해제했습니다.")
    cancelled: list[Order] = []
    if policy == "cancel_all":
        cancelled, failures = _cancel_auto_orders(db, target)
        if cancelled:
            notes.append(f"자동매매가 낸 미체결 주문 {len(cancelled)}건에 취소를 요청했습니다. 「체결 확인」으로 결과를 맞춰 주세요.")
        elif not failures:
            notes.append("취소할 자동매매 미체결 주문이 없습니다.")
        notes.extend(failures)
    else:
        waiting = _open_auto_orders(db, target)
        notes.append(
            f"미체결 주문 {len(waiting)}건은 그대로 둡니다. 주문 화면에서 직접 정정·취소할 수 있습니다."
            if waiting
            else "미체결 주문은 그대로 두는 정책입니다. 지금 미체결 자동매매 주문은 없습니다."
        )
    log_event(db, "info", "auto", " ".join(notes))
    fresh = _account(db)
    return TradingCycle(
        auto_trading_enabled=False,
        cash=fresh.cash,
        placed=[],
        notes=notes,
        target=target,
        cancelled=cancelled,
    )


def emergency_stop(db: Session) -> list[str]:
    """두 계좌 자동매매를 끄고, 자동매매가 낸 미체결 주문을 모두 취소 요청하고, 새 주문을 중지한다."""
    account = _account(db)
    account.new_orders_allowed = False
    db.commit()
    notes = ["긴급 중지: 새 주문을 중지했습니다. 다시 주문하려면 「주문 재개」를 눌러 주세요."]
    if hands_free_active(db, account):
        disable_hands_free(db, account, "긴급 중지로 무인 자동매매 해제")
        notes.append("무인 자동매매도 해제했습니다.")
    for target in (TARGET_PAPER, TARGET_LIVE):
        _turn_off(db, target, "긴급 중지")
        cancelled, failures = _cancel_auto_orders(db, target)
        label = LABELS[target]
        if cancelled:
            notes.append(f"{label} 자동매매 미체결 주문 {len(cancelled)}건에 취소를 요청했습니다.")
        notes.extend(f"{label} {item}" for item in failures)
    notes.append("모의투자·실전 자동매매를 모두 껐습니다. 보유 종목은 팔지 않았습니다.")
    log_event(db, "info", "auto", " ".join(notes))
    return notes


def run_cycle(db: Session, target: str = TARGET_PAPER) -> TradingCycle:
    """자동매매 한 번. 같은 계좌의 다른 실행이 돌고 있으면 기다리지 않고 건너뛴다."""
    target = normalize_target(target)
    account = _account(db)
    lock = _cycle_lock(account.id, target)
    if not lock.acquire(blocking=False):
        return TradingCycle(
            auto_trading_enabled=auto_enabled(db, target),
            cash=account.cash,
            placed=[],
            notes=["다른 자동매매 실행이 아직 끝나지 않아 이번 실행은 건너뜁니다."],
            target=target,
        )
    try:
        return _cycle(db, target)
    finally:
        lock.release()


def _turn_off(db: Session, target: str, note: str, side: str | None = None) -> None:
    account = _account(db)
    if target == TARGET_PAPER:
        account.auto_trading_enabled = False
        db.commit()
    elif live_auto_requested(db, account, side):
        disable_live_auto(db, account, note, side=side)


def _cycle(db: Session, target: str) -> TradingCycle:
    account = _account(db)
    route = order_route(db, account, target)
    mode = route_mode(route)
    notes: list[str] = []
    allow_sell = target != TARGET_LIVE or live_auto_active(db, account, "sell")
    allow_buy = target != TARGET_LIVE or live_auto_active(db, account, "buy")
    if target == TARGET_LIVE:
        if allow_sell and not allow_buy:
            notes.append("실전 자동매매 매도만 켜져 있습니다. 매수 신호는 내지 않습니다.")
        elif allow_buy and not allow_sell:
            notes.append("실전 자동매매 매수만 켜져 있습니다. 손절·익절·매도 신호는 내지 않습니다.")
    if route != ROUTE_LOCAL:
        synced = sync_kis_orders(db, target=target)
        if synced.checked:
            notes.append(
                f"KIS 체결 확인: 대기 주문 {synced.checked}건 중 체결 {synced.filled}건, "
                f"일부 체결 {synced.partial}건, 미체결 종료 {synced.closed}건, 대기 {synced.waiting}건."
            )
    setting = ensure_settings(db, target)
    open_now, window_note = window_state(setting, trading_settings.now_kst())
    if not open_now:
        notes.append(f"{window_note} 주문은 내지 않았습니다.")
        return _result(db, target, [], notes)

    if allow_sell:
        exits = apply_exits(db, target)
        placed: list[PaperOrderView] = list(exits.placed)
        notes.extend(exits.notes)
        busy_codes = exits.busy_codes
    else:
        placed = []
        busy_codes = set()
    row, params = get_strategy(db, target)
    risk = ensure_risk_limit(db, target)
    base_amount = risk.order_amount or DEFAULT_ORDER_AMOUNT if risk is not None else DEFAULT_ORDER_AMOUNT
    max_quantity = risk.max_quantity if risk is not None else None
    book = _book(db, route, mode)
    for code in busy_codes:
        book.sellable[code] = 0
    limit = max_invest_amount(db, target)
    universe = trading_universe(db, target)
    if target == TARGET_LIVE and not read_settings(db, target).configured_symbols:
        universe = []
        if not setting.auto_pick:
            notes.append(
                "실전 자동매매할 종목이 없습니다. 자동매매 설정(실전)에서 종목을 고르거나 종목 자동 선정을 켜고 저장해 주세요."
            )
    elif not universe and not setting.auto_pick:
        notes.append("자동매매할 종목이 없습니다. 종목을 등록하거나 자동매매 설정에서 켜 주세요.")
    cash_start: int | None = None
    invested_start = sum(book.value.values())
    afford: int | None = None
    held_n = len(book.held_codes())
    # 자동 선정인데 보유가 한도에 꽉 차면 이번 사이클만 자리 1개를 열어 새 매수 기회를 남긴다.
    effective_max = setting.max_holdings
    if setting.auto_pick and allow_buy and held_n >= setting.max_holdings:
        effective_max = held_n + 1
        notes.append(
            f"종목 자동 선정: 보유 {held_n}개가 한도 {setting.max_holdings}개에 닿아 이번 실행만 자리 1개를 엽니다."
        )
    if setting.balance_sized and allow_buy:
        try:
            cash_start = balance_plan.cash_for(db, route, mode)
        except MarketError as error:
            notes.append(f"잔고 맞춤: 잔고를 확인하지 못해 이번에는 새로 사지 않습니다. {error.message}")
            cash_start = 0
        first = balance_plan.compute(cash_start, invested_start, limit, effective_max, held_n, base_amount)
        notes.append(first.describe())
        afford = first.per_order
    refresh_codes: set[str] = set()
    if setting.auto_pick:
        if allow_buy:
            # 잔고 맞춤이 꺼져 있어도 1회 주문 금액으로 가격을 막아, 1주도 못 사는 고가주를 고르지 않는다.
            price_cap = afford if afford is not None and afford > 0 else base_amount
            extra = _auto_pick_universe(
                db,
                target,
                universe,
                effective_max,
                setting.pick_count,
                params,
                book,
                notes,
                afford=price_cap if price_cap > 0 else None,
            )
        else:
            # 매도만 켠 경우에도 보유 종목은 매도 신호 확인용으로 넣는다.
            extra = _auto_pick_universe(
                db,
                target,
                universe,
                setting.max_holdings,
                setting.pick_count,
                params,
                book,
                notes,
                afford=None,
                buys=False,
            )
        refresh_codes = {item.code for item in extra}
        universe = universe + extra
    for item in universe:
        if (route != ROUTE_LOCAL or item.code in refresh_codes) and params.timeframe == "1d":
            try:
                refresh_daily(db, item.code)
            except MarketError as error:
                notes.append(f"{item.name} 최신 KIS 일봉을 받지 못해 건너뜁니다. {error.message}")
                continue
        amount = item.order_amount or base_amount
        if cash_start is not None:
            invested = sum(book.value.values())
            amount = balance_plan.compute(
                cash_start - (invested - invested_start), invested, limit, effective_max, len(book.held_codes()), amount
            ).per_order
        _trade_symbol(
            db,
            item,
            params.timeframe,
            amount,
            max_quantity,
            placed,
            notes,
            strategy_id=row.id,
            target=target,
            book=book,
            max_holdings=setting.max_holdings,
            max_invest=limit,
            allow_sell=allow_sell,
            allow_buy=allow_buy,
        )
    return _result(db, target, placed, notes)


def _auto_pick_universe(
    db: Session,
    target: str,
    universe: list[SymbolSetting],
    max_holdings: int,
    pick_count: int,
    params,
    book: _Book,
    notes: list[str],
    *,
    afford: int | None = None,
    buys: bool = True,
) -> list[SymbolSetting]:
    """자동 선정으로 더해질 종목. 보유 중인 종목(매도 신호 확인용)과, 지금 매수 신호가 막 뜬 시가총액 상위 종목이다."""
    have = {item.code for item in universe}
    extra: list[SymbolSetting] = []
    for code in sorted(book.held_codes() - have):
        symbol = db.get(Symbol, code)
        if symbol is not None and symbol.is_active:
            extra.append(SymbolSetting(code=code, name=symbol.name, enabled=True, order_amount=None, weight_percent=None))
            have.add(code)
    if not buys:
        return extra
    slots = max_holdings - len(book.held_codes())
    if slots < 1:
        notes.append(f"종목 자동 선정: 이미 최대 보유 종목 수 {max_holdings}개라 새 종목은 고르지 않습니다.")
        return extra
    result = auto_pick.scan(
        db,
        _account(db).id,
        target,
        params,
        pick_count or auto_pick.DEFAULT_CANDIDATES,
        max_price=afford if afford is not None and afford > 0 else None,
    )
    if result.cached:
        notes.append("종목 자동 선정: 10분 안에 확인한 후보 결과를 그대로 씁니다.")
    else:
        notes.extend(result.notes)
    taken = 0
    for pick in result.picks:
        if taken >= slots:
            notes.append(f"종목 자동 선정: 새로 살 수 있는 종목은 {slots}개까지라 나머지는 이번에는 건너뜁니다.")
            break
        if pick.code in have:
            continue
        if afford is not None and pick.price > afford:
            notes.append(f"{pick.name} 현재가 {pick.price:,}원이 종목당 쓸 금액 {afford:,}원보다 비싸 고르지 않습니다.")
            continue
        try:
            auto_pick.register_pick(db, pick)
        except MarketError as error:
            notes.append(f"{pick.name} 자동 선정 등록 실패: {error.message}")
            continue
        extra.append(SymbolSetting(code=pick.code, name=pick.name, enabled=True, order_amount=None, weight_percent=None))
        have.add(pick.code)
        taken += 1
    return extra


def _trade_symbol(
    db: Session,
    item: SymbolSetting,
    timeframe: str,
    amount: int,
    max_quantity: int | None,
    placed: list[PaperOrderView],
    notes: list[str],
    *,
    strategy_id: int | None,
    target: str,
    book: _Book,
    max_holdings: int,
    max_invest: int,
    allow_sell: bool = True,
    allow_buy: bool = True,
) -> None:
    name = item.name
    try:
        _code, saved, _skipped = generate_signals(db, item.code)
        page = list_candles(db, item.code, timeframe, limit=1)
    except MarketError as error:
        notes.append(f"{name} {error.message}")
        return
    if not page.items or not saved:
        notes.append(f"{name} 최신 봉에 새 신호가 없습니다.")
        return
    last = saved[-1]
    if _bar_key(signal_timestamp(last)) != _bar_key(page.items[-1].timestamp):
        notes.append(f"{name} 최신 봉에 새 신호가 없습니다.")
        return
    code = page.symbol_code
    if last.side == "sell":
        if not allow_sell:
            notes.append(f"{name} 실전 자동매매 매도가 꺼져 있어 매도 신호를 건너뜁니다.")
            return
        quantity = book.sellable.get(code, 0)
        if quantity < 1:
            notes.append(f"{name} 팔 수 있는 보유 수량이 없어 매도 신호를 건너뛰었습니다.")
            return
    else:
        if not allow_buy:
            notes.append(f"{name} 실전 자동매매 매수가 꺼져 있어 매수 신호를 건너뜁니다.")
            return
        price = last.price
        if code not in book.held_codes() and len(book.held_codes()) >= max_holdings:
            notes.append(f"{name} 이미 {len(book.held_codes())}종목을 보유 중이라 최대 보유 종목 수 {max_holdings}개를 넘어 매수하지 않습니다.")
            return
        if item.weight_percent is not None:
            room = int(Decimal(max_invest) * Decimal(str(item.weight_percent)) / 100) - book.value.get(code, 0)
            if room < amount:
                amount = max(room, 0)
                if amount < price:
                    notes.append(
                        f"{name} 비중 한도 {item.weight_percent:g}%(최대 투자 {max_invest:,}원 기준)에 닿아 매수하지 않습니다."
                    )
                    return
        quantity = amount // price if price > 0 else 0
        if max_quantity is not None:
            quantity = min(quantity, max_quantity)
        if quantity < 1:
            notes.append(f"{name} 1회 주문 금액 {amount:,}원으로 1주도 살 수 없습니다.")
            return
    stamp = _bar_key(signal_timestamp(last))
    try:
        view = place_order(
            db,
            code,
            side=last.side,
            quantity=quantity,
            idempotency_key=f"auto-{code}-{stamp}-{last.side}"[:80],
            message_prefix="자동매매.",
            strategy_id=strategy_id,
            target=target,
        )
    except MarketError as error:
        notes.append(f"{name} {error.message}")
        return
    if view.duplicate:
        notes.append(f"{name} 이미 처리된 신호입니다.")
        return
    if last.side == "buy":
        book.value[code] = book.value.get(code, 0) + quantity * last.price
    else:
        book.sellable[code] = 0
    placed.append(view)


def _book(db: Session, route: str, mode: str) -> _Book:
    if route != ROUTE_LOCAL:
        holdings = [item for item in kis_balance(db, mode).holdings if item.quantity > 0]
        return _Book(
            sellable={item.code: item.orderable for item in holdings},
            value={item.code: item.eval_amount or item.quantity * item.last_price for item in holdings},
        )
    account = _account(db)
    rows = db.scalars(select(Position).where(Position.account_id == account.id, Position.quantity > 0)).all()
    value: dict[str, int] = {}
    for row in rows:
        try:
            price, _bar_time = _latest_close(db, row.symbol_code)
        except MarketError:
            price = row.avg_price
        value[row.symbol_code] = row.quantity * price
    return _Book(sellable={row.symbol_code: row.quantity for row in rows}, value=value)


def _result(db: Session, target: str, placed: list[PaperOrderView], notes: list[str]) -> TradingCycle:
    account = _account(db)
    return TradingCycle(
        auto_trading_enabled=auto_enabled(db, target),
        cash=account.cash,
        placed=placed,
        notes=notes,
        target=target,
    )


def _open_auto_orders(db: Session, target: str) -> list[Order]:
    account = _account(db)
    rows = db.scalars(
        select(Order)
        .where(
            Order.account_id == account.id,
            Order.mode == target,
            Order.status.in_(("submitted", "partial")),
            Order.broker_order_id.is_not(None),
        )
        .order_by(Order.id)
    ).all()
    return [row for row in rows if is_auto_order(row.idempotency_key)]


def _cancel_auto_orders(db: Session, target: str) -> tuple[list[Order], list[str]]:
    cancelled: list[Order] = []
    failures: list[str] = []
    for order in _open_auto_orders(db, target):
        try:
            cancelled.append(cancel_order(db, order.id))
        except MarketError as error:
            failures.append(f"주문 #{order.id}({order.symbol_code}) 취소 실패: {error.message}")
    return cancelled, failures


def _bar_key(value: datetime) -> str:
    return from_storage_utc(value).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%S")
