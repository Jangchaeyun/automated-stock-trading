"""계정별 분리: KIS 키는 암호화해 저장하고 화면에는 끝만 보여 준다, 설정·전략·기록·자동매매 대상은 계정마다 따로 간다,
예전 테이블을 계정 구조로 옮기는 마이그레이션은 기존 행을 첫 번째 계정에 붙인다."""

import sqlite3

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, select, update

from backend.database import session as db_session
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
from backend.services.auto_trader import AutoTrader, as_account
from backend.services.current_user import CURRENT_ACCOUNT_ID
from backend.utils.config import get_settings

USERS = ("carol_t", "dave_t")
SECRET = "SECRET-VALUE-xyz-9876"
APP_KEY = "PSkeyAbCdEf1234567890"


def _cleanup() -> None:
    db = SessionLocal()
    try:
        user_ids = [user.id for user in db.scalars(select(User).where(User.username.in_(USERS))).all()]
        if user_ids:
            account_ids = list(db.scalars(select(Account.id).where(Account.user_id.in_(user_ids))).all())
            if account_ids:
                strategy_ids = list(
                    db.scalars(select(StrategyConfig.id).where(StrategyConfig.account_id.in_(account_ids))).all()
                )
                if strategy_ids:
                    db.execute(delete(Signal).where(Signal.strategy_id.in_(strategy_ids)))
                db.execute(delete(KisCredential).where(KisCredential.account_id.in_(account_ids)))
                db.execute(delete(TradingSymbol).where(TradingSymbol.account_id.in_(account_ids)))
                db.execute(delete(TradingSetting).where(TradingSetting.account_id.in_(account_ids)))
                db.execute(delete(AppLog).where(AppLog.account_id.in_(account_ids)))
                db.execute(delete(StrategyConfig).where(StrategyConfig.account_id.in_(account_ids)))
                db.execute(delete(RiskLimit).where(RiskLimit.account_id.in_(account_ids)))
                db.execute(delete(Account).where(Account.id.in_(account_ids)))
            db.execute(delete(UserSession).where(UserSession.user_id.in_(user_ids)))
            db.execute(delete(User).where(User.id.in_(user_ids)))
        db.commit()
    finally:
        db.close()
    auth.reset_throttle()


def _register(username: str) -> TestClient:
    client = TestClient(app)
    created = client.post("/api/auth/register", json={"username": username, "password": f"{username}-pass-1"})
    assert created.status_code == 201, created.text
    return client


def _keys_body(**overrides) -> dict:
    body = {"app_key": APP_KEY, "app_secret": SECRET, "account_no": "50123456-01", "product_code": "01"}
    body.update(overrides)
    return body


def _account_id(name: str) -> int:
    db = SessionLocal()
    try:
        return db.scalars(select(Account.id).where(Account.name == name)).one()
    finally:
        db.close()


def test_kis_keys_are_encrypted_and_only_the_tail_is_shown():
    try:
        carol = _register("carol_t")
        assert carol.get("/api/status").json()["kis_paper_ready"] is False, "키를 넣기 전에는 주문·시세 키가 없다"

        saved = carol.put("/api/kis/credentials/paper", json=_keys_body())
        assert saved.status_code == 200, saved.text
        body = saved.json()
        assert body["configured"] is True and body["source"] == "account"
        assert body["key_hint"] == "****7890"
        assert body["account_hint"] == "****56"
        assert SECRET not in saved.text and APP_KEY not in saved.text, "응답에는 키 값이 나가지 않는다"

        listed = carol.get("/api/kis/credentials")
        assert listed.json()["encryption_ready"] is True
        assert listed.json()["paper"]["configured"] is True
        assert listed.json()["live"]["configured"] is False
        assert SECRET not in listed.text

        db = SessionLocal()
        try:
            row = db.scalars(
                select(KisCredential).where(KisCredential.account_id == _account_id("carol_t 모의계좌"))
            ).one()
            assert SECRET not in row.app_secret_enc and APP_KEY not in row.app_key_enc, "DB에는 암호문만 있다"
            fernet = Fernet(get_settings().credential_key.encode())
            assert fernet.decrypt(row.app_secret_enc.encode()).decode() == SECRET
            assert fernet.decrypt(row.account_no_enc.encode()).decode() == "50123456", "종합계좌 8자리만 저장하고 상품코드는 따로 둔다"
            assert row.product_code == "01"
        finally:
            db.close()

        assert carol.get("/api/status").json()["kis_paper_ready"] is True
        assert carol.delete("/api/kis/credentials/paper").json()["configured"] is False
        assert carol.get("/api/status").json()["kis_paper_ready"] is False

        assert carol.put("/api/kis/credentials/paper", json=_keys_body(app_key="  ")).status_code == 422
        assert carol.put("/api/kis/credentials/paper", json=_keys_body(account_no="12345")).status_code == 422
        assert carol.put("/api/kis/credentials/nope", json=_keys_body()).status_code == 422
    finally:
        _cleanup()


def test_settings_strategy_and_logs_belong_to_each_account():
    try:
        carol = _register("carol_t")
        dave = _register("dave_t")

        strategy = carol.get("/api/strategy").json()
        strategy["enabled"] = False
        assert carol.put("/api/strategy", json=strategy).status_code == 200
        assert carol.get("/api/strategy").json()["enabled"] is False
        assert dave.get("/api/strategy").json()["enabled"] is True, "다른 사용자의 전략 끄기가 옮겨 오지 않는다"

        assert carol.post("/api/trading/stop").status_code == 200
        carol_logs = carol.get("/api/trading/logs", params={"limit": 50}).json()
        assert any("자동매매" in row["message"] for row in carol_logs)
        assert dave.get("/api/trading/logs", params={"limit": 50}).json() == [], "다른 사용자 기록은 보이지 않는다"

        dave_settings = dave.get("/api/trading/settings", params={"target": "paper"}).json()
        assert dave_settings["window_start"] == "09:05"
    finally:
        _cleanup()


def test_auto_trader_only_picks_accounts_that_turned_auto_trading_on():
    try:
        carol = _register("carol_t")
        carol_id = _account_id("carol_t 모의계좌")
        db = SessionLocal()
        try:
            db.execute(update(Account).where(Account.id == carol_id).values(auto_trading_enabled=True))
            db.commit()
        finally:
            db.close()
        assert AutoTrader()._auto_account_ids() == [carol_id], "자동매매를 켠 계정만 반복 실행 대상이다"
        assert carol.get("/api/trading/status", params={"target": "paper"}).json()["enabled"] is True
        with as_account(carol_id):
            assert CURRENT_ACCOUNT_ID.get() == carol_id
        assert CURRENT_ACCOUNT_ID.get() is None
    finally:
        _cleanup()


def test_migration_moves_old_rows_to_the_first_account(tmp_path, monkeypatch):
    """예전 구조(계정 번호 없음)의 DB를 계정 구조로 바꾼다. 기존 행은 첫 번째 계정에 붙고, 신호의 전략 참조는 그대로 남는다."""
    legacy = tmp_path / "legacy.db"
    raw = sqlite3.connect(legacy)
    raw.executescript(
        """
        CREATE TABLE accounts (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE trading_settings (
            target TEXT PRIMARY KEY, max_holdings INTEGER, window_start TEXT, window_end TEXT,
            interval_seconds INTEGER, stop_policy TEXT, max_invest_amount INTEGER, updated_at TEXT);
        CREATE TABLE trading_symbols (
            id INTEGER PRIMARY KEY, target TEXT, symbol_code TEXT, enabled INTEGER,
            order_amount INTEGER, weight_percent NUMERIC, UNIQUE(target, symbol_code));
        CREATE TABLE strategy_configs (
            id INTEGER PRIMARY KEY, name TEXT UNIQUE, enabled INTEGER, params_json TEXT,
            created_at TEXT, updated_at TEXT);
        CREATE TABLE signals (
            id INTEGER PRIMARY KEY, strategy_id INTEGER REFERENCES strategy_configs(id));
        INSERT INTO accounts (id, name) VALUES (1, 'first'), (2, 'second');
        INSERT INTO trading_settings (target, max_holdings, window_start, window_end, interval_seconds, stop_policy, updated_at)
            VALUES ('paper', 5, '09:05', '15:15', 60, 'cancel_all', '2026-11-29 09:00:00');
        INSERT INTO trading_symbols (target, symbol_code, enabled) VALUES ('paper', '005930', 1);
        INSERT INTO strategy_configs (id, name, enabled, params_json, created_at, updated_at)
            VALUES (7, '골든크로스', 1, '{}', '2026-11-29 09:00:00', '2026-11-29 09:00:00');
        INSERT INTO signals (id, strategy_id) VALUES (1, 7);
        """
    )
    raw.commit()
    raw.close()

    def run_migration() -> None:
        engine = create_engine(f"sqlite:///{legacy.as_posix()}", connect_args={"check_same_thread": False})
        monkeypatch.setattr(db_session, "engine", engine)
        try:
            db_session._scope_to_accounts()
        finally:
            engine.dispose()

    run_migration()
    check = sqlite3.connect(legacy)
    try:
        assert check.execute("SELECT account_id, target FROM trading_settings").fetchall() == [(1, "paper")]
        assert check.execute("SELECT account_id, symbol_code FROM trading_symbols").fetchall() == [(1, "005930")]
        assert check.execute("SELECT id, account_id, name FROM strategy_configs").fetchall() == [(7, 1, "골든크로스")]
        assert check.execute("SELECT strategy_id FROM signals").fetchall() == [(7,)]
        assert check.execute("PRAGMA foreign_key_list(signals)").fetchone()[2] == "strategy_configs"
        assert check.execute("SELECT name FROM sqlite_master WHERE name LIKE '%legacy%'").fetchall() == []
    finally:
        check.close()

    run_migration()
    check = sqlite3.connect(legacy)
    try:
        assert check.execute("SELECT COUNT(*) FROM trading_settings").fetchone() == (1,), "두 번째 실행은 아무것도 바꾸지 않는다"
    finally:
        check.close()
