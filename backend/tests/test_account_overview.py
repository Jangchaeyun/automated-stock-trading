from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Candle, Fill, Order, Position, Signal, Symbol, TradingSymbol
from backend.tests.test_kis import LIVE_ENV, LIVE_KEYS, PAPER_ENV, FakeKis, _configure, _holding, _reset, _restore


def _fill(code: str, side: str, quantity: int, price: int, key: str, when: datetime, mode: str = "paper") -> None:
    db = SessionLocal()
    try:
        account = db.scalars(select(Account).order_by(Account.id)).first()
        order = Order(account_id=account.id, symbol_code=code, side=side, order_type="market", quantity=quantity,
                      price=price, status="filled", idempotency_key=key, broker_order_id=f"B-{key}", mode=mode)
        db.add(order)
        db.flush()
        db.add(Fill(order_id=order.id, price=price, quantity=quantity, filled_at=when))
        db.commit()
    finally:
        db.close()


def test_paper_balance_overview_holdings_and_realized_from_app_fills(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.holdings = [
        _holding("999001", 10, 10, "70000.0000", 70000),
        {**_holding("999002", 2, 2, "50000.0000", 49000), "pchs_amt": "100000", "evlu_pfls_amt": "-2000",
         "evlu_pfls_rt": "-2.00", "fltt_rt": "-1.50", "thdt_buyqty": "2"},
    ]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            for code in ("999001", "999002"):
                client.post("/api/symbols", json={"code": code, "name": f"종목{code}"})
            now = datetime.now(timezone.utc)
            _fill("999001", "buy", 10, 60000, "ov-buy", now - timedelta(days=40))
            _fill("999001", "sell", 4, 70000, "ov-sell-old", now - timedelta(days=35))
            _fill("999001", "sell", 2, 65000, "ov-sell-new", now - timedelta(hours=1))

            response = client.get("/api/account/balance")
            assert response.status_code == 200
            body = response.json()
            assert body["mode"] == "paper" and body["account"] == "1234****-01"
            assert body["deposit"] == 9_000_000
            assert body["next_day_cash"] == 8_990_000 and body["settlement_cash"] == 8_980_000
            assert body["orderable_cash"] == 9_000_000
            assert body["total_asset"] == 9_700_000 and body["net_asset"] == 9_690_000
            assert body["purchase_amount"] == 728_000 and body["eval_pnl"] == -28_000
            assert body["eval_return_rate"] == round(-28_000 / 728_000 * 100, 2)
            assert body["asset_change"] == -50_000 and body["asset_change_rate"] == -0.51282051
            assert body["today_buy_amount"] == 140_000 and body["today_cost"] == 21
            assert body["realized_pnl"] == 10_000, "최근 30일 안의 매도만: (65000-60000)×2"
            assert "앱에 기록된" in body["realized_source"]
            assert body["holding_count"] == 2
            assert any("종목999001" in name for name in body["today_sell_names"]), "오늘 매도 이름은 체결 기록 기준"
            first, second = body["holdings"]
            assert first["code"] == "999001" and first["weight"] == round(700000 / 798000 * 100, 2)
            assert first["purchase_amount"] == 700_000, "pchs_amt가 없으면 평균가×수량"
            assert second["pnl_rate"] == -2.0 and second["change_rate"] == -1.5 and second["today_buy_qty"] == 2
            buyable = fake.calls("/inquire-psbl-order")[-1]
            assert buyable.url.params["PDNO"] == "999001" and buyable.url.params["ORD_DVSN"] == "01"
            assert fake.calls("/inquire-period-trade-profit") == [], "모의는 실현손익 TR을 부르지 않는다"

            longer = client.get("/api/account/balance", params={"realized_days": 60}).json()
            assert longer["realized_pnl"] == 50_000
            assert client.get("/api/account/balance", params={"realized_days": 0}).status_code == 422

            before = len(fake.calls("/inquire-psbl-order"))
            holdings = client.get("/api/account/holdings").json()
            assert [item["code"] for item in holdings["items"]] == ["999001", "999002"]
            assert len(fake.calls("/inquire-psbl-order")) == before, "보유 종목만 볼 때는 매수가능조회를 하지 않는다"

            # 전량 매도해 보유에서 빠져도 오늘 매도 종목명은 체결 기록에 남는다.
            client.post("/api/symbols", json={"code": "999003", "name": "청산종목"})
            _fill("999003", "buy", 1, 10000, "ov-sold-buy", now - timedelta(days=2))
            _fill("999003", "sell", 1, 11000, "ov-sold-sell", now - timedelta(minutes=5))
            sold = client.get("/api/account/balance").json()
            assert any("청산종목" in name for name in sold["today_sell_names"])
            assert all(item["code"] != "999003" for item in sold["holdings"])

            monkeypatch.setattr(kis, "READ_RETRY_SECONDS", 0)
            fake.balance_down = True
            down = client.get("/api/account/balance")
            assert down.status_code == 409
            assert "KIS 잔고를 받지 못했습니다" in down.json()["detail"]
    finally:
        set_transport(None)
        _restore(previous)
        _reset()
        db = SessionLocal()
        try:
            codes = ["999001", "999002", "999003"]
            order_ids = list(db.scalars(select(Order.id).where(Order.symbol_code.in_(codes))).all())
            if order_ids:
                db.execute(delete(Fill).where(Fill.order_id.in_(order_ids)))
                db.execute(delete(Order).where(Order.id.in_(order_ids)))
            db.execute(delete(Signal).where(Signal.symbol_code.in_(codes)))
            db.execute(delete(Candle).where(Candle.symbol_code.in_(codes)))
            db.execute(delete(Position).where(Position.symbol_code.in_(codes)))
            db.execute(delete(TradingSymbol).where(TradingSymbol.symbol_code.in_(codes)))
            db.execute(delete(Symbol).where(Symbol.code.in_(codes)))
            db.commit()
        finally:
            db.close()


def test_live_balance_uses_kis_realized_profit(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure({**PAPER_ENV, **LIVE_ENV, **LIVE_KEYS})
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            body = client.get("/api/account/balance", params={"target": "live", "realized_days": 7}).json()
            assert body["mode"] == "live"
            assert body["realized_pnl"] == 12_345 and body["realized_rate"] == 1.23
            assert "KIS 기간별매매손익" in body["realized_source"]
            call = fake.calls("/inquire-period-trade-profit")[-1]
            assert call.headers["tr_id"] == "TTTC8715R"
            start = datetime.strptime(call.url.params["INQR_STRT_DT"], "%Y%m%d")
            end = datetime.strptime(call.url.params["INQR_END_DT"], "%Y%m%d")
            assert (end - start).days == 6
            assert fake.calls("/inquire-balance")[-1].headers["tr_id"] == "TTTC8434R"

            fake.period_profit_down = True
            partial = client.get("/api/account/balance", params={"target": "live"}).json()
            assert partial["realized_pnl"] is None
            assert any("실현손익을 받지 못했습니다" in note for note in partial["notes"])
            assert partial["total_asset"] == 9_700_000, "실현손익만 실패하면 나머지 잔고는 보여 준다"
    finally:
        set_transport(None)
        _restore(previous)
        _reset()


def test_local_route_has_no_broker_balance():
    with auth_client() as client:
        response = client.get("/api/account/balance")
        assert response.status_code == 409
