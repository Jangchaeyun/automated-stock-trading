"""운영 정리 작업: DB 자동 백업과 오래된 기록 삭제.

- 백업은 SQLite 온라인 백업으로 만든다. 서버가 돌고 있어도 일관된 복사본이 나오고, 만든 직후 무결성을 검사한다.
  파일 이름은 trading_YYYYMMDD_HHMMSS.db이고, 같은 모양의 파일만 보관 개수에 따라 지운다(다른 파일은 건드리지 않는다).
- 마지막 백업이 BACKUP_INTERVAL_HOURS보다 오래됐을 때만 새로 만든다. 서버를 자주 껐다 켜도 백업이 쏟아지지 않는다.
- 백업에는 암호화된 KIS 키와 알림 토큰이 들어 있다. 복원하려면 .env의 CREDENTIAL_KEY가 같아야 하므로 그 값은 따로 보관해야 한다.
- 지우는 것은 실행·오류 기록(app_logs)과 만료된 로그인 세션뿐이다. 주문·체결·승인 기록은 지우지 않는다.
- SQLite가 아니면(PostgreSQL 등) 자동 백업은 하지 않는다. 그때는 pg_dump 같은 DB 도구를 써야 한다."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import delete

from backend.database.session import SessionLocal, engine
from backend.models.tables import AppLog, UserSession
from backend.services.market_data import MarketError
from backend.services.trading_settings import log_event
from backend.utils.config import get_settings

logger = logging.getLogger(__name__)

BACKUP_PATTERN = re.compile(r"^trading_\d{8}_\d{6}\.db$")
CHECK_SECONDS = 3600
FAILURE_ALERT_SECONDS = 6 * 3600


@dataclass(frozen=True)
class BackupInfo:
    name: str
    size_bytes: int
    created_at: datetime


def database_file() -> Path | None:
    """백업할 SQLite 파일. SQLite가 아니면 None."""
    if engine.dialect.name != "sqlite" or not engine.url.database:
        return None
    return Path(engine.url.database)


def backups_supported() -> bool:
    return database_file() is not None


def list_backups(directory: Path | None = None) -> list[BackupInfo]:
    """새것부터 정렬한 백업 목록(이 기능이 만든 이름의 파일만)."""
    folder = directory or get_settings().backup_path
    if not folder.is_dir():
        return []
    found = []
    for path in folder.iterdir():
        if path.is_file() and BACKUP_PATTERN.match(path.name):
            info = path.stat()
            found.append(BackupInfo(path.name, info.st_size, datetime.fromtimestamp(info.st_mtime, tz=timezone.utc)))
    return sorted(found, key=lambda item: item.name, reverse=True)


def backup_due(directory: Path | None = None, interval_hours: int | None = None) -> bool:
    hours = interval_hours if interval_hours is not None else get_settings().backup_interval_hours
    latest = list_backups(directory)
    if not latest:
        return True
    return datetime.now(timezone.utc) - latest[0].created_at >= timedelta(hours=max(hours, 1))


def backup_database(directory: Path | None = None, keep: int | None = None) -> BackupInfo:
    """지금 DB의 복사본을 만든다. 무결성 검사에 실패하면 그 파일은 남기지 않고 MarketError를 낸다."""
    source = database_file()
    if source is None:
        raise MarketError("SQLite가 아닌 DB는 자동 백업하지 않습니다. DB 도구(pg_dump 등)로 백업해 주세요.", 409)
    settings = get_settings()
    folder = directory or settings.backup_path
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / f"trading_{datetime.now().strftime('%Y%m%d_%H%M%S')}.db"
    partial = final.with_name(final.name + ".partial")
    try:
        origin = sqlite3.connect(str(source))
        try:
            copy = sqlite3.connect(str(partial))
            try:
                origin.backup(copy)
            finally:
                copy.close()
        finally:
            origin.close()
        check = sqlite3.connect(str(partial))
        try:
            verdict = check.execute("PRAGMA integrity_check").fetchone()
        finally:
            check.close()
        if not verdict or verdict[0] != "ok":
            raise MarketError("백업 파일의 무결성 검사에 실패했습니다. 그 파일은 지웠습니다.", 500)
        os.replace(partial, final)
    except sqlite3.Error as error:
        raise MarketError(f"백업을 만들지 못했습니다. {type(error).__name__}", 500) from error
    finally:
        if partial.exists():
            partial.unlink(missing_ok=True)
    prune_backups(folder, keep if keep is not None else settings.backup_keep)
    info = final.stat()
    return BackupInfo(final.name, info.st_size, datetime.fromtimestamp(info.st_mtime, tz=timezone.utc))


def prune_backups(directory: Path, keep: int) -> list[str]:
    """보관 개수(최소 1개)를 넘는 오래된 백업을 지운다."""
    removed = []
    for old in list_backups(directory)[max(keep, 1):]:
        (directory / old.name).unlink(missing_ok=True)
        removed.append(old.name)
    return removed


def purge_old_records(days: int | None = None) -> tuple[int, int]:
    """보관 기간이 지난 실행·오류 기록과 만료된 로그인 세션을 지운다. (기록 수, 세션 수)"""
    keep_days = days if days is not None else get_settings().log_retention_days
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(keep_days, 1))
    db = SessionLocal()
    try:
        logs = db.execute(delete(AppLog).where(AppLog.created_at < cutoff)).rowcount or 0
        sessions = db.execute(delete(UserSession).where(UserSession.expires_at < datetime.now(timezone.utc))).rowcount or 0
        db.commit()
        return logs, sessions
    finally:
        db.close()


class Maintenance:
    """한 시간마다 깨어나, 백업이 밀렸으면 만들고 오래된 기록을 지운다."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._failure_alerted_at = 0.0

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not get_settings().maintenance_loop or self.running:
            return
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self.run_once)
            except Exception:
                logger.exception("운영 정리 작업 중 예상하지 못한 오류가 났습니다.")
            await asyncio.sleep(CHECK_SECONDS)

    def run_once(self) -> dict[str, object]:
        result: dict[str, object] = {"backup": None, "logs": 0, "sessions": 0, "error": None}
        if backups_supported() and backup_due():
            try:
                result["backup"] = backup_database().name
                self._failure_alerted_at = 0.0
            except Exception as error:
                message = error.message if isinstance(error, MarketError) else f"{type(error).__name__}"
                result["error"] = message
                logger.error("DB 자동 백업 실패: %s", message)
                self._alert_failure(message)
        logs, sessions = purge_old_records()
        result["logs"], result["sessions"] = logs, sessions
        if logs or sessions:
            logger.info("오래된 기록 %d건, 만료된 세션 %d건을 지웠습니다.", logs, sessions)
        return result

    def _alert_failure(self, message: str) -> None:
        """백업이 계속 실패해도 운영자에게는 6시간에 한 번만 알린다."""
        now = time.monotonic()
        if self._failure_alerted_at and now - self._failure_alerted_at < FAILURE_ALERT_SECONDS:
            return
        self._failure_alerted_at = now
        db = SessionLocal()
        try:
            log_event(db, "error", "maintenance", f"DB 자동 백업에 실패했습니다. {message}", notify="alert")
        finally:
            db.close()


maintenance = Maintenance()
