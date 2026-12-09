"""텔레그램 알림: 저장·암호화·시험 발송·매수매도만 알림·일일 요약. 실제 텔레그램으로는 나가지 않는다."""

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from backend.database.session import SessionLocal
from backend.models.tables import Account, NotificationSetting
from backend.services import daily_summary, notifier
from backend.services.auto_trader import as_account
from backend.services.trading_settings import log_event
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _cleanup, _settings, _strategy, _symbols

TOKEN = "123456789:AAFakeTokenFakeTokenFake_1234"
CHAT = "987654321"
KST = ZoneInfo("Asia/Seoul")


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
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["configured"] is True and body["enabled"] is True
        assert body["token_hint"].startswith("****") and TOKEN not in body["token_hint"]
        assert body["chat_hint"].endswith(CHAT[-4:])
        assert TOKEN not in client.get("/api/notifications").text

        again = client.put("/api/notifications", json={"enabled": False, "notify_orders": True, "notify_alerts": True})
        assert again.status_code == 200 and again.json()["enabled"] is False

        tested = client.post("/api/notifications/test")
        assert tested.status_code == 200 and "시험" in tested.json()["message"]
        assert telegram.sent and "시험 메시지" in telegram.sent[0]["text"]

        toggled = client.put("/api/notifications", json={"enabled": False, "notify_orders": False, "notify_alerts": True})
        assert toggled.status_code == 200

        cleared = client.delete("/api/notifications")
        assert cleared.status_code == 200 and cleared.json()["configured"] is False
        assert SessionLocal().get(NotificationSetting, _account_id()) is None
        assert TOKEN not in client.get("/api/notifications").text


def test_only_buy_sell_and_daily_summary_are_notified(telegram):
    with auth_client() as client:
        _alert("설정 전 오류")
        assert telegram.sent == []

        assert _save(client).status_code == 200
        _alert("모의투자 자동 실행 실패. 시세를 받지 못했습니다.")
        assert telegram.sent == [], "오류는 더 이상 알리지 않는다"

        _alert("모의투자 매수 체결 · 삼성전자(005930) 5주 · 70,000원", level="info", category="order")
        assert len(telegram.sent) == 1 and "매수·매도" in telegram.sent[0]["text"]

        _alert("그냥 실행 기록", level="info", category="auto")
        _alert("설정 저장", level="info", category="settings")
        assert len(telegram.sent) == 1

        assert client.put("/api/notifications", json={"enabled": True, "notify_orders": False, "notify_alerts": True}).status_code == 200
        _alert("주문 알림 끔", level="info", category="order")
        assert len(telegram.sent) == 1

        _alert("오늘 성과 요약", level="info", category="daily", notify=notifier.KIND_DAILY)
        assert len(telegram.sent) == 2 and "오늘 성과" in telegram.sent[1]["text"]


def test_same_alert_failures_do_not_break_trading(telegram):
    with auth_client() as client:
        assert _save(client).status_code == 200
        telegram.status = 401
        _alert("전송이 거절되는 중의 매수", level="info", category="order")
        status = client.get("/api/notifications").json()
        assert status["last_status"].startswith("실패") and "봇 토큰" in status["last_status"]


def test_auto_trading_orders_reach_the_phone(telegram):
    with auth_client() as client:
        try:
            _symbols(client, codes=("777701",))
            assert client.put("/api/strategy", json=_strategy() | {"buy_rule": "ma_cross", "sell_rule": "ma_cross"}).status_code == 200
            assert client.put(
                "/api/trading/settings",
                json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", order_amount=120, symbols=[{"code": "777701"}]),
            ).status_code == 200
            assert _save(client).status_code == 200
            started = client.post("/api/trading/start").json()
            assert started["placed"], started["notes"]
            assert any("[국내 주식 자동매매 · 매수·매도]" in item["text"] for item in telegram.sent), telegram.sent
            assert client.post("/api/trading/stop").status_code == 200
        finally:
            _cleanup()


def test_daily_summary_sends_once_in_window(telegram, monkeypatch):
    fixed = datetime(2026, 12, 7, 15, 10, tzinfo=KST)
    monkeypatch.setattr(daily_summary, "now_kst", lambda: fixed)
    monkeypatch.setattr(daily_summary, "in_summary_window", lambda moment=None: True)
    with auth_client() as client:
        assert _save(client).status_code == 200
        first = daily_summary.send_due_daily_summaries()
        assert first >= 1
        assert any("오늘 성과 요약" in item["text"] for item in telegram.sent)
        assert any("매수" in item["text"] and "매도" in item["text"] for item in telegram.sent)
        before = len(telegram.sent)
        again = daily_summary.send_due_daily_summaries()
        assert again == 0
        assert len(telegram.sent) == before


def test_daily_summary_lists_buy_and_sell_names(monkeypatch):
    from sqlalchemy import delete

    from backend.models.tables import Fill, Order, Symbol
    from backend.services.market_data import to_storage_utc

    fixed = datetime(2026, 12, 7, 15, 10, tzinfo=KST)
    monkeypatch.setattr(daily_summary, "now_kst", lambda: fixed)
    keys = ("summary-buy-name", "summary-sell-name")
    with auth_client() as client:
        account_id = _account_id()
        db = SessionLocal()
        try:
            with as_account(account_id):
                db.merge(Symbol(code="005930", name="삼성전자", market="KOSPI", is_active=True))
                db.merge(Symbol(code="000660", name="SK하이닉스", market="KOSPI", is_active=True))
                db.flush()
                buy = Order(
                    account_id=account_id,
                    symbol_code="005930",
                    side="buy",
                    quantity=1,
                    price=70_000,
                    status="filled",
                    mode="paper",
                    order_type="market",
                    message="매수",
                    idempotency_key=keys[0],
                )
                sell = Order(
                    account_id=account_id,
                    symbol_code="000660",
                    side="sell",
                    quantity=1,
                    price=200_000,
                    status="filled",
                    mode="paper",
                    order_type="market",
                    message="매도",
                    idempotency_key=keys[1],
                )
                db.add_all([buy, sell])
                db.flush()
                moment = to_storage_utc(fixed)
                db.add_all(
                    [
                        Fill(order_id=buy.id, quantity=1, price=70_000, filled_at=moment),
                        Fill(order_id=sell.id, quantity=1, price=200_000, filled_at=moment),
                    ]
                )
                db.commit()
                account = db.get(Account, account_id)
                text = daily_summary.build_summary_text(db, account, "paper")
                assert "매수 1건: 삼성전자(005930)" in text
                assert "매도 1건: SK하이닉스(000660)" in text
        finally:
            order_ids = [
                row.id for row in db.scalars(select(Order).where(Order.idempotency_key.in_(keys))).all()
            ]
            if order_ids:
                db.execute(delete(Fill).where(Fill.order_id.in_(order_ids)))
                db.execute(delete(Order).where(Order.id.in_(order_ids)))
                db.commit()
            db.close()
        client.delete("/api/notifications")
