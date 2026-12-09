import { useEffect, useState } from "react";
import AccountSwitch from "../components/AccountSwitch.jsx";
import AnalysisReports from "../components/AnalysisReports.jsx";
import { downloadTradesCsv, fetchPerformance, fetchStatus, toUserMessage } from "../services/api.js";

function formatWon(value) {
  return `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${formatWon(value)}`;
}

function formatPercent(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${Number(value).toFixed(2)}%`;
}

function formatTime(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

function sideLabel(side) {
  return side === "buy" ? "매수" : "매도";
}

function pnlClass(value) {
  if (value > 0) {
    return "pnl-plus";
  }
  if (value < 0) {
    return "pnl-minus";
  }
  return "";
}

export default function PerformancePage() {
  const [target, setTarget] = useState("paper");
  const [liveOpen, setLiveOpen] = useState(false);
  const [report, setReport] = useState(null);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  async function onDownload() {
    setSaving(true);
    setError("");
    try {
      await downloadTradesCsv(target);
    } catch (downloadError) {
      setError(toUserMessage(downloadError));
    } finally {
      setSaving(false);
    }
  }

  useEffect(() => {
    fetchStatus()
      .then((data) => setLiveOpen(data.live_switch_on))
      .catch(() => setLiveOpen(false));
  }, []);

  useEffect(() => {
    let ignore = false;
    setReport(null);
    setError("");
    fetchPerformance(target)
      .then((next) => {
        if (!ignore) {
          setReport(next);
        }
      })
      .catch((loadError) => {
        if (!ignore) {
          setError(toUserMessage(loadError));
        }
      });
    return () => {
      ignore = true;
    };
  }, [target]);

  return (
    <section className="performance">
      <AccountSwitch value={target} onChange={setTarget} liveOpen={liveOpen} />
      <p className="note">
        {target === "live"
          ? "실전 계좌(KIS 실전)에서 체결된 주문만 집계합니다."
          : "모의투자 계좌(로컬 모의체결 또는 KIS 모의투자)에서 체결된 주문만 집계합니다."}{" "}
        이 화면에서 새 주문은 나가지 않습니다.
      </p>
      <AnalysisReports target={target} />
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {report === null && !error ? <p className="loading">손익을 불러오는 중</p> : null}
      {report ? (
        <>
          <p className="note">{report.note}</p>
          <div className="grid">
            <article className="card">
              <p className="card-label">실현 손익</p>
              <p className={`card-value ${pnlClass(report.realized_pnl)}`}>{formatSignedWon(report.realized_pnl)}</p>
            </article>
            <article className="card">
              <p className="card-label">평가 손익</p>
              <p className={`card-value ${pnlClass(report.unrealized_pnl)}`}>{formatSignedWon(report.unrealized_pnl)}</p>
            </article>
            <article className="card">
              <p className="card-label">합계</p>
              <p className={`card-value ${pnlClass(report.total_pnl)}`}>{formatSignedWon(report.total_pnl)}</p>
            </article>
            <article className="card">
              <p className="card-label">수익률</p>
              <p className={`card-value ${pnlClass(report.return_percent)}`}>{formatPercent(report.return_percent)}</p>
            </article>
            <article className="card">
              <p className="card-label">평가금액</p>
              <p className="card-value">{formatWon(report.equity)}</p>
            </article>
            <article className="card">
              <p className="card-label">청산</p>
              <p className="card-value">
                {report.closed_trades}번 · 승 {report.wins} · 패 {report.losses}
              </p>
            </article>
          </div>

          <section className="section">
            <h2>수수료·세금 반영</h2>
            <div className="grid">
              <article className="card">
                <p className="card-label">예상 수수료</p>
                <p className="card-value">{formatWon(report.estimated_fees)}</p>
              </article>
              <article className="card">
                <p className="card-label">예상 세금(매도 때만)</p>
                <p className="card-value">{formatWon(report.estimated_taxes)}</p>
              </article>
              <article className="card">
                <p className="card-label">비용을 뺀 실현 손익</p>
                <p className={`card-value ${pnlClass(report.net_realized_pnl)}`}>{formatSignedWon(report.net_realized_pnl)}</p>
              </article>
            </div>
            <p className="note">{report.cost_note}</p>
          </section>

          <section className="section">
            <h2>전략별 성과</h2>
            {report.strategies.length === 0 ? <p className="empty">전략에 넣을 체결이 없습니다.</p> : null}
            {report.strategies.length > 0 ? (
              <div className="table-wrap">
                <table className="table history-table stack-on-narrow">
                  <thead>
                    <tr>
                      <th>전략</th>
                      <th>매수</th>
                      <th>매도</th>
                      <th>실현 손익</th>
                      <th>승</th>
                      <th>패</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.strategies.map((item) => (
                      <tr key={item.name}>
                        <td data-label="전략">{item.name}</td>
                        <td data-label="매수">{item.buy_count}</td>
                        <td data-label="매도">{item.sell_count}</td>
                        <td data-label="실현 손익" className={pnlClass(item.realized_pnl)}>
                          {formatSignedWon(item.realized_pnl)}
                        </td>
                        <td data-label="승">{item.wins}</td>
                        <td data-label="패">{item.losses}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>

          <section className="section">
            <h2>월별</h2>
            {report.months.length === 0 ? <p className="empty">월별 체결이 없습니다.</p> : null}
            {report.months.length > 0 ? (
              <PeriodTable rows={report.months} label="월" />
            ) : null}
          </section>

          <section className="section">
            <h2>일별</h2>
            {report.days.length === 0 ? <p className="empty">일별 체결이 없습니다.</p> : null}
            {report.days.length > 0 ? <PeriodTable rows={report.days} label="날짜" /> : null}
          </section>

          <section className="section">
            <h2>거래 내역</h2>
            <div className="actions">
              <button type="button" onClick={onDownload} disabled={saving || report.trade_count === 0}>
                {saving ? "만드는 중" : "엑셀(CSV)로 내려받기"}
              </button>
              <span className="note">전체 {report.trade_count}건을 담습니다. 엑셀에서 바로 열 수 있습니다.</span>
            </div>
            {report.trade_count > report.trades.length ? (
              <p className="note">최근 {report.trades.length}건만 표시합니다. 합계는 전체 {report.trade_count}건입니다.</p>
            ) : null}
            {report.trades.length === 0 ? <p className="empty">체결이 없습니다.</p> : null}
            {report.trades.length > 0 ? (
              <div className="table-wrap">
                <table className="table history-table stack-on-narrow">
                  <thead>
                    <tr>
                      <th>시각</th>
                      <th>종목</th>
                      <th>구분</th>
                      <th>수량</th>
                      <th>가격</th>
                      <th>실현 손익</th>
                      <th>수수료·세금</th>
                      <th>전략</th>
                    </tr>
                  </thead>
                  <tbody>
                    {report.trades.map((item) => (
                      <tr key={item.id}>
                        <td data-label="시각">{formatTime(item.filled_at)}</td>
                        <td data-label="종목">
                          {item.symbol_name} {item.symbol_code}
                        </td>
                        <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                          {sideLabel(item.side)}
                        </td>
                        <td data-label="수량">{item.quantity}</td>
                        <td data-label="가격">{formatWon(item.price)}</td>
                        <td data-label="실현 손익" className={pnlClass(item.realized_pnl || 0)}>
                          {item.realized_pnl == null ? "—" : formatSignedWon(item.realized_pnl)}
                        </td>
                        <td data-label="수수료·세금">{formatWon(item.fee + item.tax)}</td>
                        <td data-label="전략">{item.strategy_name}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : null}
          </section>
        </>
      ) : null}
    </section>
  );
}

function PeriodTable({ rows, label }) {
  return (
    <div className="table-wrap">
      <table className="table history-table stack-on-narrow">
        <thead>
          <tr>
            <th>{label}</th>
            <th>매수</th>
            <th>매도</th>
            <th>매수 금액</th>
            <th>매도 금액</th>
            <th>실현 손익</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((item) => (
            <tr key={item.period}>
              <td data-label={label}>{item.period}</td>
              <td data-label="매수">{item.buy_count}</td>
              <td data-label="매도">{item.sell_count}</td>
              <td data-label="매수 금액">{formatWon(item.buy_amount)}</td>
              <td data-label="매도 금액">{formatWon(item.sell_amount)}</td>
              <td data-label="실현 손익" className={pnlClass(item.realized_pnl)}>
                {formatSignedWon(item.realized_pnl)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
