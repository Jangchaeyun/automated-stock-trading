"""자동매매에 쓰는 SQLAlchemy 테이블.

설계 메모
- 금액·가격·수량은 원/주 단위 정수(또는 Decimal 수량)로 맞춰 부동 오차를 피한다.
- 모의(paper)와 실전(live) 설정은 TradingSetting.target 으로 나눈다.
- 실전 승인·자동매매·무인 상태는 Approval 행의 최신 approved 값으로 읽는다.
- 계정당 데이터 격리: StrategyConfig·RiskLimit·Order 등에 account_id 가 있다.
"""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Symbol(Base):
    __tablename__ = "symbols"

    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    market: Mapped[str] = mapped_column(String(20), default="KRX")
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Candle(Base):
    __tablename__ = "candles"
    __table_args__ = (UniqueConstraint("symbol_code", "timeframe", "timestamp", name="uq_candle_bar"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol_code: Mapped[str] = mapped_column(ForeignKey("symbols.code"), index=True)
    timeframe: Mapped[str] = mapped_column(String(8))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    open: Mapped[int] = mapped_column(Integer)
    high: Mapped[int] = mapped_column(Integer)
    low: Mapped[int] = mapped_column(Integer)
    close: Mapped[int] = mapped_column(Integer)
    volume: Mapped[int] = mapped_column(Integer)


class StrategyConfig(Base):
    """계정마다 자기 전략 설정을 가진다."""

    __tablename__ = "strategy_configs"
    __table_args__ = (UniqueConstraint("account_id", "name", name="uq_strategy_account_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    enabled: Mapped[bool] = mapped_column(default=False)
    params_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    symbol_code: Mapped[str] = mapped_column(ForeignKey("symbols.code"), index=True)
    strategy_id: Mapped[int] = mapped_column(ForeignKey("strategy_configs.id"))
    side: Mapped[str] = mapped_column(String(8))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    price: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class User(Base):
    """로그인하는 사용자. 비밀번호는 해시(pbkdf2_sha256$...)로만 저장한다."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))
    is_active: Mapped[bool] = mapped_column(default=True)
    must_change_password: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class UserSession(Base):
    """로그인 세션. 쿠키에는 임의 토큰을 주고, DB에는 토큰의 SHA-256 해시만 둔다."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Account(Base):
    """로그인 사용자(=매매 계정). 모의 현금·자동매매 ON·실주문·신규주문 허용 플래그를 가진다."""

    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, unique=True)
    name: Mapped[str] = mapped_column(String(80))
    mode: Mapped[str] = mapped_column(String(16), default="paper")
    cash: Mapped[int] = mapped_column(Integer)
    max_invest_amount: Mapped[int] = mapped_column(Integer)
    auto_trading_enabled: Mapped[bool] = mapped_column(default=False)
    live_trading_enabled: Mapped[bool] = mapped_column(default=False)
    new_orders_allowed: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (UniqueConstraint("account_id", "symbol_code", name="uq_position_symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    symbol_code: Mapped[str] = mapped_column(ForeignKey("symbols.code"))
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    avg_price: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Order(Base):
    """주문 1건. target(paper/live)·경로·상태·idempotency로 중복·복구를 추적한다."""

    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    symbol_code: Mapped[str] = mapped_column(ForeignKey("symbols.code"), index=True)
    side: Mapped[str] = mapped_column(String(8))
    order_type: Mapped[str] = mapped_column(String(16), default="limit")
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    idempotency_key: Mapped[str] = mapped_column(String(80), unique=True)
    broker_order_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    broker_org_no: Mapped[str | None] = mapped_column(String(16), nullable=True)
    limit_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    mode: Mapped[str] = mapped_column(String(16), default="paper")
    strategy_id: Mapped[int | None] = mapped_column(ForeignKey("strategy_configs.id"), nullable=True)
    message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Fill(Base):
    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id"), index=True)
    price: Mapped[int] = mapped_column(Integer)
    quantity: Mapped[int] = mapped_column(Integer)
    filled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RiskLimit(Base):
    __tablename__ = "risk_limits"
    __table_args__ = (UniqueConstraint("account_id", "symbol_code", name="uq_risk_symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    symbol_code: Mapped[str] = mapped_column(String(12), default="")
    order_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_quantity: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_weight_percent: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    stop_loss_percent: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    take_profit_percent: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    max_daily_buys: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Approval(Base):
    """실전 승인·자동매매·무인 등 액션 로그. 같은 action의 최신 행이 현재 상태다."""

    __tablename__ = "approvals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    action: Mapped[str] = mapped_column(String(40))
    approved: Mapped[bool] = mapped_column(default=False)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StockMaster(Base):
    """KIS 종목 마스터 파일(kospi_code.mst, kosdaq_code.mst)에서 읽은 종목. 하루 한 번 새로 받는다."""

    __tablename__ = "stock_master"

    code: Mapped[str] = mapped_column(String(12), primary_key=True)
    standard_code: Mapped[str] = mapped_column(String(12), default="")
    name: Mapped[str] = mapped_column(String(100), index=True)
    market: Mapped[str] = mapped_column(String(10), index=True)
    group_code: Mapped[str] = mapped_column(String(4), default="")
    base_price: Mapped[int] = mapped_column(Integer, default=0)
    halted: Mapped[bool] = mapped_column(default=False)
    liquidation: Mapped[bool] = mapped_column(default=False)
    administrative: Mapped[bool] = mapped_column(default=False)
    warning_code: Mapped[str] = mapped_column(String(4), default="")
    previous_volume: Mapped[int] = mapped_column(Integer, default=0)
    listed_on: Mapped[str] = mapped_column(String(8), default="")
    market_cap: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TradingSetting(Base):
    """계좌(paper·live)별 자동매매 설정. 주문 한도(1회 금액·손절·익절·하루 매수)는 risk_limits에 있다."""

    __tablename__ = "trading_settings"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    target: Mapped[str] = mapped_column(String(8), primary_key=True)
    max_holdings: Mapped[int] = mapped_column(Integer, default=5)
    window_start: Mapped[str] = mapped_column(String(5), default="09:05")
    window_end: Mapped[str] = mapped_column(String(5), default="15:15")
    interval_seconds: Mapped[int] = mapped_column(Integer, default=60)
    stop_policy: Mapped[str] = mapped_column(String(16), default="cancel_all")
    max_invest_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 사용자가 고른 종목 말고도, 시가총액 상위 후보 중 매수 신호가 뜬 종목을 앱이 골라 준다.
    auto_pick: Mapped[bool] = mapped_column(default=False, server_default="0")
    pick_count: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    # 켜면 주문 가능 현금과 남은 투자 한도에 맞춰 종목당 금액을 나눈다(한 번 살 때 쓸 돈은 상한으로 유지).
    balance_sized: Mapped[bool] = mapped_column(default=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class TradingSymbol(Base):
    """자동매매 종목별 설정. 행이 없으면 등록된 종목 전체를 계좌 기본 금액으로 돈다."""

    __tablename__ = "trading_symbols"
    __table_args__ = (UniqueConstraint("account_id", "target", "symbol_code", name="uq_trading_symbol"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    target: Mapped[str] = mapped_column(String(8))
    symbol_code: Mapped[str] = mapped_column(ForeignKey("symbols.code"))
    enabled: Mapped[bool] = mapped_column(default=True)
    order_amount: Mapped[int | None] = mapped_column(Integer, nullable=True)
    weight_percent: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)


class AppLog(Base):
    __tablename__ = "app_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 계정 번호가 없는 기록(예전 기록, 백그라운드 시작 실패 등)은 NULL이다.
    account_id: Mapped[int | None] = mapped_column(ForeignKey("accounts.id"), nullable=True, index=True)
    level: Mapped[str] = mapped_column(String(16), index=True)
    category: Mapped[str] = mapped_column(String(40), index=True)
    message: Mapped[str] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

class KisCredential(Base):
    """계정별 KIS 키. 앱 키·시크릿·계좌번호는 CREDENTIAL_KEY로 암호화해 저장하고, 화면에는 끝 몇 자리만 보낸다."""

    __tablename__ = "kis_credentials"
    __table_args__ = (UniqueConstraint("account_id", "mode", name="uq_kis_credential_account_mode"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    mode: Mapped[str] = mapped_column(String(8))
    app_key_enc: Mapped[str] = mapped_column(Text)
    app_secret_enc: Mapped[str] = mapped_column(Text)
    account_no_enc: Mapped[str] = mapped_column(Text)
    product_code: Mapped[str] = mapped_column(String(4), default="01")
    key_hint: Mapped[str] = mapped_column(String(16))
    account_hint: Mapped[str] = mapped_column(String(16), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

class NotificationSetting(Base):
    """계정별 알림 설정. 텔레그램 봇 토큰과 채팅 ID는 CREDENTIAL_KEY로 암호화해 저장하고, 화면에는 끝 몇 자리만 보낸다."""

    __tablename__ = "notification_settings"

    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(default=True)
    bot_token_enc: Mapped[str] = mapped_column(Text)
    chat_id_enc: Mapped[str] = mapped_column(Text)
    token_hint: Mapped[str] = mapped_column(String(16))
    chat_hint: Mapped[str] = mapped_column(String(16))
    notify_orders: Mapped[bool] = mapped_column(default=True)
    # 화면에서는 「장 마감 전 오늘 성과 요약·분석 리포트」로 쓴다.
    notify_alerts: Mapped[bool] = mapped_column(default=True)
    last_daily_summary_on: Mapped[str] = mapped_column(String(10), default="")
    last_status: Mapped[str] = mapped_column(String(200), default="")
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class AnalysisReport(Base):
    """계정·계좌·기간마다 저장하는 분석 리포트. 체결을 읽고 주문은 내지 않는다."""

    __tablename__ = "analysis_reports"
    __table_args__ = (
        UniqueConstraint("account_id", "target", "period", "report_on", name="uq_analysis_report"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id"), index=True)
    target: Mapped[str] = mapped_column(String(8))
    period: Mapped[str] = mapped_column(String(8))
    report_on: Mapped[str] = mapped_column(String(10))
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text)
    realized_pnl: Mapped[int] = mapped_column(Integer, default=0)
    unrealized_pnl: Mapped[int] = mapped_column(Integer, default=0)
    buy_count: Mapped[int] = mapped_column(Integer, default=0)
    sell_count: Mapped[int] = mapped_column(Integer, default=0)
    signal_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
