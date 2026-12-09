"""무인 자동매매: 한 번 허용하면 당일 승인·자동매매 매도/매수를 서버가 연다."""

from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _settings
from backend.tests.test_kis import LIVE_ENV, LIVE_KEYS, _configure, _reset, _restore

CODE = "999023"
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


def _prepare_live_settings(client) -> None:
    strategy_before = client.get("/api/strategy").json()
    assert client.put(
        "/api/strategy",
        json={k: strategy_before[k] for k in STRATEGY_KEYS} | {"enabled": True},
    ).status_code == 200
    body = _settings(
        buy_rule=strategy_before["buy_rule"],
        sell_rule=strategy_before["sell_rule"],
        # 이후 실전 주문 테스트의 FakeKIS 보유평가(~70만원)보다 낮으면 안 된다.
        max_invest_amount=1_000_000,
        auto_pick=True,
        pick_count=30,
        balance_sized=False,
        symbols=[{"code": CODE, "enabled": True, "order_amount": 100_000}],
    )
    client.post("/api/symbols", json={"code": CODE, "name": "무인점검"})
    assert client.put("/api/trading/settings", params={"target": "live"}, json=body).status_code == 200


def _cleanup_live(previous) -> None:
    """다른 테스트에 실전 게이트·신규주문 중지가 남지 않게 되돌린다."""
    try:
        with auth_client() as client:
            client.post("/api/live/hands-free/off")
            client.post("/api/live/revoke")
            client.post("/api/orders/resume")
    finally:
        _restore(previous)
        _reset()


def test_hands_free_opens_day_and_auto_gates(monkeypatch):
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    try:
        _reset()
        with auth_client() as client:
            client.post("/api/live/revoke")
            client.post("/api/live/hands-free/off")
            _prepare_live_settings(client)

            text = client.get("/api/status").json()["hands_free_confirm_text"]
            assert text == "무인 자동매매를 허용합니다"

            wrong = client.post("/api/live/hands-free", json={"confirm": "네"})
            assert wrong.status_code == 422

            on = client.post("/api/live/hands-free", json={"confirm": text})
            assert on.status_code == 200, on.text
            body = on.json()
            assert body["hands_free"] is True
            assert body["sell_approved"] is True
            assert body["buy_approved"] is True

            trading = client.get("/api/trading/status", params={"target": "live"}).json()
            assert trading["hands_free"] is True
            assert trading["enabled"] is True
            assert trading["live_auto_sell_enabled"] is True
            assert trading["live_auto_buy_enabled"] is True
            settings = client.get("/api/trading/settings", params={"target": "live"}).json()
            assert settings["balance_sized"] is True, "무인 허용 시 잔고 맞춤을 켠다"

            off = client.post("/api/live/hands-free/off")
            assert off.status_code == 200
            assert off.json()["hands_free"] is False
            after = client.get("/api/trading/status", params={"target": "live"}).json()
            assert after["live_auto_sell_enabled"] is False
            assert after["live_auto_buy_enabled"] is False
            assert after["enabled"] is False
    finally:
        _cleanup_live(previous)


def test_hands_free_blocked_when_live_switch_off(monkeypatch):
    previous = _configure({**LIVE_KEYS, "TRADING_MODE": "paper", "LIVE_TRADING_ENABLED": "false"})
    try:
        _reset()
        with auth_client() as client:
            text = client.get("/api/status").json()["hands_free_confirm_text"]
            blocked = client.post("/api/live/hands-free", json={"confirm": text})
            assert blocked.status_code == 409
            assert "스위치" in blocked.json()["detail"]
    finally:
        _cleanup_live(previous)


def test_emergency_stop_disables_hands_free(monkeypatch):
    previous = _configure({**LIVE_ENV, **LIVE_KEYS})
    try:
        _reset()
        with auth_client() as client:
            client.post("/api/live/revoke")
            _prepare_live_settings(client)
            text = client.get("/api/status").json()["hands_free_confirm_text"]
            assert client.post("/api/live/hands-free", json={"confirm": text}).status_code == 200
            assert client.get("/api/status").json()["hands_free"] is True

            stopped = client.post("/api/trading/emergency-stop")
            assert stopped.status_code == 200
            assert any("무인" in note for note in stopped.json()["notes"])
            assert client.get("/api/status").json()["hands_free"] is False
            # 긴급 중지는 신규 주문도 막으므로, 이 테스트 안에서 재개해 다른 테스트에 영향을 주지 않는다.
            assert client.post("/api/orders/resume").status_code == 200
    finally:
        _cleanup_live(previous)
