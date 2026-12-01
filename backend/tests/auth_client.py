"""로그인된 테스트 클라이언트. 세션 시작 때(conftest) 'tester'를 먼저 가입시키면, 원래 있던 모의계좌가 tester의 계좌가 된다.
기존 테스트는 '첫 번째 계좌'를 직접 보므로 이 계좌가 그대로 쓰인다."""

from contextlib import contextmanager

from fastapi.testclient import TestClient

from backend.main import app

TESTER = "tester"
TESTER_PASSWORD = "tester-password-1234"


def login_tester(client: TestClient) -> None:
    response = client.post("/api/auth/login", json={"username": TESTER, "password": TESTER_PASSWORD})
    if response.status_code == 200:
        return
    created = client.post("/api/auth/register", json={"username": TESTER, "password": TESTER_PASSWORD})
    assert created.status_code == 201, created.text


@contextmanager
def auth_client():
    with TestClient(app) as client:
        login_tester(client)
        yield client
