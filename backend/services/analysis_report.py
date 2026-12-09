"""평일 장 마감 전에 계좌별 분석 리포트를 만들어 저장한다.

저장된 체결과 매매 신호만 읽는다. 증권사에 주문을 내지 않고, 잔고를 다시 조회하지도 않는다.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database.session import SessionLocal
from backend.models.tables import Account, AnalysisReport, Signal, StrategyConfig, Symbol
from backend.services import notifier
from backend.services.daily_summary import in_summary_window
from backend.services.market_data import KST, from_storage_utc
from backend.services.paper_orders import (
    ROUTE_LOCAL,
    TARGET_LIVE,
    TARGET_PAPER,
    TARGETS,
    _account,
    broker_route,
    list_positions,
)
from backend.services.performance import MANUAL_STRATEGY, build_performance
from backend.services.trading_settings import log_event, now_kst

logger = logging.getLogger(__name__)

PERIOD_DAILY = "daily"
PERIOD_WEEKLY = "weekly"
PERIODS = (PERIOD_DAILY, PERIOD_WEEKLY)
LIST_LIMIT = 30
NAME_LIMIT = 8


@dataclass(frozen=True)
class ReportDraft:
    title: str
    body: str
    realized_pnl: int
    unrealized_pnl: int
    buy_count: int
    sell_count: int
    signal_count: int


def normalize_period(value: str | None) -> str:
    from backend.services.market_data import MarketError

    period = (value or PERIOD_DAILY).strip().lower()
    if period not in PERIODS:
        raise MarketError("리포트 기간은 일일(daily) 또는 주간(weekly)입니다.", 422)
    return period


def period_bounds(day: date, period: str) -> tuple[date, date]:
    if period == PERIOD_WEEKLY:
        return day - timedelta(days=day.weekday()), day
    return day, day


def build_report(db: Session, target: str, period: str, day: date) -> ReportDraft:
    """기간 안의 체결과 신호로 리포트 문장을 만든다."""
    start, end = period_bounds(day, period)
    route = broker_route(target)
    performance = build_performance(db, target, history_limit=None, with_balance=False)
    trades = [
        item
        for item in performance.trades
        if start <= item.filled_at.astimezone(KST).date() <= end
    ]
    buys = _unique_labels((item.symbol_name, item.symbol_code) for item in trades if item.side == "buy")
    sells = _unique_labels((item.symbol_name, item.symbol_code) for item in trades if item.side == "sell")
    realized = sum(item.realized_pnl or 0 for item in trades if item.side == "sell")
    fees = sum(item.fee for item in trades)
    taxes = sum(item.tax for item in trades)
    strategies = _strategy_lines(trades)
    signals = _signals(db, start, end)
    unrealized = 0
    holdings = "평가손익은 증권사 잔고를 다시 조회하지 않습니다. 성과 화면에서 확인할 수 있습니다."
    if route == ROUTE_LOCAL:
        positions = [item for item in list_positions(db) if item.quantity > 0]
        unrealized = sum(item.unrealized_pnl or 0 for item in positions)
        holdings = f"보유 {len(positions)}종목 · 평가손익 {_won(unrealized)} (저장된 마지막 종가)"
    label = "실전" if target == TARGET_LIVE else "모의투자"
    kind = "주간" if period == PERIOD_WEEKLY else "일일"
    span = end.isoformat() if start == end else f"{start.isoformat()}~{end.isoformat()}"
    title = f"{span} {label} {kind} 분석"
    summary = _summary(len(buys), len(sells), realized, len(signals))
    signal_lines = _signal_lines(signals)
    body = "\n".join(
        [
            title,
            "",
            "한 줄 요약",
            summary,
            "",
            "손익",
            f"- 실현손익 {_won(realized)}",
            f"- 예상 수수료 {_won(fees)}",
            f"- 예상 세금 {_won(taxes)}",
            f"- 비용을 뺀 실현손익 {_won(realized - fees - taxes)}",
            f"- {holdings}",
            "",
            "매매",
            f"- {_names('매수', buys)}",
            f"- {_names('매도', sells)}",
            "",
            "전략",
            *(strategies or ["- 이 기간에 판 주문이 없어 전략 손익이 없습니다."]),
            "",
            "신호",
            "- 신호는 모의·실전 구분 없이 이 계정의 전략 신호입니다.",
            f"- 매수 신호 {sum(1 for item in signals if item[0] == 'buy')}건, 매도 신호 {sum(1 for item in signals if item[0] == 'sell')}건",
            *(signal_lines or ["- 이 기간의 매매 신호가 없습니다."]),
            "",
            "이 리포트는 저장된 체결과 신호만 읽습니다. 새 주문은 나가지 않습니다.",
        ]
    )
    return ReportDraft(title, body, realized, unrealized, len(buys), len(sells), len(signals))


def save_report(db: Session, target: str, period: str, day: date, *, refresh: bool) -> tuple[AnalysisReport, bool]:
    """같은 날 리포트가 있으면 그대로 두고, refresh일 때만 내용을 다시 계산한다."""
    account = _account(db)
    report_on = day.isoformat()
    row = db.scalars(
        select(AnalysisReport).where(
            AnalysisReport.account_id == account.id,
            AnalysisReport.target == target,
            AnalysisReport.period == period,
            AnalysisReport.report_on == report_on,
        )
    ).first()
    if row is not None and not refresh:
        return row, False
    draft = build_report(db, target, period, day)
    created = row is None
    if row is None:
        row = AnalysisReport(
            account_id=account.id,
            target=target,
            period=period,
            report_on=report_on,
        )
        db.add(row)
    row.title = draft.title
    row.body = draft.body
    row.realized_pnl = draft.realized_pnl
    row.unrealized_pnl = draft.unrealized_pnl
    row.buy_count = draft.buy_count
    row.sell_count = draft.sell_count
    row.signal_count = draft.signal_count
    db.commit()
    db.refresh(row)
    return row, created


def list_reports(db: Session, target: str, limit: int = LIST_LIMIT) -> list[AnalysisReport]:
    account = _account(db)
    if limit < 1 or limit > 100:
        from backend.services.market_data import MarketError

        raise MarketError("리포트는 1개 이상 100개 이하로 조회합니다.", 422)
    return list(
        db.scalars(
            select(AnalysisReport)
            .where(AnalysisReport.account_id == account.id, AnalysisReport.target == target)
            .order_by(AnalysisReport.report_on.desc(), AnalysisReport.id.desc())
            .limit(limit)
        ).all()
    )


def generate_due_reports() -> int:
    """창 안에 있으면 계정마다 오늘 일일 리포트를 만든다. 금요일이면 주간 리포트도 만든다.

    이미 있는 리포트는 다시 만들지 않는다. 체결이나 신호가 있는 리포트만 알린다.
    새로 만든 계정의 수를 돌려준다.
    """
    if not in_summary_window():
        return 0
    day = now_kst().date()
    periods = [PERIOD_DAILY]
    if day.weekday() == 4:
        periods.append(PERIOD_WEEKLY)
    from backend.services.auto_trader import as_account

    db = SessionLocal()
    count = 0
    try:
        accounts = list(db.scalars(select(Account).order_by(Account.id)).all())
        for account in accounts:
            with as_account(account.id):
                try:
                    if _generate_for_current(db, day, periods):
                        count += 1
                except Exception:
                    logger.exception("분석 리포트를 만들지 못했습니다(계정 %s)", account.id)
        return count
    finally:
        db.close()


def _generate_for_current(db: Session, day: date, periods: list[str]) -> bool:
    created_rows: list[AnalysisReport] = []
    for target in TARGETS:
        for period in periods:
            try:
                row, created = save_report(db, target, period, day, refresh=False)
            except Exception:
                logger.exception("분석 리포트를 만들지 못했습니다(%s, %s)", target, period)
                continue
            if created:
                created_rows.append(row)
    notable = [row for row in created_rows if row.buy_count or row.sell_count or row.signal_count]
    if notable:
        log_event(db, "info", "report", _notice(notable), notify=notifier.KIND_REPORT)
    return bool(created_rows)


def _notice(rows: list[AnalysisReport]) -> str:
    lines = ["분석 리포트를 만들었습니다."]
    for row in rows:
        label = "실전" if row.target == TARGET_LIVE else "모의투자"
        kind = "주간" if row.period == PERIOD_WEEKLY else "일일"
        lines.append(f"{label} {kind} · 실현 {_won(row.realized_pnl)} · 매수 {row.buy_count}건 · 매도 {row.sell_count}건")
    lines.append("성과 화면에서 전체 내용을 볼 수 있습니다.")
    return "\n".join(lines)


def _summary(buy_count: int, sell_count: int, realized: int, signal_count: int) -> str:
    if buy_count == 0 and sell_count == 0 and signal_count == 0:
        return "이 기간에는 체결도 매매 신호도 없었습니다."
    if sell_count == 0 and buy_count > 0:
        text = "매수만 있었습니다. 아직 판 종목이 없어 실현손익은 0원입니다."
    elif realized > 0:
        text = f"판 종목에서 {_won(realized)} 이익이 났습니다."
    elif realized < 0:
        text = f"판 종목에서 {_won(realized)} 손실이 났습니다."
    elif sell_count:
        text = "판 종목의 실현손익은 0원입니다."
    else:
        text = "체결된 주문은 없습니다."
    if signal_count and buy_count == 0 and sell_count == 0:
        text += " 신호는 있었지만 체결된 주문은 없습니다."
    return text


def _strategy_lines(trades) -> list[str]:
    bucket: dict[str, list[int]] = {}
    for item in trades:
        if item.side != "sell":
            continue
        stats = bucket.setdefault(item.strategy_name or MANUAL_STRATEGY, [0, 0])
        stats[0] += item.realized_pnl or 0
        stats[1] += 1
    if not bucket:
        return []
    ranked = sorted(bucket, key=lambda name: bucket[name][0], reverse=True)
    lines = [f"- {name} {_won(bucket[name][0])} (매도 {bucket[name][1]}건)" for name in ranked[:5]]
    best = ranked[0]
    worst = ranked[-1]
    if len(ranked) > 1 and best != worst:
        lines.append(f"- 이익이 가장 큰 전략은 {best}, 손실이 가장 큰 전략은 {worst}입니다.")
    return lines


def _signals(db: Session, start: date, end: date) -> list[tuple[str, str, str]]:
    account = _account(db)
    rows = db.execute(
        select(Signal, StrategyConfig.name, Symbol.name)
        .join(StrategyConfig, Signal.strategy_id == StrategyConfig.id)
        .outerjoin(Symbol, Symbol.code == Signal.symbol_code)
        .where(StrategyConfig.account_id == account.id)
        .order_by(Signal.timestamp, Signal.id)
    ).all()
    found: list[tuple[str, str, str]] = []
    for signal, strategy_name, symbol_name in rows:
        local_day = from_storage_utc(signal.timestamp).astimezone(KST).date()
        if not start <= local_day <= end:
            continue
        label = f"{symbol_name}({signal.symbol_code})" if symbol_name else signal.symbol_code
        side = "매수" if signal.side == "buy" else "매도"
        reason = f" · {signal.reason}" if signal.reason else ""
        found.append((signal.side, f"{label} {side}{reason}", strategy_name))
    return found


def _signal_lines(signals: list[tuple[str, str, str]]) -> list[str]:
    lines = [f"- {text} ({strategy})" for _side, text, strategy in signals[:NAME_LIMIT]]
    extra = len(signals) - NAME_LIMIT
    if extra > 0:
        lines.append(f"- 외 {extra}건")
    return lines


def _unique_labels(pairs) -> list[str]:
    seen: list[str] = []
    for name, code in pairs:
        label = f"{name}({code})" if name and name != code else code
        if label not in seen:
            seen.append(label)
    return seen


def _names(label: str, names: list[str]) -> str:
    if not names:
        return f"{label} 0건"
    shown = names[:NAME_LIMIT]
    extra = len(names) - len(shown)
    text = ", ".join(shown)
    if extra:
        text = f"{text} 외 {extra}종목"
    return f"{label} {len(names)}건: {text}"


def _won(value: int) -> str:
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,}원"
