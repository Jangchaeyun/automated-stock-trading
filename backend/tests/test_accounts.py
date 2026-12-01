"""비밀번호 변경, 회원 탈퇴, 운영자 기능. 운영자는 테스트 계정 'tester'(처음 만든 계정의 주인)다."""

from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from backend.database.session import SessionLocal
from backend.main import app
from backend.models.tables import (
    Account,
    AppLog,
    KisCredential,
    NotificationSetting,
    Order,
    RiskLimit,
    StrategyConfig,
    Symbol,
    TradingSetting,
    User,
    UserSession,
)
from backend.services import account_lifecycle, auth
from backend.tests.auth_client import TESTER_PASSWORD, auth_client
from backend.tests.test_notifications import CHAT, TOKEN

USERS = ("dave_t", "erin_t", "frank_t")
OLD, NEW = "dave-password-1", "dave-password-2"
CODE = "999802"


def _cleanup() -> None:
    db = SessionLocal()
    try:
        for name in USERS:
            user = db.scalar(select(User).where(User.username == name))
            if user is not None:
                account = auth.account_of(db, user)
                if account is not None:
                    db.execute(update(Account).where(Account.id == account.id).values(auto_trading_enabled=False))
                    db.commit()
                    db.query(Order).filter(Order.account_id == account.id).delete()
                    db.commit()
                account_lifecycle.erase_user(db, user)
        db.query(Symbol).filter(Symbol.code == CODE).delete()
        db.commit()
    finally:
        db.close()
    auth.reset_throttle()


def _register(client: TestClient, name: str, password: str):
    response = client.post("/api/auth/register", json={"username": name, "password": password})
    assert response.status_code == 201, response.text
    return response


def _login(name: str, password: str) -> int:
    with TestClient(app) as stranger:
        return stranger.post("/api/auth/login", json={"username": name, "password": password}).status_code


def _user_id(name: str) -> int:
    db = SessionLocal()
    try:
        return db.scalar(select(User.id).where(User.username == name))
    finally:
        db.close()


def test_change_password_checks_current_and_ends_other_sessions():
    try:
        with TestClient(app) as phone, TestClient(app) as laptop:
            _register(phone, "dave_t", OLD)
            assert laptop.post("/api/auth/login", json={"username": "dave_t", "password": OLD}).status_code == 200

            wrong = phone.post("/api/auth/change-password", json={"current_password": "nope-nope-nope", "new_password": NEW})
            assert wrong.status_code == 403 and "현재 비밀번호" in wrong.json()["detail"]
            short = phone.post("/api/auth/change-password", json={"current_password": OLD, "new_password": "short"})
            assert short.status_code == 422
            same = phone.post("/api/auth/change-password", json={"current_password": OLD, "new_password": OLD})
            assert same.status_code == 422 and "같습니다" in same.json()["detail"]

            ok = phone.post("/api/auth/change-password", json={"current_password": OLD, "new_password": NEW})
            assert ok.status_code == 200
            assert phone.get("/api/auth/me").status_code == 200, "비밀번호를 바꾼 이 기기는 로그인이 유지된다"
            assert laptop.get("/api/auth/me").status_code == 401, "다른 기기의 로그인은 끊긴다"

            assert _login("dave_t", OLD) == 401
            assert _login("dave_t", NEW) == 200

            db = SessionLocal()
            try:
                stored = db.scalar(select(User.password_hash).where(User.username == "dave_t"))
                assert NEW not in stored and stored.startswith("pbkdf2_sha256$")
            finally:
                db.close()

            for _ in range(5):
                phone.post("/api/auth/change-password", json={"current_password": "nope-nope-nope", "new_password": "whatever-1234"})
            locked = phone.post("/api/auth/change-password", json={"current_password": NEW, "new_password": "whatever-1234"})
            assert locked.status_code == 429, "비밀번호 확인을 5번 틀리면 맞는 비밀번호도 잠시 막힌다"
    finally:
        _cleanup()


def test_delete_account_is_guarded_and_erases_everything():
    try:
        with auth_client() as tester:
            operator_try = tester.post("/api/auth/delete-account", json={"password": TESTER_PASSWORD})
            assert operator_try.status_code == 409 and "운영자 계정" in operator_try.json()["detail"]
            assert tester.get("/api/auth/me").status_code == 200

        db = SessionLocal()
        try:
            tester_orders = db.scalar(select(func.count()).select_from(Order).where(Order.account_id == _first_account(db)))
        finally:
            db.close()

        with TestClient(app) as erin:
            _register(erin, "erin_t", "erin-password-1")
            assert erin.put("/api/kis/credentials/paper", json={"app_key": "PSabcdefgh1234", "app_secret": "secret-value-xyz",
                                                                  "account_no": "12345678-01"}).status_code == 200
            assert erin.put("/api/notifications", json={"bot_token": TOKEN, "chat_id": CHAT, "enabled": True,
                                                        "notify_orders": True, "notify_alerts": True}).status_code == 200
            assert erin.post("/api/symbols", json={"code": CODE, "name": "탈퇴시험"}).status_code == 201

            assert erin.post("/api/auth/delete-account", json={"password": "wrong-password-1"}).status_code == 403

            db = SessionLocal()
            try:
                user = db.scalar(select(User).where(User.username == "erin_t"))
                account = auth.account_of(db, user)
                account_id = account.id
                erin_user_id = user.id
                account.auto_trading_enabled = True
                db.commit()
            finally:
                db.close()
            blocked = erin.post("/api/auth/delete-account", json={"password": "erin-password-1"})
            assert blocked.status_code == 409 and "자동매매" in blocked.json()["detail"]

            db = SessionLocal()
            try:
                db.execute(update(Account).where(Account.id == account_id).values(auto_trading_enabled=False))
                order = Order(account_id=account_id, symbol_code=CODE, side="buy", order_type="limit", quantity=1, price=100,
                              status="submitted", idempotency_key="erin-open-1", broker_order_id="0000999999", mode="paper")
                db.add(order)
                db.commit()
                order_id = order.id
            finally:
                db.close()
            waiting = erin.post("/api/auth/delete-account", json={"password": "erin-password-1"})
            assert waiting.status_code == 409 and "끝나지 않은 주문" in waiting.json()["detail"]

            db = SessionLocal()
            try:
                db.query(Order).filter(Order.id == order_id).update({"status": "filled"})
                db.commit()
            finally:
                db.close()
            done = erin.post("/api/auth/delete-account", json={"password": "erin-password-1"})
            assert done.status_code == 200
            assert erin.get("/api/status").status_code == 401, "탈퇴하면 같은 쿠키로도 들어갈 수 없다"

        assert _login("erin_t", "erin-password-1") == 401
        db = SessionLocal()
        try:
            assert db.scalar(select(User).where(User.username == "erin_t")) is None
            assert db.get(Account, account_id) is None
            for model in (KisCredential, NotificationSetting, StrategyConfig, RiskLimit, TradingSetting, AppLog, Order):
                assert db.scalar(select(func.count()).select_from(model).where(model.account_id == account_id)) == 0, model.__name__
            assert db.scalar(select(func.count()).select_from(UserSession).where(UserSession.user_id == erin_user_id)) == 0
            assert db.scalar(select(func.count()).select_from(Order).where(Order.account_id == _first_account(db))) == tester_orders, \
                "다른 사용자의 기록은 그대로다"
        finally:
            db.close()
    finally:
        _cleanup()


def _first_account(db) -> int:
    return db.scalars(select(Account.id).order_by(Account.id)).first()


def test_only_the_operator_can_manage_users():
    try:
        with TestClient(app) as frank, auth_client() as admin:
            _register(frank, "frank_t", "frank-password-1")
            assert frank.get("/api/auth/me").json()["is_admin"] is False
            assert admin.get("/api/auth/me").json()["is_admin"] is True
            assert frank.get("/api/admin/users").status_code == 403
            frank_id = _user_id("frank_t")
            assert frank.post(f"/api/admin/users/{frank_id}/unlock").status_code == 403, "일반 사용자는 관리 기능을 쓸 수 없다"

            users = {item["username"]: item for item in admin.get("/api/admin/users").json()}
            assert users["tester"]["is_admin"] is True and users["frank_t"]["is_admin"] is False
            assert users["frank_t"]["is_active"] is True and users["frank_t"]["locked"] is False
            assert users["frank_t"]["last_login_at"] is not None
            assert "password" not in str(users).lower() and "hash" not in str(users).lower()
            admin_id = users["tester"]["id"]

            for action in ("unlock", "reset-password"):
                assert admin.post(f"/api/admin/users/{admin_id}/{action}").status_code == 409, "자기 자신에게는 쓸 수 없다"
            assert admin.post(f"/api/admin/users/{admin_id}/active", json={"active": False}).status_code == 409
            assert admin.post("/api/admin/users/999999/unlock").status_code == 404

            # 로그인을 5번 틀려 잠기면 목록에 보이고, 운영자가 풀 수 있다.
            for _ in range(5):
                assert _login("frank_t", "nope-nope-nope") in (401, 429)
            assert _login("frank_t", "frank-password-1") == 429
            locked = {item["username"]: item for item in admin.get("/api/admin/users").json()}["frank_t"]
            assert locked["locked"] is True
            assert admin.post(f"/api/admin/users/{frank_id}/unlock").json()["locked"] is False
            assert _login("frank_t", "frank-password-1") == 200

            # 계정을 끄면 로그인이 끊기고 자동매매도 꺼진다.
            db = SessionLocal()
            try:
                db.execute(update(Account).where(Account.user_id == frank_id).values(auto_trading_enabled=True))
                db.commit()
            finally:
                db.close()
            off = admin.post(f"/api/admin/users/{frank_id}/active", json={"active": False})
            assert off.status_code == 200 and off.json()["is_active"] is False and off.json()["auto_trading"] is False
            assert frank.get("/api/status").status_code == 401, "계정을 끄면 이미 로그인한 기기도 끊긴다"
            assert _login("frank_t", "frank-password-1") == 401
            assert admin.post(f"/api/admin/users/{frank_id}/active", json={"active": True}).json()["is_active"] is True
            assert _login("frank_t", "frank-password-1") == 200

            # 임시 비밀번호를 발급하면 예전 비밀번호와 로그인은 모두 끊긴다.
            with TestClient(app) as old_session:
                assert old_session.post("/api/auth/login", json={"username": "frank_t", "password": "frank-password-1"}).status_code == 200
                reset = admin.post(f"/api/admin/users/{frank_id}/reset-password")
                assert reset.status_code == 200
                temporary = reset.json()["temporary_password"]
                assert len(temporary) >= auth.MIN_PASSWORD_LENGTH
                assert old_session.get("/api/auth/me").status_code == 401
            assert _login("frank_t", "frank-password-1") == 401
            assert _login("frank_t", temporary) == 200

            db = SessionLocal()
            try:
                stored = db.scalar(select(User.password_hash).where(User.username == "frank_t"))
                assert temporary not in stored
                assert not any(temporary in row.message for row in db.scalars(select(AppLog)).all()), "임시 비밀번호는 기록에 남기지 않는다"
            finally:
                db.close()
    finally:
        _cleanup()
