import asyncio
import json

from fastapi.testclient import TestClient

from backend.tests.auth_client import auth_client
from backend.main import app
from backend.services.market_data import MarketError
from backend.services.realtime import TICK_COLUMNS, RealtimeHub, parse_ticks


def _tick_values(code: str, price: int, time: str = "093001") -> list[str]:
    row = {name: "0" for name in TICK_COLUMNS}
    row.update(
        {
            "MKSC_SHRN_ISCD": code,
            "STCK_CNTG_HOUR": time,
            "STCK_PRPR": str(price),
            "PRDY_VRSS": "500",
            "PRDY_CTRT": "0.71",
            "STCK_OPRC": "70000",
            "STCK_HGPR": str(price + 100),
            "STCK_LWPR": "69800",
            "CNTG_VOL": "15",
            "ACML_VOL": "123456",
            "ACML_TR_PBMN": "8700000000",
            "BSOP_DATE": "20261130",
            "TRHT_YN": "N",
        }
    )
    return [row[name] for name in TICK_COLUMNS]


def _frame(*rows: list[str]) -> str:
    return f"0|H0STCNT0|{len(rows):03d}|" + "^".join(value for row in rows for value in row)


def test_parse_ticks_reads_multiple_records():
    ticks = parse_ticks(_frame(_tick_values("005930", 70500), _tick_values("005930", 70600, "093002")))
    assert [tick.price for tick in ticks] == [70500, 70600]
    assert ticks[0].code == "005930" and ticks[0].day == "20261130" and ticks[0].time == "093001"
    assert ticks[0].acc_volume == 123456 and ticks[0].change_rate == 0.71
    assert parse_ticks("1|H0STCNI9|001|encrypted") == []
    assert parse_ticks("0|H0STASP0|001|a^b") == []


class FakeSocket:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.pongs: list[bytes] = []
        self.inbox: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def send(self, text: str) -> None:
        message = json.loads(text)
        self.sent.append(message)
        code = message["body"]["input"]["tr_key"]
        subscribe = message["header"]["tr_type"] == "1"
        reply = {
            "header": {"tr_id": "H0STCNT0", "tr_key": code, "encrypt": "N"},
            "body": {"rt_cd": "0" if code != "999999" else "1", "msg_cd": "OPSP0000",
                     "msg1": "SUBSCRIBE SUCCESS" if subscribe else "UNSUBSCRIBE SUCCESS"},
        }
        await self.inbox.put(json.dumps(reply))

    async def pong(self, data: bytes) -> None:
        self.pongs.append(data)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.inbox.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True


async def _next(queue: asyncio.Queue, kind: str, timeout: float = 3.0) -> dict:
    async def find():
        while True:
            event = await queue.get()
            if event["type"] == kind:
                return event

    return await asyncio.wait_for(find(), timeout)


def test_hub_subscribes_streams_ticks_answers_ping_and_unsubscribes():
    async def scenario():
        sockets: list[FakeSocket] = []
        urls: list[str] = []
        approvals: list[str] = []

        def connect(url: str):
            urls.append(url)
            sockets.append(FakeSocket())
            return sockets[-1]

        def approval(mode: str) -> str:
            approvals.append(mode)
            return "approval-1"

        hub = RealtimeHub(approval=approval, mode=lambda: "paper", connect=connect, idle_seconds=0, retry_seconds=(0.01,))
        listener, queue = hub.add_listener(["5930", "000660"])
        status = await _next(queue, "status")
        assert status["state"] in {"idle", "connecting"}
        connected = None
        while connected is None or connected["state"] != "connected":
            connected = await _next(queue, "status")
        assert urls == ["ws://ops.koreainvestment.com:31000/tryitout"]
        assert approvals == ["paper"]

        for _ in range(50):
            if len(sockets[0].sent) == 2:
                break
            await asyncio.sleep(0.02)
        assert [(m["body"]["input"]["tr_key"], m["header"]["tr_type"]) for m in sockets[0].sent] == [("000660", "1"), ("005930", "1")]
        assert sockets[0].sent[0]["header"]["approval_key"] == "approval-1"
        assert sockets[0].sent[0]["body"]["input"]["tr_id"] == "H0STCNT0"
        notice = await _next(queue, "notice")
        assert notice["ok"] is True

        await sockets[0].inbox.put(_frame(_tick_values("005930", 70500)))
        tick = await _next(queue, "tick")
        assert tick["code"] == "005930" and tick["price"] == 70500
        assert hub.status().ticks == 1
        assert hub.last_tick("005930").price == 70500

        ping = json.dumps({"header": {"tr_id": "PINGPONG", "datetime": "20261130093000"}})
        await sockets[0].inbox.put(ping)
        for _ in range(50):
            if sockets[0].pongs:
                break
            await asyncio.sleep(0.02)
        assert sockets[0].pongs == [ping.encode("utf-8")]

        other, other_queue = hub.add_listener(["005930"])
        replay = await _next(other_queue, "tick")
        assert replay["price"] == 70500, "새로 붙은 화면도 마지막 체결가를 바로 받는다"
        hub.remove_listener(listener)
        for _ in range(50):
            if any(m["header"]["tr_type"] == "2" for m in sockets[0].sent):
                break
            await asyncio.sleep(0.02)
        assert [m["body"]["input"]["tr_key"] for m in sockets[0].sent if m["header"]["tr_type"] == "2"] == ["000660"]

        hub.remove_listener(other)
        for _ in range(100):
            if hub.status().state == "idle" and sockets[0].closed:
                break
            await asyncio.sleep(0.02)
        assert hub.status().state == "idle"
        assert sockets[0].closed is True
        await hub.stop()

    asyncio.run(scenario())


def test_hub_reports_rejections_reconnects_and_limits():
    async def scenario():
        sockets: list[FakeSocket] = []

        def connect(url: str):
            sockets.append(FakeSocket())
            return sockets[-1]

        hub = RealtimeHub(approval=lambda mode: "key", mode=lambda: "live", connect=connect, idle_seconds=0, retry_seconds=(0.01,))
        listener, queue = hub.add_listener(["999999"])
        rejected = await _next(queue, "notice")
        assert rejected["ok"] is False and rejected["code"] == "999999"

        await sockets[0].inbox.put(None)
        reconnecting = None
        while reconnecting is None or reconnecting["state"] != "error":
            reconnecting = await _next(queue, "status")
        assert "다시 연결" in reconnecting["message"]
        while (await _next(queue, "status"))["state"] != "connected":
            pass
        assert len(sockets) == 2

        try:
            hub.add_listener([f"{index:06d}" for index in range(1, 21)])
            raise AssertionError("21종목은 막아야 한다")
        except MarketError as error:
            assert error.status_code == 409
        hub.remove_listener(listener)
        await hub.stop()

        def broken(mode: str) -> str:
            raise MarketError("KIS 모의투자 키가 없습니다.", 409)

        failing = RealtimeHub(approval=broken, mode=lambda: "paper", connect=connect)
        _, failing_queue = failing.add_listener(["005930"])
        while (status := await _next(failing_queue, "status"))["state"] != "error":
            pass
        assert "키가 없습니다" in status["message"]
        await failing.stop()

    asyncio.run(scenario())


def test_realtime_api_validates_codes():
    with auth_client() as client:
        assert client.get("/api/realtime/status").json()["state"] == "idle"
        assert client.get("/api/realtime/stream", params={"codes": "ABCDEFGH"}).status_code == 422
        assert client.get("/api/realtime/stream", params={"codes": " , "}).status_code == 422
