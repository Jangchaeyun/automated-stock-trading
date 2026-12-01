"""서버를 다시 켰을 때: 보내던 중 끊긴 주문 정리, 자동매매 켜짐 상태 이어받기, 재시작 알림."""

from sqlalchemy import delete, select, update

from backend.database.session import SessionLocal
from backend.models.tables import Account, AppLog, Candle, Order, Signal, Symbol
from backend.services.auto_trader import AutoTrader, as_account
from backend.services.recovery import recover_after_restart
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _cleanup, _settings, _strategy, _symbols
from backend.tests.test_notifications import _save, telegram  # noqa: F401  (telegram은 pytest 도구)

CODE = "999801"  # 다른 테스트가 남기는 종목과 겹치지 않는 전용 코드


def _account_id() -> int:
    db = SessionLocal()
    try:
        return db.scalars(select(Account.id).order_by(Account.id)).first()
    finally:
        db.close()


def _add_order(status: str, key: str, broker_order_id: str | None = None) -> int:
    db = SessionLocal()
    try:
        order = Order(
            account_id=_account_id(),
            symbol_code=CODE,
            side="buy",
            order_type="market",
            quantity=3,
            price=70000,
            status=status,
            idempotency_key=key,
            broker_order_id=broker_order_id,
            mode="paper",
            message="KIS 모의투자로 보내는 중입니다.",
        )
        db.add(order)
        db.commit()
        return order.id
    finally:
        db.close()


def _order(order_id: int) -> Order:
    db = SessionLocal()
    try:
        return db.get(Order, order_id)
    finally:
        db.close()


def _new_orders_allowed() -> bool:
    db = SessionLocal()
    try:
        return db.get(Account, _account_id()).new_orders_allowed
    finally:
        db.close()


def _forget() -> None:
    """이 테스트가 만든 종목과 봉, 신호를 지운다(주문은 _cleanup이 먼저 지운다)."""
    db = SessionLocal()
    try:
        db.execute(delete(Signal).where(Signal.symbol_code == CODE))
        db.execute(delete(Candle).where(Candle.symbol_code == CODE))
        db.execute(delete(Symbol).where(Symbol.code == CODE))
        db.execute(update(Account).where(Account.id == _account_id()).values(new_orders_allowed=True, auto_trading_enabled=False))
        db.commit()
    finally:
        db.close()


def test_orders_cut_off_while_sending_become_unknown_and_pause_new_orders(telegram):
    with auth_client() as client:
        try:
            _symbols(client, codes=(CODE,))
            assert _save(client).status_code == 200
            stuck = _add_order("sending", f"auto-{CODE}-20261125T010000-buy")
            sent = _add_order("submitted", f"auto-{CODE}-20261125T020000-buy", broker_order_id="0000111111")
            assert _new_orders_allowed() is True

            report = recover_after_restart()
            assert report.interrupted_orders == [stuck] and report.paused_accounts == [_account_id()]

            fixed = _order(stuck)
            assert fixed.status == "unknown" and "서버가 다시 켜지기 전에" in fixed.message
            assert _order(sent).status == "submitted", "접수된 주문은 건드리지 않는다"
            assert _new_orders_allowed() is False, "결과를 모르는 주문이 있으면 새 주문을 중지한다"

            db = SessionLocal()
            try:
                logs = db.scalars(select(AppLog).where(AppLog.level == "error")).all()
                assert any("결과를 알 수 없습니다" in row.message for row in logs)
            finally:
                db.close()
            assert any("결과를 알 수 없습니다" in item["text"] for item in telegram.sent), "휴대폰으로도 알린다"

            blocked = client.post("/api/orders/buy", json={"code": CODE, "quantity": 1, "idempotency_key": "after-restart-1",
                                                            "order_type": "market"})
            assert blocked.status_code == 409, "재개 전에는 새 주문이 나가지 않는다"
            assert client.post("/api/orders/resume").json() == {"new_orders_allowed": True}

            again = recover_after_restart()
            assert again.interrupted_orders == [], "두 번째 재시작에서는 더 바꿀 것이 없다"
        finally:
            _cleanup()
            _forget()


def test_auto_trading_state_is_picked_up_again_after_restart(telegram):
    with auth_client() as client:
        try:
            _symbols(client, codes=(CODE,))
            assert client.put("/api/strategy", json=_strategy() | {"buy_rule": "ma_cross", "sell_rule": "ma_cross"}).status_code == 200
            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", order_amount=120,
                                                                    symbols=[{"code": CODE}])).status_code == 200
            assert _save(client).status_code == 200
            assert client.post("/api/trading/start").status_code == 200
            assert client.get("/api/trading/status").json()["enabled"] is True

            # 서버가 꺼졌다 켜진 상황: 메모리 상태(다음 실행 시각 등)가 없는 새 실행기와 복구 절차.
            telegram.sent.clear()
            report = recover_after_restart()
            assert _account_id() in report.resumed_accounts
            assert any("자동매매를 이어서 돕니다" in item["text"] for item in telegram.sent), "재시작을 알린다"

            fresh = AutoTrader()
            account_id = _account_id()
            assert account_id in fresh._auto_account_ids(), "켜 둔 상태는 DB에서 그대로 이어진다"
            with as_account(account_id):
                assert fresh._due(account_id, "paper") is True, "다음 실행 시각이 없으면 매매 가능 시간 안에서 바로 돈다"
                fresh._run_once(account_id, "paper")
                assert fresh.last("paper") is not None and fresh.last("paper").error is None
                assert fresh._due(account_id, "paper") is False, "그 뒤로는 설정한 간격을 따른다"
            db = SessionLocal()
            try:
                assert any("자동 실행 완료" in row.message for row in db.scalars(select(AppLog).where(AppLog.category == "auto")).all())
            finally:
                db.close()
        finally:
            client.post("/api/trading/stop")
            _cleanup()
            _forget()
