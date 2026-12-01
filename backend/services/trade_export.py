"""거래 내역을 엑셀에서 바로 열 수 있는 CSV로 만든다. 저장된 체결만 읽고 주문은 내지 않는다."""

from __future__ import annotations

import csv
import io

from sqlalchemy.orm import Session

from backend.services.market_data import KST
from backend.services.paper_orders import TARGET_PAPER
from backend.services.performance import build_performance

HEADER = [
    "체결 시각",
    "종목코드",
    "종목명",
    "구분",
    "수량",
    "체결가",
    "거래금액",
    "예상 수수료",
    "예상 세금",
    "실현 손익(비용 전)",
    "전략",
    "메모",
]
# 엑셀이 수식으로 읽는 시작 문자. 글자 칸에서 이 문자로 시작하면 앞에 작은따옴표를 붙여 글자로 보이게 한다.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def safe_text(value: str) -> str:
    text = str(value or "")
    return "'" + text if text.startswith(FORMULA_PREFIXES) else text


def build_trades_csv(db: Session, target: str = TARGET_PAPER) -> str:
    """전체 체결을 오래된 순서로 담는다. 첫 글자에 BOM을 붙여 엑셀에서 한글이 깨지지 않게 한다."""
    report = build_performance(db, target, history_limit=None, with_balance=False)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(HEADER)
    for item in reversed(report.trades):
        writer.writerow(
            [
                item.filled_at.astimezone(KST).strftime("%Y-%m-%d %H:%M:%S"),
                safe_text(item.symbol_code),
                safe_text(item.symbol_name),
                "매수" if item.side == "buy" else "매도",
                item.quantity,
                item.price,
                item.quantity * item.price,
                item.fee,
                item.tax,
                "" if item.realized_pnl is None else item.realized_pnl,
                safe_text(item.strategy_name),
                safe_text(item.message),
            ]
        )
    return "\ufeff" + buffer.getvalue()
