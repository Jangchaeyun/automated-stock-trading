"""잔고 맞춤과 잔고 기준 추천이 사용자 한도를 넘기지 않고 현금 안에서만 계산되는지 확인한다."""

from types import SimpleNamespace

from backend.services import auto_pick, balance_plan, recommend, trading
from backend.tests.auth_client import auth_client
from backend.tests.test_auto_trading import _settings
from backend.tests.test_trading import _hide_others, _reset, _risk, _strategy, _symbol


STRATEGY_KEYS = (
    "enabled", "timeframe", "ma_short", "ma_long", "rsi_period", "rsi_oversold", "rsi_overbought",
    "use_rsi_filter", "volume_period", "volume_ratio_min", "use_volume_filter",
)


def _rules(strategy: dict) -> dict:
    return {"buy_rule": strategy["buy_rule"], "sell_rule": strategy["sell_rule"]}


def test_budget_splits_cash_but_never_exceeds_limits():
    even = balance_plan.compute(1_000_000, 0, 10_000_000, 4, 0, 500_000)
    assert even.usable == 950_000 and even.free_slots == 4 and even.per_order == 237_500
    assert balance_plan.compute(1_000_000, 0, 10_000_000, 4, 0, 100_000).per_order == 100_000, "주문 한도가 상한"
    room = balance_plan.compute(1_000_000, 100_000, 300_000, 2, 0, 500_000)
    assert room.usable == 200_000 and room.per_order == 100_000, "남은 투자 한도 안에서만"
    assert balance_plan.compute(1_000_000, 0, 10_000_000, 2, 2, 500_000).per_order == 0, "자리가 없으면 사지 않는다"
    assert balance_plan.compute(1_000_000, 500_000, 400_000, 2, 0, 500_000).per_order == 0, "한도를 넘었으면 사지 않는다"
    assert balance_plan.compute(-5, 0, 10_000_000, 2, 0, 500_000).per_order == 0
    assert "예비금" in even.describe()


def test_unaffordable_picks_are_skipped_before_registering(monkeypatch):
    picks = [
        auto_pick.Pick("988801", "싼종목", "KOSPI", 4_000, "신호"),
        auto_pick.Pick("988802", "비싼종목", "KOSPI", 90_000, "신호"),
    ]
    monkeypatch.setattr(auto_pick, "scan", lambda *a, **k: auto_pick.ScanResult(scanned=2, picks=picks))
    registered: list[str] = []
    monkeypatch.setattr(auto_pick, "register_pick", lambda db, pick: registered.append(pick.code) or True)
    with auth_client():
        from backend.database.session import SessionLocal

        with SessionLocal() as db:
            notes: list[str] = []
            book = SimpleNamespace(held_codes=lambda: set())
            extra = trading._auto_pick_universe(
                db, "paper", [], 3, 30, auto_pick_params(), book, notes, afford=5_000
            )
            assert [item.code for item in extra] == ["988801"] and registered == ["988801"]
            assert any("비싸" in note for note in notes)


def auto_pick_params():
    from backend.services.strategy import StrategyParams

    return StrategyParams()


def test_balance_sized_cycle_spends_only_what_the_balance_allows(monkeypatch):
    monkeypatch.setattr(balance_plan, "cash_for", lambda db, route, mode: 100)
    with auth_client() as client:
        hidden: list[str] = []
        before = client.get("/api/strategy").json()
        try:
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            _symbol(client, "888812")
            hidden = _hide_others(client, "888812")
            assert client.put("/api/strategy", json=_strategy(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2)).status_code == 200
            body = _settings(
                buy_rule="ma_cross",
                sell_rule="ma_cross",
                order_amount=120,
                stop_loss_percent=50,
                take_profit_percent=200,
                max_holdings=1,
                max_invest_amount=10_000_000,
                balance_sized=True,
            )
            saved = client.put("/api/trading/settings", json=body)
            assert saved.status_code == 200, saved.text
            assert saved.json()["balance_sized"] is True
            started = client.post("/api/trading/start")
            assert started.status_code == 200, started.text
            result = started.json()
            fills = [item for item in result["placed"] if item["symbol_code"] == "888812"]
            assert len(fills) == 1 and fills[0]["side"] == "buy"
            assert fills[0]["quantity"] == 7, "현금 100원의 95%=95원 ÷ 12원 = 7주(주문 한도 120원보다 작게)"
            assert any("잔고 맞춤" in note for note in result["notes"])
        finally:
            client.post("/api/trading/stop")
            client.put("/api/trading/settings", json=_settings(balance_sized=False, **_rules(before)))
            client.put("/api/strategy", json={key: before[key] for key in STRATEGY_KEYS})
            client.put("/api/risk", json=_risk())
            _reset(hidden)


def test_recommendations_use_my_cash_and_do_not_order(monkeypatch):
    picks = [
        auto_pick.Pick("988801", "비싼종목", "KOSPI", 250_000, "신호"),
        auto_pick.Pick("988802", "살만한종목", "KOSDAQ", 50_000, "신호"),
        auto_pick.Pick("988803", "보유종목", "KOSPI", 10_000, "신호"),
    ]
    monkeypatch.setattr(auto_pick, "scan", lambda *a, **k: auto_pick.ScanResult(scanned=3, picks=picks, notes=["메모"]))
    monkeypatch.setattr(balance_plan, "cash_for", lambda db, route, mode: 1_000_000)
    monkeypatch.setattr(recommend, "_book", lambda db, route, mode: trading._Book(sellable={"988803": 1}, value={"988803": 10_000}))
    with auth_client() as client:
        before = client.get("/api/strategy").json()
        try:
            body = _settings(max_holdings=5, order_amount=1_000_000, max_invest_amount=10_000_000)
            assert client.put("/api/trading/settings", json=body).status_code == 200
            orders_before = len(client.get("/api/orders").json())
            report = client.get("/api/trading/recommendations")
            assert report.status_code == 200, report.text
            data = report.json()
            assert data["cash"] == 1_000_000 and data["reserve_percent"] == 5
            assert data["free_slots"] == 4 and data["usable"] == 950_000 and data["per_order"] == 237_500
            by_code = {item["code"]: item for item in data["items"]}
            assert list(by_code) == ["988802"], "살 수 있는 종목만 추천한다"
            assert by_code["988802"]["affordable"] and by_code["988802"]["quantity"] == 4 and by_code["988802"]["cost"] == 200_000
            assert data["empty_reason"] is None and data["empty_message"] is None
            assert any("1주도 살 수 없는 종목" in note for note in data["notes"])
            assert any("이미 보유 중인 종목" in note for note in data["notes"])
            assert len(client.get("/api/orders").json()) == orders_before, "추천은 주문을 내지 않는다"
        finally:
            client.put("/api/trading/settings", json=_settings(**_rules(before)))
            client.put("/api/strategy", json={key: before[key] for key in STRATEGY_KEYS})


def test_recommendations_never_halt_orders_when_the_balance_lookup_fails(monkeypatch):
    from backend.services.market_data import MarketError
    from backend.services.paper_orders import ROUTE_KIS_PAPER

    picks = [auto_pick.Pick("988802", "살만한종목", "KOSDAQ", 50_000, "신호")]
    monkeypatch.setattr(recommend, "read_route", lambda target: ROUTE_KIS_PAPER)
    monkeypatch.setattr(
        auto_pick,
        "scan",
        lambda *a, **k: auto_pick.ScanResult(scanned=20, picks=picks, notes=["시간 제한 60초에 닿아 20개까지만 확인했습니다."], candidates=30, partial=True),
    )

    def broken(mode):
        raise MarketError("KIS 잔고를 받지 못했습니다. 500", 502)

    monkeypatch.setattr(recommend, "fetch_balance", broken)
    with auth_client() as client:
        before = client.get("/api/trading/status").json()["new_orders_allowed"]
        failed = client.get("/api/trading/recommendations")
        assert failed.status_code == 502 and "잔고" in failed.json()["detail"]
        assert client.get("/api/trading/status").json()["new_orders_allowed"] == before, "추천 조회는 신규 주문을 멈추지 않는다"

        holding = SimpleNamespace(code="988803", quantity=1, orderable=1, eval_amount=10_000, last_price=10_000)
        monkeypatch.setattr(recommend, "fetch_balance", lambda mode: SimpleNamespace(cash=1_000_000, holdings=[holding]))
        ok = client.get("/api/trading/recommendations")
        assert ok.status_code == 200, ok.text
        data = ok.json()
        assert data["cash"] == 1_000_000 and data["candidates"] == 30 and data["scanned"] == 20 and data["partial"] is True
        assert data["items"][0]["code"] == "988802" and data["items"][0]["quantity"] >= 1


def test_recommendations_empty_reason_explains_no_signals(monkeypatch):
    monkeypatch.setattr(
        auto_pick,
        "scan",
        lambda *a, **k: auto_pick.ScanResult(scanned=12, picks=[], notes=["확인 완료"], candidates=20),
    )
    monkeypatch.setattr(balance_plan, "cash_for", lambda db, route, mode: 100_000)
    monkeypatch.setattr(recommend, "_book", lambda db, route, mode: trading._Book(sellable={}, value={}))
    with auth_client() as client:
        before = client.get("/api/strategy").json()
        try:
            body = _settings(max_holdings=3, order_amount=100_000, max_invest_amount=1_000_000)
            assert client.put("/api/trading/settings", json=body).status_code == 200
            report = client.get("/api/trading/recommendations")
            assert report.status_code == 200, report.text
            data = report.json()
            assert data["items"] == []
            assert data["empty_reason"] == "no_signals"
            assert "매수 신호" in data["empty_message"]
        finally:
            client.put("/api/trading/settings", json=_settings(**_rules(before)))
            client.put("/api/strategy", json={key: before[key] for key in STRATEGY_KEYS})
