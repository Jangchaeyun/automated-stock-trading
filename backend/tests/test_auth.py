"""로그인: 로그인 없이는 API가 막히고, 가입한 사용자끼리 계좌가 나뉘고, 로그아웃하면 세션이 끝나는지 확인한다."""

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from backend.database.session import SessionLocal
from backend.main import app
from backend.models.tables import (
    Account,
    AppLog,
    KisCredential,
    RiskLimit,
    Signal,
    StrategyConfig,
    TradingSetting,
    TradingSymbol,
    User,
    UserSession,
)
from backend.services import auth
from backend.tests.auth_client import TESTER, auth_client

USERS = ("alice_t", "bob_t", "carol_t")


def _cleanup() -> None:
    db = SessionLocal()
    try:
        users = list(db.scalars(select(User).where(User.username.in_(USERS))).all())
        ids = [user.id for user in users]
        if ids:
            account_ids = list(db.scalars(select(Account.id).where(Account.user_id.in_(ids))).all())
            if account_ids:
                db.execute(delete(RiskLimit).where(RiskLimit.account_id.in_(account_ids)))
                db.execute(delete(KisCredential).where(KisCredential.account_id.in_(account_ids)))
                db.execute(delete(TradingSymbol).where(TradingSymbol.account_id.in_(account_ids)))
                db.execute(delete(TradingSetting).where(TradingSetting.account_id.in_(account_ids)))
                db.execute(delete(AppLog).where(AppLog.account_id.in_(account_ids)))
                strategy_ids = list(
                    db.scalars(select(StrategyConfig.id).where(StrategyConfig.account_id.in_(account_ids))).all()
                )
                if strategy_ids:
                    db.execute(delete(Signal).where(Signal.strategy_id.in_(strategy_ids)))
                db.execute(delete(StrategyConfig).where(StrategyConfig.account_id.in_(account_ids)))
            db.execute(delete(Account).where(Account.user_id.in_(ids)))
            db.execute(delete(UserSession).where(UserSession.user_id.in_(ids)))
            db.execute(delete(User).where(User.id.in_(ids)))
        db.commit()
    finally:
        db.close()
    auth.reset_throttle()


def test_anonymous_requests_are_refused():
    with TestClient(app) as client:
        assert client.get("/api/status").status_code == 401
        assert client.get("/api/orders").status_code == 401
        assert client.get("/api/risk").status_code == 401
        assert client.post("/api/trading/start").status_code == 401
        assert client.get("/api/auth/me").status_code == 401
        assert client.post("/api/auth/logout").status_code == 200


def test_each_user_gets_their_own_account_and_logout_ends_the_session():
    try:
        with TestClient(app) as alice:
            created = alice.post("/api/auth/register", json={"username": "alice_t", "password": "alice-password-1"})
            assert created.status_code == 201
            cookie = created.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=lax" in cookie
            assert alice.get("/api/auth/me").json()["username"] == "alice_t"

            status = alice.get("/api/status").json()
            assert status["account_name"] == "alice_t 모의계좌"
            assert status["cash"] == 10_000_000
            assert alice.get("/api/orders").json() == []

        with auth_client() as tester:
            tester_status = tester.get("/api/status").json()
            assert tester_status["account_name"] != "alice_t 모의계좌"
            assert tester.get("/api/auth/me").json()["username"] == TESTER

        with TestClient(app) as alice_again:
            assert alice_again.post("/api/auth/login", json={"username": "alice_t", "password": "alice-password-1"}).status_code == 200
            assert alice_again.get("/api/status").json()["account_name"] == "alice_t 모의계좌"
            assert alice_again.post("/api/auth/logout").status_code == 200
            assert alice_again.get("/api/status").status_code == 401, "로그아웃하면 같은 쿠키로도 들어갈 수 없다"
    finally:
        _cleanup()


def test_bad_input_wrong_password_and_throttle():
    try:
        with TestClient(app) as client:
            assert client.post("/api/auth/register", json={"username": "bob_t", "password": "bob-password-1"}).status_code == 201
            client.post("/api/auth/logout")

            assert client.post("/api/auth/register", json={"username": "bob_t", "password": "another-pass-1"}).status_code == 409
            assert client.post("/api/auth/register", json={"username": "a b", "password": "long-enough-1"}).status_code == 422
            assert client.post("/api/auth/register", json={"username": "carol_t", "password": "short"}).status_code == 422

            wrong = client.post("/api/auth/login", json={"username": "bob_t", "password": "nope-nope-nope"})
            assert wrong.status_code == 401
            assert "맞지 않습니다" in wrong.json()["detail"]
            assert client.post("/api/auth/login", json={"username": "ghost_t", "password": "nope-nope-nope"}).status_code == 401

            for _ in range(4):
                client.post("/api/auth/login", json={"username": "bob_t", "password": "nope-nope-nope"})
            locked = client.post("/api/auth/login", json={"username": "bob_t", "password": "bob-password-1"})
            assert locked.status_code == 429, "5번 틀리면 맞는 비밀번호도 잠시 막힌다"
    finally:
        _cleanup()


def test_password_is_stored_as_hash_and_token_is_stored_as_digest():
    try:
        with TestClient(app) as client:
            token_response = client.post("/api/auth/register", json={"username": "carol_t", "password": "carol-password-1"})
            assert token_response.status_code == 201
            token = token_response.cookies.get(auth.SESSION_COOKIE)
            assert token

        db = SessionLocal()
        try:
            user = db.scalar(select(User).where(User.username == "carol_t"))
            assert user.password_hash.startswith("pbkdf2_sha256$") and "carol-password-1" not in user.password_hash
            session = db.scalar(select(UserSession).where(UserSession.user_id == user.id))
            assert session.token_hash != token and len(session.token_hash) == 64
        finally:
            db.close()
    finally:
        _cleanup()
