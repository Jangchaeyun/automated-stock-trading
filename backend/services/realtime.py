"""KIS 웹소켓 실시간 체결가(H0STCNT0)를 받아 화면에 나눠 준다.

공식 open-trading-api(kis_auth.py, domestic_stock_functions_ws.py, kis_devlp.yaml)로 확인한 내용:
- 주소: 실전 ws://ops.koreainvestment.com:21000, 모의 ws://ops.koreainvestment.com:31000, 경로 /tryitout
- 접속키: POST /oauth2/Approval (KisClient.approval_key)
- 구독: {"header": {approval_key, custtype "P", tr_type "1" 등록 / "2" 해제, content-type "utf-8"},
         "body": {"input": {"tr_id": "H0STCNT0", "tr_key": 종목코드}}}
- 체결 데이터: "0|H0STCNT0|건수|값^값^..." 한 건이 46개 열, 암호화하지 않는다
- 시스템 메시지는 JSON이고 PINGPONG이 오면 pong으로 답한다
- 한 연결에서 구독은 최대 40개

브라우저 쪽은 이 서버가 연결 하나만 열고, 보고 있는 종목만 구독한다.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import datetime

from backend.services.market_data import KST, MarketError, normalize_code

logger = logging.getLogger(__name__)

WS_URLS = {"live": "ws://ops.koreainvestment.com:21000", "paper": "ws://ops.koreainvestment.com:31000"}
WS_PATH = "/tryitout"
TICK_TR = "H0STCNT0"
TICK_COLUMNS = [
    "MKSC_SHRN_ISCD", "STCK_CNTG_HOUR", "STCK_PRPR", "PRDY_VRSS_SIGN",
    "PRDY_VRSS", "PRDY_CTRT", "WGHN_AVRG_STCK_PRC", "STCK_OPRC",
    "STCK_HGPR", "STCK_LWPR", "ASKP1", "BIDP1", "CNTG_VOL", "ACML_VOL",
    "ACML_TR_PBMN", "SELN_CNTG_CSNU", "SHNU_CNTG_CSNU", "NTBY_CNTG_CSNU",
    "CTTR", "SELN_CNTG_SMTN", "SHNU_CNTG_SMTN", "CCLD_DVSN", "SHNU_RATE",
    "PRDY_VOL_VRSS_ACML_VOL_RATE", "OPRC_HOUR", "OPRC_VRSS_PRPR_SIGN",
    "OPRC_VRSS_PRPR", "HGPR_HOUR", "HGPR_VRSS_PRPR_SIGN", "HGPR_VRSS_PRPR",
    "LWPR_HOUR", "LWPR_VRSS_PRPR_SIGN", "LWPR_VRSS_PRPR", "BSOP_DATE",
    "NEW_MKOP_CLS_CODE", "TRHT_YN", "ASKP_RSQN1", "BIDP_RSQN1",
    "TOTAL_ASKP_RSQN", "TOTAL_BIDP_RSQN", "VOL_TNRT",
    "PRDY_SMNS_HOUR_ACML_VOL", "PRDY_SMNS_HOUR_ACML_VOL_RATE",
    "HOUR_CLS_CODE", "MRKT_TRTM_CLS_CODE", "VI_STND_PRC", "MARKET_CLS_CODE",
]
MAX_CODES = 20
QUEUE_SIZE = 200
IDLE_SECONDS = 30.0
RETRY_SECONDS = (1, 2, 5, 10, 30)


@dataclass(frozen=True)
class Tick:
    code: str
    day: str
    time: str
    price: int
    change: int
    change_rate: float
    open: int
    high: int
    low: int
    volume: int
    acc_volume: int
    acc_amount: int
    halted: bool
    received_at: str


@dataclass(frozen=True)
class RealtimeStatus:
    state: str
    mode: str
    message: str
    codes: list[str]
    listeners: int
    ticks: int
    last_tick_at: str | None
    changed_at: str


def parse_ticks(raw: str) -> list[Tick]:
    parts = raw.split("|", 3)
    if len(parts) < 4 or parts[1] != TICK_TR:
        return []
    if parts[0] != "0":
        return []
    try:
        count = int(parts[2])
    except ValueError:
        return []
    values = parts[3].split("^")
    width = len(TICK_COLUMNS)
    now = datetime.now(KST).isoformat()
    ticks: list[Tick] = []
    for index in range(count):
        chunk = values[index * width : (index + 1) * width]
        if len(chunk) < width:
            break
        row = dict(zip(TICK_COLUMNS, chunk))
        try:
            ticks.append(
                Tick(
                    code=row["MKSC_SHRN_ISCD"].strip(),
                    day=row["BSOP_DATE"].strip(),
                    time=row["STCK_CNTG_HOUR"].strip(),
                    price=int(row["STCK_PRPR"]),
                    change=int(row["PRDY_VRSS"]),
                    change_rate=float(row["PRDY_CTRT"]),
                    open=int(row["STCK_OPRC"]),
                    high=int(row["STCK_HGPR"]),
                    low=int(row["STCK_LWPR"]),
                    volume=int(row["CNTG_VOL"]),
                    acc_volume=int(row["ACML_VOL"]),
                    acc_amount=int(row["ACML_TR_PBMN"]),
                    halted=row["TRHT_YN"].strip().upper() == "Y",
                    received_at=now,
                )
            )
        except (KeyError, ValueError):
            logger.warning("실시간 체결 한 건을 해석하지 못했습니다.")
    return ticks


def subscribe_message(approval_key: str, code: str, subscribe: bool) -> str:
    return json.dumps(
        {
            "header": {
                "approval_key": approval_key,
                "custtype": "P",
                "tr_type": "1" if subscribe else "2",
                "content-type": "utf-8",
            },
            "body": {"input": {"tr_id": TICK_TR, "tr_key": code}},
        }
    )


def _default_approval(mode: str) -> str:
    from backend.services.kis_market import kis_client

    return kis_client(mode).approval_key()


def _default_mode() -> str:
    from backend.services.kis_market import market_mode

    return market_mode()


def _default_connect(url: str):
    from websockets.asyncio.client import connect

    return connect(url, open_timeout=10)


class RealtimeHub:
    def __init__(
        self,
        *,
        approval: Callable[[str], str] = _default_approval,
        mode: Callable[[], str] = _default_mode,
        connect: Callable[[str], object] = _default_connect,
        urls: dict[str, str] | None = None,
        idle_seconds: float = IDLE_SECONDS,
        retry_seconds: tuple[float, ...] = RETRY_SECONDS,
    ) -> None:
        self._approval = approval
        self._mode = mode
        self._connect = connect
        self._urls = urls or WS_URLS
        self._idle_seconds = idle_seconds
        self._retry_seconds = retry_seconds
        self._ids = itertools.count(1)
        self._listeners: dict[int, tuple[set[str], asyncio.Queue]] = {}
        self._last: dict[str, Tick] = {}
        self._changed: asyncio.Event | None = None
        self._task: asyncio.Task | None = None
        self._state = "idle"
        self._message = "실시간 시세를 보는 화면이 없습니다."
        self._current_mode = ""
        self._subscribed: set[str] = set()
        self._ticks = 0
        self._last_tick_at: str | None = None
        self._changed_at = datetime.now(KST).isoformat()

    def status(self) -> RealtimeStatus:
        return RealtimeStatus(
            state=self._state,
            mode=self._current_mode,
            message=self._message,
            codes=sorted(self._subscribed),
            listeners=len(self._listeners),
            ticks=self._ticks,
            last_tick_at=self._last_tick_at,
            changed_at=self._changed_at,
        )

    def last_tick(self, code: str) -> Tick | None:
        return self._last.get(code)

    def add_listener(self, codes: list[str]) -> tuple[int, asyncio.Queue]:
        normalized = {normalize_code(code) for code in codes if code.strip()}
        if not normalized:
            raise MarketError("실시간으로 볼 종목코드를 넣어 주세요.", 422)
        wanted = self._wanted() | normalized
        if len(wanted) > MAX_CODES:
            raise MarketError(f"실시간 시세는 한 번에 {MAX_CODES}종목까지만 받습니다.", 409)
        listener_id = next(self._ids)
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._listeners[listener_id] = (normalized, queue)
        for code in normalized:
            if code in self._last:
                self._put(queue, {"type": "tick", **asdict(self._last[code])})
        self._put(queue, {"type": "status", **asdict(self.status())})
        self._wake()
        return listener_id, queue

    def remove_listener(self, listener_id: int) -> None:
        self._listeners.pop(listener_id, None)
        self._wake()

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        self._subscribed.clear()
        self._changed = None
        self._set_state("idle", "실시간 연결을 닫았습니다.")

    def _wanted(self) -> set[str]:
        wanted: set[str] = set()
        for codes, _ in self._listeners.values():
            wanted |= codes
        return wanted

    def _wake(self) -> None:
        if self._changed is None:
            self._changed = asyncio.Event()
        self._changed.set()
        if self._listeners and (self._task is None or self._task.done()):
            self._task = asyncio.create_task(self._run())

    def _put(self, queue: asyncio.Queue, event: dict) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        queue.put_nowait(event)

    def _broadcast(self, event: dict, code: str | None = None) -> None:
        for codes, queue in list(self._listeners.values()):
            if code is None or code in codes:
                self._put(queue, event)

    def _set_state(self, state: str, message: str) -> None:
        self._state = state
        self._message = message
        self._changed_at = datetime.now(KST).isoformat()
        self._broadcast({"type": "status", **asdict(self.status())})

    async def _run(self) -> None:
        attempt = 0
        while self._listeners:
            try:
                await self._session()
                attempt = 0
            except asyncio.CancelledError:
                raise
            except MarketError as error:
                self._set_state("error", error.message)
                return
            except Exception as error:
                self._subscribed.clear()
                wait = self._retry_seconds[min(attempt, len(self._retry_seconds) - 1)]
                attempt += 1
                self._set_state("error", f"KIS 실시간 연결이 끊겼습니다({type(error).__name__}). {wait}초 뒤 다시 연결합니다.")
                await asyncio.sleep(wait)
        self._subscribed.clear()
        self._set_state("idle", "실시간 시세를 보는 화면이 없어 연결을 닫았습니다.")

    async def _session(self) -> None:
        mode = self._mode()
        self._current_mode = mode
        self._set_state("connecting", "KIS 웹소켓 접속키를 받는 중입니다.")
        try:
            key = await asyncio.to_thread(self._approval, mode)
        except MarketError:
            raise
        except Exception as error:
            message = getattr(error, "message", type(error).__name__)
            raise MarketError(f"KIS 웹소켓 접속키를 받지 못했습니다. {message}", 502) from error
        url = self._urls[mode] + WS_PATH
        async with self._connect(url) as ws:
            self._subscribed.clear()
            label = "실전" if mode == "live" else "모의투자"
            self._set_state("connected", f"KIS {label} 실시간 체결가에 연결했습니다.")
            reader = asyncio.create_task(self._read(ws))
            try:
                idle_since: float | None = None
                loop = asyncio.get_running_loop()
                while True:
                    await self._sync(ws, key)
                    if not self._listeners:
                        idle_since = idle_since or loop.time()
                        if loop.time() - idle_since >= self._idle_seconds:
                            return
                    else:
                        idle_since = None
                    assert self._changed is not None
                    self._changed.clear()
                    waiter = asyncio.create_task(self._changed.wait())
                    done, _ = await asyncio.wait({reader, waiter}, timeout=1.0, return_when=asyncio.FIRST_COMPLETED)
                    waiter.cancel()
                    if reader in done:
                        reader.result()
                        raise ConnectionError("KIS가 연결을 닫았습니다.")
            finally:
                reader.cancel()

    async def _sync(self, ws, key: str) -> None:
        wanted = self._wanted()
        for code in sorted(wanted - self._subscribed):
            await ws.send(subscribe_message(key, code, True))
            self._subscribed.add(code)
        for code in sorted(self._subscribed - wanted):
            await ws.send(subscribe_message(key, code, False))
            self._subscribed.discard(code)
            self._last.pop(code, None)

    async def _read(self, ws) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                raw = raw.decode("utf-8", errors="replace")
            if raw[:1] in ("0", "1"):
                for tick in parse_ticks(raw):
                    self._last[tick.code] = tick
                    self._ticks += 1
                    self._last_tick_at = tick.received_at
                    self._broadcast({"type": "tick", **asdict(tick)}, tick.code)
                continue
            await self._system(ws, raw)

    async def _system(self, ws, raw: str) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        header = message.get("header") or {}
        if header.get("tr_id") == "PINGPONG":
            await ws.pong(raw.encode("utf-8"))
            return
        body = message.get("body") or {}
        code = str(header.get("tr_key") or "")
        text = str(body.get("msg1") or "").strip()
        if body and str(body.get("rt_cd")) != "0":
            self._subscribed.discard(code)
            self._broadcast({"type": "notice", "code": code, "ok": False, "message": text or "KIS가 구독을 거절했습니다."}, code or None)
        elif text:
            self._broadcast({"type": "notice", "code": code, "ok": True, "message": text}, code or None)


hub = RealtimeHub()


async def stream_events(codes: list[str], is_disconnected: Callable[[], Awaitable[bool]]):
    """SSE 한 줄씩 내보낸다. 연결이 끊기면 구독을 정리한다."""
    listener_id, queue = hub.add_listener(codes)
    try:
        while not await is_disconnected():
            try:
                event = await asyncio.wait_for(queue.get(), timeout=15)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    finally:
        hub.remove_listener(listener_id)
