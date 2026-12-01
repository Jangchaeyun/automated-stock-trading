"""텔레그램 알림: 저장·암호화·시험 발송·실패 처리·알림 종류·중복 억제. 실제 텔레그램으로는 나가지 않는다."""

import json
import logging

import httpx
import pytest
from sqlalchemy import select

from backend.database.session import SessionLocal
from backend.models.tables import Account, NotificationSetting
from backend.services import notifier
from backend.services.auto_trader import as_account
from backend.services.trading_settings import log_event
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _cleanup, _settings, _strategy, _symbols

TOKEN = "123456789:AAFakeTokenFakeTokenFake_1234"
CHAT = "987654321"


class FakeTelegram:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.sent: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert TOKEN in str(request.url), "토큰은 텔레그램 주소로만 간다"
        self.sent.append(json.loads(request.content))
        return httpx.Response(self.status, json={"ok": self.status == 200})


@pytest.fixture
def telegram(monkeypatch):
    fake = FakeTelegram()
    notifier.set_transport(httpx.MockTransport(fake))
    notifier.reset_repeats()
    monkeypatch.setattr(notifier, "_spawn", lambda function, *args: function(*args))
    try:
        yield fake
    finally:
        notifier.set_transport(None)
        notifier.reset_repeats()
        with auth_client() as client:
            client.delete("/api/notifications")


def _save(client, **overrides):
    body = {"bot_token": TOKEN, "chat_id": CHAT, "enabled": True, "notify_orders": True, "notify_alerts": True}
    body.update(overrides)
    return client.put("/api/notifications", json=body)


def _account_id() -> int:
    db = SessionLocal()
    try:
        return db.scalars(select(Account.id).order_by(Account.id)).first()
    finally:
        db.close()


def _alert(message: str, *, level: str = "error", category: str = "auto", notify: str | None = None) -> None:
    db = SessionLocal()
    try:
        with as_account(_account_id()):
            log_event(db, level, category, message, notify=notify)
    finally:
        db.close()


def test_token_is_validated_encrypted_and_never_returned(telegram):
    with auth_client() as client:
        assert client.get("/api/notifications").json()["configured"] is False
        for bad in (
            {"bot_token": "abc", "chat_id": CHAT},
            {"bot_token": TOKEN, "chat_id": "not-a-chat"},
            {"bot_token": TOKEN, "chat_id": ""},
            {"bot_token": "", "chat_id": ""},
        ):
            assert _save(client, **bad).status_code == 422, bad

        saved = _save(client)
        assert saved.status_code == 200
        body = saved.json()
        assert body["configured"] is True and body["enabled"] is True
        assert body["token_hint"] == "****1234" and body["chat_hint"] == "****4321"
        assert TOKEN not in saved.text and CHAT not in saved.text
        assert TOKEN not in client.get("/api/notifications").text

        db = SessionLocal()
        try:
            row = db.get(NotificationSetting, _account_id())
            assert TOKEN not in row.bot_token_enc and CHAT not in row.chat_id_enc, "DB에는 암호문만 있다"
        finally:
            db.close()

        # 토큰·채팅 ID를 비워 보내면 저장된 값은 두고 스위치만 바뀐다.
        toggled = client.put("/api/notifications", json={"enabled": False, "notify_orders": False, "notify_alerts": True})
        assert toggled.status_code == 200 and toggled.json()["enabled"] is False
        assert toggled.json()["token_hint"] == "****1234"
        assert client.put("/api/notifications", json={"bot_token": TOKEN, "enabled": True}).status_code == 422, "하나만 바꾸는 것은 막는다"

        assert client.delete("/api/notifications").json()["configured"] is False


def test_test_message_reports_success_and_friendly_failures(telegram, caplog):
    with auth_client() as client:
        assert client.post("/api/notifications/test").status_code == 409, "저장 전에는 보낼 수 없다"
        assert _save(client).status_code == 200

        ok = client.post("/api/notifications/test")
        assert ok.status_code == 200 and "시험 메시지" in ok.json()["message"]
        assert telegram.sent[-1]["chat_id"] == CHAT and "시험 메시지" in telegram.sent[-1]["text"]
        assert client.get("/api/notifications").json()["last_status"] == "시험 메시지를 보냈습니다."

        for status, hint in ((401, "봇 토큰"), (400, "채팅 ID"), (403, "차단"), (429, "잠시")):
            telegram.status = status
            failed = client.post("/api/notifications/test")
            assert failed.status_code == 502 and hint in failed.json()["detail"], status
            assert TOKEN not in failed.text

        def explode(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError(f"연결 실패 {request.url}")

        notifier.set_transport(httpx.MockTransport(explode))
        with caplog.at_level(logging.DEBUG):
            down = client.post("/api/notifications/test")
        assert down.status_code == 502 and "연결하지 못했습니다" in down.json()["detail"]
        assert TOKEN not in down.text and TOKEN not in caplog.text, "오류 메시지와 로그에 토큰(요청 주소)이 새면 안 된다"
        assert TOKEN not in client.get("/api/notifications").text


def test_orders_and_alerts_are_sent_by_kind_and_switches(telegram):
    with auth_client() as client:
        _alert("알림 없음 상태의 오류")
        assert telegram.sent == [], "설정이 없으면 보내지 않는다"

        assert _save(client).status_code == 200
        _alert("모의투자 자동 실행 실패. 시세를 받지 못했습니다.")
        assert len(telegram.sent) == 1 and "알림" in telegram.sent[0]["text"] and "시세를 받지 못했습니다" in telegram.sent[0]["text"]

        _alert("자동매매. 삼성전자 5주 매수", level="info", category="order")
        assert len(telegram.sent) == 2 and "주문" in telegram.sent[1]["text"]

        _alert("그냥 실행 기록", level="info", category="auto")
        _alert("설정 저장", level="info", category="settings")
        assert len(telegram.sent) == 2, "오류·주문이 아닌 기록은 알리지 않는다"

        _alert("오늘 실주문 승인이 없어 멈췄습니다.", level="info", category="auto", notify="alert")
        assert len(telegram.sent) == 3, "알림으로 지정한 기록은 보낸다"

        assert client.put("/api/notifications", json={"enabled": True, "notify_orders": False, "notify_alerts": True}).status_code == 200
        _alert("주문 알림 끔", level="info", category="order")
        assert len(telegram.sent) == 3
        _alert("다른 오류")
        assert len(telegram.sent) == 4

        assert client.put("/api/notifications", json={"enabled": False, "notify_orders": True, "notify_alerts": True}).status_code == 200
        _alert("전체 끔 상태의 오류 2")
        assert len(telegram.sent) == 4


def test_same_alert_is_sent_once_and_failures_do_not_break_trading(telegram):
    with auth_client() as client:
        assert _save(client).status_code == 200
        for _ in range(5):
            _alert("1분마다 되풀이되는 같은 오류")
        assert len(telegram.sent) == 1, "같은 알림은 30분 안에 한 번만"
        _alert("다른 내용의 오류")
        assert len(telegram.sent) == 2

        telegram.status = 401
        _alert("전송이 거절되는 중의 오류")  # 예외가 밖으로 나오지 않아야 한다.
        status = client.get("/api/notifications").json()
        assert status["last_status"].startswith("실패") and "봇 토큰" in status["last_status"]


def test_auto_trading_orders_reach_the_phone(telegram):
    with auth_client() as client:
        try:
            _symbols(client, codes=("777701",))
            assert client.put("/api/strategy", json=_strategy() | {"buy_rule": "ma_cross", "sell_rule": "ma_cross"}).status_code == 200
            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", order_amount=120,
                                                                    symbols=[{"code": "777701"}])).status_code == 200
            assert _save(client).status_code == 200
            started = client.post("/api/trading/start").json()
            assert started["placed"], started["notes"]
            assert any("자동매매" in item["text"] and "[국내 주식 자동매매 · 주문]" in item["text"] for item in telegram.sent), telegram.sent
            assert client.post("/api/trading/stop").status_code == 200
        finally:
            _cleanup()
