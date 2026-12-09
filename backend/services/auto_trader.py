"""자동매매 반복 실행. 계정마다, 자동매매가 켜진 구분(모의투자·실전)만, 매매 가능 시간 안에서 설정한 간격마다 한 번씩 돈다.
실전은 그 계정의 오늘 실주문 승인과 실전 자동매매 확인이 모두 살아 있을 때만 돈다.

계정마다 KIS 키와 설정, 전략, 기록이 따로라서, 실행할 때 그 계정 번호를 ContextVar에 채워 넣고 돈다.
실행 상태(다음 실행 시각, 마지막 결과, 실행 중 여부)도 (계정 번호, 구분) 쌍으로 나눠 가진다.

실행은 스레드에서 따로 DB 세션을 열어 돌고, 결과와 오류는 그 계정의 app_logs에 남긴다. 서버를 다시 켜도 켜 둔 상태
(계정의 auto_trading_enabled)를 이어서 돈다. 테스트에서는 AUTO_TRADING_LOOP=false로 끈다."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select

from backend.database.session import SessionLocal
from backend.models.tables import Account
from backend.services import trading_settings
from backend.services.current_user import CURRENT_ACCOUNT_ID
from backend.services.market_data import MarketError
from backend.services.paper_orders import TARGET_LIVE, TARGET_PAPER
from backend.services.trading import LABELS, TradingCycle, auto_enabled, run_cycle
from backend.services.trading_settings import ensure_settings, log_event, window_state
from backend.utils.config import get_settings

logger = logging.getLogger(__name__)
TICK_SECONDS = 5
AUTO_TARGETS = (TARGET_PAPER, TARGET_LIVE)


@dataclass
class CycleRecord:
    started_at: datetime
    finished_at: datetime | None = None
    placed: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str | None = None
    source: str = "schedule"


@contextmanager
def as_account(account_id: int) -> Iterator[None]:
    """이 블록 안의 DB 조회와 KIS 호출이 이 계정을 기준으로 돌게 한다."""
    token = CURRENT_ACCOUNT_ID.set(account_id)
    try:
        yield
    finally:
        CURRENT_ACCOUNT_ID.reset(token)


def _key(target: str) -> tuple[int | None, str]:
    return (CURRENT_ACCOUNT_ID.get(), target)


class AutoTrader:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._last: dict[tuple[int | None, str], CycleRecord] = {}
        self._next: dict[tuple[int | None, str], datetime] = {}
        self._busy: set[tuple[int | None, str]] = set()

    @property
    def loop_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not get_settings().auto_trading_loop or self.loop_running:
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

    # 아래 조회·기록 함수는 현재 요청(또는 실행 중인 계정)의 구분 상태를 다룬다.
    def last(self, target: str) -> CycleRecord | None:
        return self._last.get(_key(target))

    def next_run(self, target: str) -> datetime | None:
        return self._next.get(_key(target))

    def busy(self, target: str) -> bool:
        return _key(target) in self._busy

    def record(self, target: str, cycle: TradingCycle, started_at: datetime, source: str, interval: int) -> None:
        self._last[_key(target)] = CycleRecord(
            started_at=started_at,
            finished_at=trading_settings.now_kst(),
            placed=[view.order.message for view in cycle.placed],
            notes=list(cycle.notes),
            source=source,
        )
        self._next[_key(target)] = trading_settings.now_kst() + timedelta(seconds=interval)

    def record_error(self, target: str, message: str, started_at: datetime, source: str, interval: int) -> None:
        self._last[_key(target)] = CycleRecord(
            started_at=started_at,
            finished_at=trading_settings.now_kst(),
            error=message,
            source=source,
        )
        self._next[_key(target)] = trading_settings.now_kst() + timedelta(seconds=interval)

    def forget(self, target: str) -> None:
        self._next.pop(_key(target), None)

    async def _run(self) -> None:
        while True:
            try:
                await asyncio.to_thread(self._maybe_daily_summary)
            except Exception:
                logger.exception("장 마감 전 성과 요약 알림 중 오류")
            for account_id in await asyncio.to_thread(self._auto_account_ids):
                for target in AUTO_TARGETS:
                    key = (account_id, target)
                    try:
                        if await asyncio.to_thread(self._due, account_id, target):
                            self._busy.add(key)
                            try:
                                await asyncio.to_thread(self._run_once, account_id, target)
                            finally:
                                self._busy.discard(key)
                    except Exception:
                        logger.exception("자동매매 반복 실행 중 예상하지 못한 오류 (계정 %s, %s)", account_id, target)
            await asyncio.sleep(TICK_SECONDS)

    def _maybe_daily_summary(self) -> None:
        from backend.services.daily_summary import send_due_daily_summaries

        sent = send_due_daily_summaries()
        if sent:
            logger.info("장 마감 전 오늘 성과 요약을 %d개 계정에 보냈습니다.", sent)
        from backend.services.analysis_report import generate_due_reports

        made = generate_due_reports()
        if made:
            logger.info("분석 리포트를 %d개 계정에 만들었습니다.", made)

    def _auto_account_ids(self) -> list[int]:
        """자동매매가 켜진 구분이 하나라도 있는 계정 번호."""
        db = SessionLocal()
        try:
            found: list[int] = []
            for account_id in db.scalars(select(Account.id).order_by(Account.id)).all():
                with as_account(account_id):
                    if any(auto_enabled(db, target) for target in AUTO_TARGETS):
                        found.append(account_id)
            db.commit()
            return found
        finally:
            db.close()

    def _due(self, account_id: int, target: str) -> bool:
        key = (account_id, target)
        with as_account(account_id):
            db = SessionLocal()
            try:
                if not auto_enabled(db, target):
                    self._next.pop(key, None)
                    return False
                setting = ensure_settings(db, target)
                db.commit()
                open_now, _note = window_state(setting, trading_settings.now_kst())
                if not open_now:
                    return False
                planned = self._next.get(key)
                return planned is None or trading_settings.now_kst() >= planned
            finally:
                db.close()

    def _run_once(self, account_id: int, target: str) -> None:
        with as_account(account_id):
            started = trading_settings.now_kst()
            db = SessionLocal()
            interval = 60
            try:
                interval = ensure_settings(db, target).interval_seconds
                cycle = run_cycle(db, target)
                self.record(target, cycle, started, "schedule", interval)
                label = LABELS[target]
                log_event(db, "info", "auto", f"{label} 자동 실행 완료. 새 주문 {len(cycle.placed)}건.", "\n".join(cycle.notes) or None)
            except MarketError as error:
                db.rollback()
                self.record_error(target, error.message, started, "schedule", interval)
                log_event(db, "error", "auto", f"{LABELS[target]} 자동 실행 실패. {error.message}")
            except Exception as error:
                db.rollback()
                self.record_error(target, f"예상하지 못한 오류: {type(error).__name__}", started, "schedule", interval)
                log_event(db, "error", "auto", f"{LABELS[target]} 자동 실행 중 예상하지 못한 오류가 났습니다. {type(error).__name__}: {error}")
                raise
            finally:
                db.close()


auto_trader = AutoTrader()
