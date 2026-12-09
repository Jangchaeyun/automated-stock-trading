"""분석 리포트는 저장된 체결과 신호만 읽고, 같은 날은 한 번만 자동으로 만든다."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import delete, func, select

from backend.database.session import SessionLocal
from backend.models.tables import Account, AnalysisReport, Fill, Order, Signal, StrategyConfig, Symbol
from backend.services import analysis_report, notifier
from backend.services.auto_trader import as_account
from backend.services.market_data import to_storage_utc
from backend.tests.auth_client import auth_client
from backend.tests.test_notifications import _account_id, _save

KST = ZoneInfo("Asia/Seoul")
DAY = datetime(2026, 12, 8, 15, 10, tzinfo=KST)
FRIDAY = datetime(2026, 12, 4, 15, 10, tzinfo=KST)


@pytest.fixture
def telegram(monkeypatch):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    notifier.set_transport(httpx.MockTransport(handler))
    notifier.reset_repeats()
    monkeypatch.setattr(notifier, "_spawn", lambda function, *args: function(*args))
    try:
        yield sent
    finally:
        notifier.set_transport(None)
        notifier.reset_repeats()


def _seed(account_id: int, moment: datetime) -> None:
    db = SessionLocal()
    try:
        with as_account(account_id):
            db.merge(Symbol(code="005930", name="삼성전자", market="KOSPI", is_active=True))
            db.merge(Symbol(code="000660", name="SK하이닉스", market="KOSPI", is_active=True))
            db.flush()
            strategy = db.scalars(
                select(StrategyConfig).where(
                    StrategyConfig.account_id == account_id,
                    StrategyConfig.name == "리포트테스트",
                )
            ).first()
            if strategy is None:
                strategy = StrategyConfig(account_id=account_id, name="리포트테스트", enabled=False, params_json="{}")
                db.add(strategy)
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
                idempotency_key="report-buy",
            )
            sell = Order(
                account_id=account_id,
                symbol_code="005930",
                side="sell",
                quantity=1,
                price=80_000,
                status="filled",
                mode="paper",
                order_type="market",
                message="매도",
                idempotency_key="report-sell",
            )
            db.add_all([buy, sell])
            db.flush()
            stored = to_storage_utc(moment)
            db.add_all(
                [
                    Fill(order_id=buy.id, quantity=1, price=70_000, filled_at=stored),
                    Fill(order_id=sell.id, quantity=1, price=80_000, filled_at=stored),
                    Signal(
                        symbol_code="000660",
                        strategy_id=strategy.id,
                        side="buy",
                        timestamp=stored,
                        price=200_000,
                        reason="이평 상향",
                    ),
                ]
            )
            db.commit()
    finally:
        db.close()


def _cleanup() -> None:
    db = SessionLocal()
    try:
        order_ids = [
            row.id
            for row in db.scalars(select(Order).where(Order.idempotency_key.in_(("report-buy", "report-sell")))).all()
        ]
        if order_ids:
            db.execute(delete(Fill).where(Fill.order_id.in_(order_ids)))
            db.execute(delete(Order).where(Order.id.in_(order_ids)))
        strategy_ids = [
            row.id
            for row in db.scalars(select(StrategyConfig).where(StrategyConfig.name == "리포트테스트")).all()
        ]
        if strategy_ids:
            db.execute(delete(Signal).where(Signal.strategy_id.in_(strategy_ids)))
            db.execute(delete(StrategyConfig).where(StrategyConfig.id.in_(strategy_ids)))
        db.execute(delete(AnalysisReport))
        extra = list(db.scalars(select(Account).where(Account.name == "리포트다른계정")).all())
        for account in extra:
            db.delete(account)
        db.commit()
    finally:
        db.close()


def test_report_names_profit_and_signal(monkeypatch):
    monkeypatch.setattr(analysis_report, "now_kst", lambda: DAY)
    with auth_client():
        account_id = _account_id()
        try:
            _seed(account_id, DAY)
            db = SessionLocal()
            try:
                with as_account(account_id):
                    draft = analysis_report.build_report(db, "paper", "daily", DAY.date())
            finally:
                db.close()
            assert "삼성전자(005930)" in draft.body
            assert "매수 1건" in draft.body and "매도 1건" in draft.body
            assert "이익이 났습니다" in draft.body
            assert draft.realized_pnl == 10_000
            assert "SK하이닉스(000660) 매수 · 이평 상향" in draft.body
            assert "리포트테스트" in draft.body
            assert "새 주문은 나가지 않습니다" in draft.body
        finally:
            _cleanup()


def test_due_reports_once_per_day_and_weekly_on_friday(telegram, monkeypatch):
    monkeypatch.setattr(analysis_report, "now_kst", lambda: DAY)
    monkeypatch.setattr(analysis_report, "in_summary_window", lambda moment=None: False)
    with auth_client() as client:
        assert _save(client).status_code == 200
        try:
            _seed(_account_id(), DAY)
            assert analysis_report.generate_due_reports() == 0
            monkeypatch.setattr(analysis_report, "in_summary_window", lambda moment=None: True)
            assert analysis_report.generate_due_reports() >= 1
            assert analysis_report.generate_due_reports() == 0
            assert any("분석 리포트" in item["text"] and "모의투자 일일" in item["text"] for item in telegram)
            db = SessionLocal()
            try:
                periods = set(
                    db.scalars(
                        select(AnalysisReport.period).where(
                            AnalysisReport.account_id == _account_id(),
                            AnalysisReport.report_on == DAY.date().isoformat(),
                        )
                    ).all()
                )
            finally:
                db.close()
            assert periods == {"daily"}

            monkeypatch.setattr(analysis_report, "now_kst", lambda: FRIDAY)
            _move_fills(FRIDAY)
            assert analysis_report.generate_due_reports() >= 1
            db = SessionLocal()
            try:
                friday = {
                    row.period
                    for row in db.scalars(
                        select(AnalysisReport).where(AnalysisReport.report_on == FRIDAY.date().isoformat())
                    ).all()
                }
            finally:
                db.close()
            assert friday == {"daily", "weekly"}
            assert any("주간" in item["text"] for item in telegram)
        finally:
            _cleanup()
            client.delete("/api/notifications")


def test_report_api_refreshes_and_hides_other_accounts(monkeypatch):
    monkeypatch.setattr(analysis_report, "now_kst", lambda: DAY)
    with auth_client() as client:
        account_id = _account_id()
        before = _order_count()
        try:
            _seed(account_id, DAY)
            created = client.post("/api/reports", json={"target": "paper", "period": "daily"})
            assert created.status_code == 200, created.text
            body = created.json()
            assert body["created"] is True
            assert body["realized_pnl"] == 10_000
            assert "삼성전자(005930)" in body["body"]

            again = client.post("/api/reports", json={"target": "paper", "period": "daily"})
            assert again.status_code == 200
            assert again.json()["created"] is False
            assert again.json()["id"] == body["id"]

            listed = client.get("/api/reports", params={"target": "paper"})
            assert listed.status_code == 200
            assert [item["id"] for item in listed.json()] == [body["id"]]

            db = SessionLocal()
            try:
                other = Account(name="리포트다른계정", mode="paper", cash=1, max_invest_amount=1)
                db.add(other)
                db.flush()
                hidden = AnalysisReport(
                    account_id=other.id,
                    target="paper",
                    period="daily",
                    report_on="2020-01-02",
                    title="다른 사람",
                    body="보이면 안 됩니다",
                    realized_pnl=1,
                    unrealized_pnl=0,
                    buy_count=0,
                    sell_count=0,
                    signal_count=0,
                )
                db.add(hidden)
                db.commit()
                hidden_id = hidden.id
            finally:
                db.close()
            titles = {item["title"] for item in client.get("/api/reports").json()}
            assert "다른 사람" not in titles
            assert hidden_id not in {item["id"] for item in client.get("/api/reports").json()}

            invalid = client.post("/api/reports", json={"target": "paper", "period": "year"})
            assert invalid.status_code == 422
            assert _order_count() == before + 2
        finally:
            _cleanup()


def _move_fills(moment: datetime) -> None:
    db = SessionLocal()
    try:
        stored = to_storage_utc(moment)
        orders = list(db.scalars(select(Order).where(Order.idempotency_key.in_(("report-buy", "report-sell")))).all())
        for order in orders:
            for fill in db.scalars(select(Fill).where(Fill.order_id == order.id)).all():
                fill.filled_at = stored
        for signal in db.scalars(select(Signal).where(Signal.reason == "이평 상향")).all():
            signal.timestamp = stored
        db.commit()
    finally:
        db.close()


def _order_count() -> int:
    db = SessionLocal()
    try:
        return db.scalar(select(func.count()).select_from(Order)) or 0
    finally:
        db.close()
