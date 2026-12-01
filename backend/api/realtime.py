"""실시간 체결가를 서버 전송 이벤트(SSE)로 내보낸다."""

from dataclasses import asdict

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from backend.services.market_data import MarketError
from backend.services.realtime import hub, stream_events

router = APIRouter(prefix="/realtime", tags=["realtime"])


@router.get("/status")
def get_status() -> dict:
    return asdict(hub.status())


@router.get("/stream")
async def get_stream(request: Request, codes: str = Query(min_length=1, max_length=200)) -> StreamingResponse:
    items = [code for code in codes.split(",") if code.strip()]
    try:
        events = stream_events(items, request.is_disconnected)
        first = await events.__anext__()
    except MarketError as error:
        raise HTTPException(status_code=error.status_code, detail=error.message) from error

    async def body():
        yield first
        async for chunk in events:
            yield chunk

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
