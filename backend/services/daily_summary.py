"""장 마감 전 오늘 성과 요약 알림.

평일 15:00~15:25(한국 시각)에 계정마다 하루 한 번, 매수·매도 건수와 실현·평가손익을 텔레그램/웹 알림으로 보낸다.
알림 설정의 notify_alerts 스위치를 「장 마감 전 성과 요약」으로 쓴다."""

from __future__ import annotations

import logging
from datetime import date, time

from sqlalchemy import select

from backend.database.session import SessionLocal
from backend.models.tables import Account, Fill, NotificationSetting, Order, StockMaster, Symbol
from backend.services import notifier, performance
from backend.services.auto_trader import as_account
from backend.services.market_data import KST, from_storage_utc
from backend.services.paper_orders import TARGET_LIVE, TARGET_PAPER
from backend.services.trading_settings import log_event, now_kst

logger = logging.getLogger(__name__)

SUMMARY_START = time(15, 0)
SUMMARY_END = time(15, 25)
FILLED = ("filled", "partial")


def _today() -> date:
    return now_kst().date()


def in_summary_window(moment=None) -> bool:
    local = moment or now_kst()
    if local.weekday() >= 5:
        return False
    clock = local.time()
    return SUMMARY_START <= clock < SUMMARY_END


def filled_side_names(db, account_id: int, mode: str, day: date) -> tuple[list[str], list[str]]:
    """지정일 체결된 매수·매도 종목 이름(없으면 코드)을 각각 돌려준다. 같은 종목은 한 번만. 보유 여부와 무관."""
    rows = db.execute(
        select(Order, Fill)
        .join(Fill, Fill.order_id == Order.id)
        .where(Order.account_id == account_id, Order.mode == mode, Order.status.in_(FILLED))
        .order_by(Fill.filled_at, Fill.id)
    ).all()
    seen: set[int] = set()
    buy_codes: list[str] = []
    sell_codes: list[str] = []
    for order, fill in rows:
        local_day = from_storage_utc(fill.filled_at).astimezone(KST).date()
        if local_day != day or order.id in seen:
            continue
        seen.add(order.id)
        if order.side == "buy":
            if order.symbol_code not in buy_codes:
                buy_codes.append(order.symbol_code)
        elif order.symbol_code not in sell_codes:
            sell_codes.append(order.symbol_code)
    codes = list(dict.fromkeys([*buy_codes, *sell_codes]))
    names: dict[str, str] = {}
    if codes:
        names.update(
            {row.code: row.name for row in db.scalars(select(Symbol).where(Symbol.code.in_(codes))).all() if row.name}
        )
        missing = [code for code in codes if code not in names]
        if missing:
            names.update(
                {
                    row.code: row.name
                    for row in db.scalars(select(StockMaster).where(StockMaster.code.in_(missing))).all()
                    if row.name
                }
            )
    def label(code: str) -> str:
        name = names.get(code)
        return f"{name}({code})" if name else code

    return [label(code) for code in buy_codes], [label(code) for code in sell_codes]


def _format_won(value: int) -> str:
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,}원"


def _format_names(label: str, names: list[str]) -> str:
    if not names:
        return f"{label} 0건"
    return f"{label} {len(names)}건: {', '.join(names)}"


def build_summary_text(db, account: Account, target: str) -> str:
    day = _today()
    report = performance.build_performance(db, target, history_limit=None, with_balance=True)
    realized = performance.realized_between(db, target, day, day)
    mode = "live" if target == TARGET_LIVE else "paper"
    buys, sells = filled_side_names(db, account.id, mode, day)
    label = "실전" if target == TARGET_LIVE else "모의투자"
    return (
        f"오늘 성과 요약 ({label}) · {day.isoformat()}\n"
        f"실현손익 {_format_won(realized)} · 평가손익 {_format_won(report.unrealized_pnl)}\n"
        f"{_format_names('매수', buys)}\n"
        f"{_format_names('매도', sells)}\n"
        f"장 마감 전 안내입니다."
    )


def send_daily_summary_for_account(db, account: Account) -> list[str]:
    """이 계정에 오늘 요약이 아직이면 모의·실전 각각 보낸다."""
    row = db.get(NotificationSetting, account.id)
    if row is None or not row.enabled or not row.notify_alerts:
        return []
    today = _today().isoformat()
    if (row.last_daily_summary_on or "") == today:
        return []
    sent: list[str] = []
    for target in (TARGET_PAPER, TARGET_LIVE):
        try:
            text = build_summary_text(db, account, target)
        except Exception as error:
            logger.warning(
                "오늘 성과 요약을 만들지 못했습니다(계정 %s, %s): %s",
                account.id,
                target,
                type(error).__name__,
            )
            continue
        log_event(db, "info", "daily", text, notify=notifier.KIND_DAILY)
        sent.append(text)
    row = db.get(NotificationSetting, account.id)
    if row is not None and sent:
        row.last_daily_summary_on = today
        db.commit()
    return sent


def send_due_daily_summaries() -> int:
    """창 안에 있으면 알림이 켜진 계정에 요약을 보낸다. 보낸 계정 수를 돌려준다."""
    if not in_summary_window():
        return 0
    db = SessionLocal()
    count = 0
    try:
        accounts = list(db.scalars(select(Account).order_by(Account.id)).all())
        for account in accounts:
            with as_account(account.id):
                try:
                    if send_daily_summary_for_account(db, account):
                        count += 1
                except Exception:
                    logger.exception("오늘 성과 요약 전송 실패(계정 %s)", account.id)
        return count
    finally:
        db.close()
