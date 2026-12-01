"""잔고 조회 실패와 초당 호출 제한은 신규 주문을 멈추지 않는다. 주문 결과를 모를 때만 멈춘다."""

import pytest

from backend.services import paper_orders
from backend.services.market_data import MarketError


def test_a_failed_balance_read_does_not_halt_new_orders(monkeypatch):
    halted: list[bool] = []
    monkeypatch.setattr(paper_orders, "_halt_new_orders", lambda db: halted.append(True))
    monkeypatch.setattr(paper_orders, "fetch_balance", lambda mode: (_ for _ in ()).throw(MarketError("KIS 잔고를 받지 못했습니다. 500", 502)))
    with pytest.raises(MarketError) as raised:
        paper_orders.kis_balance(None, "paper")
    assert raised.value.status_code == 502
    assert halted == [], "잔고 조회 실패로 계좌 전체 신규 주문을 멈추지 않는다"

