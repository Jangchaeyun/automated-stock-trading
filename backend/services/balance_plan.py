"""잔고 맞춤. 내 예수금과 남은 투자 한도에 맞춰 종목당 쓸 금액을 정한다.

원칙: 사용자가 정한 한도를 넘기지 않는다. 한 번 살 때 쓸 돈(주문 한도)은 상한으로 남고, 잔고 맞춤은 그 안에서
금액을 더 줄이기만 한다. 수수료·가격 변동에 대비해 현금의 일부(예비금)는 항상 남긴다.

현금 기준은 증권사 예수금(dnca_tot_amt)이다. 주문가능현금(buying power)과 숫자가 다를 수 있다."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from backend.services.paper_orders import ROUTE_LOCAL, _account, kis_balance

RESERVE_PERCENT = 5


@dataclass(frozen=True)
class Budget:
    cash: int
    invested: int
    max_invest: int
    usable: int
    free_slots: int
    per_order: int

    def describe(self) -> str:
        return (
            f"잔고 맞춤: 예수금 {self.cash:,}원에서 예비금 {RESERVE_PERCENT}%를 남기고, "
            f"남은 투자 한도 {max(self.max_invest - self.invested, 0):,}원 안에서 쓸 수 있는 돈 {self.usable:,}원을 "
            f"새로 살 수 있는 종목 {self.free_slots}개에 나눠 종목당 {self.per_order:,}원까지 씁니다."
        )


def compute(cash: int, invested: int, max_invest: int, max_holdings: int, held: int, order_cap: int) -> Budget:
    """종목당 주문 금액 = min(쓸 수 있는 돈 ÷ 새로 살 수 있는 종목 수, 1회 주문 한도). 자리가 없으면 0."""
    cash = max(int(cash), 0)
    reserved = cash * (100 - RESERVE_PERCENT) // 100
    usable = max(min(reserved, max_invest - invested), 0)
    slots = max(max_holdings - held, 0)
    per_order = min(usable // slots, max(order_cap, 0)) if slots else 0
    return Budget(cash, invested, max_invest, usable, slots, per_order)


def cash_for(db: Session, route: str, mode: str) -> int:
    """예산 계산에 쓰는 현금. KIS 경로는 증권사 예수금, 로컬 모의는 앱 계좌 현금."""
    if route != ROUTE_LOCAL:
        return max(kis_balance(db, mode).cash, 0)
    return max(_account(db).cash, 0)
