import io
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, update

from backend.brokers import kis
from backend.brokers.kis import set_transport
from backend.database.session import SessionLocal
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account, Fill, Order, StockMaster, Symbol
from backend.services import stock_master
from backend.services.stock_master import (
    KOSDAQ_FIELDS,
    KOSDAQ_WIDTHS,
    KOSPI_FIELDS,
    KOSPI_WIDTHS,
    parse_master,
    set_master_transport,
)
from backend.tests.test_kis import PAPER_ENV, FakeKis, _configure, _reset, _restore, _trade

LAYOUTS = {"KOSPI": (KOSPI_WIDTHS, KOSPI_FIELDS), "KOSDAQ": (KOSDAQ_WIDTHS, KOSDAQ_FIELDS)}


def _line(market: str, code: str, name: str, **values: str) -> str:
    widths, fields = LAYOUTS[market]
    columns = [" " * width for width in widths]
    defaults = {"group": "ST", "base_price": "70000", "halted": "N", "liquidation": "N", "administrative": "N",
                "warning": "00", "previous_volume": "1000", "listed_on": "20200102", "market_cap": "500"}
    defaults.update(values)
    for key, value in defaults.items():
        index = fields[key]
        columns[index] = value.rjust(widths[index], "0") if value.isdigit() and key != "warning" else value.ljust(widths[index])
    return f"{code:<9}{'KR7' + code + '000':<12}{name}" + "".join(columns)


def _zip(market: str, lines: list[str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(stock_master.MASTER_FILES[market], "\n".join(lines).encode("cp949"))
    return buffer.getvalue()


def _master_server(calls: list[str]):
    kospi = [
        _line("KOSPI", "999001", "테스트전자"),
        _line("KOSPI", "999002", "정지산업", halted="Y"),
        _line("KOSPI", "999003", "관리제약", administrative="Y", warning="02"),
        _line("KOSPI", "999004", "테스트전자우"),
        _line("KOSPI", "0001A0", "신규상장", group="EF"),
    ] + [_line("KOSPI", f"91{index:04d}", f"채움코스피{index}") for index in range(100)]
    kosdaq = [_line("KOSDAQ", "888001", "코스닥바이오")] + [
        _line("KOSDAQ", f"92{index:04d}", f"채움코스닥{index}") for index in range(100)
    ]
    files = {"kospi_code.mst.zip": _zip("KOSPI", kospi), "kosdaq_code.mst.zip": _zip("KOSDAQ", kosdaq)}

    def handler(request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        calls.append(name)
        return httpx.Response(200, content=files[name])

    return handler


def _clean_stocks() -> None:
    db = SessionLocal()
    try:
        db.execute(delete(StockMaster))
        db.execute(update(Symbol).where(Symbol.code.in_(["999001", "999002", "999003", "888001"])).values(is_active=False))
        db.commit()
    finally:
        db.close()


def test_master_parser_reads_official_layout():
    rows = parse_master("KOSPI", "\n".join([_line("KOSPI", "005930", "삼성전자", halted="Y", warning="01")]).encode("cp949"))
    assert rows[0]["code"] == "005930"
    assert rows[0]["name"] == "삼성전자"
    assert rows[0]["halted"] is True
    assert rows[0]["warning_code"] == "01"
    assert rows[0]["base_price"] == 70000
    rows = parse_master("KOSDAQ", _line("KOSDAQ", "888001", "코스닥바이오", liquidation="Y", market_cap="1234").encode("cp949"))
    assert rows[0]["liquidation"] is True
    assert rows[0]["market_cap"] == 1234
    assert rows[0]["market"] == "KOSDAQ"


def test_search_quote_watchlist_candles_and_order_blocks(monkeypatch):
    monkeypatch.setattr(kis, "MIN_INTERVAL_SECONDS", {"paper": 0, "live": 0})
    calls: list[str] = []
    fake = FakeKis()
    _clean_stocks()
    previous = _configure(PAPER_ENV)
    set_transport(httpx.MockTransport(fake))
    set_master_transport(httpx.MockTransport(_master_server(calls)))
    try:
        with auth_client() as client:
            found = client.get("/api/stocks/search", params={"q": "테스트전자"})
            assert found.status_code == 200
            names = [item["name"] for item in found.json()["items"]]
            assert names[:2] == ["테스트전자", "테스트전자우"]
            assert sorted(calls) == ["kosdaq_code.mst.zip", "kospi_code.mst.zip"]

            assert client.get("/api/stocks/search", params={"q": "바이오"}).json()["items"][0]["market"] == "KOSDAQ"
            assert client.get("/api/stocks/search", params={"q": "바이오", "market": "KOSPI"}).json()["items"] == []
            by_code = client.get("/api/stocks/search", params={"q": "0001a0"}).json()["items"]
            assert by_code[0]["code"] == "0001A0" and by_code[0]["kind"] == "ETF"
            halted = client.get("/api/stocks/search", params={"q": "정지산업"}).json()["items"][0]
            assert halted["halted"] is True
            assert len(calls) == 2, "같은 날에는 마스터를 다시 받지 않는다"
            assert client.get("/api/stocks/search", params={"q": "x", "market": "NYSE"}).status_code == 422

            fake.quote_output = {
                "stck_prpr": "71000", "prdy_vrss": "-500", "prdy_ctrt": "-0.70", "acml_vol": "123456",
                "acml_tr_pbmn": "8765432100", "stck_oprc": "71500", "stck_hgpr": "72000", "stck_lwpr": "70500",
                "stck_mxpr": "92900", "stck_llam": "50100", "stck_sdpr": "71500", "aspr_unit": "100",
                "rprs_mrkt_kor_name": "KOSPI", "temp_stop_yn": "N", "sltr_yn": "N", "mang_issu_cls_code": "N",
                "mrkt_warn_cls_code": "00", "invt_caful_yn": "N", "short_over_yn": "N", "iscd_stat_cls_code": "55",
            }
            quote = client.get("/api/stocks/999001/quote")
            assert quote.status_code == 200
            body = quote.json()
            assert body["name"] == "테스트전자"
            assert body["price"] == 71000 and body["change"] == -500 and body["change_rate"] == -0.7
            assert body["volume"] == 123456 and body["trade_amount"] == 8765432100
            assert body["tradability"] == {"can_buy": True, "can_sell": True, "blocks": [], "notices": []}
            assert body["watchlisted"] is False
            assert body["mode"] == "paper"

            fake.quote_output = {**fake.quote_output, "mang_issu_cls_code": "Y", "mrkt_warn_cls_code": "02"}
            risky = client.get("/api/stocks/999003/quote").json()["tradability"]
            assert risky["can_buy"] is False and risky["can_sell"] is True
            assert risky["notices"] == ["시장경고: 투자경고"]

            fake.quote_output = {**fake.quote_output, "mang_issu_cls_code": "N", "mrkt_warn_cls_code": "00"}
            stopped = client.get("/api/stocks/999002/quote").json()["tradability"]
            assert stopped["can_buy"] is False and stopped["can_sell"] is False, "마스터의 거래정지도 반영한다"
            fake.quote_output = {**fake.quote_output, "iscd_stat_cls_code": "58"}
            assert client.get("/api/stocks/999001/quote").json()["tradability"]["can_sell"] is False
            fake.quote_output = {**fake.quote_output, "iscd_stat_cls_code": "55"}
            missing = client.get("/api/stocks/777777/quote").json()["tradability"]
            assert missing["can_buy"] is False and "마스터에 없는" in missing["blocks"][0]
            assert client.get("/api/stocks/12/quote").json()["code"] == "000012"
            assert client.get("/api/stocks/ABCDEFG/quote").status_code == 422
            assert client.get("/api/stocks/q530031/quote").json()["code"] == "Q530031"

            chart = client.get("/api/stocks/999001/chart")
            assert chart.status_code == 200
            assert [bar["close"] for bar in chart.json()["bars"]] == [69000, 70000]
            assert chart.json()["bars"][-1]["ma_short"] is None, "봉이 모자라면 지표는 비워 둔다"
            assert chart.json()["params"]["ma_long"] == 20
            assert client.get("/api/stocks/999001/chart", params={"ma_short": 30, "ma_long": 20}).status_code == 422

            candles = client.get("/api/stocks/999001/candles")
            assert candles.status_code == 200
            assert candles.json()["source"] == "kis"
            assert [bar["close"] for bar in candles.json()["items"]] == [69000, 70000]

            added = client.post("/api/stocks/watchlist", json={"code": "999001"})
            assert added.status_code == 201
            assert added.json()["name"] == "테스트전자" and added.json()["market"] == "KOSPI"
            assert client.post("/api/stocks/watchlist", json={"code": "999001"}).status_code == 409
            assert client.post("/api/stocks/watchlist", json={"code": "777777"}).status_code == 404
            assert "999001" in [item["code"] for item in client.get("/api/stocks/watchlist").json()]
            assert client.get("/api/stocks/999001/quote").json()["watchlisted"] is True
            assert client.get("/api/stocks/search", params={"q": "테스트전자"}).json()["items"][0]["watchlisted"] is True

            db = SessionLocal()
            try:
                account = db.scalars(select(Account).order_by(Account.id)).first()
                order = Order(account_id=account.id, symbol_code="999001", side="buy", order_type="market", quantity=3,
                              price=69000, status="filled", idempotency_key="chart-marker", mode="paper")
                db.add(order)
                db.flush()
                db.add(Fill(order_id=order.id, price=69000, quantity=3, filled_at=datetime(2026, 11, 26, 1, 0, tzinfo=timezone.utc)))
                db.commit()
            finally:
                db.close()
            markers = client.get("/api/stocks/999001/chart").json()["markers"]
            assert [(item["kind"], item["side"], item["quantity"], item["text"]) for item in markers] == [("fill", "buy", 3, "모의 매수 3주")]

            assert client.post("/api/stocks/watchlist", json={"code": "999002"}).status_code == 201
            assert client.post("/api/stocks/watchlist", json={"code": "999003"}).status_code == 201
            orders_before = fake.order_count
            fake.quote_output = {**fake.quote_output, "temp_stop_yn": "Y"}
            blocked = client.post("/api/orders/buy", json=_trade("999001", 1, "stock-halt-buy"))
            assert blocked.status_code == 409 and "거래정지" in blocked.json()["detail"]
            blocked = client.post("/api/orders/sell", json=_trade("999001", 1, "stock-halt-sell"))
            assert blocked.status_code == 409 and "거래정지" in blocked.json()["detail"]
            fake.quote_output = {**fake.quote_output, "temp_stop_yn": "N"}
            blocked = client.post("/api/orders/buy", json=_trade("999002", 1, "stock-master-halt"))
            assert blocked.status_code == 409
            blocked = client.post("/api/orders/buy", json=_trade("999003", 1, "stock-admin"))
            assert blocked.status_code == 409 and "관리종목" in blocked.json()["detail"]
            assert fake.order_count == orders_before, "막힌 주문은 KIS로 보내지 않는다"

            assert client.delete("/api/stocks/watchlist/999001").status_code == 204
            assert "999001" not in [item["code"] for item in client.get("/api/stocks/watchlist").json()]
            assert client.delete("/api/stocks/watchlist/999001").status_code == 404
    finally:
        set_transport(None)
        set_master_transport(None)
        _restore(previous)
        _clean_stocks()
        _reset()


def test_master_download_failure_keeps_old_list(monkeypatch):
    calls: list[str] = []
    _clean_stocks()
    set_master_transport(httpx.MockTransport(_master_server(calls)))
    try:
        with auth_client() as client:
            assert client.post("/api/stocks/master/refresh").json()["counts"] == {"KOSPI": 105, "KOSDAQ": 101}
            db = SessionLocal()
            try:
                db.execute(update(StockMaster).values(updated_at=datetime.now(timezone.utc) - timedelta(days=2)))
                db.commit()
            finally:
                db.close()
            set_master_transport(httpx.MockTransport(lambda request: httpx.Response(503)))
            stale = client.get("/api/stocks/search", params={"q": "테스트전자"})
            assert stale.status_code == 200
            assert stale.json()["items"][0]["code"] == "999001"
            assert "새로 받지 못해" in stale.json()["note"]
            assert client.post("/api/stocks/master/refresh").status_code == 502

            _clean_stocks()
            empty = client.get("/api/stocks/search", params={"q": "테스트전자"})
            assert empty.status_code == 502
    finally:
        set_master_transport(None)
        _clean_stocks()
