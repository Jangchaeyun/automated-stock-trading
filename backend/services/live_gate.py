"""실주문 게이트(안전장치의 중심).

주문이 나가려면 다음을 모두 통과해야 한다.
  1) .env 실주문 스위치 + 실전 KIS 키
  2) 당일 승인(한국 시각, 매도 → 매수 순)
  3) 자동매매를 쓸 때는 매도 자동 → 매수 자동 확인 문구
  4) (선택) 무인 모드: 서버가 당일·자동 게이트를 유지. 해제 시 자동매매도 끔

레거시 live_trading / live_auto 기록은 당일 안에서는 매도·매수 둘 다 열린 것으로 읽는다.
새 기록은 live_sell / live_buy / live_auto_sell / live_auto_buy / hands_free 만 남긴다.

포트폴리오 포인트: UI에서 버튼을 숨겨도 API가 이 모듈을 거치면 주문이 막힌다.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Account, Approval, TradingSetting
from backend.services.kis_keys import credentials_for_account
from backend.services.market_data import KST, MarketError, from_storage_utc
from backend.utils.config import get_settings

# 레거시(읽기 호환)
LIVE_ACTION = "live_trading"
LIVE_CONFIRM_TEXT = "실주문을 승인합니다"
LIVE_AUTO_ACTION = "live_auto"
LIVE_AUTO_CONFIRM_TEXT = "실전 자동매매를 시작합니다"

# 분리 승인
LIVE_SELL_ACTION = "live_sell"
LIVE_BUY_ACTION = "live_buy"
LIVE_SELL_CONFIRM_TEXT = "실전 매도를 승인합니다"
LIVE_BUY_CONFIRM_TEXT = "실전 매수를 승인합니다"
LIVE_AUTO_SELL_ACTION = "live_auto_sell"
LIVE_AUTO_BUY_ACTION = "live_auto_buy"
LIVE_AUTO_SELL_CONFIRM_TEXT = "실전 자동매매 매도를 시작합니다"
LIVE_AUTO_BUY_CONFIRM_TEXT = "실전 자동매매 매수를 시작합니다"

# 무인 자동매매: 한 번 허용하면 당일 승인·자동매매 매도/매수를 서버가 유지한다.
HANDS_FREE_ACTION = "hands_free"
HANDS_FREE_CONFIRM_TEXT = "무인 자동매매를 허용합니다"

SIDES = ("sell", "buy")


@dataclass(frozen=True)
class SideGate:
    approved: bool
    approved_at: datetime | None
    expires_at: datetime | None


@dataclass(frozen=True)
class LiveStatus:
    switch_on: bool
    keys_ready: bool
    # 하위 호환: 매도 또는 매수 중 하나라도 당일 승인이면 True
    approved: bool
    approved_at: datetime | None
    expires_at: datetime | None
    sell: SideGate
    buy: SideGate
    sell_confirm_text: str = LIVE_SELL_CONFIRM_TEXT
    buy_confirm_text: str = LIVE_BUY_CONFIRM_TEXT
    auto_sell_confirm_text: str = LIVE_AUTO_SELL_CONFIRM_TEXT
    auto_buy_confirm_text: str = LIVE_AUTO_BUY_CONFIRM_TEXT
    hands_free: bool = False
    hands_free_confirm_text: str = HANDS_FREE_CONFIRM_TEXT


def _normalize_side(side: str | None) -> str | None:
    if side is None:
        return None
    value = str(side).strip().lower()
    if value not in SIDES:
        raise MarketError("승인은 sell(매도) 또는 buy(매수)만 가능합니다.", 422)
    return value


def _day_end(moment: datetime) -> datetime:
    local = moment.astimezone(KST)
    end = (local + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return end.astimezone(timezone.utc)


def _latest_approval(db: Session, account_id: int, action: str) -> Approval | None:
    return db.scalars(
        select(Approval)
        .where(Approval.account_id == account_id, Approval.action == action)
        .order_by(Approval.id.desc())
    ).first()


def _gate_from_actions(db: Session, account_id: int, *actions: str) -> SideGate:
    """여러 액션 중 가장 최근 '승인됨'이 오늘 만료 전이면 그 게이트를 연다."""
    best_at: datetime | None = None
    for action in actions:
        latest = _latest_approval(db, account_id, action)
        if latest is None or not latest.approved:
            continue
        approved_at = from_storage_utc(latest.created_at)
        if best_at is None or approved_at > best_at:
            best_at = approved_at
    if best_at is None:
        return SideGate(False, None, None)
    expires_at = _day_end(best_at)
    if datetime.now(timezone.utc) >= expires_at:
        return SideGate(False, None, None)
    return SideGate(True, best_at, expires_at)


def _switch_and_keys(db: Session, account: Account) -> tuple[bool, bool]:
    settings = get_settings()
    switch_on = settings.effective_trading_mode == "live"
    keys_ready = credentials_for_account(db, account, "live") is not None
    return switch_on, keys_ready


def live_status(db: Session, account: Account) -> LiveStatus:
    switch_on, keys_ready = _switch_and_keys(db, account)
    raw_sell = _gate_from_actions(db, account.id, LIVE_SELL_ACTION, LIVE_ACTION)
    raw_buy = _gate_from_actions(db, account.id, LIVE_BUY_ACTION, LIVE_ACTION)
    sell_ok = switch_on and keys_ready and account.live_trading_enabled and raw_sell.approved
    buy_ok = switch_on and keys_ready and account.live_trading_enabled and raw_buy.approved
    sell = SideGate(sell_ok, raw_sell.approved_at if sell_ok else None, raw_sell.expires_at if sell_ok else None)
    buy = SideGate(buy_ok, raw_buy.approved_at if buy_ok else None, raw_buy.expires_at if buy_ok else None)

    approved = sell.approved or buy.approved
    approved_at = None
    expires_at = None
    if sell.approved and buy.approved:
        approved_at = min(t for t in (sell.approved_at, buy.approved_at) if t is not None)
        expires_at = max(t for t in (sell.expires_at, buy.expires_at) if t is not None)
    elif sell.approved:
        approved_at, expires_at = sell.approved_at, sell.expires_at
    elif buy.approved:
        approved_at, expires_at = buy.approved_at, buy.expires_at

    return LiveStatus(
        switch_on=switch_on,
        keys_ready=keys_ready,
        approved=approved,
        approved_at=approved_at,
        expires_at=expires_at,
        sell=sell,
        buy=buy,
        hands_free=hands_free_active(db, account),
    )


def sync_live_flag(db: Session, account: Account) -> LiveStatus:
    """당일 유효 승인이 하나도 없으면 live_trading_enabled를 끈다.
    무인 자동매매가 켜져 있으면 ensure가 다시 열 수 있게 플래그는 유지한다."""
    switch_on, keys_ready = _switch_and_keys(db, account)
    sell_raw = _gate_from_actions(db, account.id, LIVE_SELL_ACTION, LIVE_ACTION)
    buy_raw = _gate_from_actions(db, account.id, LIVE_BUY_ACTION, LIVE_ACTION)
    any_valid = switch_on and keys_ready and (sell_raw.approved or buy_raw.approved)
    if account.live_trading_enabled and not any_valid and not hands_free_active(db, account):
        account.live_trading_enabled = False
        db.commit()
    return live_status(db, account)


def approve_live(db: Session, account: Account, confirm: str, side: str | None = None) -> LiveStatus:
    side = _normalize_side(side)
    status = live_status(db, account)
    if not status.switch_on:
        raise MarketError(
            "실주문 스위치가 꺼져 있습니다. .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾼 뒤 서버를 다시 켜야 합니다.",
            409,
        )
    if not status.keys_ready:
        raise MarketError(
            "실전 KIS 키가 없습니다. .env의 KIS_LIVE_APP_KEY, KIS_LIVE_APP_SECRET, KIS_LIVE_ACCOUNT_NO를 채워 주세요.",
            409,
        )

    # side 없으면 레거시 문구로 매도+매수 동시 승인(테스트/구 UI 호환). 신규 UI는 side 필수.
    if side is None:
        if confirm.strip() != LIVE_CONFIRM_TEXT:
            raise MarketError(f"확인 문구가 다릅니다. '{LIVE_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
        account.live_trading_enabled = True
        db.add(Approval(account_id=account.id, action=LIVE_SELL_ACTION, approved=True, note="화면에서 실전 매도 승인(레거시 일괄)"))
        db.add(Approval(account_id=account.id, action=LIVE_BUY_ACTION, approved=True, note="화면에서 실전 매수 승인(레거시 일괄)"))
        db.commit()
        return live_status(db, account)

    if side == "sell":
        if confirm.strip() != LIVE_SELL_CONFIRM_TEXT:
            raise MarketError(f"확인 문구가 다릅니다. '{LIVE_SELL_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
        account.live_trading_enabled = True
        db.add(Approval(account_id=account.id, action=LIVE_SELL_ACTION, approved=True, note="화면에서 실전 매도 승인"))
        db.commit()
        return live_status(db, account)

    # buy: 매도 승인이 살아 있어야 한다.
    sell_raw = _gate_from_actions(db, account.id, LIVE_SELL_ACTION, LIVE_ACTION)
    if not sell_raw.approved or not account.live_trading_enabled:
        raise MarketError("매수 승인 전에 먼저 「실전 매도를 승인합니다」로 매도 승인을 해 주세요.", 422)
    if confirm.strip() != LIVE_BUY_CONFIRM_TEXT:
        raise MarketError(f"확인 문구가 다릅니다. '{LIVE_BUY_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
    account.live_trading_enabled = True
    db.add(Approval(account_id=account.id, action=LIVE_BUY_ACTION, approved=True, note="화면에서 실전 매수 승인"))
    db.commit()
    return live_status(db, account)


def _turn_off_auto_actions(db: Session, account: Account, actions: list[tuple[str, str]]) -> None:
    for action, note in actions:
        latest = _latest_approval(db, account.id, action)
        if latest is not None and latest.approved:
            db.add(Approval(account_id=account.id, action=action, approved=False, note=note))


def revoke_live(db: Session, account: Account, side: str | None = None) -> LiveStatus:
    side = _normalize_side(side)
    if side is None or side == "sell":
        # 매도 해제(또는 전체): 매수·자동매매·무인 전부 끔
        account.live_trading_enabled = False
        db.add(Approval(account_id=account.id, action=LIVE_SELL_ACTION, approved=False, note="화면에서 실전 매도 해제"))
        db.add(Approval(account_id=account.id, action=LIVE_BUY_ACTION, approved=False, note="매도 해제로 실전 매수 승인 해제"))
        db.add(Approval(account_id=account.id, action=LIVE_ACTION, approved=False, note="화면에서 실주문 해제"))
        _turn_off_auto_actions(
            db,
            account,
            [
                (LIVE_AUTO_SELL_ACTION, "매도 해제로 실전 자동매매 매도 중지"),
                (LIVE_AUTO_BUY_ACTION, "매도 해제로 실전 자동매매 매수 중지"),
                (LIVE_AUTO_ACTION, "실주문 해제로 실전 자동매매 중지"),
                (HANDS_FREE_ACTION, "실주문 해제로 무인 자동매매 중지"),
            ],
        )
        db.commit()
        return live_status(db, account)

    # 매수만 해제
    db.add(Approval(account_id=account.id, action=LIVE_BUY_ACTION, approved=False, note="화면에서 실전 매수 해제"))
    _turn_off_auto_actions(db, account, [(LIVE_AUTO_BUY_ACTION, "매수 해제로 실전 자동매매 매수 중지")])
    sell_raw = _gate_from_actions(db, account.id, LIVE_SELL_ACTION, LIVE_ACTION)
    if not sell_raw.approved:
        account.live_trading_enabled = False
    db.commit()
    return live_status(db, account)


def _legacy_auto_on(db: Session, account: Account) -> bool:
    latest = _latest_approval(db, account.id, LIVE_AUTO_ACTION)
    return latest is not None and latest.approved


def live_auto_requested(db: Session, account: Account, side: str | None = None) -> bool:
    """마지막 실전 자동매매 기록이 켜짐인지. side=None이면 매도·매수·레거시 중 하나라도."""
    side = _normalize_side(side)
    if side == "sell":
        latest = _latest_approval(db, account.id, LIVE_AUTO_SELL_ACTION)
        if latest is not None:
            return bool(latest.approved)
        return _legacy_auto_on(db, account)
    if side == "buy":
        latest = _latest_approval(db, account.id, LIVE_AUTO_BUY_ACTION)
        if latest is not None:
            return bool(latest.approved)
        return _legacy_auto_on(db, account)
    return (
        live_auto_requested(db, account, "sell")
        or live_auto_requested(db, account, "buy")
        or _legacy_auto_on(db, account)
    )


def live_auto_active(db: Session, account: Account, side: str | None = None) -> bool:
    """당일 side 승인과 자동매매 시작 확인이 모두 살아 있는지."""
    side = _normalize_side(side)
    status = live_status(db, account)
    if side is None:
        return live_auto_active(db, account, "sell") or live_auto_active(db, account, "buy")

    day = status.sell if side == "sell" else status.buy
    if not day.approved or day.approved_at is None:
        return False

    action = LIVE_AUTO_SELL_ACTION if side == "sell" else LIVE_AUTO_BUY_ACTION
    latest = _latest_approval(db, account.id, action)
    if latest is not None and latest.approved and from_storage_utc(latest.created_at) >= day.approved_at:
        return True
    # 레거시 live_auto: 당일 승인 이후에 켜졌으면 매도·매수 모두 활성으로 본다.
    legacy = _latest_approval(db, account.id, LIVE_AUTO_ACTION)
    return (
        legacy is not None
        and legacy.approved
        and from_storage_utc(legacy.created_at) >= day.approved_at
    )


def enable_live_auto(db: Session, account: Account, confirm: str | None, note: str, side: str = "sell") -> None:
    side = _normalize_side(side) or "sell"
    require_live(db, account, side)
    if side == "sell":
        if (confirm or "").strip() != LIVE_AUTO_SELL_CONFIRM_TEXT:
            # 레거시 문구도 매도 시작으로 허용(구 테스트/클라이언트가 한동안 쓸 수 있음)
            if (confirm or "").strip() != LIVE_AUTO_CONFIRM_TEXT:
                raise MarketError(
                    f"실전 자동매매 매도 확인 문구가 다릅니다. '{LIVE_AUTO_SELL_CONFIRM_TEXT}'를 그대로 입력해 주세요.",
                    422,
                )
        db.add(Approval(account_id=account.id, action=LIVE_AUTO_SELL_ACTION, approved=True, note=note[:1000]))
        db.commit()
        return

    # buy: 당일 매수 승인 + 자동 매도 ON
    if not live_auto_active(db, account, "sell"):
        raise MarketError(
            "자동매매 매수는 매도 자동매매가 켜진 뒤에만 시작할 수 있습니다. 먼저 매도 자동매매를 시작해 주세요.",
            409,
        )
    if (confirm or "").strip() != LIVE_AUTO_BUY_CONFIRM_TEXT:
        raise MarketError(
            f"실전 자동매매 매수 확인 문구가 다릅니다. '{LIVE_AUTO_BUY_CONFIRM_TEXT}'를 그대로 입력해 주세요.",
            422,
        )
    db.add(Approval(account_id=account.id, action=LIVE_AUTO_BUY_ACTION, approved=True, note=note[:1000]))
    db.commit()


def disable_live_auto(db: Session, account: Account, note: str, side: str | None = None) -> None:
    side = _normalize_side(side)
    actions: list[str]
    if side == "sell":
        # 매도 끄면 매수도 끔
        actions = [LIVE_AUTO_SELL_ACTION, LIVE_AUTO_BUY_ACTION, LIVE_AUTO_ACTION]
    elif side == "buy":
        actions = [LIVE_AUTO_BUY_ACTION]
    else:
        actions = [LIVE_AUTO_SELL_ACTION, LIVE_AUTO_BUY_ACTION, LIVE_AUTO_ACTION]
    for action in actions:
        latest = _latest_approval(db, account.id, action)
        if latest is not None and latest.approved:
            db.add(Approval(account_id=account.id, action=action, approved=False, note=note[:1000]))
    db.commit()


def require_live(db: Session, account: Account, side: str | None = None) -> None:
    """실전 주문 전 검사. side가 있으면 그 방향 당일 승인, 없으면 매도·매수 중 하나라도."""
    status = sync_live_flag(db, account)
    if not status.switch_on:
        raise MarketError("실주문 스위치가 꺼져 있습니다.", 409)
    if not status.keys_ready:
        raise MarketError("실전 KIS 키가 없어 실주문을 보낼 수 없습니다.", 409)
    side = _normalize_side(side)
    if side == "sell":
        if not status.sell.approved:
            raise MarketError("실전 매도 승인이 없습니다. 계좌 화면에서 매도 승인한 뒤에만 매도 주문이 나갑니다.", 409)
        return
    if side == "buy":
        if not status.buy.approved:
            raise MarketError("실전 매수 승인이 없습니다. 계좌 화면에서 매도 승인 후 매수 승인한 뒤에만 매수 주문이 나갑니다.", 409)
        return
    if not status.approved:
        raise MarketError("실주문 승인이 없습니다. 계좌 화면에서 오늘 승인한 뒤에만 주문이 나갑니다.", 409)


def hands_free_active(db: Session, account: Account) -> bool:
    latest = _latest_approval(db, account.id, HANDS_FREE_ACTION)
    return latest is not None and latest.approved


def enable_hands_free(db: Session, account: Account, confirm: str) -> LiveStatus:
    switch_on, keys_ready = _switch_and_keys(db, account)
    if not switch_on:
        raise MarketError(
            "실주문 스위치가 꺼져 있습니다. .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾼 뒤 서버를 다시 켜야 합니다.",
            409,
        )
    if not keys_ready:
        raise MarketError("실전 KIS 키가 없습니다. 실전 키를 채운 뒤 무인 자동매매를 허용해 주세요.", 409)
    if confirm.strip() != HANDS_FREE_CONFIRM_TEXT:
        raise MarketError(f"확인 문구가 다릅니다. '{HANDS_FREE_CONFIRM_TEXT}'를 그대로 입력해 주세요.", 422)
    from backend.services.trading_settings import read_settings

    view = read_settings(db, "live")
    chosen = [item for item in view.symbols if item.enabled] if view.configured_symbols else []
    if not view.auto_pick and not chosen:
        raise MarketError(
            "무인 자동매매를 켜려면 자동매매 설정(실전)에서 종목을 고르거나 종목 자동 선정을 켠 뒤 저장해 주세요.",
            409,
        )
    db.add(
        Approval(
            account_id=account.id,
            action=HANDS_FREE_ACTION,
            approved=True,
            note="화면에서 무인 자동매매 허용",
        )
    )
    db.commit()
    ensure_hands_free_gates(db, account)
    return live_status(db, account)


def disable_hands_free(db: Session, account: Account, note: str = "화면에서 무인 자동매매 해제") -> LiveStatus:
    """무인을 끄면 자동매매 매도·매수도 함께 멈춰, 이후 손 없이 다시 켜지지 않게 한다."""
    if not hands_free_active(db, account):
        return live_status(db, account)
    db.add(Approval(account_id=account.id, action=HANDS_FREE_ACTION, approved=False, note=note[:1000]))
    _turn_off_auto_actions(
        db,
        account,
        [
            (LIVE_AUTO_SELL_ACTION, f"{note}: 매도 자동매매 중지"),
            (LIVE_AUTO_BUY_ACTION, f"{note}: 매수 자동매매 중지"),
            (LIVE_AUTO_ACTION, f"{note}: 레거시 자동매매 중지"),
        ],
    )
    db.commit()
    return live_status(db, account)


def ensure_hands_free_gates(db: Session, account: Account) -> list[str]:
    """무인 ON이면 당일 매도·매수 승인과 자동매매 매도·매수를 순서대로 연다. 남긴 안내 문구를 돌려준다."""
    notes: list[str] = []
    if not hands_free_active(db, account):
        return notes
    switch_on, keys_ready = _switch_and_keys(db, account)
    if not switch_on or not keys_ready:
        notes.append("무인 자동매매가 켜져 있지만 실주문 스위치 또는 실전 키가 없어 게이트를 열지 않습니다.")
        return notes

    from backend.services.trading_settings import read_settings

    view = read_settings(db, "live")
    chosen = [item for item in view.symbols if item.enabled] if view.configured_symbols else []
    if not view.auto_pick and not chosen:
        notes.append("무인 자동매매: 실전 설정에 종목·자동 선정이 없어 게이트를 열지 않습니다.")
        return notes

    # 소액 실전에서 고가주를 피하려면 잔고 맞춤이 켜져 있어야 한다.
    row = db.get(TradingSetting, (account.id, "live"))
    if row is not None and not row.balance_sized:
        row.balance_sized = True
        db.commit()
        notes.append("무인 자동매매: 잔고 맞춤을 켰습니다.")

    sell_raw = _gate_from_actions(db, account.id, LIVE_SELL_ACTION, LIVE_ACTION)
    buy_raw = _gate_from_actions(db, account.id, LIVE_BUY_ACTION, LIVE_ACTION)
    changed = False
    if not sell_raw.approved:
        db.add(Approval(account_id=account.id, action=LIVE_SELL_ACTION, approved=True, note="무인 자동매매: 당일 매도 승인"))
        changed = True
        notes.append("무인 자동매매: 당일 매도 승인을 열었습니다.")
    if not buy_raw.approved:
        db.add(Approval(account_id=account.id, action=LIVE_BUY_ACTION, approved=True, note="무인 자동매매: 당일 매수 승인"))
        changed = True
        notes.append("무인 자동매매: 당일 매수 승인을 열었습니다.")
    if not account.live_trading_enabled:
        account.live_trading_enabled = True
        changed = True
    if changed:
        db.commit()

    if not live_auto_active(db, account, "sell"):
        db.add(
            Approval(
                account_id=account.id,
                action=LIVE_AUTO_SELL_ACTION,
                approved=True,
                note="무인 자동매매: 매도 자동매매 시작",
            )
        )
        db.commit()
        notes.append("무인 자동매매: 매도 자동매매를 켰습니다.")
    if not live_auto_active(db, account, "buy"):
        db.add(
            Approval(
                account_id=account.id,
                action=LIVE_AUTO_BUY_ACTION,
                approved=True,
                note="무인 자동매매: 매수 자동매매 시작",
            )
        )
        db.commit()
        notes.append("무인 자동매매: 매수 자동매매를 켰습니다.")
    return notes
