"""SQLite 연결, 스키마 생성, 모의계좌 1개 시드."""

from collections.abc import Generator

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from backend.models.tables import Account, Base
from backend.utils.config import get_settings

settings = get_settings()
engine = create_engine(
    settings.resolve_database_url(),
    connect_args={"check_same_thread": False},
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


ADDED_COLUMNS = {
    "orders": {
        "strategy_id": "INTEGER",
        "broker_org_no": "VARCHAR(16)",
        "limit_price": "INTEGER",
    },
    "accounts": {
        "user_id": "INTEGER",
    },
    "app_logs": {
        "account_id": "INTEGER",
    },
    "trading_settings": {
        "auto_pick": "BOOLEAN NOT NULL DEFAULT 0",
        "pick_count": "INTEGER NOT NULL DEFAULT 30",
        "balance_sized": "BOOLEAN NOT NULL DEFAULT 0",
    },
    "notification_settings": {
        "last_daily_summary_on": "VARCHAR(10) NOT NULL DEFAULT ''",
    },
    "users": {
        "must_change_password": "BOOLEAN NOT NULL DEFAULT 0",
    },
}

# 계정별로 나뉘는 테이블. account_id 열이 없는 예전 테이블은 한 번 다시 만들고, 기존 행은 첫 번째 계정에 붙인다.
ACCOUNT_SCOPED_TABLES = ("trading_settings", "trading_symbols", "strategy_configs")


def _ensure_added_columns() -> None:
    """이미 만들어진 테이블에 새 열만 더한다. 기존 데이터는 그대로 둔다."""
    with engine.begin() as connection:
        for table, columns in ADDED_COLUMNS.items():
            rows = connection.exec_driver_sql(f"PRAGMA table_info({table})").fetchall()
            if not rows:
                continue
            existing = {row[1] for row in rows}
            for name, kind in columns.items():
                if name not in existing:
                    connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")


def _scope_to_accounts() -> None:
    """예전 테이블을 계정별 구조로 바꾼다. 한 트랜잭션에서 돌고, 실패하면 아무것도 바꾸지 않는다.

    SQLite는 기본 키나 유니크 제약을 바꿀 수 없어서 테이블을 새로 만든다. 외래 키 검사와 이름 바꿈 시 참조 갱신은
    잠시 끈다. 끝나면 연결 설정을 원래대로 돌려놓는다."""
    from sqlalchemy.schema import CreateIndex, CreateTable

    raw = engine.raw_connection()
    cursor = raw.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=OFF")
        cursor.execute("PRAGMA legacy_alter_table=ON")
        cursor.execute("BEGIN")
        for name in ACCOUNT_SCOPED_TABLES:
            columns = [row[1] for row in cursor.execute(f"PRAGMA table_info({name})").fetchall()]
            if not columns or "account_id" in columns:
                continue
            table = Base.metadata.tables[name]
            legacy = f"{name}__legacy"
            cursor.execute(f"ALTER TABLE {name} RENAME TO {legacy}")
            cursor.execute(str(CreateTable(table).compile(engine)))
            for index in table.indexes:
                cursor.execute(str(CreateIndex(index).compile(engine)))
            first = cursor.execute("SELECT id FROM accounts ORDER BY id LIMIT 1").fetchone()
            shared = [column.name for column in table.columns if column.name != "account_id" and column.name in columns]
            if first is not None and shared:
                names = ", ".join(shared)
                cursor.execute(
                    f"INSERT INTO {name} ({names}, account_id) SELECT {names}, ? FROM {legacy}",
                    (first[0],),
                )
            cursor.execute(f"DROP TABLE {legacy}")
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        cursor.execute("PRAGMA legacy_alter_table=OFF")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
        raw.close()


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    Base.metadata.create_all(bind=engine)
    _ensure_added_columns()
    _scope_to_accounts()
    db = SessionLocal()
    try:
        existing = db.scalars(select(Account).limit(1)).first()
        if existing is None:
            db.add(
                Account(
                    name="모의계좌",
                    mode="paper",
                    cash=settings.paper_initial_cash,
                    max_invest_amount=settings.max_invest_amount,
                    auto_trading_enabled=False,
                    live_trading_enabled=False,
                    new_orders_allowed=True,
                )
            )
        from backend.services.current_user import CURRENT_ACCOUNT_ID
        from backend.services.paper_orders import ensure_risk_limit
        from backend.services.strategy import ensure_strategy
        from backend.services.trading_settings import ensure_settings

        db.commit()
        for account in db.scalars(select(Account)).all():
            token = CURRENT_ACCOUNT_ID.set(account.id)
            try:
                for target in ("paper", "live"):
                    ensure_strategy(db, target)
                    ensure_risk_limit(db, target, account=account)
                    ensure_settings(db, target)
            finally:
                CURRENT_ACCOUNT_ID.reset(token)
        for account in db.scalars(select(Account)).all():
            account.max_invest_amount = get_settings().max_invest_amount
        if get_settings().effective_trading_mode != "live":
            for account in db.scalars(select(Account)).all():
                account.live_trading_enabled = False
        db.commit()
    finally:
        db.close()
