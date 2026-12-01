"""KIS 공식 종목 마스터 파일로 코스피·코스닥 종목을 저장하고 검색한다.

내려받는 주소와 고정폭 구조는 koreainvestment/open-trading-api의
stocks_info/kis_kospi_code_mst.py, kis_kosdaq_code_mst.py와 같다.
- 한 줄 = 앞부분(단축코드 9자, 표준코드 12자, 한글명) + 뒷부분(코스피 228자, 코스닥 222자, 줄바꿈 포함)
- 인코딩 cp949, zip 안에 kospi_code.mst / kosdaq_code.mst
- 증권그룹구분코드 ST 주권, EF ETF, RT 리츠, DR 예탁증서, FS 외국주권, BC 수익증권, FE 해외ETF 등
- 시장경고 00 해당없음, 01 투자주의, 02 투자경고, 03 투자위험
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from backend.models.tables import StockMaster
from backend.services.market_data import KST, MarketError, from_storage_utc

MASTER_URLS = {
    "KOSPI": "https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip",
    "KOSDAQ": "https://new.real.download.dws.co.kr/common/master/kosdaq_code.mst.zip",
}
MASTER_FILES = {"KOSPI": "kospi_code.mst", "KOSDAQ": "kosdaq_code.mst"}
TAIL_LENGTH = {"KOSPI": 228, "KOSDAQ": 222}
KOSPI_WIDTHS = [
    2, 1, 4, 4, 4, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
    1, 9, 5, 5, 1, 1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1, 1, 1, 1, 1, 9,
    9, 9, 5, 9, 8, 9, 3, 1, 1, 1,
]
KOSDAQ_WIDTHS = [
    2, 1, 4, 4, 4, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 9, 5, 5, 1,
    1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1, 1, 1, 1, 9, 9, 9, 5, 9, 8, 9,
    3, 1, 1, 1,
]
# 공식 열 순서에서 쓰는 열의 위치
KOSPI_FIELDS = {"group": 0, "base_price": 31, "halted": 34, "liquidation": 35, "administrative": 36,
                "warning": 37, "previous_volume": 47, "listed_on": 49, "market_cap": 65}
KOSDAQ_FIELDS = {"group": 0, "base_price": 26, "halted": 29, "liquidation": 30, "administrative": 31,
                 "warning": 32, "previous_volume": 42, "listed_on": 44, "market_cap": 59}
LAYOUT = {"KOSPI": (KOSPI_WIDTHS, KOSPI_FIELDS), "KOSDAQ": (KOSDAQ_WIDTHS, KOSDAQ_FIELDS)}
GROUP_LABELS = {
    "ST": "주식", "EF": "ETF", "EN": "ETN", "RT": "리츠", "DR": "예탁증서", "FS": "외국주식", "BC": "수익증권",
    "FE": "해외ETF", "MF": "투자회사", "SC": "선박투자", "IF": "인프라투융자", "EW": "ELW",
    "SW": "신주인수권증권", "SR": "신주인수권증서",
}
WARNING_LABELS = {"01": "투자주의", "02": "투자경고", "03": "투자위험"}
SEARCH_LIMIT = 50
TIMEOUT_SECONDS = 30.0

_transport: httpx.BaseTransport | None = None


@dataclass(frozen=True)
class MasterRefresh:
    counts: dict[str, int]
    updated_at: datetime


def set_master_transport(transport: httpx.BaseTransport | None) -> None:
    """테스트에서 가짜 파일 서버를 끼운다."""
    global _transport
    _transport = transport


def parse_master(market: str, content: bytes) -> list[dict]:
    widths, fields = LAYOUT[market]
    tail = TAIL_LENGTH[market] - 1
    rows: list[dict] = []
    for line in content.decode("cp949", errors="replace").splitlines():
        if len(line) <= tail + 21:
            continue
        head, rest = line[: len(line) - tail], line[len(line) - tail :]
        code = head[0:9].strip()
        name = head[21:].strip()
        if not code or not name:
            continue
        values: list[str] = []
        position = 0
        for width in widths:
            values.append(rest[position : position + width].strip())
            position += width

        def text(key: str) -> str:
            return values[fields[key]] if fields[key] < len(values) else ""

        rows.append(
            {
                "code": code,
                "standard_code": head[9:21].strip(),
                "name": name,
                "market": market,
                "group_code": text("group"),
                "base_price": _number(text("base_price")),
                "halted": text("halted") == "Y",
                "liquidation": text("liquidation") == "Y",
                "administrative": text("administrative") == "Y",
                "warning_code": text("warning"),
                "previous_volume": _number(text("previous_volume")),
                "listed_on": text("listed_on"),
                "market_cap": _number(text("market_cap")),
            }
        )
    return rows


def download_master(market: str) -> bytes:
    try:
        with httpx.Client(timeout=TIMEOUT_SECONDS, transport=_transport, follow_redirects=True) as client:
            response = client.get(MASTER_URLS[market])
    except httpx.HTTPError as error:
        raise MarketError(f"{market} 종목 마스터를 내려받지 못했습니다. {type(error).__name__}", 502) from error
    if response.status_code != 200:
        raise MarketError(f"{market} 종목 마스터를 내려받지 못했습니다. 응답 코드 {response.status_code}.", 502)
    try:
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            return archive.read(MASTER_FILES[market])
    except (zipfile.BadZipFile, KeyError) as error:
        raise MarketError(f"{market} 종목 마스터 파일 형식이 예상과 다릅니다.", 502) from error


def refresh_master(db: Session) -> MasterRefresh:
    """두 시장을 모두 받은 뒤에만 바꾼다. 하나라도 실패하면 기존 목록을 그대로 둔다."""
    parsed = {market: parse_master(market, download_master(market)) for market in MASTER_URLS}
    for market, rows in parsed.items():
        if len(rows) < 100:
            raise MarketError(f"{market} 종목 마스터에 종목이 {len(rows)}개뿐이라 반영하지 않았습니다.", 502)
    now = datetime.now(timezone.utc)
    db.execute(delete(StockMaster))
    seen: set[str] = set()
    for rows in parsed.values():
        for row in rows:
            if row["code"] in seen:
                continue
            seen.add(row["code"])
            db.add(StockMaster(**row, updated_at=now))
    db.commit()
    return MasterRefresh({market: len(rows) for market, rows in parsed.items()}, now)


def master_updated_at(db: Session) -> datetime | None:
    value = db.scalar(select(func.max(StockMaster.updated_at)))
    return from_storage_utc(value) if value is not None else None


def ensure_master(db: Session) -> str:
    """비어 있거나 오늘(한국 시각) 받은 적이 없으면 새로 받는다. 받지 못하면 저장된 목록을 쓰고 알려 준다."""
    updated = master_updated_at(db)
    if updated is not None and updated.astimezone(KST).date() == datetime.now(KST).date():
        return ""
    try:
        refresh_master(db)
    except MarketError as error:
        db.rollback()
        if updated is None:
            raise
        return f"오늘 종목 마스터를 새로 받지 못해 {updated.astimezone(KST):%Y-%m-%d} 목록을 씁니다. {error.message}"
    return ""


def search_master(db: Session, query: str, market: str | None = None, limit: int = 20) -> list[StockMaster]:
    text = query.strip()
    if not text:
        raise MarketError("검색어를 넣어 주세요.", 422)
    if limit < 1 or limit > SEARCH_LIMIT:
        raise MarketError(f"검색 개수는 1~{SEARCH_LIMIT}개입니다.", 422)
    statement = select(StockMaster).where(
        or_(StockMaster.name.contains(text), StockMaster.code.startswith(text.upper()))
    )
    if market:
        normalized = market.strip().upper()
        if normalized not in MASTER_URLS:
            raise MarketError("시장은 KOSPI 또는 KOSDAQ입니다.", 422)
        statement = statement.where(StockMaster.market == normalized)
    rows = list(db.scalars(statement).all())
    upper = text.upper()
    rows.sort(
        key=lambda row: (
            row.code != upper,
            row.name != text,
            not row.name.startswith(text),
            row.group_code != "ST",
            -row.market_cap,
            row.name,
        )
    )
    return rows[:limit]


def master_row(db: Session, code: str) -> StockMaster | None:
    return db.get(StockMaster, code.strip().upper())


def group_label(code: str) -> str:
    return GROUP_LABELS.get(code, f"기타({code})" if code else "기타")


def warning_label(code: str) -> str:
    return WARNING_LABELS.get(code, "")


def _number(value: str) -> int:
    try:
        return int(value) if value else 0
    except ValueError:
        return 0
