"""일봉은 버튼 없이 자동으로 채워지고, 실패해도 화면과 저장된 봉은 그대로 남는다."""

from backend.services import kis_market
from backend.services.market_data import MarketError
from backend.tests.auth_client import auth_client
from backend.database.session import SessionLocal
from backend.models.tables import Candle, Symbol
from sqlalchemy import delete

CODE = "988820"


def _reset(monkeypatch, calls, fail=None):
    kis_market._last_fetch.clear()
    monkeypatch.setattr(kis_market, "market_mode", lambda: "paper")
    monkeypatch.setattr(kis_market, "current_credentials", lambda mode: object())

    def fake_refresh(db, code, **kwargs):
        calls.append(code)
        if fail is not None:
            raise MarketError(fail, 502)
        return 1

    monkeypatch.setattr(kis_market, "refresh_daily", fake_refresh)


def test_daily_refresh_waits_thirty_minutes_and_retries_after_failure(monkeypatch):
    calls: list[str] = []
    _reset(monkeypatch, calls)
    assert kis_market.ensure_fresh_daily(None, CODE) is None and calls == [CODE]
    assert kis_market.ensure_fresh_daily(None, CODE) is None and calls == [CODE], "30분 안에는 다시 받지 않는다"
    assert kis_market.ensure_fresh_daily(None, CODE, force=True) is None and len(calls) == 2, "등록할 때는 강제로 받는다"

    _reset(monkeypatch, calls := [], fail="KIS 500 오류")
    assert kis_market.ensure_fresh_daily(None, CODE) == "KIS 500 오류"
    assert kis_market.ensure_fresh_daily(None, CODE) == "KIS 500 오류" and len(calls) == 2, "실패하면 다음 요청에 다시 시도한다"
    kis_market._last_fetch.clear()


def test_no_keys_means_no_kis_call(monkeypatch):
    calls: list[str] = []
    _reset(monkeypatch, calls)
    monkeypatch.setattr(kis_market, "current_credentials", lambda mode: None)
    assert kis_market.ensure_fresh_daily(None, CODE) is None and calls == []
    kis_market._last_fetch.clear()


def test_opening_a_daily_chart_refreshes_but_minute_chart_does_not(monkeypatch):
    from backend.api import market as market_api

    seen: list[tuple[str, bool]] = []
    monkeypatch.setattr(market_api, "ensure_fresh_daily", lambda db, code, force=False: seen.append((code, force)))
    with auth_client() as client:
        client.post("/api/symbols", json={"code": CODE, "name": "자동일봉"})
        client.get(f"/api/symbols/{CODE}/candles", params={"timeframe": "1d"})
        client.get(f"/api/symbols/{CODE}/candles", params={"timeframe": "1m"})
        assert (CODE, True) in seen, "종목을 등록하면 일봉을 채운다"
        assert seen.count((CODE, False)) == 1, "일봉 차트를 열 때만 확인하고, 분봉은 확인하지 않는다"
    with SessionLocal() as db:
        db.execute(delete(Candle).where(Candle.symbol_code == CODE))
        db.execute(delete(Symbol).where(Symbol.code == CODE))
        db.commit()
