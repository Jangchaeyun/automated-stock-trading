"""운영 기능: DB 백업, 오래된 기록 정리, KIS 키 교체 안전장치."""

import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update

from backend.database.session import SessionLocal
from backend.main import app
from backend.models.tables import Account, AppLog, KisCredential, Order, Symbol, User, UserSession
from backend.services import account_lifecycle, maintenance
from backend.services.market_data import MarketError
from backend.tests.auth_client import auth_client
from backend.tests.test_notifications import _save, telegram  # noqa: F401  (telegram은 pytest 도구)
from backend.utils.config import get_settings


def _users_in(path) -> int:
    connection = sqlite3.connect(str(path))
    try:
        return connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    finally:
        connection.close()


def _users_now() -> int:
    db = SessionLocal()
    try:
        return db.scalar(select(func.count()).select_from(User))
    finally:
        db.close()


def test_backup_is_a_verified_copy_and_only_its_own_files_are_pruned(tmp_path):
    assert maintenance.backups_supported() is True
    for day in range(1, 5):
        (tmp_path / f"trading_2020010{day}_000000.db").write_bytes(b"old")
    (tmp_path / "backup_before_step2_20261129.db").write_bytes(b"manual")
    (tmp_path / "notes.txt").write_text("keep me")

    info = maintenance.backup_database(tmp_path, keep=3)
    assert info.size_bytes > 0 and info.name.startswith("trading_") and info.name.endswith(".db")
    assert _users_in(tmp_path / info.name) == _users_now(), "백업 파일은 같은 내용을 담은 정상 DB다"

    names = sorted(path.name for path in tmp_path.iterdir())
    assert not any(name.endswith(".partial") for name in names), "임시 파일이 남지 않는다"
    assert "trading_20200101_000000.db" not in names and "trading_20200102_000000.db" not in names, "보관 개수를 넘은 옛 백업은 지운다"
    assert "trading_20200103_000000.db" in names and "trading_20200104_000000.db" in names and info.name in names
    assert "backup_before_step2_20261129.db" in names and "notes.txt" in names, "이 기능이 만든 이름이 아닌 파일은 건드리지 않는다"
    assert [item.name for item in maintenance.list_backups(tmp_path)][0] == info.name, "새것부터 보인다"


def test_backup_is_only_made_when_due_and_failures_leave_nothing_behind(tmp_path, monkeypatch):
    assert maintenance.backup_due(tmp_path, 24) is True, "백업이 하나도 없으면 만든다"
    info = maintenance.backup_database(tmp_path)
    assert maintenance.backup_due(tmp_path, 24) is False, "방금 만들었으면 또 만들지 않는다"
    old = time.time() - 3 * 24 * 3600
    os.utime(tmp_path / info.name, (old, old))
    assert maintenance.backup_due(tmp_path, 24) is True, "간격이 지나면 새로 만든다"

    broken = tmp_path / "not_a_database_dir"
    broken.mkdir()
    monkeypatch.setattr(maintenance, "database_file", lambda: broken)
    other = tmp_path / "other"
    with pytest.raises(MarketError) as failed:
        maintenance.backup_database(other)
    assert failed.value.status_code == 500
    assert list(other.iterdir()) == [], "실패하면 반쪽짜리 파일을 남기지 않는다"

    monkeypatch.setattr(maintenance, "database_file", lambda: None)
    with pytest.raises(MarketError) as unsupported:
        maintenance.backup_database(other)
    assert unsupported.value.status_code == 409 and "pg_dump" in unsupported.value.message


def test_old_logs_and_expired_sessions_are_purged_but_orders_are_not():
    db = SessionLocal()
    try:
        user_id = db.scalar(select(User.id).where(User.username == "tester"))
        account_id = db.scalars(select(Account.id).order_by(Account.id)).first()
        now = datetime.now(timezone.utc)
        db.add(AppLog(account_id=account_id, level="info", category="auto", message="오래된 기록 OPS", created_at=now - timedelta(days=100)))
        db.add(AppLog(account_id=account_id, level="error", category="auto", message="최근 기록 OPS", created_at=now - timedelta(days=1)))
        db.add(UserSession(user_id=user_id, token_hash="e" * 64, expires_at=now - timedelta(days=1)))
        db.commit()
        valid_before = db.scalar(select(func.count()).select_from(UserSession).where(UserSession.expires_at > now))
        orders_before = db.scalar(select(func.count()).select_from(Order))

        logs, sessions = maintenance.purge_old_records(90)
        assert logs >= 1 and sessions >= 1

        messages = db.scalars(select(AppLog.message).where(AppLog.message.like("%OPS"))).all()
        assert messages == ["최근 기록 OPS"]
        assert db.scalar(select(func.count()).select_from(UserSession).where(UserSession.token_hash == "e" * 64)) == 0
        assert db.scalar(select(func.count()).select_from(UserSession).where(UserSession.expires_at > now)) == valid_before, "유효한 세션은 남는다"
        assert db.scalar(select(func.count()).select_from(Order)) == orders_before, "주문 기록은 지우지 않는다"
    finally:
        db.execute(delete(AppLog).where(AppLog.message.like("%OPS")))
        db.commit()
        db.close()


def test_scheduled_run_backs_up_only_when_due_and_alerts_the_operator_once(tmp_path, monkeypatch, telegram):
    monkeypatch.setattr(get_settings(), "backup_dir", str(tmp_path))
    runner = maintenance.Maintenance()

    first = runner.run_once()
    assert first["backup"] and first["error"] is None
    assert runner.run_once()["backup"] is None, "방금 만들었으면 건너뛴다"
    assert len(list(tmp_path.glob("trading_*.db"))) == 1

    with auth_client() as client:
        assert _save(client).status_code == 200
        for path in tmp_path.glob("trading_*.db"):
            path.unlink()

        def broken(*_args, **_kwargs):
            raise MarketError("디스크가 가득 찼습니다.", 500)

        monkeypatch.setattr(maintenance, "backup_database", broken)
        failing = maintenance.Maintenance()
        assert failing.run_once()["error"] == "디스크가 가득 찼습니다."
        assert failing.run_once()["error"] == "디스크가 가득 찼습니다."
        alerts = [item for item in telegram.sent if "자동 백업에 실패" in item["text"]]
        assert len(alerts) == 1, "백업이 계속 실패해도 운영자에게는 한 번만 알린다"

        db = SessionLocal()
        try:
            db.execute(delete(AppLog).where(AppLog.category == "maintenance"))
            db.commit()
        finally:
            db.close()


def test_admin_can_list_and_run_backups_but_ordinary_users_cannot(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "backup_dir", str(tmp_path))
    try:
        with TestClient(app) as gina, auth_client() as admin:
            assert gina.post("/api/auth/register", json={"username": "gina_t", "password": "gina-password-1"}).status_code == 201
            assert gina.get("/api/admin/maintenance").status_code == 403
            assert gina.post("/api/admin/backups").status_code == 403

            before = admin.get("/api/admin/maintenance").json()
            assert before["supported"] is True and before["backups"] == []
            assert before["keep"] == get_settings().backup_keep and before["log_retention_days"] == get_settings().log_retention_days

            made = admin.post("/api/admin/backups")
            assert made.status_code == 200 and made.json()["size_bytes"] > 0
            listed = admin.get("/api/admin/maintenance").json()["backups"]
            assert [item["name"] for item in listed] == [made.json()["name"]]
    finally:
        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "gina_t"))
            if user is not None:
                account_lifecycle.erase_user(db, user)
        finally:
            db.close()


def test_kis_account_cannot_be_swapped_while_trading_but_keys_can_be_rotated():
    code = "999803"
    keys = {"app_key": "PSabcdefgh1234", "app_secret": "secret-one", "account_no": "11111111-01"}
    with auth_client() as client:
        try:
            assert client.put("/api/kis/credentials/paper", json=keys).status_code == 200, "자동매매가 꺼져 있으면 자유롭게 저장"
            db = SessionLocal()
            try:
                account_id = db.scalars(select(Account.id).order_by(Account.id)).first()
                db.execute(update(Account).where(Account.id == account_id).values(auto_trading_enabled=True))
                db.commit()
            finally:
                db.close()

            rotated = client.put("/api/kis/credentials/paper", json=keys | {"app_key": "PSzzzzzzzz9999", "app_secret": "secret-two"})
            assert rotated.status_code == 200 and rotated.json()["key_hint"] == "****9999", "같은 계좌의 키 교체는 켜 둔 채로 된다"

            swapped = client.put("/api/kis/credentials/paper", json=keys | {"account_no": "22222222-01"})
            assert swapped.status_code == 409 and "자동매매가 켜져" in swapped.json()["detail"]
            removed = client.delete("/api/kis/credentials/paper")
            assert removed.status_code == 409 and "자동매매가 켜져" in removed.json()["detail"]
            assert client.get("/api/kis/credentials").json()["paper"]["key_hint"] == "****9999", "거절되면 저장된 키는 그대로다"

            db = SessionLocal()
            try:
                db.execute(update(Account).where(Account.id == account_id).values(auto_trading_enabled=False))
                db.add(Symbol(code=code, name="키교체시험"))
                db.commit()
                order = Order(account_id=account_id, symbol_code=code, side="buy", order_type="limit", quantity=1, price=100,
                              status="submitted", idempotency_key="key-swap-open-1", broker_order_id="0000888888", mode="paper")
                db.add(order)
                db.commit()
                order_id = order.id
            finally:
                db.close()
            waiting = client.put("/api/kis/credentials/paper", json=keys | {"account_no": "22222222-01"})
            assert waiting.status_code == 409 and "끝나지 않은" in waiting.json()["detail"]
            assert client.delete("/api/kis/credentials/paper").status_code == 409

            db = SessionLocal()
            try:
                db.execute(update(Order).where(Order.id == order_id).values(status="filled"))
                db.commit()
            finally:
                db.close()
            moved = client.put("/api/kis/credentials/paper", json=keys | {"account_no": "22222222-01"})
            assert moved.status_code == 200, "주문이 모두 끝나면 계좌를 바꿀 수 있다"
            assert client.delete("/api/kis/credentials/paper").status_code == 200
        finally:
            db = SessionLocal()
            try:
                db.execute(delete(Order).where(Order.idempotency_key == "key-swap-open-1"))
                db.execute(delete(Symbol).where(Symbol.code == code))
                db.execute(delete(KisCredential))
                db.execute(update(Account).values(auto_trading_enabled=False))
                db.commit()
            finally:
                db.close()
