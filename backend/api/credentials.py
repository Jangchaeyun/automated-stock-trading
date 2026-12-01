"""계정별 KIS 키 입력·확인·삭제. 키 값은 저장할 때만 받고, 응답에는 끝 몇 자리만 보낸다."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import Account
from backend.services import kis_keys
from backend.services.current_user import current_account_id
from backend.services.market_data import MarketError

router = APIRouter(tags=["kis-keys"])


class KisKeyBody(BaseModel):
    app_key: str = Field(min_length=1, max_length=200)
    app_secret: str = Field(min_length=1, max_length=400)
    account_no: str = Field(min_length=8, max_length=20)
    product_code: str = Field(default="01", max_length=4)


class KisKeyStatus(BaseModel):
    mode: str
    configured: bool
    source: str | None
    key_hint: str | None
    account_hint: str | None
    product_code: str | None


class KisKeysResponse(BaseModel):
    encryption_ready: bool
    paper: KisKeyStatus
    live: KisKeyStatus


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _account(db: Session) -> Account:
    account_id = current_account_id(db)
    account = db.get(Account, account_id) if account_id is not None else None
    if account is None:
        raise HTTPException(status_code=503, detail="계좌가 초기화되지 않았습니다.")
    return account


def _status(db: Session, account: Account, mode: str) -> KisKeyStatus:
    return KisKeyStatus(**kis_keys.masked(db, account, mode))


@router.get("/kis/credentials", response_model=KisKeysResponse)
def get_kis_keys(db: Session = Depends(get_db)) -> KisKeysResponse:
    account = _account(db)
    return KisKeysResponse(
        encryption_ready=kis_keys.encryption_ready(),
        paper=_status(db, account, "paper"),
        live=_status(db, account, "live"),
    )


@router.put("/kis/credentials/{mode}", response_model=KisKeyStatus)
def put_kis_keys(mode: str, body: KisKeyBody, db: Session = Depends(get_db)) -> KisKeyStatus:
    account = _account(db)
    try:
        kis_keys.store(
            db,
            account,
            mode,
            app_key=body.app_key,
            app_secret=body.app_secret,
            account_no=body.account_no,
            product_code=body.product_code,
        )
    except MarketError as error:
        raise _http(error) from error
    return _status(db, account, mode)


@router.delete("/kis/credentials/{mode}", response_model=KisKeyStatus)
def delete_kis_keys(mode: str, db: Session = Depends(get_db)) -> KisKeyStatus:
    account = _account(db)
    try:
        kis_keys.remove(db, account, mode)
    except MarketError as error:
        raise _http(error) from error
    return _status(db, account, mode)
