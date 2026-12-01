"""가짜 KIS 서버로 모의 시세·주문과 실주문 문을 확인한다. 실제 증권사로는 나가지 않는다."""

import json
import os
import shutil
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from backend.brokers import kis
from backend.brokers.kis import KisApiError, KisClient, KisCredentials, set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Approval, Candle, Fill, Order, Position, RiskLimit, Signal, Symbol
from backend.utils.config import KIS_LIVE_BASE_URL, KIS_PAPER_BASE_URL, get_settings

PAPER_ENV = {
    "ORDER_BROKER": "kis",
    "KIS_APP_KEY": "paper-key",
    "KIS_APP_SECRET": "paper-secret",
    "KIS_ACCOUNT_NO": "12345678-01",
}
LIVE_ENV = {
    "TRADING_MODE": "live",
    "LIVE_TRADING_ENABLED": "true",
}
LIVE_KEYS = {
    "KIS_LIVE_APP_KEY": "live-key",
    "KIS_LIVE_APP_SECRET": "live-secret",
    "KIS_LIVE_ACCOUNT_NO": "87654321",
}
ORDER_OK = {
    "rt_cd": "0",
    "msg_cd": "APBK0013",
    "msg1": "주문 전송 완료 되었습니다.",
    "output": {"KRX_FWDG_ORD_ORGNO": "00950", "ODNO": "0000117057", "ORD_TMD": "121052"},
}

MCI_ERROR = {"rt_cd": "1", "msg_cd": "OPSQ0008", "msg1": "호출 후처리(MCI전송) 오류 입니다."}


class FakeKis:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.order_mode = "ok"
        self.order_count = 0
        self.holdings: list[dict] = [_holding("999001", 10, 10, "70000.0000", 70000)]
        self.fill_pages: list[list[dict]] = [[]]
        self.cash = "9000000"
        self.flaky = 0
        self.balance_down = False
        self.stock_value = "700000"
        self.buyable_qty = "100"
        self.revise_mode = "ok"
        self.revise_count = 0
        self.quote_output: dict = {"stck_prpr": "70000"}
        self.period_profit_down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == "/oauth2/tokenP":
            return httpx.Response(
                200,
                json={
                    "access_token": "token-1",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "access_token_token_expired": "2099-01-01 00:00:00",
                },
            )
        if path.endswith("/quotations/inquire-price"):
            if self.flaky > 0:
                self.flaky -= 1
                return httpx.Response(200, json=MCI_ERROR)
            return httpx.Response(200, json={"rt_cd": "0", "msg_cd": "MCA00000", "msg1": "정상처리 되었습니다.", "output": self.quote_output})
        if path.endswith("/quotations/inquire-daily-itemchartprice"):
            return httpx.Response(
                200,
                json={
                    "rt_cd": "0",
                    "msg_cd": "MCA00000",
                    "msg1": "정상처리 되었습니다.",
                    "output1": {"stck_prpr": "70000"},
                    "output2": [
                        {"stck_bsop_date": "20261127", "stck_oprc": "69000", "stck_hgpr": "71000", "stck_lwpr": "68500", "stck_clpr": "70000", "acml_vol": "1234567"},
                        {"stck_bsop_date": "20261126", "stck_oprc": "68000", "stck_hgpr": "69500", "stck_lwpr": "67500", "stck_clpr": "69000", "acml_vol": "2345678"},
                        {},
                    ],
                },
            )
        if path.endswith("/trading/order-cash"):
            if self.order_mode == "reject":
                return httpx.Response(200, json={"rt_cd": "1", "msg_cd": "40910000", "msg1": "모의투자 주문이 불가한 계좌입니다."})
            if self.order_mode == "mci":
                return httpx.Response(200, json=MCI_ERROR)
            if self.order_mode == "rate":
                return httpx.Response(500, json={"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."})
            if self.order_mode == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            body = json.loads(json.dumps(ORDER_OK))
            body["output"]["ODNO"] = f"{117057 + self.order_count:010d}"
            self.order_count += 1
            return httpx.Response(200, json=body)
        if path.endswith("/trading/inquire-psbl-order"):
            return httpx.Response(
                200,
                json={
                    "rt_cd": "0",
                    "msg_cd": "20310000",
                    "msg1": "모의투자 조회가 완료되었습니다.",
                    "output": {
                        "ord_psbl_cash": self.cash,
                        "nrcvb_buy_amt": self.cash,
                        "nrcvb_buy_qty": self.buyable_qty,
                        "max_buy_amt": self.cash,
                        "max_buy_qty": self.buyable_qty,
                        "psbl_qty_calc_unpr": request.url.params.get("ORD_UNPR", "0"),
                    },
                },
            )
        if path.endswith("/trading/order-rvsecncl"):
            if self.revise_mode == "reject":
                return httpx.Response(200, json={"rt_cd": "1", "msg_cd": "40330000", "msg1": "정정취소 가능한 수량이 없습니다."})
            if self.revise_mode == "timeout":
                raise httpx.ReadTimeout("timed out", request=request)
            self.revise_count += 1
            return httpx.Response(
                200,
                json={
                    "rt_cd": "0",
                    "msg_cd": "APBK0013",
                    "msg1": "주문 전송 완료 되었습니다.",
                    "output": {"krx_fwdg_ord_orgno": "00950", "odno": f"{900000 + self.revise_count:010d}", "ord_tmd": "101500"},
                },
            )
        if path.endswith("/trading/inquire-balance"):
            if self.balance_down:
                return httpx.Response(200, json=MCI_ERROR)
            summary = {
                "dnca_tot_amt": self.cash,
                "scts_evlu_amt": self.stock_value,
                "tot_evlu_amt": "9700000",
                "evlu_pfls_smtl_amt": "-28000",
                "nxdy_excc_amt": "8990000",
                "prvs_rcdl_excc_amt": "8980000",
                "pchs_amt_smtl_amt": "728000",
                "nass_amt": "9690000",
                "bfdy_tot_asst_evlu_amt": "9750000",
                "asst_icdc_amt": "-50000",
                "asst_icdc_erng_rt": "-0.51282051",
                "thdt_buy_amt": "140000",
                "thdt_sll_amt": "0",
                "thdt_tlex_amt": "21",
            }
            return httpx.Response(
                200,
                headers={"tr_cont": "D"},
                json={"rt_cd": "0", "msg_cd": "20310000", "msg1": "모의투자 조회가 완료되었습니다.", "output1": self.holdings, "output2": [summary]},
            )
        if path.endswith("/trading/inquire-period-trade-profit"):
            if self.period_profit_down:
                return httpx.Response(200, json={"rt_cd": "1", "msg_cd": "OPSQ0002", "msg1": "없는 서비스 코드 입니다"})
            return httpx.Response(
                200,
                headers={"tr_cont": "D"},
                json={
                    "rt_cd": "0",
                    "msg_cd": "KIOK0560",
                    "msg1": "조회할 내용이 없습니다",
                    "output1": [{"trad_dt": "20261127", "pdno": "999001", "rlzt_pfls": "12345"}],
                    "output2": {"tot_rlzt_pfls": "12345", "tot_pftrt": "1.23000000", "buy_tr_amt_smtl": "1000000",
                                "sll_tr_amt_smtl": "1012345", "tot_fee": "150", "tot_tltx": "2000"},
                },
            )
        if path.endswith("/trading/inquire-daily-ccld"):
            page = 1 if request.headers.get("tr_cont") == "N" else 0
            more = page + 1 < len(self.fill_pages)
            return httpx.Response(
                200,
                headers={"tr_cont": "M" if more else "D"},
                json={
                    "rt_cd": "0",
                    "msg_cd": "20310000",
                    "msg1": "모의투자 조회가 완료되었습니다.",
                    "ctx_area_fk100": "FK-NEXT" if more else "",
                    "ctx_area_nk100": "NK-NEXT" if more else "",
                    "output1": self.fill_pages[page],
                    "output2": {"tot_ord_qty": "0"},
                },
            )
        return httpx.Response(404, json={"rt_cd": "1", "msg1": "없는 경로"})

    def calls(self, suffix: str) -> list[httpx.Request]:
        return [item for item in self.requests if item.url.path.endswith(suffix)]


def test_client_reuses_token_and_sends_official_headers(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    token_dir = get_settings().token_dir / "client"
    fake = FakeKis()
    set_transport(httpx.MockTransport(fake))
    try:
        credentials = KisCredentials("paper", KIS_PAPER_BASE_URL, "paper-key", "paper-secret", "12345678", "01")
        client = KisClient(credentials, token_dir=token_dir, sleep=lambda _seconds: None)
        assert client.quote("005930") == 70000
        assert client.quote("005930") == 70000
        set_transport(httpx.MockTransport(fake))
        again = KisClient(credentials, token_dir=token_dir, sleep=lambda _seconds: None)
        assert again.quote("005930") == 70000
        assert len(fake.calls("/oauth2/tokenP")) == 1

        token_body = json.loads(fake.calls("/oauth2/tokenP")[0].content)
        assert token_body == {"grant_type": "client_credentials", "appkey": "paper-key", "appsecret": "paper-secret"}
        quote = fake.calls("/inquire-price")[0]
        assert quote.url.host == "openapivts.koreainvestment.com"
        assert quote.url.port == 29443
        assert quote.headers["tr_id"] == "FHKST01010100"
        assert quote.headers["custtype"] == "P"
        assert quote.headers["authorization"] == "Bearer token-1"
        assert quote.headers["appkey"] == "paper-key"
        assert quote.url.params["FID_COND_MRKT_DIV_CODE"] == "J"
        assert quote.url.params["FID_INPUT_ISCD"] == "005930"

        bars = client.daily_bars("005930", date(2026, 7, 1), date(2026, 11, 27))
        assert [bar.day for bar in bars] == [date(2026, 11, 26), date(2026, 11, 27)]
        assert bars[-1].close == 70000
        daily = fake.calls("/inquire-daily-itemchartprice")[0]
        assert daily.headers["tr_id"] == "FHKST03010100"
        assert daily.url.params["FID_PERIOD_DIV_CODE"] == "D"
        assert daily.url.params["FID_ORG_ADJ_PRC"] == "0"
        assert daily.url.params["FID_INPUT_DATE_1"] == "20260701"

        before = len(fake.calls("/inquire-price"))
        fake.flaky = 2
        assert client.quote("005930") == 70000
        assert len(fake.calls("/inquire-price")) == before + 3
        fake.flaky = 4
        with pytest.raises(KisApiError) as failed:
            client.quote("005930")
        assert failed.value.code == "OPSQ0008"
        fake.flaky = 0

        fake.order_mode = "mci"
        with pytest.raises(KisApiError) as refused:
            client.order_cash("buy", "005930", 1)
        assert refused.value.rejected is True
        assert len(fake.calls("/order-cash")) == 1
        fake.order_mode = "rate"
        with pytest.raises(KisApiError) as limited:
            client.order_cash("buy", "005930", 1)
        assert (limited.value.rejected, limited.value.uncertain) == (True, False)
        assert len(fake.calls("/order-cash")) == 2
    finally:
        set_transport(None)
        shutil.rmtree(token_dir, ignore_errors=True)


def test_kis_paper_quotes_and_orders_do_not_touch_local_cash(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            status = client.get("/api/status").json()
            assert status["broker"] == "kis-paper"
            assert status["kis_paper_ready"] is True
            assert status["live_trading_enabled"] is False

            assert client.post("/api/symbols", json={"code": "999001", "name": "KIS종목"}).status_code == 201
            old = {"timestamp": "2024-01-02T15:30:00+09:00", "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
            assert client.post("/api/symbols/999001/candles", json={"timeframe": "1d", "candles": [old]}).status_code == 200
            imported = client.post("/api/symbols/999001/kis-daily")
            assert imported.status_code == 200
            assert imported.json()["stored"] == 2
            assert imported.json()["first_day"] == "2026-11-26"
            assert imported.json()["last_day"] == "2026-11-27"
            candles = client.get("/api/symbols/999001/candles", params={"timeframe": "1d"}).json()
            assert candles["total"] == 2
            assert candles["items"][-1]["close"] == 70000
            assert candles["items"][-1]["timestamp"].startswith("2026-11-27T06:30:00")

            quote = client.get("/api/symbols/999001/kis-quote")
            assert quote.status_code == 200
            assert quote.json()["price"] == 70000
            assert quote.json()["mode"] == "paper"

            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200
            bought = client.post("/api/symbols/999001/orders", json=_order("buy", 10, "kis-buy"))
            assert bought.status_code == 200
            body = bought.json()
            assert body["status"] == "submitted"
            assert body["price"] == 70000
            assert body["cash"] == 10_000_000
            assert body["position_quantity"] == 0
            assert "0000117057" in body["message"]
            assert "로컬 현금" in body["message"]
            sent = fake.calls("/order-cash")[0]
            assert sent.url.host == "openapivts.koreainvestment.com"
            assert sent.headers["tr_id"] == "VTTC0012U"
            assert json.loads(sent.content) == {
                "CANO": "12345678",
                "ACNT_PRDT_CD": "01",
                "PDNO": "999001",
                "ORD_DVSN": "01",
                "ORD_QTY": "10",
                "ORD_UNPR": "0",
                "EXCG_ID_DVSN_CD": "KRX",
                "SLL_TYPE": "",
                "CNDT_PRIC": "",
            }

            replay = client.post("/api/symbols/999001/orders", json=_order("buy", 10, "kis-buy"))
            assert replay.json()["duplicate"] is True
            assert len(fake.calls("/order-cash")) == 1

            sold = client.post("/api/symbols/999001/orders", json=_order("sell", 3, "kis-sell"))
            assert sold.status_code == 200
            assert fake.calls("/order-cash")[-1].headers["tr_id"] == "VTTC0011U"

            too_big = client.post("/api/symbols/999001/orders", json=_order("buy", 20, "kis-big"))
            assert too_big.status_code == 409
            assert "1회 주문 금액" in too_big.json()["detail"]
            assert len(fake.calls("/order-cash")) == 2

            fake.fill_pages = [[]]
            waiting = client.post("/api/symbols/999001/orders", json=_order("buy", 1, "kis-wait"))
            assert waiting.status_code == 409
            assert "체결 확인 전인 매수 주문" in waiting.json()["detail"]
            assert fake.calls("/inquire-daily-ccld"), "막기 전에 KIS 체결을 한 번 맞춰 본다"
            assert len(fake.calls("/order-cash")) == 2
            fake.fill_pages = [[_kis_fill("0000117057", "02", ordered=10, filled=0, amount=0, remaining=0, code="999001")]]

            fake.order_mode = "reject"
            rejected = client.post("/api/symbols/999001/orders", json=_order("buy", 1, "kis-reject"))
            assert rejected.status_code == 409
            assert "거절" in rejected.json()["detail"]
            assert "모의투자 주문이 불가한 계좌" in rejected.json()["detail"]
            assert client.get("/api/status").json()["new_orders_allowed"] is True

            fake.order_mode = "timeout"
            lost = client.post("/api/symbols/999001/orders", json=_order("buy", 1, "kis-timeout"))
            assert lost.status_code == 502
            assert "확인해 주세요" in lost.json()["detail"]
            assert client.get("/api/status").json()["new_orders_allowed"] is False
            halted = client.post("/api/symbols/999001/orders", json=_order("buy", 1, "kis-after"))
            assert halted.status_code == 409
            assert "중지" in halted.json()["detail"]

            statuses = {item["side"] + ":" + item["status"] for item in client.get("/api/orders").json()}
            assert statuses == {"buy:cancelled", "sell:submitted", "buy:rejected", "buy:unknown"}
            assert client.get("/api/status").json()["cash"] == 10_000_000
            assert client.get("/api/positions").json() == []
            assert client.get("/api/performance").json()["trades"] == []
            assert client.post("/api/orders/exits").json()["orders"] == []
    finally:
        set_transport(None)
        _restore(previous)
        _reset()


def test_kis_fills_balance_exits_and_performance(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    fake.holdings = [_holding("999003", 0, 0, "0", 70000)]
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": "999003", "name": "체결종목"}).status_code == 201
            assert client.put("/api/risk", json=_risk(max_daily_buys=10)).status_code == 200
            assert client.post("/api/orders/exits").json()["orders"] == []

            no_stock = client.post("/api/symbols/999003/orders", json=_order("sell", 1, "sync-sell-early"))
            assert no_stock.status_code == 409
            assert "주문가능 수량이 0주" in no_stock.json()["detail"]
            assert fake.calls("/order-cash") == []

            fake.stock_value = "9500000"
            over = client.post("/api/symbols/999003/orders", json=_order("buy", 10, "sync-over"))
            assert over.status_code == 409
            assert "최대 투자 금액" in over.json()["detail"]
            assert fake.calls("/order-cash") == []
            fake.stock_value = "0"

            assert client.post("/api/symbols/999003/orders", json=_order("buy", 10, "sync-buy")).json()["status"] == "submitted"
            fake.holdings = [_holding("999003", 10, 10, "70100.0000", 70000)]
            assert client.post("/api/symbols/999003/orders", json=_order("sell", 3, "sync-sell")).json()["status"] == "submitted"
            buy_no, sell_no = "0000117057", "0000117058"

            fake.fill_pages = [
                [_kis_fill(buy_no, "02", ordered=10, filled=10, amount=701000, remaining=0)],
                [
                    _kis_fill(sell_no, "01", ordered=3, filled=2, amount=142000, remaining=1),
                    _kis_fill("0000999999", "02", ordered=1, filled=1, amount=70000, remaining=0, code="123456"),
                ],
            ]
            first = client.post("/api/kis/sync")
            assert first.status_code == 200
            body = first.json()
            assert (body["checked"], body["filled"], body["partial"], body["closed"], body["waiting"]) == (2, 1, 1, 0, 0)
            assert {item["order_no"] for item in body["broker_orders"]} == {buy_no, sell_no, "0000999999"}
            pages = fake.calls("/inquire-daily-ccld")
            assert pages[0].headers["tr_id"] == "VTTC0081R"
            assert pages[0].headers["tr_cont"] == ""
            assert pages[0].url.params["CANO"] == "12345678"
            assert pages[0].url.params["INQR_STRT_DT"] == pages[0].url.params["INQR_END_DT"]
            assert pages[0].url.params["CCLD_DVSN"] == "00"
            assert pages[0].url.params["EXCG_ID_DVSN_CD"] == "KRX"
            assert pages[1].headers["tr_cont"] == "N"
            assert pages[1].url.params["CTX_AREA_FK100"] == "FK-NEXT"
            assert pages[1].url.params["CTX_AREA_NK100"] == "NK-NEXT"

            orders = {item["side"]: item for item in client.get("/api/orders").json()}
            assert orders["buy"]["status"] == "filled"
            assert orders["buy"]["price"] == 70100
            assert "전량 체결" in orders["buy"]["message"]
            assert orders["sell"]["status"] == "partial"

            fake.fill_pages = [[_kis_fill(sell_no, "01", ordered=3, filled=3, amount=213500, remaining=0)]]
            second = client.post("/api/kis/sync").json()
            assert (second["checked"], second["filled"]) == (1, 1)
            sell = next(item for item in client.get("/api/orders").json() if item["side"] == "sell")
            assert sell["status"] == "filled"
            assert sell["message"].count("체결 확인:") == 1
            assert client.post("/api/kis/sync").json()["checked"] == 0

            report = client.get("/api/performance").json()
            assert [(item["side"], item["quantity"], item["price"]) for item in reversed(report["trades"])] == [
                ("buy", 10, 70100),
                ("sell", 2, 71000),
                ("sell", 1, 71500),
            ]
            assert report["realized_pnl"] == 1800 + 1400
            assert report["cash"] == 9_000_000
            assert report["unrealized_pnl"] == -28000
            assert "KIS" in report["note"]

            fake.holdings = [
                _holding("999003", 7, 7, "70100.0000", 66000),
                _holding("123456", 5, 5, "10000.0000", 5000),
            ]
            balance = client.get("/api/kis/balance")
            assert balance.status_code == 200
            assert balance.json()["mode"] == "paper"
            assert balance.json()["cash"] == 9_000_000
            assert [item["code"] for item in balance.json()["holdings"]] == ["999003", "123456"]
            balance_call = fake.calls("/inquire-balance")[-1]
            assert balance_call.headers["tr_id"] == "VTTC8434R"
            assert balance_call.url.params["INQR_DVSN"] == "02"
            assert balance_call.url.params["AFHR_FLPR_YN"] == "N"

            sent_before = len(fake.calls("/order-cash"))
            exits = client.post("/api/orders/exits").json()["orders"]
            assert len(exits) == 1
            assert exits[0]["symbol_code"] == "999003"
            assert exits[0]["quantity"] == 7
            assert "손절" in exits[0]["message"]
            assert json.loads(fake.calls("/order-cash")[-1].content)["ORD_QTY"] == "7"
            assert fake.calls("/order-cash")[-1].headers["tr_id"] == "VTTC0011U"
            assert client.post("/api/orders/exits").json()["orders"] == []
            assert len(fake.calls("/order-cash")) == sent_before + 1

            assert client.get("/api/status").json()["cash"] == 10_000_000
            assert client.get("/api/positions").json() == []

            fake.holdings = []
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            cycle = client.post("/api/trading/start")
            assert cycle.status_code == 200
            assert any("KIS 체결 확인" in note for note in cycle.json()["notes"])
            assert client.post("/api/trading/stop").status_code == 200

            monkeypatch.setattr(kis, "READ_RETRY_SECONDS", 0)
            fake.balance_down = True
            broken = client.post("/api/trading/start")
            assert broken.status_code == 409
            assert "잔고" in broken.json()["detail"]
            assert len([item for item in fake.calls("/inquire-balance") if item.url.params["CANO"]]) > 0
            assert client.get("/api/status").json()["auto_trading_enabled"] is False
    finally:
        set_transport(None)
        _restore(previous)
        _reset()


def test_live_orders_need_switch_keys_and_same_day_approval(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": "999002", "name": "실전종목"}).status_code == 201
            confirm = client.get("/api/status").json()["live_confirm_text"]
            closed = client.post("/api/live/approve", json={"confirm": confirm})
            assert closed.status_code == 409
            assert "스위치" in closed.json()["detail"]

            switch_off = client.get("/api/kis/balance", params={"target": "live"})
            assert switch_off.status_code == 409
            assert "실전 계좌가 꺼져" in switch_off.json()["detail"]
            assert client.post("/api/symbols/999002/orders", json=_order("buy", 1, "live-off", "live")).status_code == 409
            assert client.get("/api/risk", params={"target": "nope"}).status_code == 422

            _configure(LIVE_ENV)
            status = client.get("/api/status").json()
            assert status["broker"] == "kis-paper"
            assert status["live_switch_on"] is True
            assert status["live_keys_ready"] is False
            assert status["live_trading_enabled"] is False
            assert status["live_max_invest_amount"] == 1_000_000
            no_keys = client.post("/api/live/approve", json={"confirm": confirm})
            assert no_keys.status_code == 409
            assert "실전 KIS 키" in no_keys.json()["detail"]
            blocked = client.post("/api/symbols/999002/orders", json=_order("buy", 1, "live-no-keys", "live"))
            assert blocked.status_code == 409

            paper_buy = client.post("/api/symbols/999002/orders", json=_order("buy", 1, "paper-while-live-on"))
            assert paper_buy.status_code == 200
            assert paper_buy.json()["mode"] == "paper"
            assert fake.calls("/order-cash")[-1].headers["tr_id"] == "VTTC0012U"
            assert fake.calls("/order-cash")[-1].headers["appkey"] == "paper-key"
            paper_sent = len(fake.calls("/order-cash"))

            _configure(LIVE_KEYS)
            live_risk = client.get("/api/risk", params={"target": "live"}).json()
            assert live_risk["order_amount"] == 200_000
            assert live_risk["max_quantity"] == 1
            assert live_risk["max_daily_buys"] == 1
            assert client.get("/api/risk").json()["order_amount"] == 1_000_000
            wrong = client.post("/api/live/approve", json={"confirm": "네"})
            assert wrong.status_code == 422
            unapproved = client.post("/api/symbols/999002/orders", json=_order("buy", 1, "live-unapproved", "live"))
            assert unapproved.status_code == 409
            assert "승인" in unapproved.json()["detail"]
            assert len(fake.calls("/order-cash")) == paper_sent

            balance = client.get("/api/kis/balance", params={"target": "live"})
            assert balance.status_code == 200
            assert balance.json()["mode"] == "live"
            assert fake.calls("/inquire-balance")[-1].headers["tr_id"] == "TTTC8434R"

            approved = client.post("/api/live/approve", json={"confirm": confirm})
            assert approved.status_code == 200
            assert approved.json()["approved"] is True
            assert client.get("/api/status").json()["live_trading_enabled"] is True
            assert client.get("/api/status").json()["live_approved_until"] is not None

            too_many_check = _live_check(client, "buy", 2)
            assert too_many_check["ok"] is False and too_many_check["confirm_token"] is None
            assert any("최대 수량 1주" in item for item in too_many_check["blocks"])
            too_many = client.post("/api/symbols/999002/orders", json=_live_order("buy", 2, "live-two", None))
            assert too_many.status_code == 409

            buy_check = _live_check(client, "buy", 1)
            assert buy_check["ok"] is True and buy_check["confirm_token"]
            live_buy = client.post(
                "/api/symbols/999002/orders",
                json=_live_order("buy", 1, "live-buy", buy_check["confirm_token"]),
            )
            assert live_buy.status_code == 200
            assert live_buy.json()["status"] == "submitted"
            assert live_buy.json()["mode"] == "live"
            sent = fake.calls("/order-cash")[-1]
            assert f"{sent.url.scheme}://{sent.url.host}:{sent.url.port}" == KIS_LIVE_BASE_URL
            assert sent.headers["tr_id"] == "TTTC0012U"
            assert sent.headers["appkey"] == "live-key"
            assert json.loads(sent.content)["CANO"] == "87654321"
            assert [item["mode"] for item in client.get("/api/orders", params={"target": "live"}).json()] == ["live"]
            assert [item["mode"] for item in client.get("/api/orders", params={"target": "paper"}).json()] == ["paper"]

            daily_check = _live_check(client, "buy", 1)
            assert daily_check["ok"] is False and daily_check["confirm_token"] is None
            assert any("매수 횟수" in item for item in daily_check["blocks"])
            daily = client.post("/api/symbols/999002/orders", json=_live_order("buy", 1, "live-second", None))
            assert daily.status_code == 409
            paper_no = paper_buy.json()["broker_order_id"]
            fake.fill_pages = [[_kis_fill(paper_no, "02", ordered=1, filled=1, amount=70000, remaining=0, code="999002")]]
            paper_again = client.post("/api/symbols/999002/orders", json=_order("buy", 1, "paper-after-live"))
            assert paper_again.status_code == 200
            assert fake.calls("/order-cash")[-1].headers["tr_id"] == "VTTC0012U"

            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            cycle = client.post("/api/trading/start")
            assert cycle.status_code == 200
            assert client.post("/api/trading/stop").status_code == 200
            live_sent = [item for item in fake.calls("/order-cash") if item.headers["appkey"] == "live-key"]
            assert len(live_sent) == 1

            revoked = client.post("/api/live/revoke")
            assert revoked.json()["approved"] is False
            after_revoke = client.post("/api/symbols/999002/orders", json=_order("sell", 1, "live-revoked", "live"))
            assert after_revoke.status_code == 409

            assert client.post("/api/live/approve", json={"confirm": confirm}).status_code == 200
            _age_approvals(days=1)
            assert client.get("/api/status").json()["live_trading_enabled"] is False
            stale = client.post("/api/symbols/999002/orders", json=_order("sell", 1, "live-stale", "live"))
            assert stale.status_code == 409

            assert client.post("/api/live/approve", json={"confirm": confirm}).status_code == 200
            _configure({"TRADING_MODE": "paper", "LIVE_TRADING_ENABLED": "false"})
            paper = client.get("/api/status").json()
            assert paper["broker"] == "kis-paper"
            assert paper["live_trading_enabled"] is False
            assert len([item for item in fake.calls("/order-cash") if item.headers["appkey"] == "live-key"]) == 1
    finally:
        set_transport(None)
        _restore(previous)
        _reset()


def test_broker_status_limit_orders_cancel_modify_and_transactions(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    fake = FakeKis()
    set_transport(httpx.MockTransport(fake))
    try:
        with auth_client() as client:
            assert client.post("/api/symbols", json={"code": "999005", "name": "지정가종목"}).status_code == 201
            local = client.post("/api/orders/buy", json={**_trade("999005", 1, "local-limit"), "order_type": "limit", "price": 69000})
            assert local.status_code == 409
            assert "시장가만" in local.json()["detail"]
            assert client.get("/api/account/status").json()["route"] == "local-paper"

            previous = _configure(PAPER_ENV)
            status = client.get("/api/account/status").json()
            assert status["provider"] == "kis"
            assert status["configured"] is True
            assert status["account"] == "1234****-01"
            assert status["checked"] is False
            assert status["connected"] is None
            assert fake.calls("/inquire-balance") == []
            checked = client.get("/api/account/status", params={"check": True}).json()
            assert checked["connected"] is True
            assert checked["token_valid"] is True
            assert checked["token_expires_at"].startswith("2099-01-01")
            live = client.get("/api/account/status", params={"target": "live", "check": True}).json()
            assert live["configured"] is False
            assert live["enabled"] is False

            no_price = client.post("/api/orders/buy", json={**_trade("999005", 1, "no-price"), "order_type": "limit"})
            assert no_price.status_code == 422
            market_price = client.post("/api/orders/buy", json={**_trade("999005", 1, "market-price"), "price": 69000})
            assert market_price.status_code == 422

            fake.buyable_qty = "1"
            short = client.post("/api/orders/buy", json={**_trade("999005", 2, "short"), "order_type": "limit", "price": 69000})
            assert short.status_code == 409
            assert "주문 가능 금액이 부족" in short.json()["detail"]
            assert fake.calls("/order-cash") == []
            fake.buyable_qty = "100"

            first = client.post("/api/orders/buy", json={**_trade("999005", 2, "limit-1"), "order_type": "limit", "price": 69000})
            assert first.status_code == 200
            assert first.json()["order_type"] == "limit"
            assert first.json()["limit_price"] == 69000
            assert first.json()["status"] == "submitted"
            sent = json.loads(fake.calls("/order-cash")[-1].content)
            assert sent["ORD_DVSN"] == "00"
            assert sent["ORD_UNPR"] == "69000"
            buyable = fake.calls("/inquire-psbl-order")[-1]
            assert buyable.headers["tr_id"] == "VTTC8908R"
            assert buyable.url.params["ORD_DVSN"] == "00"
            assert buyable.url.params["ORD_UNPR"] == "69000"
            assert buyable.url.params["PDNO"] == "999005"
            first_id = first.json()["id"]
            first_no = first.json()["broker_order_id"]
            assert client.get(f"/api/orders/{first_id}").json()["broker_order_id"] == first_no
            assert client.get("/api/orders/999999").status_code == 404

            waiting = _kis_fill(first_no, "02", ordered=2, filled=0, amount=0, remaining=2, code="999005")
            fake.fill_pages = [[{**waiting, "ord_gno_brno": "00950", "ord_unpr": "69000", "ord_dvsn_name": "지정가"}]]
            cancelled = client.post(f"/api/orders/{first_id}/cancel")
            assert cancelled.status_code == 200
            assert cancelled.json()["status"] == "cancel_requested"
            revise = fake.calls("/order-rvsecncl")[-1]
            assert revise.headers["tr_id"] == "VTTC0013U"
            body = json.loads(revise.content)
            assert body["RVSE_CNCL_DVSN_CD"] == "02"
            assert body["ORGN_ODNO"] == first_no
            assert body["KRX_FWDG_ORD_ORGNO"] == "00950"
            assert body["ORD_QTY"] == "2"
            assert body["QTY_ALL_ORD_YN"] == "Y"
            assert body["ORD_DVSN"] == "00"
            assert client.post(f"/api/orders/{first_id}/cancel").status_code == 409

            fake.fill_pages = [[{**waiting, "rmn_qty": "0", "cnc_cfrm_qty": "2"}]]
            assert client.post("/api/kis/sync").status_code == 200
            assert client.get(f"/api/orders/{first_id}").json()["status"] == "cancelled"

            second = client.post("/api/orders/buy", json={**_trade("999005", 2, "limit-2"), "order_type": "limit", "price": 68000})
            second_id = second.json()["id"]
            second_no = second.json()["broker_order_id"]
            half = _kis_fill(second_no, "02", ordered=2, filled=1, amount=68000, remaining=1, code="999005")
            fake.fill_pages = [[{**half, "ord_gno_brno": "00950"}]]
            modified = client.post(f"/api/orders/{second_id}/modify", json={"price": 69500})
            assert modified.status_code == 200
            assert modified.json()["quantity"] == 1
            assert modified.json()["limit_price"] == 69500
            assert modified.json()["status"] == "submitted"
            body = json.loads(fake.calls("/order-rvsecncl")[-1].content)
            assert body["RVSE_CNCL_DVSN_CD"] == "01"
            assert body["ORD_UNPR"] == "69500"
            assert body["ORD_QTY"] == "1"
            original = client.get(f"/api/orders/{second_id}").json()
            assert original["status"] == "filled"
            assert original["quantity"] == 1
            assert modified.json()["broker_order_id"] == "0000900002"
            assert client.post(f"/api/orders/{second_id}/modify", json={"price": 70000}).status_code == 409

            replacement_id = modified.json()["id"]
            pending = _kis_fill("0000900002", "02", ordered=1, filled=0, amount=0, remaining=1, code="999005")
            fake.fill_pages = [[{**pending, "ord_gno_brno": "00950"}]]
            fake.revise_mode = "reject"
            refused = client.post(f"/api/orders/{replacement_id}/cancel")
            assert refused.status_code == 409
            assert "거절" in refused.json()["detail"]
            fake.revise_mode = "timeout"
            unknown = client.post(f"/api/orders/{replacement_id}/cancel")
            assert unknown.status_code == 502
            assert client.get("/api/status").json()["new_orders_allowed"] is False
            assert client.post("/api/orders/resume").status_code == 200

            fake.fill_pages = [[{**half, "orgn_odno": "", "ord_dvsn_name": "지정가"}, {**pending, "orgn_odno": second_no}]]
            history = client.get("/api/account/transactions", params={"start": "2026-11-01"})
            assert history.status_code == 200
            assert history.json()["mode"] == "paper"
            assert {item["order_no"] for item in history.json()["items"]} == {second_no, "0000900002"}
            assert any(item["original_order_no"] == second_no for item in history.json()["items"])
            assert fake.calls("/inquire-daily-ccld")[-1].url.params["INQR_STRT_DT"] == "20261101"
            assert client.get("/api/account/transactions", params={"start": "2026-11-30", "end": "2026-11-01"}).status_code == 422
            _restore(previous)
    finally:
        set_transport(None)
        _restore({})
        _reset()


def _trade(code: str, quantity: int, key: str, target: str = "paper") -> dict:
    return {"code": code, "quantity": quantity, "idempotency_key": key, "target": target}


def _configure(values: dict[str, str]) -> dict[str, str | None]:
    previous = {}
    for name, value in values.items():
        previous[name] = os.environ.get(name)
        os.environ[name] = value
    get_settings.cache_clear()
    return previous


def _restore(previous: dict[str, str | None]) -> None:
    for name in [*PAPER_ENV, *LIVE_ENV, *LIVE_KEYS]:
        os.environ.pop(name, None)
    os.environ.update(
        {
            "TRADING_MODE": "paper",
            "LIVE_TRADING_ENABLED": "false",
            "ORDER_BROKER": "local",
            "KIS_APP_KEY": "",
            "KIS_APP_SECRET": "",
            "KIS_ACCOUNT_NO": "",
            "KIS_LIVE_APP_KEY": "",
            "KIS_LIVE_APP_SECRET": "",
            "KIS_LIVE_ACCOUNT_NO": "",
        }
    )
    del previous
    get_settings.cache_clear()
    shutil.rmtree(get_settings().token_dir, ignore_errors=True)


def _holding(code: str, quantity: int, orderable: int, avg_price: str, last_price: int) -> dict:
    return {
        "pdno": code,
        "prdt_name": f"종목{code}",
        "hldg_qty": str(quantity),
        "ord_psbl_qty": str(orderable),
        "pchs_avg_pric": avg_price,
        "prpr": str(last_price),
        "evlu_amt": str(quantity * last_price),
        "evlu_pfls_amt": "0",
    }


def _kis_fill(order_no: str, side_code: str, *, ordered: int, filled: int, amount: int, remaining: int, code: str = "999003") -> dict:
    return {
        "ord_dt": date.today().strftime("%Y%m%d"),
        "odno": order_no,
        "sll_buy_dvsn_cd": side_code,
        "pdno": code,
        "prdt_name": "체결종목",
        "ord_qty": str(ordered),
        "ord_tmd": "093015",
        "tot_ccld_qty": str(filled),
        "avg_prvs": str(amount // filled if filled else 0),
        "tot_ccld_amt": str(amount),
        "rmn_qty": str(remaining),
        "rjct_qty": "0",
        "cncl_yn": "N",
    }


def _strategy() -> dict:
    return {
        "enabled": True,
        "timeframe": "1d",
        "ma_short": 5,
        "ma_long": 20,
        "rsi_period": 14,
        "rsi_oversold": 30,
        "rsi_overbought": 70,
        "use_rsi_filter": True,
        "volume_period": 20,
        "volume_ratio_min": 1,
        "use_volume_filter": False,
    }


def _order(side: str, quantity: int, key: str, target: str = "paper") -> dict:
    return {"side": side, "quantity": quantity, "idempotency_key": key, "target": target}


def _live_check(client, side: str, quantity: int) -> dict:
    response = client.post(
        "/api/orders/check",
        json={"code": "999002", "side": side, "quantity": quantity, "target": "live"},
    )
    assert response.status_code == 200
    return response.json()


def _live_order(side: str, quantity: int, key: str, token: str | None) -> dict:
    body = _order(side, quantity, key, "live")
    body["confirm_token"] = token
    return body


def _risk(**overrides) -> dict:
    body = {
        "order_amount": 1_000_000,
        "max_quantity": None,
        "stop_loss_percent": 5,
        "take_profit_percent": 10,
        "max_daily_buys": 3,
    }
    body.update(overrides)
    return body


def _age_approvals(days: int) -> None:
    db = SessionLocal()
    try:
        for row in db.scalars(select(Approval)).all():
            row.created_at = row.created_at - timedelta(days=days)
        db.commit()
    finally:
        db.close()


def _reset() -> None:
    db = SessionLocal()
    try:
        db.execute(delete(Fill))
        db.execute(delete(Order))
        db.execute(delete(Position))
        db.execute(delete(Approval))
        db.execute(update(Account).values(cash=10_000_000, new_orders_allowed=True, live_trading_enabled=False, auto_trading_enabled=False))
        account = db.scalars(select(Account).order_by(Account.id)).one()
        db.execute(delete(RiskLimit).where(RiskLimit.symbol_code == "@live"))
        # 종목을 등록하면 일봉을 자동으로 받으므로, 테스트 종목은 봉·신호까지 같이 지운다
        test_codes = ["999001", "999002"]
        db.execute(delete(Candle).where(Candle.symbol_code.in_(test_codes)))
        db.execute(delete(Signal).where(Signal.symbol_code.in_(test_codes)))
        db.execute(delete(RiskLimit).where(RiskLimit.symbol_code.in_(test_codes)))
        db.execute(delete(Symbol).where(Symbol.code.in_(test_codes)))
        risk = db.scalars(select(RiskLimit).where(RiskLimit.account_id == account.id, RiskLimit.symbol_code == "")).first()
        if risk is not None:
            risk.order_amount = 1_000_000
            risk.max_quantity = None
            risk.stop_loss_percent = 5
            risk.take_profit_percent = 10
            risk.max_daily_buys = 3
        db.commit()
    finally:
        db.close()
