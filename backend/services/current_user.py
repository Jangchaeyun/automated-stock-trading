"""현재 요청을 보낸 사용자의 계정 번호. 로그인 확인 단계(require_user)가 요청마다 채운다.

요청 처리 중에만 값이 있고, 값이 없으면(자동매매 실행기 등 백그라운드) 기존처럼 첫 번째 계정을 쓴다.
자동매매 실행기는 계정마다 이 값을 직접 채워서 돌린다. ContextVar라서 요청끼리 값이 섞이지 않는다."""

from contextvars import ContextVar

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.models.tables import Account

CURRENT_ACCOUNT_ID: ContextVar[int | None] = ContextVar("current_account_id", default=None)


def current_account_id(db: Session) -> int | None:
    value = CURRENT_ACCOUNT_ID.get()
    if value is not None:
        return value
    return db.scalars(select(Account.id).order_by(Account.id)).first()
