"""실전 매도→매수 승인 분리와 자동매매 단계 시작."""

import httpx
from sqlalchemy import delete

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.models.tables import Candle, Signal, Symbol, TradingSetting, TradingSymbol
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _settings
from backend.tests.test_kis import FakeKis, LIVE_ENV, LIVE_KEYS, _configure, _reset, _restore

CODE = "999013"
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


def _forget() -> None:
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


def test_buy_day_approval_requires_sell_first_and_revoking_sell_clears_buy(monkeypatch):
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    try:
        _reset()
        with auth_client() as client:
            status = client.get("/api/status").json()
            sell_text = status["live_sell_confirm_text"]
            buy_text = status["live_buy_confirm_text"]
            client.post("/api/live/revoke")

            buy_first = client.post("/api/live/approve", json={"confirm": buy_text, "side": "buy"})
            assert buy_first.status_code == 422
            assert "매도" in buy_first.json()["detail"]

            assert client.post("/api/live/approve", json={"confirm": sell_text, "side": "sell"}).status_code == 200
            mid = client.get("/api/status").json()
            assert mid["live_sell_approved"] is True and mid["live_buy_approved"] is False

            assert client.post("/api/live/approve", json={"confirm": buy_text, "side": "buy"}).status_code == 200
            both = client.get("/api/status").json()
            assert both["live_sell_approved"] is True and both["live_buy_approved"] is True

            assert client.post("/api/live/revoke", json={"side": "sell"}).status_code == 200
            cleared = client.get("/api/status").json()
            assert cleared["live_sell_approved"] is False and cleared["live_buy_approved"] is False
    finally:
        _restore(previous)
        _reset()


def test_manual_buy_blocked_when_only_sell_approved(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    set_transport(httpx.MockTransport(fake))
    try:
        _reset()
        with auth_client() as client:
            client.post("/api/symbols", json={"code": CODE, "name": "매도만승인"})
            client.post("/api/live/revoke")
            sell_text = client.get("/api/status").json()["live_sell_confirm_text"]
            assert client.post("/api/live/approve", json={"confirm": sell_text, "side": "sell"}).status_code == 200

            check = client.post(
                "/api/orders/check",
                json={"code": CODE, "side": "buy", "quantity": 1, "target": "live"},
            )
            assert check.status_code == 409
            assert "매수 승인" in check.json()["detail"]

            sell_check = client.post(
                "/api/orders/check",
                json={"code": CODE, "side": "sell", "quantity": 1, "target": "live"},
            )
            # 보유가 없어도 승인 게이트는 통과하고, 수량 부족 등으로 막힐 수 있다.
            assert sell_check.status_code in (200, 409)
            if sell_check.status_code == 409:
                assert "매수 승인" not in sell_check.json()["detail"]
    finally:
        set_transport(None)
        _restore(previous)
        _reset()
        _forget()


def test_live_auto_buy_requires_sell_auto_and_skips_buys_when_sell_only(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    set_transport(httpx.MockTransport(fake))
    try:
        _reset()
        with auth_client() as client:
            strategy_before = client.get("/api/strategy").json()
            try:
                client.post("/api/symbols", json={"code": CODE, "name": "자동단계"})
                client.post("/api/live/revoke")
                status = client.get("/api/status").json()
                sell_day = status["live_sell_confirm_text"]
                buy_day = status["live_buy_confirm_text"]
                assert client.post("/api/live/approve", json={"confirm": sell_day, "side": "sell"}).status_code == 200
                assert client.post("/api/live/approve", json={"confirm": buy_day, "side": "buy"}).status_code == 200

                assert client.put(
                    "/api/strategy",
                    json={k: strategy_before[k] for k in STRATEGY_KEYS} | {"enabled": True},
                ).status_code == 200
                body = _settings(
                    buy_rule=strategy_before["buy_rule"],
                    sell_rule=strategy_before["sell_rule"],
                    max_invest_amount=500_000,
                    symbols=[{"code": CODE, "enabled": True, "order_amount": 200_000}],
                )
                assert client.put("/api/trading/settings", params={"target": "live"}, json=body).status_code == 200

                trading = client.get("/api/trading/status", params={"target": "live"}).json()
                sell_auto = trading["live_auto_sell_confirm_text"]
                buy_auto = trading["live_auto_buy_confirm_text"]

                buy_first = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": buy_auto, "side": "buy"},
                )
                assert buy_first.status_code == 409
                assert "매도" in buy_first.json()["detail"]

                started_sell = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": sell_auto, "side": "sell"},
                )
                assert started_sell.status_code == 200, started_sell.text
                after_sell = client.get("/api/trading/status", params={"target": "live"}).json()
                assert after_sell["enabled"] is True
                assert after_sell["live_auto_sell_enabled"] is True
                assert after_sell["live_auto_buy_enabled"] is False
                notes = " ".join(started_sell.json().get("notes") or [])
                assert "매도만" in notes or "매수 신호는 내지 않습니다" in notes or after_sell["live_auto_buy_enabled"] is False

                started_buy = client.post(
                    "/api/trading/start",
                    params={"target": "live"},
                    json={"confirm": buy_auto, "side": "buy"},
                )
                assert started_buy.status_code == 200, started_buy.text
                after_buy = client.get("/api/trading/status", params={"target": "live"}).json()
                assert after_buy["live_auto_buy_enabled"] is True

                assert client.post("/api/trading/stop", params={"target": "live"}, json={}).status_code == 200
            finally:
                _reset()
                restored = client.put("/api/strategy", json={k: strategy_before[k] for k in STRATEGY_KEYS})
                assert restored.status_code == 200, restored.text
    finally:
        set_transport(None)
        _restore(previous)
        _reset()
        _forget()
