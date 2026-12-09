"""자동매매 설정·전략 규칙·실행 한도·중지 정책·반복 실행."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, AppLog, Candle, Order, Signal, Symbol, TradingSetting, TradingSymbol
from backend.services import trading_settings
from backend.services.auto_trader import AutoTrader, as_account
from backend.services.market_data import KST
from backend.services.strategy import build_strategy_params, decisions_for_candles
from backend.tests.test_kis import PAPER_ENV, FakeKis, _configure, _kis_fill, _reset, _restore

CODES = ("777701", "777702", "777703")


def _bars(closes: list[float]) -> list:
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [SimpleNamespace(timestamp=start + timedelta(days=index), close=close, volume=1000) for index, close in enumerate(closes)]


def test_rules_macd_rsi_bollinger_and_no_sell():
    falling_then_rising = [100 - index for index in range(30)] + [70 + index * 2 for index in range(15)]
    macd = build_strategy_params(buy_rule="macd_cross", sell_rule="macd_cross", use_rsi_filter=False)
    decisions = decisions_for_candles(_bars(falling_then_rising), macd)
    buys = [item for item in decisions if item.side == "buy"]
    assert buys and "MACD선이 시그널선을 상향" in buys[-1].reason and buys[-1].price > 70

    rsi = build_strategy_params(buy_rule="rsi_reversal", sell_rule="none", rsi_period=3)
    found = decisions_for_candles(_bars([50, 48, 46, 44, 42, 40, 38, 45, 52, 60, 70, 80, 90, 85]), rsi)
    assert [item.side for item in found] == ["buy"], "sell_rule=none이면 매도 신호가 없다"
    assert "과매도 30 아래에서 위로" in found[0].reason and found[0].accepted

    bands = build_strategy_params(buy_rule="bollinger", sell_rule="bollinger")
    closes = [100.0] * 25 + [100, 101, 99, 100, 80, 100]
    bollinger = decisions_for_candles(_bars(closes), bands)
    assert any(item.side == "buy" and "하단 밴드" in item.reason for item in bollinger)

    with pytest.raises(Exception):
        build_strategy_params(buy_rule="unknown")


def test_settings_validate_and_persist():
    with auth_client() as client:
        try:
            _symbols(client)
            default = client.get("/api/trading/settings").json()
            assert (default["window_start"], default["window_end"], default["interval_seconds"]) == ("09:05", "15:15", 60)
            assert default["stop_policy"] == "cancel_all" and default["configured_symbols"] is False
            assert "macd_cross" in default["buy_rules"] and "none" in default["sell_rules"]

            body = _settings(symbols=[{"code": "777701", "order_amount": 200, "weight_percent": 10}])
            saved = client.put("/api/trading/settings", json=body)
            assert saved.status_code == 200
            view = saved.json()
            assert view["buy_rule"] == "macd_cross" and view["max_holdings"] == 2 and view["configured_symbols"] is True
            first = next(item for item in view["symbols"] if item["code"] == "777701")
            assert (first["enabled"], first["order_amount"], first["weight_percent"]) == (True, 200, 10.0)
            assert next(item for item in view["symbols"] if item["code"] == "777702")["enabled"] is False
            assert client.get("/api/strategy").json()["buy_rule"] == "macd_cross"

            for bad in (
                {"window_start": "08:30"},
                {"window_start": "15:00", "window_end": "10:00"},
                {"window_end": "9시"},
                {"interval_seconds": 10},
                {"stop_policy": "sell_all"},
                {"max_holdings": 0},
                {"buy_rule": "magic"},
                {"symbols": [{"code": "000000"}]},
                {"symbols": [{"code": "777701", "weight_percent": 0}]},
                {"symbols": [{"code": "777701"}, {"code": "777701"}]},
            ):
                assert client.put("/api/trading/settings", json=_settings(**bad)).status_code == 422, bad
            live = client.put("/api/trading/settings", params={"target": "live"}, json=_settings(max_invest_amount=5_000_000))
            assert live.status_code == 422 and "LIVE_MAX_INVEST_AMOUNT" in live.json()["detail"]
            live_ok = client.put("/api/trading/settings", params={"target": "live"}, json=_settings(max_invest_amount=300_000))
            assert live_ok.json()["max_invest_amount"] == 300_000 and live_ok.json()["max_invest_cap"] == 1_000_000
            assert client.get("/api/trading/settings").json()["max_invest_amount"] == 10_000_000, "계좌별로 따로 저장"
            assert any("설정을 저장" in row["message"] for row in client.get("/api/trading/logs").json())
        finally:
            _cleanup()


def test_local_cycle_respects_window_holdings_weight_and_amount(monkeypatch):
    with auth_client() as client:
        try:
            _symbols(client)
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            symbols = [
                {"code": "777701", "order_amount": 60},
                {"code": "777702", "order_amount": 600, "weight_percent": 0.1},
                {"code": "777703"},
            ]
            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", max_holdings=1,
                                                                    order_amount=120, max_invest_amount=1_000_000, symbols=symbols)).status_code == 200

            monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 28, 10, 0, tzinfo=KST))
            weekend = client.post("/api/trading/start")
            assert weekend.status_code == 200
            assert weekend.json()["placed"] == [] and any("주말" in note for note in weekend.json()["notes"])
            assert client.post("/api/trading/stop", params={"pending": "keep"}).status_code == 200

            monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 25, 10, 0, tzinfo=KST))
            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", max_holdings=1,
                                                                    order_amount=120, max_invest_amount=1_000_000, symbols=symbols)).status_code == 200
            run = client.post("/api/trading/start").json()
            bought = {item["symbol_code"]: item for item in run["placed"]}
            assert list(bought) == ["777701"], run["notes"]
            assert bought["777701"]["quantity"] == 5, "종목별 투자 금액 60원 / 12원"
            assert any("최대 보유 종목 수 1개" in note for note in run["notes"])

            status = client.get("/api/trading/status").json()
            assert status["enabled"] is True and status["in_window"] is True
            assert status["last_cycle"]["source"] == "start" and status["next_run_at"] is not None
            assert "이평 골든크로스" in status["strategy_text"]

            busy = client.put("/api/trading/settings", json=_settings())
            assert busy.status_code == 409
            assert client.post("/api/trading/stop").status_code == 200

            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", max_holdings=5,
                                                                    order_amount=120, max_invest_amount=10_000, symbols=symbols)).status_code == 200
            second = client.post("/api/trading/start").json()
            placed = {item["symbol_code"]: item["quantity"] for item in second["placed"]}
            assert placed == {"777703": 10}, second["notes"]
            assert any("비중 한도 0.1%" in note for note in second["notes"])
            assert any("이미 처리된 신호" in note for note in second["notes"])
            assert client.post("/api/trading/stop").status_code == 200
        finally:
            _cleanup()


def test_stop_cancels_only_auto_orders_and_scheduler_runs_once(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.holdings = []
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            _symbols(client, codes=("777701",))
            assert client.put("/api/trading/settings", json=_settings(symbols=[{"code": "777701"}])).status_code == 200
            manual = client.post("/api/orders/buy", json={"code": "777701", "quantity": 1, "idempotency_key": "manual-1",
                                                           "order_type": "limit", "price": 69000})
            assert manual.status_code == 200
            db = SessionLocal()
            try:
                account = db.scalars(select(Account).order_by(Account.id)).first()
                db.add(Order(account_id=account.id, symbol_code="777701", side="buy", order_type="market", quantity=2, price=70000,
                             status="submitted", idempotency_key="auto-777701-20261125T063000-buy", broker_order_id="0000555555",
                             broker_org_no="00950", mode="paper", message="자동매매."))
                db.execute(update(Account).values(auto_trading_enabled=True))
                db.commit()
            finally:
                db.close()

            waiting = _kis_fill("0000555555", "02", ordered=2, filled=0, amount=0, remaining=2, code="777701")
            fake.fill_pages = [[{**waiting, "ord_gno_brno": "00950"}]]
            stopped = client.post("/api/trading/stop")
            assert stopped.status_code == 200
            body = stopped.json()
            assert len(body["cancelled_order_ids"]) == 1
            revise = fake.calls("/order-rvsecncl")
            assert len(revise) == 1 and b"0000555555" in revise[0].content
            assert client.get(f"/api/orders/{manual.json()['id']}").json()["status"] == "submitted", "직접 낸 주문은 건드리지 않는다"
            assert any("미체결 주문 1건에 취소를 요청" in note for note in body["notes"])

            trader = AutoTrader()
            db = SessionLocal()
            try:
                db.execute(update(Account).values(auto_trading_enabled=True))
                db.commit()
                account_id = db.scalars(select(Account.id).order_by(Account.id)).first()
            finally:
                db.close()
            with as_account(account_id):
                assert trader._due(account_id, "paper") is True
                trader._run_once(account_id, "paper")
                assert trader.last("paper") is not None and trader.last("paper").error is None
                assert trader._due(account_id, "paper") is False, "다음 실행은 간격 뒤"
                monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 25, 16, 0, tzinfo=KST))
                trader.forget("paper")
                assert trader._due(account_id, "paper") is False, "매매 가능 시간 밖"
            db = SessionLocal()
            try:
                logs = db.scalars(select(AppLog).where(AppLog.category == "auto")).all()
                assert any("자동 실행 완료" in row.message for row in logs)
            finally:
                db.close()
    finally:
        set_transport(None)
        _restore(previous)
        _cleanup()


def test_stopped_target_can_edit_while_other_runs():
    """한쪽만 중지하면 그 계좌의 금액·전략을 바꿀 수 있고, 돌고 있는 쪽 전략은 그대로 둔다."""
    with auth_client() as client:
        try:
            _symbols(client)
            assert client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross")).status_code == 200
            assert client.put(
                "/api/trading/settings",
                params={"target": "live"},
                json=_settings(buy_rule="ma_cross", sell_rule="ma_cross", max_invest_amount=300_000, order_amount=100_000),
            ).status_code == 200
            db = SessionLocal()
            try:
                db.execute(update(Account).values(auto_trading_enabled=True))
                db.commit()
            finally:
                db.close()

            paper_busy = client.put("/api/trading/settings", json=_settings(buy_rule="ma_cross", sell_rule="ma_cross"))
            assert paper_busy.status_code == 409
            assert "모의투자" in paper_busy.json()["detail"]

            live_ok = client.put(
                "/api/trading/settings",
                params={"target": "live"},
                json=_settings(buy_rule="macd_cross", sell_rule="none", max_invest_amount=300_000, order_amount=100_000),
            )
            assert live_ok.status_code == 200, live_ok.text
            assert live_ok.json()["buy_rule"] == "macd_cross"
            assert live_ok.json()["order_amount"] == 100_000
            paper = client.get("/api/trading/settings", params={"target": "paper"}).json()
            assert paper["buy_rule"] == "ma_cross", "돌고 있는 모의 전략은 그대로 둔다"
        finally:
            db = SessionLocal()
            try:
                db.execute(update(Account).values(auto_trading_enabled=False))
                db.commit()
            finally:
                db.close()
            _cleanup()


def _settings(**overrides) -> dict:
    body = {
        "buy_rule": "macd_cross",
        "sell_rule": "none",
        "order_amount": 1_000_000,
        "max_quantity": None,
        "stop_loss_percent": 50,
        "take_profit_percent": 200,
        "max_daily_buys": 10,
        "max_invest_amount": 10_000_000,
        "max_holdings": 2,
        "window_start": "09:05",
        "window_end": "15:15",
        "interval_seconds": 60,
        "stop_policy": "cancel_all",
        "symbols": [],
    }
    body.update(overrides)
    return body


def _strategy() -> dict:
    return {
        "enabled": True,
        "timeframe": "1d",
        "ma_short": 2,
        "ma_long": 3,
        "rsi_period": 2,
        "rsi_oversold": 30,
        "rsi_overbought": 70,
        "use_rsi_filter": False,
        "volume_period": 20,
        "volume_ratio_min": 1,
        "use_volume_filter": False,
    }


def _symbols(client: TestClient, codes: tuple[str, ...] = CODES) -> None:
    for code in codes:
        assert client.post("/api/symbols", json={"code": code, "name": f"자동{code}"}).status_code == 201
        candles = [
            {"timestamp": f"2024-12-0{index + 2}T15:30:00+09:00", "open": close, "high": close, "low": close, "close": close, "volume": 1000}
            for index, close in enumerate([10, 10, 10, 12])
        ]
        assert client.post(f"/api/symbols/{code}/candles", json={"timeframe": "1d", "candles": candles}).status_code == 200


def _cleanup() -> None:
    _reset()
    db = SessionLocal()
    try:
        db.execute(delete(TradingSymbol))
        db.execute(delete(TradingSetting))
        db.execute(delete(AppLog))
        db.execute(delete(Signal).where(Signal.symbol_code.in_(CODES)))
        db.execute(delete(Candle).where(Candle.symbol_code.in_(CODES)))
        db.execute(delete(Symbol).where(Symbol.code.in_(CODES)))
        account = db.scalars(select(Account).order_by(Account.id)).first()
        account.max_invest_amount = 10_000_000
        db.commit()
    finally:
        db.close()
    with auth_client() as client:
        body = _strategy()
        body.update(ma_short=5, ma_long=20, rsi_period=14, use_rsi_filter=True, buy_rule="ma_cross", sell_rule="ma_cross")
        client.put("/api/strategy", json=body)
