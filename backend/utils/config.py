"""환경 변수. 모의투자는 늘 쓸 수 있고, 실전 계좌는 모드와 스위치가 모두 열릴 때만 함께 쓸 수 있다."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_VERSION = "0.1.0"
KIS_PAPER_BASE_URL = "https://openapivts.koreainvestment.com:29443"
KIS_LIVE_BASE_URL = "https://openapi.koreainvestment.com:9443"
ORDER_BROKERS = {"local", "kis"}


class Settings(BaseSettings):
    trading_mode: str = "paper"
    live_trading_enabled: bool = False
    order_broker: str = "local"
    paper_initial_cash: int = 10_000_000
    max_invest_amount: int = 10_000_000
    live_max_invest_amount: int = 1_000_000
    # 전일 대비 등락률이 이 값(절댓값, %) 이상이면 신규 매수를 막는다. 매도(손절 포함)는 막지 않는다.
    price_move_limit_percent: float = 15.0
    broker_provider: str = "kis"
    database_url: str = "sqlite:///./data/trading.db"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    # HTTPS 도메인에서 운영할 때는 true로 켠다. 켜면 세션 쿠키가 HTTPS 연결에서만 전송된다.
    session_cookie_secure: bool = False
    # API 문서(/docs, /openapi.json)를 여는지. 운영에서는 끈다.
    api_docs_enabled: bool = False
    # 사용자별 KIS 키를 DB에 암호화해 저장할 때 쓰는 Fernet 키. 비어 있으면 키를 저장할 수 없다.
    credential_key: str = ""
    kis_app_key: str = ""
    kis_app_secret: str = ""
    kis_account_no: str = ""
    kis_account_product_code: str = "01"
    kis_live_app_key: str = ""
    kis_live_app_secret: str = ""
    kis_live_account_no: str = ""
    kis_live_account_product_code: str = "01"
    kis_hts_id: str = ""
    kis_token_dir: str = "data"
    auto_trading_loop: bool = True
    # 운영 정리 작업(DB 백업, 오래된 기록 삭제). 테스트에서는 MAINTENANCE_LOOP=false로 끈다.
    maintenance_loop: bool = True
    backup_dir: str = "data/backups"
    # 백업 파일을 몇 개까지 남길지, 몇 시간마다 새로 만들지
    backup_keep: int = 14
    backup_interval_hours: int = 24
    # 이보다 오래된 실행·오류 기록과 만료된 로그인 세션을 지운다. 주문·체결 기록은 지우지 않는다.
    log_retention_days: int = 90

    # 손익에 반영할 예상 비용(%). 수수료는 사고팔 때 모두, 세금은 팔 때만 낸다. 세율은 바뀔 수 있어 설정으로 둔다.
    fee_rate_percent: float = 0.015
    sell_tax_rate_percent: float = 0.20

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def effective_trading_mode(self) -> str:
        if self.trading_mode.strip().lower() == "live" and self.live_trading_enabled:
            return "live"
        return "paper"

    @property
    def live_switch_on(self) -> bool:
        return self.effective_trading_mode == "live"

    @property
    def broker(self) -> str:
        value = self.order_broker.strip().lower()
        return value if value in ORDER_BROKERS else "local"

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]
        # Render가 넣어 주는 공개 URL. CORS_ORIGINS를 비워 둬도 같은 오리진·리다이렉트에 대비한다.
        render_url = os.environ.get("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
        if render_url and render_url not in origins:
            origins.append(render_url)
        return origins

    @property
    def token_dir(self) -> Path:
        path = Path(self.kis_token_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @property
    def backup_path(self) -> Path:
        path = Path(self.backup_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    def resolve_database_url(self) -> str:
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            return self.database_url
        raw = self.database_url[len(prefix) :]
        path = Path(raw)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return prefix + path.as_posix()


@lru_cache
def get_settings() -> Settings:
    return Settings()
