"""FastAPI 애플리케이션 진입점.

수명 주기:
  1) DB 초기화
  2) 재시작 복구(전송 중 주문 → 결과 확인 필요, 신규 주문 중지)
  3) 자동매매 루프·유지보수 루프 시작
  종료 시 루프·실시간 허브를 정리한다.

라우터는 `backend.api`에만 두고, 도메인은 `backend.services`에 둔다.
`frontend/dist`가 있으면(PaaS 단일 컨테이너) UI도 같은 프로세스가 서빙한다.
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.api.account import router as account_router
from backend.api.admin import router as admin_router
from backend.api.credentials import router as credentials_router
from backend.api.auth import require_user
from backend.api.auth import router as auth_router
from backend.api.backtest import router as backtest_router
from backend.api.indicators import router as indicator_router
from backend.api.kis import router as kis_router
from backend.api.orders import router as order_router
from backend.api.performance import router as performance_router
from backend.api.market import router as market_router
from backend.api.notifications import router as notifications_router
from backend.api.realtime import router as realtime_router
from backend.api.reports import router as reports_router
from backend.api.status import public_router as public_status_router
from backend.api.status import router as status_router
from backend.api.stocks import router as stocks_router
from backend.api.strategy import router as strategy_router
from backend.api.trading import router as trading_router
from backend.database.session import init_db
from backend.services.auto_trader import auto_trader
from backend.services.maintenance import maintenance
from backend.services.realtime import hub as realtime_hub
from backend.services.recovery import recover_after_restart
from backend.utils.config import APP_VERSION, get_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """기동·종료 훅. 복구 실패해도 서버는 기동한다(원인은 로그)."""
    init_db()
    settings = get_settings()
    logger.info(
        "데이터베이스 준비 완료. 매매 모드=%s 실주문 스위치=%s 주문 브로커=%s",
        settings.effective_trading_mode,
        settings.effective_trading_mode == "live",
        settings.broker,
    )
    try:
        report = recover_after_restart()
        if report.interrupted_orders:
            logger.warning("보내던 중 멈춘 주문 %d건을 '결과 확인 필요'로 바꾸고 새 주문을 중지했습니다.", len(report.interrupted_orders))
    except Exception:
        logger.exception("재시작 복구 중 오류가 났습니다.")
    auto_trader.start()
    maintenance.start()
    yield
    await maintenance.stop()
    await auto_trader.stop()
    await realtime_hub.stop()


def create_app() -> FastAPI:
    """앱 인스턴스 생성. CORS·라우터·인증 의존성을 여기서 묶는다."""
    settings = get_settings()
    docs_on = settings.api_docs_enabled
    app = FastAPI(
        title="국내 주식 자동매매",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if docs_on else None,
        redoc_url=None,
        openapi_url="/openapi.json" if docs_on else None,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 인증 라우터와 상태 확인(health)만 로그인 없이 열고, 나머지는 모두 로그인해야 한다.
    protected = [Depends(require_user)]
    app.include_router(public_status_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(status_router, prefix="/api", dependencies=protected)
    app.include_router(market_router, prefix="/api", dependencies=protected)
    app.include_router(indicator_router, prefix="/api", dependencies=protected)
    app.include_router(strategy_router, prefix="/api", dependencies=protected)
    app.include_router(backtest_router, prefix="/api", dependencies=protected)
    app.include_router(order_router, prefix="/api", dependencies=protected)
    app.include_router(performance_router, prefix="/api", dependencies=protected)
    app.include_router(reports_router, prefix="/api", dependencies=protected)
    app.include_router(trading_router, prefix="/api", dependencies=protected)
    app.include_router(kis_router, prefix="/api", dependencies=protected)
    app.include_router(credentials_router, prefix="/api", dependencies=protected)
    app.include_router(notifications_router, prefix="/api", dependencies=protected)
    app.include_router(admin_router, prefix="/api", dependencies=protected)
    app.include_router(account_router, prefix="/api", dependencies=protected)
    app.include_router(stocks_router, prefix="/api", dependencies=protected)
    app.include_router(realtime_router, prefix="/api", dependencies=protected)
    _mount_frontend(app)
    return app


def _mount_frontend(app: FastAPI) -> None:
    """Vite 빌드 산출물이 있으면 같은 오리진에서 SPA를 제공한다(Render 등 단일 서비스용)."""
    from backend.utils.config import PROJECT_ROOT

    dist = PROJECT_ROOT / "frontend" / "dist"
    if not dist.is_dir() or not (dist / "index.html").is_file():
        return
    assets = dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="frontend-assets")

    @app.get("/")
    def spa_index() -> FileResponse:
        return FileResponse(dist / "index.html")

    @app.get("/{full_path:path}")
    def spa_fallback(full_path: str) -> FileResponse:
        # /api 는 위에서 이미 라우팅된다. 그 외는 정적 파일 또는 index.html.
        if full_path.startswith("api/") or full_path in {"docs", "openapi.json", "redoc"}:
            raise HTTPException(status_code=404)
        candidate = dist / full_path
        if full_path and candidate.is_file() and dist in candidate.resolve().parents:
            return FileResponse(candidate)
        return FileResponse(dist / "index.html")


app = create_app()
