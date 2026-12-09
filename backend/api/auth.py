"""회원가입, 로그인, 로그아웃, 내 정보. require_user는 나머지 API 모든 라우터에 붙는다.

로그인 확인이 통과하면 그 요청의 계정 번호를 CURRENT_ACCOUNT_ID에 넣어, 주문·잔고·설정이 그 사용자 계정으로만 가게 한다."""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import SessionLocal, get_db
from backend.services import account_lifecycle, auth
from backend.services.current_user import CURRENT_ACCOUNT_ID
from backend.services.market_data import MarketError
from backend.utils.config import get_settings

router = APIRouter(tags=["auth"])


class AuthBody(BaseModel):
    username: str
    password: str


class MeResponse(BaseModel):
    username: str
    account_id: int
    is_admin: bool = False
    must_change_password: bool = False


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class DeleteAccountBody(BaseModel):
    password: str


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _set_session(response: Response, token: str) -> None:
    response.set_cookie(
        auth.SESSION_COOKIE,
        token,
        max_age=int(timedelta(days=auth.SESSION_DAYS).total_seconds()),
        httponly=True,
        samesite="lax",
        secure=get_settings().session_cookie_secure,
        path="/",
    )


PASSWORD_CHANGE_PATHS = {
    "/api/auth/me",
    "/api/auth/logout",
    "/api/auth/change-password",
}


def _lookup(token: str | None) -> tuple[int, int, str, bool] | None:
    db = SessionLocal()
    try:
        user = auth.user_for_token(db, token)
        if user is None:
            return None
        account = auth.account_of(db, user)
        return user.id, account.id, user.username, bool(getattr(user, "must_change_password", False))
    finally:
        db.close()


async def require_user(request: Request) -> None:
    """로그인하지 않았거나 세션이 만료됐으면 401. 통과하면 이 요청의 계정을 정한다."""
    found = await run_in_threadpool(_lookup, request.cookies.get(auth.SESSION_COOKIE))
    if found is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    CURRENT_ACCOUNT_ID.set(found[1])
    if found[3] and request.url.path not in PASSWORD_CHANGE_PATHS:
        raise HTTPException(status_code=403, detail="임시 비밀번호를 새 비밀번호로 바꾼 뒤에 이용할 수 있습니다.")


def _me(db: Session, token: str) -> MeResponse:
    user = auth.user_for_token(db, token)
    account = auth.account_of(db, user)
    return MeResponse(
        username=user.username,
        account_id=account.id,
        is_admin=account_lifecycle.is_admin(db, user),
        must_change_password=bool(getattr(user, "must_change_password", False)),
    )


@router.post("/auth/register", response_model=MeResponse, status_code=201)
def post_register(body: AuthBody, response: Response, db: Session = Depends(get_db)) -> MeResponse:
    try:
        auth.register(db, body.username, body.password)
        token = auth.login(db, body.username, body.password)
    except MarketError as error:
        raise _http(error) from error
    _set_session(response, token)
    return _me(db, token)


@router.post("/auth/login", response_model=MeResponse)
def post_login(body: AuthBody, response: Response, db: Session = Depends(get_db)) -> MeResponse:
    try:
        token = auth.login(db, body.username, body.password)
    except MarketError as error:
        raise _http(error) from error
    _set_session(response, token)
    return _me(db, token)


@router.post("/auth/logout")
def post_logout(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, bool]:
    auth.logout(db, request.cookies.get(auth.SESSION_COOKIE))
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/me", response_model=MeResponse, dependencies=[Depends(require_user)])
def get_me(request: Request, db: Session = Depends(get_db)) -> MeResponse:
    return _me(db, request.cookies.get(auth.SESSION_COOKIE) or "")


def _current_user(request: Request, db: Session):
    user = auth.user_for_token(db, request.cookies.get(auth.SESSION_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    return user


@router.post("/auth/change-password", dependencies=[Depends(require_user)])
def post_change_password(body: ChangePasswordBody, request: Request, db: Session = Depends(get_db)) -> dict[str, bool]:
    user = _current_user(request, db)
    try:
        auth.change_password(db, user, body.current_password, body.new_password, request.cookies.get(auth.SESSION_COOKIE))
    except MarketError as error:
        raise _http(error) from error
    return {"ok": True}


@router.post("/auth/delete-account", dependencies=[Depends(require_user)])
def post_delete_account(
    body: DeleteAccountBody, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, bool]:
    user = _current_user(request, db)
    try:
        account_lifecycle.delete_account(db, user, body.password)
    except MarketError as error:
        raise _http(error) from error
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    return {"ok": True}
