"""종목 등록과 샘플 일봉·분봉이 저장되고 다시 조회되는지 확인한다."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from backend.tests.auth_client import auth_client
from backend.main import app
from backend.services.market_data import build_sample_bars

KST = ZoneInfo("Asia/Seoul")
AS_OF = "2024-12-02"


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _assert_ohlc(row: dict) -> None:
    assert row["low"] <= row["open"] <= row["high"]
    assert row["low"] <= row["close"] <= row["high"]
    assert row["volume"] >= 0


def test_sample_bars_match_the_last_daily_session():
    daily, minutes = build_sample_bars("035420", datetime.fromisoformat(AS_OF).date())
    assert len(daily) == 120
    assert len(minutes) == 390
    assert minutes[0].open == daily[-1].open
    assert minutes[-1].close == daily[-1].close
    assert minutes[0].timestamp.astimezone(KST).strftime("%Y-%m-%d %H:%M") == "2024-12-02 09:00"
    assert minutes[-1].timestamp.astimezone(KST).strftime("%Y-%m-%d %H:%M") == "2024-12-02 15:29"
    assert daily[-1].timestamp.astimezone(KST).strftime("%Y-%m-%d %H:%M") == "2024-12-02 15:30"
    for bar in [*daily, *minutes]:
        assert bar.low <= bar.open <= bar.high
        assert bar.low <= bar.close <= bar.high
        assert bar.volume > 0
    assert all(bar.timestamp.astimezone(KST).weekday() < 5 for bar in daily)


def test_register_sample_and_query_roundtrip():
    with auth_client() as client:
        created = client.post("/api/symbols", json={"code": "321", "name": "짧은코드", "market": "KOSDAQ"})
        assert created.status_code == 201
        assert created.json()["code"] == "000321"

        duplicate = client.post("/api/symbols", json={"code": "000321", "name": "다른이름"})
        assert duplicate.status_code == 409

        invalid = client.post("/api/symbols", json={"code": "12A", "name": "잘못된코드"})
        assert invalid.status_code == 422
        assert "종목코드" in invalid.json()["detail"]

        missing = client.get("/api/symbols/999999/candles")
        assert missing.status_code == 404

        sample = client.post("/api/symbols/000321/sample-candles", json={"as_of": AS_OF, "daily_count": 20})
        assert sample.status_code == 200
        body = sample.json()
        assert body["source"] == "sample"
        assert body["daily_stored"] == 20
        assert body["minute_stored"] == 390
        assert "실제 체결가" in body["note"]

        again = client.post("/api/symbols/000321/sample-candles", json={"as_of": AS_OF, "daily_count": 20})
        assert again.status_code == 200
        assert again.json()["daily_stored"] == 20
        assert again.json()["minute_stored"] == 390

        daily = client.get("/api/symbols/000321/candles", params={"timeframe": "1d", "limit": 100})
        assert daily.status_code == 200
        daily_body = daily.json()
        assert daily_body["total"] == 20
        assert len(daily_body["items"]) == 20
        assert [row["timestamp"] for row in daily_body["items"]] == sorted(row["timestamp"] for row in daily_body["items"])
        for row in daily_body["items"]:
            _assert_ohlc(row)
        last_daily = _parse(daily_body["items"][-1]["timestamp"]).astimezone(KST)
        assert last_daily.strftime("%Y-%m-%d %H:%M") == "2024-12-02 15:30"

        minutes = client.get("/api/symbols/000321/candles", params={"timeframe": "1m", "limit": 2000})
        minute_rows = minutes.json()["items"]
        assert minutes.json()["total"] == 390
        assert len(minute_rows) == 390
        assert _parse(minute_rows[0]["timestamp"]).astimezone(KST).strftime("%H:%M") == "09:00"
        assert _parse(minute_rows[-1]["timestamp"]).astimezone(KST).strftime("%H:%M") == "15:29"
        assert minute_rows[0]["open"] == daily_body["items"][-1]["open"]
        assert minute_rows[-1]["close"] == daily_body["items"][-1]["close"]

        future = client.post("/api/symbols/000321/sample-candles", json={"as_of": "2099-01-04"})
        assert future.status_code == 422
        assert "기준일" in future.json()["detail"]


def test_manual_candle_upsert_and_hide_symbol():
    with auth_client() as client:
        created = client.post("/api/symbols", json={"code": "111111", "name": "수동종목"})
        assert created.status_code == 201
        payload = {
            "timeframe": "1d",
            "candles": [
                {
                    "timestamp": "2024-12-02T15:30:00+09:00",
                    "open": 10000,
                    "high": 11000,
                    "low": 9000,
                    "close": 10500,
                    "volume": 1000,
                }
            ],
        }
        saved = client.post("/api/symbols/111111/candles", json=payload)
        assert saved.status_code == 200
        assert saved.json()["saved"] == 1
        assert saved.json()["total"] == 1

        payload["candles"][0]["close"] = 10600
        payload["candles"][0]["high"] = 11000
        updated = client.post("/api/symbols/111111/candles", json=payload)
        assert updated.json()["total"] == 1
        listed = client.get("/api/symbols/111111/candles", params={"timeframe": "1d"})
        assert listed.json()["items"][0]["close"] == 10600

        broken = client.post(
            "/api/symbols/111111/candles",
            json={
                "timeframe": "1d",
                "candles": [
                    {
                        "timestamp": "2024-12-03T15:30:00+09:00",
                        "open": 10000,
                        "high": 9000,
                        "low": 8000,
                        "close": 9500,
                        "volume": 10,
                    }
                ],
            },
        )
        assert broken.status_code == 422
        assert "고가" in broken.json()["detail"]

        renamed = client.patch("/api/symbols/111111", json={"name": "수동종목변경", "market": "KOSPI"})
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "수동종목변경"

        removed = client.delete("/api/symbols/111111")
        assert removed.status_code == 204
        assert client.get("/api/symbols/111111").status_code == 404
        codes = {item["code"] for item in client.get("/api/symbols").json()}
        assert "111111" not in codes

        restored = client.post("/api/symbols", json={"code": "111111", "name": "다시등록"})
        assert restored.status_code == 201
        assert client.get("/api/symbols/111111/candles").json()["total"] == 1


def test_sample_symbols_are_idempotent():
    with auth_client() as client:
        first = client.post("/api/sample-symbols", json={"as_of": AS_OF, "daily_count": 20})
        assert first.status_code == 200
        second = client.post("/api/sample-symbols", json={"as_of": AS_OF, "daily_count": 20})
        assert second.status_code == 200
        # upsert 개수는 요청한 20개. 전체 저장 수는 다른 테스트가 남긴 봉 때문에 더 많을 수 있다.
        by_code = {item["symbol_code"]: item for item in second.json()}
        assert by_code["005930"]["daily_upserted"] == 20
        assert by_code["000660"]["daily_upserted"] == 20
        first_stored = {item["symbol_code"]: item["daily_stored"] for item in first.json()}
        assert by_code["005930"]["daily_stored"] == first_stored["005930"]
        assert by_code["000660"]["daily_stored"] == first_stored["000660"]
        names = {item["code"]: item["name"] for item in client.get("/api/symbols").json()}
        assert names["005930"] == "삼성전자"
        assert names["000660"] == "SK하이닉스"
