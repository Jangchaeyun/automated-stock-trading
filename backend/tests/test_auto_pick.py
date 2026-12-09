"""종목 자동 선정이 후보를 좁게 고르고, 신호가 뜬 종목만 올리며, 설정·실전 안전 규칙을 지키는지 확인한다."""

from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete

from backend.database.session import SessionLocal
from backend.models.tables import StockMaster, Symbol
from backend.services import auto_pick, trading
from backend.services.market_data import MarketError
from backend.services.strategy import StrategyParams
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _settings

CODES = ("988801", "988802", "988803", "988804", "988805", "988806", "988807")
RISING_AFTER_FALL = [100 - index for index in range(30)] + [70 + index * 3 for index in range(12)]
PARAMS = StrategyParams(buy_rule="macd_cross", sell_rule="none", use_rsi_filter=False)


def _master(code: str, name: str, cap: int, **overrides) -> StockMaster:
    values = dict(code=code, name=name, market="KOSPI", group_code="ST", base_price=10_000, market_cap=cap)
    values.update(overrides)
    return StockMaster(**values)


def _clean() -> None:
    auto_pick._bar_cache.clear()
    with SessionLocal() as db:
        db.execute(delete(StockMaster).where(StockMaster.code.in_(CODES)))
        db.execute(delete(Symbol).where(Symbol.code.in_(CODES)))
        db.commit()


def _bars(closes: list[int]):
    start = date(2026, 1, 1)
    return [
        SimpleNamespace(day=start + timedelta(days=index), open=close, high=close, low=close, close=close, volume=1000)
        for index, close in enumerate(closes)
    ]


def test_candidates_are_top_market_cap_and_skip_risky_stocks():
    _clean()
    with SessionLocal() as db:
        db.add_all(
            [
                _master("988801", "대형주", 10**15 + 7),
                _master("988802", "거래정지", 10**15 + 6, halted=True),
                _master("988803", "관리종목", 10**15 + 5, administrative=True),
                _master("988804", "정리매매", 10**15 + 4, liquidation=True),
                _master("988805", "ETF", 10**15 + 3, group_code="EF"),
                _master("988806", "시장경고", 10**15 + 2, warning_code="02"),
                _master("988807", "중형주", 10**15 + 1, market="KOSDAQ"),
            ]
        )
        db.commit()
        picked = [row.code for row in auto_pick.candidates(db, 5) if row.code in CODES]
        assert picked == ["988801", "988807"]
        assert len(auto_pick.candidates(db, 5)) <= 5
    _clean()


def test_candidates_can_be_limited_to_affordable_base_price():
    _clean()
    with SessionLocal() as db:
        db.add_all(
            [
                _master("988801", "고가주", 10**15 + 3, base_price=120_000),
                _master("988802", "살만한주", 10**15 + 2, base_price=20_000),
                _master("988803", "더싼주", 10**15 + 1, base_price=5_000),
            ]
        )
        db.commit()
        picked = [row.code for row in auto_pick.candidates(db, 5, max_price=24_073) if row.code in CODES]
        assert picked == ["988802", "988803"], "종목당 예산 이하 종목만 시가총액 순으로 고른다"
        assert auto_pick.candidates(db, 5, max_price=4_000) == []
    _clean()


def test_candidate_count_is_bounded():
    for bad in (0, 4, 51, True, "30", None):
        with pytest.raises(MarketError):
            auto_pick.check_count(bad)
    assert auto_pick.check_count(30) == 30


def test_only_a_fresh_buy_signal_on_the_latest_bar_is_picked():
    row = _master("988801", "대형주", 1)
    series = auto_pick._Bar
    from datetime import datetime, time

    from backend.services.market_data import KST

    def bars(closes):
        return [
            series(datetime.combine(item.day, time(15, 30), tzinfo=KST), item.open, item.high, item.low, item.close, item.volume)
            for item in _bars(closes)
        ]

    fresh = None
    for cut in range(31, len(RISING_AFTER_FALL) + 1):
        pick = auto_pick._fresh_buy(row, bars(RISING_AFTER_FALL[:cut]), PARAMS)
        if pick is not None:
            fresh = (cut, pick)
            break
    assert fresh is not None, "하락 뒤 반등 구간에서 매수 신호가 한 번은 떠야 한다"
    cut, pick = fresh
    assert pick.code == "988801" and pick.price == RISING_AFTER_FALL[cut - 1]
    aged = bars(RISING_AFTER_FALL[: cut + 3])
    assert auto_pick._fresh_buy(row, aged, PARAMS) is None, "신호가 지난 뒤에는 자동매매용으로 고르지 않는다"
    recent = auto_pick._buy_pick(row, aged, PARAMS, max_age_bars=5)
    assert recent is not None and "거래일 전 신호" in recent.reason, "추천용으로는 최근 신호도 고른다"
    assert auto_pick._fresh_buy(row, bars([100]), PARAMS) is None
    assert auto_pick._fresh_buy(row, bars(list(range(100, 50, -1))), PARAMS) is None, "계속 내리는 종목은 고르지 않는다"


def test_scan_reads_only_candidates_caches_and_stops_after_repeated_failures(monkeypatch):
    _clean()
    calls: list[str] = []
    class Client:
        def daily_bars(self, code, start, end):
            calls.append(code)
            return _bars(RISING_AFTER_FALL[:fresh_cut] if code == "988801" else list(range(100, 50, -1)))

    from datetime import datetime, time

    from backend.services.market_data import KST

    fresh_cut = 0
    row = _master("x", "x", 1)
    for index in range(31, len(RISING_AFTER_FALL) + 1):
        series = [
            auto_pick._Bar(datetime.combine(item.day, time(15, 30), tzinfo=KST), item.open, item.high, item.low, item.close, 1000)
            for item in _bars(RISING_AFTER_FALL[:index])
        ]
        if auto_pick._fresh_buy(row, series, PARAMS) is not None:
            fresh_cut = index
            break
    assert fresh_cut

    monkeypatch.setattr(auto_pick, "kis_client", lambda mode: Client())
    monkeypatch.setattr(auto_pick, "market_mode", lambda: "paper")
    monkeypatch.setattr(auto_pick, "ensure_master", lambda db: None)
    auto_pick.forget(-1, "paper")
    with SessionLocal() as db:
        db.add_all([_master("988801", "대형주", 10**15 + 2), _master("988802", "다른주", 10**15 + 1)])
        db.commit()
        first = auto_pick.scan(db, -1, "paper", PARAMS, 5)
        assert [item.code for item in first.picks] == ["988801"]
        assert first.scanned == len(calls) and not first.cached
        assert all(code in {row.code for row in auto_pick.candidates(db, 5)} for code in calls)
        before = len(calls)
        second = auto_pick.scan(db, -1, "paper", PARAMS, 5)
        assert second.cached and len(calls) == before, "10분 안에는 KIS를 다시 부르지 않는다"
        assert [item.code for item in second.picks] == ["988801"]

        minute = auto_pick.scan(db, -2, "paper", StrategyParams(timeframe="1m"), 5)
        assert minute.picks == [] and "일봉" in minute.notes[0]

        class Broken:
            def daily_bars(self, code, start, end):
                calls.append(code)
                raise MarketError("끊김", 502)

        calls.clear()
        monkeypatch.setattr(auto_pick, "kis_client", lambda mode: Broken())
        failed = auto_pick.scan(db, -3, "paper", PARAMS, 30, force=True)
        assert failed.scanned == 0 and failed.picks == []
        assert len(calls) == 2, "후보 2개를 모두 시도하고, 실패해도 멈추지 않고 다음 종목은 본다"
    for account_id in (-1, -2, -3):
        auto_pick.forget(account_id, "paper")
    _clean()


def test_auto_pick_universe_registers_only_signalled_stocks_within_free_slots(monkeypatch):
    _clean()
    picks = [auto_pick.Pick(code, f"종목{code}", "KOSPI", 10_000, "신호") for code in CODES[:3]]
    monkeypatch.setattr(
        auto_pick, "scan", lambda *args, **kwargs: auto_pick.ScanResult(scanned=3, picks=picks, notes=["메모"])
    )
    registered: list[str] = []
    monkeypatch.setattr(auto_pick, "register_pick", lambda db, pick: registered.append(pick.code) or True)
    with auth_client():
        with SessionLocal() as db:
            book = SimpleNamespace(held_codes=lambda: {"988809"})
            notes: list[str] = []
            extra = trading._auto_pick_universe(db, "paper", [], 3, 30, PARAMS, book, notes)
            assert [item.code for item in extra] == ["988801", "988802"], "빈 자리 2개까지만 고른다"
            assert registered == ["988801", "988802"]
            assert any("건너뜁니다" in note for note in notes)

            full = trading._auto_pick_universe(db, "paper", [], 1, 30, PARAMS, book, [])
            assert full == [] and registered == ["988801", "988802"], "가득 찼으면 새 종목을 올리지 않는다"
    _clean()


def test_auto_pick_setting_is_validated_saved_per_target_and_live_start_needs_symbols_or_pick():
    with auth_client() as client:
        try:
            default = client.get("/api/trading/settings").json()
            assert default["auto_pick"] is False and default["pick_count"] == 30

            for bad in ({"pick_count": 4}, {"pick_count": 51}, {"pick_count": 0}):
                assert client.put("/api/trading/settings", json=_settings(auto_pick=True, **bad)).status_code == 422, bad
            saved = client.put("/api/trading/settings", json=_settings(auto_pick=True, pick_count=10))
            assert saved.status_code == 200, saved.text
            assert saved.json()["auto_pick"] is True and saved.json()["pick_count"] == 10
            assert client.get("/api/trading/settings").json()["pick_count"] == 10
            assert client.get("/api/trading/settings", params={"target": "live"}).json()["auto_pick"] is False, "모의와 실전은 따로 저장"

            live = client.put("/api/trading/settings", params={"target": "live"}, json=_settings(max_invest_amount=300_000))
            assert live.status_code == 200
            blocked = client.post("/api/trading/start", params={"target": "live"}, json={"confirm": "실전 자동매매를 시작합니다"})
            assert blocked.status_code == 409
            assert client.get("/api/trading/status", params={"target": "live"}).json()["enabled"] is False
        finally:
            client.put("/api/trading/settings", json=_settings(auto_pick=False, pick_count=30))
            client.put("/api/trading/settings", params={"target": "live"}, json=_settings(max_invest_amount=300_000))


def test_force_resume_continues_from_partial_scan(monkeypatch):
    _clean()
    monkeypatch.setattr(auto_pick, "market_mode", lambda: "paper")
    monkeypatch.setattr(auto_pick, "ensure_master", lambda db: None)
    calls: list[str] = []

    class Client:
        def daily_bars(self, code, start, end):
            calls.append(code)
            return _bars([100] * 30)

    monkeypatch.setattr(auto_pick, "kis_client", lambda mode: Client())
    with SessionLocal() as db:
        rows = [_master(code, f"종목{code}", 10**15 + index) for index, code in enumerate(CODES[:4])]
        db.add_all(rows)
        db.commit()
        pool = [row.code for row in auto_pick.candidates(db, 5)]
        assert len(pool) >= 4
        auto_pick.forget(-10, "paper")
        partial = auto_pick.ScanResult(
            scanned=2,
            picks=[],
            notes=["일부"],
            candidates=len(pool),
            partial=True,
            pool_codes=pool,
            checked_codes=pool[:2],
        )
        auto_pick._cache[(-10, "paper", 0, 0)] = (0.0, 120.0, partial)
        second = auto_pick.scan(db, -10, "paper", PARAMS, 5, force=True, budget=None)
        assert second.scanned == len(pool)
        assert not second.partial
        assert second.checked_codes == pool
        assert calls == pool[2:], "이미 확인한 종목은 건너뛰고 나머지만 조회한다"
        assert any("이어" in note for note in second.notes)
    auto_pick.forget(-10, "paper")
    _clean()


def test_scan_stops_at_the_time_budget_and_after_repeated_errors(monkeypatch):
    _clean()
    ticks = iter(range(0, 10_000, 30))
    monkeypatch.setattr(auto_pick, "clock", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(auto_pick, "market_mode", lambda: "paper")
    monkeypatch.setattr(auto_pick, "ensure_master", lambda db: None)
    calls: list[str] = []

    class Slow:
        def daily_bars(self, code, start, end):
            calls.append(code)
            return _bars([100] * 30)

    monkeypatch.setattr(auto_pick, "kis_client", lambda mode: Slow())
    with SessionLocal() as db:
        db.add_all([_master(code, f"종목{code}", 10**15 + index) for index, code in enumerate(CODES)])
        db.commit()
        auto_pick.forget(-4, "paper")
        limited = auto_pick.scan(db, -4, "paper", PARAMS, 7, budget=60)
        assert limited.partial and limited.scanned == len(calls) < 7 and limited.candidates == 7
        assert any("시간 제한" in note for note in limited.notes)

        calls.clear()
        auto_pick.forget(-5, "paper")
        unlimited = auto_pick.scan(db, -5, "paper", PARAMS, 7, budget=None)
        assert unlimited.scanned == 7 and not unlimited.partial

        class Flaky:
            def daily_bars(self, code, start, end):
                calls.append(code)
                if len(calls) % 2 == 1:
                    raise MarketError("KIS 500 오류", 502)
                return _bars([100] * 30)

        calls.clear()
        monkeypatch.setattr(auto_pick, "kis_client", lambda mode: Flaky())
        monkeypatch.setattr(auto_pick, "MAX_TOTAL_FAILURES", 2)
        auto_pick.forget(-6, "paper")
        flaky = auto_pick.scan(db, -6, "paper", PARAMS, 7, budget=None)
        assert flaky.partial and flaky.errors == 2 and len(calls) == 3
        assert any("마지막 오류: KIS 500 오류" in note for note in flaky.notes)
    for account_id in (-4, -5, -6):
        auto_pick.forget(account_id, "paper")
    _clean()
