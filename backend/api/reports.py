"""저장된 분석 리포트 조회와 즉시 생성. 주문은 내지 않는다."""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from backend.database.session import get_db
from backend.models.tables import AnalysisReport
from backend.services import analysis_report
from backend.services.analysis_report import PERIOD_DAILY, list_reports, normalize_period, save_report
from backend.services.market_data import MarketError
from backend.services.paper_orders import normalize_target

router = APIRouter(tags=["reports"])


class ReportResponse(BaseModel):
    id: int
    target: str
    period: str
    report_on: str
    title: str
    body: str
    realized_pnl: int
    unrealized_pnl: int
    buy_count: int
    sell_count: int
    signal_count: int
    created_at: datetime
    updated_at: datetime


class ReportWriteResponse(ReportResponse):
    created: bool


class ReportBody(BaseModel):
    target: str = "paper"
    period: str = PERIOD_DAILY


def _http(error: MarketError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.message)


def _response(row: AnalysisReport) -> ReportResponse:
    return ReportResponse(
        id=row.id,
        target=row.target,
        period=row.period,
        report_on=row.report_on,
        title=row.title,
        body=row.body,
        realized_pnl=row.realized_pnl,
        unrealized_pnl=row.unrealized_pnl,
        buy_count=row.buy_count,
        sell_count=row.sell_count,
        signal_count=row.signal_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/reports", response_model=list[ReportResponse])
def get_reports(
    target: str = "paper",
    limit: int = Query(default=30),
    db: Session = Depends(get_db),
) -> list[ReportResponse]:
    try:
        rows = list_reports(db, normalize_target(target), limit)
    except MarketError as error:
        raise _http(error) from error
    return [_response(row) for row in rows]


@router.post("/reports", response_model=ReportWriteResponse)
def post_report(body: ReportBody, db: Session = Depends(get_db)) -> ReportWriteResponse:
    """오늘(한국 날짜) 기준으로 리포트를 만들거나, 이미 있으면 다시 계산한다."""
    try:
        target = normalize_target(body.target)
        period = normalize_period(body.period)
        # analysis_report.now_kst 를 써야 테스트·스케줄이 같은 시계를 패치할 수 있다.
        row, created = save_report(db, target, period, analysis_report.now_kst().date(), refresh=True)
    except MarketError as error:
        raise _http(error) from error
    payload = _response(row)
    return ReportWriteResponse(**payload.model_dump(), created=created)
