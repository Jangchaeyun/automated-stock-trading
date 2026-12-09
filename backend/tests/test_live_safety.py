"""실전 안전장치 점검. 확인 번호는 한 번만 쓰고 확인한 주문에만 맞으며, 실전 자동매매는 오늘 승인과 확인 문구가 모두 있어야 켜지고,
긴급 중지는 두 계좌를 모두 끄고 새 주문을 막는다. 실제 증권사로는 나가지 않는다(가짜 KIS 서버).

이 파일이 만든 종목·캔들·신호·실전 설정은 끝에 지워서 다른 테스트의 전략 판단에 영향을 주지 않게 한다.
계좌 전략은 모의와 실전이 함께 쓰므로, 실전 자동매매 테스트가 바꾼 전략은 원래 값으로 되돌린다."""

import httpx
from sqlalchemy import delete, update

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.models.tables import Account, Candle, Signal, Symbol, TradingSetting, TradingSymbol
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _settings
from backend.tests.test_kis import FakeKis, LIVE_ENV, LIVE_KEYS, _configure, _reset, _restore

CODE = "999003"
STRATEGY_KEYS = (
    "enabled",
    "timeframe",
    "ma_short",
    "ma_long",
    "rsi_period",
    "rsi_oversold",
    "rsi_overbought",
    "use_rsi_filter",
    "volume_period",
    "volume_ratio_min",
    "use_volume_filter",
)


def _forget_test_rows() -> None:
    db = SessionLocal()
    try:
        db.execute(delete(Signal).where(Signal.symbol_code == CODE))
        db.execute(delete(TradingSymbol).where(TradingSymbol.symbol_code == CODE))
        db.execute(delete(TradingSetting).where(TradingSetting.target == "live"))
        db.execute(delete(Candle).where(Candle.symbol_code == CODE))
        db.execute(delete(Symbol).where(Symbol.code == CODE))
        db.commit()
    finally:
        db.close()


def _order_body(side: str, quantity: int, key: str, token: str | None = None, target: str = "live") -> dict:
    return {
        "side": side,
        "quantity": quantity,
        "idempotency_key": key,
        "target": target,
        "confirm_token": token,
    }


def _check(client, side: str, quantity: int) -> dict:
    response = client.post(
        "/api/orders/check",
        json={"code": CODE, "side": side, "quantity": quantity, "target": "live"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def _live_ready(client) -> None:
    client.post("/api/symbols", json={"code": CODE, "name": "실전안전점검"})
    client.post("/api/live/revoke")
    status = client.get("/api/status").json()
    assert client.post("/api/live/approve", json={"confirm": status["live_sell_confirm_text"], "side": "sell"}).status_code == 200
    assert client.post("/api/live/approve", json={"confirm": status["live_buy_confirm_text"], "side": "buy"}).status_code == 200


def test_live_confirmation_number_is_single_use_and_bound_to_the_checked_order(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    set_transport(httpx.MockTransport(fake))
    try:
        _reset()
        with auth_client() as client:
            _live_ready(client)

            no_token = client.post(f"/api/symbols/{CODE}/orders", json=_order_body("buy", 1, "live-no-token"))
            assert no_token.status_code == 409
            assert len(fake.calls("/order-cash")) == 0, "확인 번호 없이는 KIS로 나가지 않는다"

            check = _check(client, "buy", 1)
            token = check["confirm_token"]
            assert check["ok"] is True and token

            # 확인과 다른 주문(매도 1주)은 나가지 않고, 이 확인 번호는 그 시도에서 없어진다.
            different = client.post(f"/api/symbols/{CODE}/orders", json=_order_body("sell", 1, "live-diff", token))
            assert different.status_code == 409
            assert len(fake.calls("/order-cash")) == 0

            again_after_mismatch = client.post(f"/api/symbols/{CODE}/orders", json=_order_body("buy", 1, "live-after", token))
            assert again_after_mismatch.status_code == 409, "틀린 시도에 쓴 확인 번호는 다시 쓸 수 없다"
            assert len(fake.calls("/order-cash")) == 0

            fresh = _check(client, "buy", 1)["confirm_token"]
            sent = client.post(f"/api/symbols/{CODE}/orders", json=_order_body("buy", 1, "live-ok", fresh))
            assert sent.status_code == 200, sent.text
            assert len(fake.calls("/order-cash")) == 1

            reused = client.post(f"/api/symbols/{CODE}/orders", json=_order_body("buy", 1, "live-reuse", fresh))
            assert reused.status_code == 409, "같은 확인 번호로 두 번 나가지 않는다"
            assert len(fake.calls("/order-cash")) == 1
    finally:
        set_transport(None)
        _restore(previous)
        _reset()
        _forget_test_rows()


def test_live_auto_trading_needs_todays_approval_and_the_exact_confirmation_text(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    set_transport(httpx.MockTransport(fake))
    try:
        _reset()
        with auth_client() as client:
            strategy_before = client.get("/api/strategy").json()
            try:
                client.post("/api/symbols", json={"code": CODE, "name": "실전안전점검"})
                client.post("/api/live/revoke")
                trading_status = client.get("/api/trading/status", params={"target": "live"}).json()
                confirm_text = trading_status["live_auto_sell_confirm_text"]
                assert confirm_text == "실전 자동매매 매도를 시작합니다"

                # 계좌 전략은 모의와 함께 쓰므로, 매매 규칙은 지금 값 그대로 보낸다.
                assert client.put("/api/strategy", json={k: strategy_before[k] for k in STRATEGY_KEYS} | {"enabled": True}).status_code == 200
                body = _settings(
                    buy_rule=strategy_before["buy_rule"],
                    sell_rule=strategy_before["sell_rule"],
                    max_invest_amount=500_000,
                    symbols=[{"code": CODE, "enabled": True, "order_amount": 200_000}],
                )
                assert client.put("/api/trading/settings", params={"target": "live"}, json=body).status_code == 200

                no_approval = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": confirm_text, "side": "sell"},
                )
                assert no_approval.status_code == 409
                assert "승인" in no_approval.json()["detail"]

                day = client.get("/api/status").json()
                assert client.post("/api/live/approve", json={"confirm": day["live_sell_confirm_text"], "side": "sell"}).status_code == 200

                wrong = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": "네", "side": "sell"},
                )
                assert wrong.status_code == 422
                assert "확인 문구" in wrong.json()["detail"]
                assert client.get("/api/trading/status", params={"target": "live"}).json()["enabled"] is False

                no_body = client.post("/api/trading/start", params={"target": "live"}, json={"side": "sell"})
                assert no_body.status_code == 422, "확인 문구 없이는 시작하지 않는다"
                assert client.get("/api/trading/status", params={"target": "live"}).json()["enabled"] is False

                started = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": confirm_text, "side": "sell"},
                )
                assert started.status_code == 200, started.text
                assert client.get("/api/trading/status", params={"target": "live"}).json()["enabled"] is True

                stopped = client.post("/api/trading/stop", params={"target": "live"}, json={})
                assert stopped.status_code == 200
                assert client.get("/api/trading/status", params={"target": "live"}).json()["enabled"] is False
            finally:
                _reset()
                restored = client.put("/api/strategy", json={k: strategy_before[k] for k in STRATEGY_KEYS})
                assert restored.status_code == 200, restored.text
    finally:
        set_transport(None)
        _restore(previous)
        _reset()
        _forget_test_rows()


def test_emergency_stop_turns_both_accounts_off_and_blocks_new_orders(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    _reset()
    db = SessionLocal()
    try:
        db.execute(update(Account).values(auto_trading_enabled=True))
        db.commit()
    finally:
        db.close()
    try:
        with auth_client() as client:
            assert client.get("/api/trading/status", params={"target": "paper"}).json()["enabled"] is True

            stopped = client.post("/api/trading/emergency-stop")
            assert stopped.status_code == 200, stopped.text
            notes = stopped.json()["notes"]
            assert any("새 주문을 중지" in note for note in notes)
            assert any("보유 종목은 팔지 않았습니다" in note for note in notes)

            assert client.get("/api/trading/status", params={"target": "paper"}).json()["enabled"] is False
            assert client.get("/api/status").json()["new_orders_allowed"] is False

            blocked = client.post(
                f"/api/symbols/{CODE}/orders",
                json={"side": "buy", "quantity": 1, "idempotency_key": "emergency-blocked", "target": "paper"},
            )
            assert blocked.status_code == 409
            assert "중지" in blocked.json()["detail"]

            resumed = client.post("/api/orders/resume")
            assert resumed.status_code == 200
            assert client.get("/api/status").json()["new_orders_allowed"] is True
    finally:
        _reset()
        _forget_test_rows()
