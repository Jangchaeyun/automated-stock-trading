"""자동 선택: 종목마다 과거 봉으로 설정을 고르고, 고르지 못하면 현재 설정을 쓴다."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete

from backend.database.session import SessionLocal
from backend.models.tables import Candle, Signal, Symbol
from backend.services.auto_pick import _Bar
from backend.services.auto_strategy import MIN_CLOSED_TRADES, SELECTION_CASH, pick_params
from backend.services.backtest import _candidate_params, default_candidates, simulate_trades
from backend.services.strategy import StrategyParams, decisions_for_candles, resolve_for_candles
from backend.tests.auth_client import auth_client

KST = timezone(timedelta(hours=9))
CODE = "888840"


def _zigzag(count: int) -> list[_Bar]:
    """100원과 118원 사이를 오르내리는 가격. 이평선이 자주 교차해 거래가 생긴다."""
    bars = []
    for k in range(count):
        phase = k % 12
        close = 100 + (phase if phase < 6 else 12 - phase) * 3
        stamp = datetime(2026, 1, 1, 15, 30, tzinfo=KST) + timedelta(days=k)
        bars.append(_Bar(stamp, close, close, close, close, 1000))
    return bars


def _flat(count: int) -> list[_Bar]:
    return [_Bar(datetime(2026, 1, 1, 15, 30, tzinfo=KST) + timedelta(days=k), 100, 100, 100, 100, 1000) for k in range(count)]


def test_flat_prices_fall_back_to_the_current_setting():
    base = StrategyParams(auto_select=True, use_rsi_filter=False)
    picked, note = pick_params(base, _flat(40))
    assert picked == replace(base, auto_select=False)
    assert "현재 설정" in note


def test_pick_is_the_candidate_with_the_best_net_return():
    base = StrategyParams(auto_select=True, use_rsi_filter=False)
    manual = replace(base, auto_select=False)
    candles = _zigzag(120)
    scores = {}
    for item in default_candidates(manual):
        params = _candidate_params(manual, item)
        result = simulate_trades(
            decisions_for_candles(candles, params), starting_cash=SELECTION_CASH, last_price=int(candles[-1].close)
        )
        if result.closed_trades >= MIN_CLOSED_TRADES:
            scores[item.label] = (result.net_return_percent, params)

    picked, note = pick_params(base, candles)
    assert picked.auto_select is False
    if not scores or max(score for score, _ in scores.values()) <= 0:
        assert picked == manual, "좋은 후보가 없으면 현재 설정을 쓴다"
    else:
        best = max(score for score, _ in scores.values())
        assert picked in [params for score, params in scores.values() if score == best]
        assert "순수익률" in note


def test_resolve_does_nothing_when_auto_select_is_off():
    params = StrategyParams(auto_select=False, use_rsi_filter=False)
    resolved, label = resolve_for_candles(params, _zigzag(60))
    assert resolved is params and label == ""


def test_auto_select_is_saved_and_signals_say_they_were_chosen_automatically():
    with auth_client() as client:
        before = client.get("/api/strategy").json()
        try:
            client.post("/api/symbols", json={"code": CODE, "name": "자동선택"})
            bars = [
                {
                    "timestamp": bar.timestamp.isoformat(),
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                }
                for bar in _zigzag(120)
            ]
            saved = client.post(f"/api/symbols/{CODE}/candles", json={"timeframe": "1d", "candles": bars})
            assert saved.status_code == 200, saved.text

            put = client.put("/api/strategy", json={**before, "auto_select": True})
            assert put.status_code == 200, put.text
            assert put.json()["auto_select"] is True
            assert client.get("/api/strategy").json()["auto_select"] is True

            run = client.post(f"/api/symbols/{CODE}/signals")
            assert run.status_code == 200, run.text
            for signal in run.json()["signals"]:
                assert signal["reason"].startswith("자동 선택"), signal["reason"]
        finally:
            client.put("/api/strategy", json={**before, "auto_select": False})
            db = SessionLocal()
            try:
                db.execute(delete(Signal).where(Signal.symbol_code == CODE))
                db.execute(delete(Candle).where(Candle.symbol_code == CODE))
                db.execute(delete(Symbol).where(Symbol.code == CODE))
                db.commit()
            finally:
                db.close()
