"""서버를 다시 켰을 때 이어받는 일.

- 자동매매 켜짐 상태, 설정, 주문 기록은 DB에 있어서 그대로 이어진다. 다음 실행 시각만 메모리에 있어서, 켜지면 매매 가능 시간 안에
  바로 한 번 돌고(KIS 체결 확인부터 시작), 그 뒤로 설정한 간격을 따른다.
- 주문을 KIS로 보내는 도중에 서버가 꺼졌다면 그 주문은 'sending'(보내는 중)으로 남는다. 접수됐는지 알 수 없고, 이대로 두면
  같은 종목의 새 주문을 영원히 막고 체결 확인 대상에서도 빠진다. 그래서 '결과 확인 필요'로 바꾸고 새 주문을 중지한 뒤,
  사용자가 KIS에서 확인하고 직접 재개하게 한다(주문 결과를 모를 때의 평소 규칙과 같다)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from sqlalchemy import select

from backend.database.session import SessionLocal
from backend.models.tables import Account, Order
from backend.services.auto_trader import as_account
from backend.services.live_gate import live_auto_active
from backend.services.trading_settings import log_event

logger = logging.getLogger(__name__)

INTERRUPTED_NOTE = (
    " | 서버가 다시 켜지기 전에 KIS로 보내던 주문입니다. 접수됐을 수 있으니 KIS에서 확인해 주세요. "
    "확인한 뒤 「주문 재개」를 눌러야 새 주문이 나갑니다."
)


@dataclass
class RecoveryReport:
    interrupted_orders: list[int] = field(default_factory=list)
    paused_accounts: list[int] = field(default_factory=list)
    resumed_accounts: list[int] = field(default_factory=list)


def recover_after_restart() -> RecoveryReport:
    report = RecoveryReport()
    db = SessionLocal()
    try:
        stuck = db.scalars(select(Order).where(Order.status == "sending").order_by(Order.id)).all()
        by_account: dict[int, list[Order]] = {}
        for order in stuck:
            order.status = "unknown"
            order.message = (order.message or "") + INTERRUPTED_NOTE
            by_account.setdefault(order.account_id, []).append(order)
            report.interrupted_orders.append(order.id)
        for account_id in by_account:
            account = db.get(Account, account_id)
            if account is not None:
                account.new_orders_allowed = False
                report.paused_accounts.append(account.id)
        db.commit()
        for account_id, orders in by_account.items():
            codes = ", ".join(sorted({order.symbol_code for order in orders}))
            with as_account(account_id):
                log_event(
                    db,
                    "error",
                    "auto",
                    f"서버가 꺼지는 순간 KIS로 보내던 주문 {len(orders)}건({codes})의 결과를 알 수 없습니다. "
                    "KIS에서 접수 여부를 확인하고, 새 주문을 중지했으니 확인 뒤 「주문 재개」를 눌러 주세요.",
                    notify="alert",
                )
        for account in db.scalars(select(Account).order_by(Account.id)).all():
            with as_account(account.id):
                if account.auto_trading_enabled or live_auto_active(db, account):
                    report.resumed_accounts.append(account.id)
                    log_event(
                        db,
                        "info",
                        "auto",
                        "서버가 다시 켜져 자동매매를 이어서 돕니다. 켜 둔 상태와 설정은 그대로입니다."
                        + (" 새 주문이 중지되어 있어 주문은 나가지 않습니다." if not account.new_orders_allowed else ""),
                        notify="alert",
                    )
    finally:
        db.close()
    return report
