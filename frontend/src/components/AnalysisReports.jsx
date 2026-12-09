import { useEffect, useState } from "react";
import { createReport, fetchReports, toUserMessage } from "../services/api.js";

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function pnlClass(value) {
  if (value > 0) return "pnl-plus";
  if (value < 0) return "pnl-minus";
  return "";
}

function periodLabel(period) {
  return period === "weekly" ? "주간" : "일일";
}

export default function AnalysisReports({ target }) {
  const [items, setItems] = useState(null);
  const [selectedId, setSelectedId] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");

  useEffect(() => {
    let ignore = false;
    setItems(null);
    setSelectedId(null);
    setError("");
    fetchReports(target)
      .then((rows) => {
        if (ignore) return;
        setItems(rows);
        setSelectedId(rows[0]?.id ?? null);
      })
      .catch((loadError) => {
        if (!ignore) setError(toUserMessage(loadError));
      });
    return () => {
      ignore = true;
    };
  }, [target]);

  async function onCreate(period) {
    setBusy(period);
    setError("");
    try {
      const saved = await createReport(target, period);
      const rows = await fetchReports(target);
      setItems(rows);
      setSelectedId(saved.id);
    } catch (createError) {
      setError(toUserMessage(createError));
    } finally {
      setBusy("");
    }
  }

  const selected = items?.find((item) => item.id === selectedId) || null;

  return (
    <section className="section">
      <h2>분석 리포트</h2>
      <p className="note">
        평일 15:00~15:25에 오늘 리포트를 자동으로 만듭니다. 금요일이면 이번 주 리포트도 만듭니다. 체결이나 신호가 있을 때만
        알림이 가고, 여기서는 주문하지 않습니다.
      </p>
      <div className="actions">
        <button type="button" className="primary" onClick={() => onCreate("daily")} disabled={busy !== ""}>
          {busy === "daily" ? "만드는 중" : "오늘 리포트 만들기"}
        </button>
        <button type="button" onClick={() => onCreate("weekly")} disabled={busy !== ""}>
          {busy === "weekly" ? "만드는 중" : "이번 주 리포트 만들기"}
        </button>
      </div>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {items === null && !error ? <p className="loading">리포트를 불러오는 중</p> : null}
      {items && items.length === 0 ? <p className="empty">아직 만든 리포트가 없습니다.</p> : null}
      {items && items.length > 0 ? (
        <div className="report-list" role="list">
          {items.map((item) => (
            <button
              key={item.id}
              type="button"
              role="listitem"
              aria-pressed={item.id === selectedId}
              onClick={() => setSelectedId(item.id)}
            >
              <span>{periodLabel(item.period)}</span>
              <span>{item.report_on}</span>
              <span className={pnlClass(item.realized_pnl)}>{formatSignedWon(item.realized_pnl)}</span>
            </button>
          ))}
        </div>
      ) : null}
      {selected ? <pre className="report-body">{selected.body}</pre> : null}
    </section>
  );
}
