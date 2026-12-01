"""수수료·세금 추정, 거래 내역 CSV, 백테스트 비교가 숫자와 안전 규칙을 지키는지 확인한다."""

from datetime import datetime, timezone

from backend.services.backtest import simulate_trades
from backend.services.costs import costs_for, fee_for, tax_for
from backend.services.strategy import StrategyDecision
from backend.services.trade_export import HEADER, safe_text
from backend.tests.auth_client import auth_client
from backend.tests.test_performance import _candle, _order, _reset, _risk, _strategy, _symbol

CODE = "999804"
COMPARE_CODE = "999805"


def test_costs_follow_the_configured_rates():
    assert fee_for(100_000) == 15
    assert fee_for(110_000) == 16
    assert fee_for(0) == 0
    assert tax_for("buy", 1_000_000) == 0
    assert tax_for("sell", 110_000) == 220
    assert costs_for("sell", 11_000, 10) == (16, 220)


def test_backtest_reports_costs_separately():
    day = lambda n: datetime(2024, 12, n, tzinfo=timezone.utc)  # noqa: E731
    decisions = [
        StrategyDecision(timestamp=day(1), side="buy", price=10_000, accepted=True, reason="t"),
        StrategyDecision(timestamp=day(2), side="sell", price=11_000, accepted=True, reason="t"),
    ]
    result = simulate_trades(decisions, starting_cash=1_000_000, last_price=11_000)
    assert result.total_pnl == 100_000
    assert result.fees == 150 + 165
    assert result.taxes == 2_200
    assert result.net_pnl == 100_000 - 150 - 165 - 2_200
    assert result.net_return_percent == round(result.net_pnl / 1_000_000 * 100, 2)


def test_csv_export_has_all_trades_and_neutralizes_formulas():
    assert safe_text("=SUM(A1)") == "'=SUM(A1)"
    assert safe_text("+1") == "'+1"
    assert safe_text("@cmd") == "'@cmd"
    assert safe_text("삼성전자") == "삼성전자"

    with auth_client() as client:
        try:
            _symbol(client, CODE, "CSV종목", [10_000])
            assert client.put("/api/risk", json=_risk(order_amount=10_000_000, max_daily_buys=10)).status_code == 200
            assert client.post(f"/api/symbols/{CODE}/orders", json=_order("buy", 10, "csv-buy")).status_code == 200
            _candle(client, CODE, "2024-12-10T15:30:00+09:00", 11_000)
            assert client.post(f"/api/symbols/{CODE}/orders", json=_order("sell", 10, "csv-sell")).status_code == 200

            report = client.get("/api/performance").json()
            assert report["estimated_fees"] == 15 + 16
            assert report["estimated_taxes"] == 220
            assert report["realized_pnl"] == 10_000
            assert report["net_realized_pnl"] == 10_000 - 31 - 220
            sold = next(item for item in report["trades"] if item["side"] == "sell")
            assert (sold["fee"], sold["tax"]) == (16, 220)

            response = client.get("/api/performance/export.csv")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/csv")
            assert "attachment" in response.headers["content-disposition"]
            text = response.content.decode("utf-8")
            assert text.startswith("\ufeff")
            lines = text.lstrip("\ufeff").strip().split("\r\n")
            assert lines[0].split(",") == HEADER
            assert len(lines) == 3
            assert lines[1].split(",")[3] == "매수"
            assert lines[2].split(",")[3] == "매도"
            assert lines[2].split(",")[8] == "220"
            assert client.get("/api/performance/export.csv?target=wrong").status_code in (400, 422)
        finally:
            _reset([])
            client.delete(f"/api/symbols/{CODE}")


def test_backtest_compare_ranks_settings_and_adds_buy_and_hold():
    with auth_client() as client:
        try:
            assert client.post("/api/symbols", json={"code": COMPARE_CODE, "name": "비교종목"}).status_code == 201
            candles = [
                {
                    "timestamp": f"2024-11-0{offset + 1}T15:30:00+09:00",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000,
                }
                for offset, close in enumerate([10, 10, 10, 12, 12, 9])
            ]
            assert client.post(f"/api/symbols/{COMPARE_CODE}/candles", json={"timeframe": "1d", "candles": candles}).status_code == 200
            saved = client.put("/api/strategy", json=_strategy(use_rsi_filter=False, ma_short=2, ma_long=3, rsi_period=2))
            assert saved.status_code == 200

            cash_before = client.get("/api/status").json()["cash"]
            body = client.post(
                f"/api/symbols/{COMPARE_CODE}/backtest/compare",
                json={"candidates": [{"label": "빠름", "ma_short": 2, "ma_long": 3}, {"label": "느림", "ma_short": 3, "ma_long": 5}]},
            )
            assert body.status_code == 200
            data = body.json()
            assert [item["label"] for item in data["rows"]] == ["빠름", "느림", "그냥 사서 보유"]
            assert data["rows"][-1]["baseline"] is True
            assert not data["rows"][0]["baseline"]
            assert data["bars"] == 6
            fast = data["rows"][0]
            assert fast["closed_trades"] == 1
            assert fast["net_pnl"] == fast["total_pnl"] - fast["fees"] - fast["taxes"]
            hold = data["rows"][-1]
            assert hold["open_quantity"] == 10_000_000 // 10
            assert hold["total_pnl"] == hold["open_quantity"] * (9 - 10)
            assert data["best_label"] in {"빠름", "느림"}
            assert "주문은 나가지 않습니다" in data["note"]

            default = client.post(f"/api/symbols/{COMPARE_CODE}/backtest/compare")
            assert default.status_code == 200
            assert default.json()["rows"][0]["label"] == "현재 설정"

            same = client.post(
                f"/api/symbols/{COMPARE_CODE}/backtest/compare",
                json={"candidates": [{"label": "같음", "ma_short": 2}, {"label": "같음", "ma_short": 3}]},
            )
            assert same.status_code == 422
            wrong = client.post(
                f"/api/symbols/{COMPARE_CODE}/backtest/compare",
                json={"candidates": [{"label": "거꾸로", "ma_short": 10, "ma_long": 5}]},
            )
            assert wrong.status_code == 422
            many = client.post(
                f"/api/symbols/{COMPARE_CODE}/backtest/compare",
                json={"candidates": [{"label": f"설정{n}", "ma_short": 2} for n in range(7)]},
            )
            assert many.status_code == 422
            assert client.get("/api/status").json()["cash"] == cash_before
        finally:
            assert client.put("/api/strategy", json=_strategy()).status_code == 200
            client.delete(f"/api/symbols/{COMPARE_CODE}")
