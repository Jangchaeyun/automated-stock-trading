"""테스트는 별도 SQLite 파일을 쓰고, 모의투자 스위치를 고정한다. KIS 키는 비워 실제 증권사로 나가지 않게 한다."""

import os
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TEST_DB = ROOT / "data" / "pytest_step1.db"
if TEST_DB.exists():
    TEST_DB.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["TRADING_MODE"] = "paper"
os.environ["LIVE_TRADING_ENABLED"] = "false"
os.environ["ORDER_BROKER"] = "local"
os.environ["PAPER_INITIAL_CASH"] = "10000000"
os.environ["AUTO_TRADING_LOOP"] = "false"
os.environ["MAINTENANCE_LOOP"] = "false"
os.environ["FEE_RATE_PERCENT"] = "0.015"
os.environ["SELL_TAX_RATE_PERCENT"] = "0.20"
os.environ["MAX_INVEST_AMOUNT"] = "10000000"
for name in (
    "KIS_APP_KEY",
    "KIS_APP_SECRET",
    "KIS_ACCOUNT_NO",
    "KIS_LIVE_APP_KEY",
    "KIS_LIVE_APP_SECRET",
    "KIS_LIVE_ACCOUNT_NO",
):
    os.environ[name] = ""
os.environ["KIS_TOKEN_DIR"] = (ROOT / "data" / "pytest_tokens").as_posix()
# 테스트 전용 암호화 키. 개발자 .env의 키와 섞이지 않게 실행할 때마다 새로 만든다.
from cryptography.fernet import Fernet  # noqa: E402

os.environ["CREDENTIAL_KEY"] = Fernet.generate_key().decode()


@pytest.fixture(autouse=True)
def market_hours(monkeypatch):
    """자동매매의 매매 가능 시간 확인은 수요일 10:00(KST)으로 고정한다. 주문 기록의 날짜 계산은 실제 시각을 쓴다."""
    from backend.services import trading_settings
    from backend.services.market_data import KST

    monkeypatch.setattr(trading_settings, "now_kst", lambda: datetime(2026, 11, 25, 10, 0, tzinfo=KST))

@pytest.fixture(scope="session", autouse=True)
def tester_account():
    """가장 먼저 테스트 사용자를 가입시켜 원래 모의계좌를 가져가게 한다(auth_client 설명 참고)."""
    from backend.tests.auth_client import auth_client

    with auth_client():
        yield
