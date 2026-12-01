"""상태 API와 모의계좌 시드가 한 번만 만들어지는지 확인한다."""

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.database.session import SessionLocal, init_db
from backend.tests.auth_client import auth_client
from backend.main import app
from backend.models.tables import Account


def test_health_and_paper_status():
    with auth_client() as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"

        status = client.get("/api/status")
        assert status.status_code == 200
        body = status.json()
        assert body["trading_mode"] == "paper"
        assert body["live_trading_enabled"] is False
        assert body["auto_trading_enabled"] is False
        assert body["broker"] == "local-paper"
        assert body["cash"] == 10_000_000
        assert body["account_name"] == "모의계좌"


def test_init_db_does_not_duplicate_account():
    init_db()
    init_db()
    db = SessionLocal()
    try:
        count = db.scalar(select(func.count()).select_from(Account))
        assert count == 1
    finally:
        db.close()
