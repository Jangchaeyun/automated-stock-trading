import { useCallback, useEffect, useRef, useState } from "react";
import { fetchExitWatch, runExits, toUserMessage } from "../services/api.js";

const REFRESH_MS = 60000;
const STATE_TONES = { stop: "is-blocked", take: "is-ok", selling: "", gave_up: "is-blocked", unregistered: "is-blocked" };
const ORDER_STATUS = {
  sending: "보내는 중",
  submitted: "접수",
  partial: "일부 체결",
  filled: "체결",
  rejected: "거절",
  cancelled: "취소",
  cancel_requested: "취소 요청",
  unknown: "결과 확인 필요",
};

function won(value) {
  return value == null ? "—" : `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function clock(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

export default function ExitWatch({ target, onRun }) {
  const [watch, setWatch] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [result, setResult] = useState([]);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const request = latest.current + 1;
    latest.current = request;
    setLoading(true);
    try {
      const next = await fetchExitWatch(target);
      if (latest.current === request) {
        setWatch(next);
        setError("");
      }
    } catch (loadError) {
      if (latest.current === request) {
        setError(toUserMessage(loadError));
      }
    } finally {
      if (latest.current === request) {
        setLoading(false);
      }
    }
  }, [target]);

  useEffect(() => {
    setWatch(null);
    setResult([]);
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  async function onCheck() {
    setBusy(true);
    setError("");
    setResult([]);
    try {
      const run = await runExits(target);
      const messages = [...run.orders.map((item) => item.message), ...run.notes];
      setResult(messages.length > 0 ? messages : ["손절·익절 기준에 닿은 보유 종목이 없습니다. 주문은 내지 않았습니다."]);
      await load();
      onRun?.();
    } catch (runError) {
      setError(toUserMessage(runError));
    } finally {
      setBusy(false);
    }
  }

  const isLive = target === "live";

  return (
    <section className="section">
      <h2>손절·익절 감시</h2>
      <p className="note">
        {watch
          ? `손절 ${watch.stop_loss_percent ?? "—"}% · 익절 ${watch.take_profit_percent ?? "—"}%. ${watch.notes.join(" ")}`
          : "보유 종목을 불러오는 중입니다."}{" "}
        체결 확인 전 매도 주문이 있으면 다시 내지 않고, 거절되면 하루 3번까지만 다시 냅니다.
      </p>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      <div className="actions">
        <button type="button" onClick={load} disabled={loading || busy}>
          {loading ? "불러오는 중" : "새로고침"}
        </button>
        <button type="button" className="primary" onClick={onCheck} disabled={busy || loading || isLive}>
          지금 손절·익절 확인
        </button>
        {watch ? <span className="card-hint">조회 {clock(watch.fetched_at)}</span> : null}
      </div>
      {isLive ? <p className="note">실전 계좌는 보기만 합니다. 실전 손절·익절 주문은 9단계에서 이중 확인과 함께 엽니다.</p> : null}
      {result.length > 0 ? (
        <ul className="notes">
          {result.map((item, index) => (
            <li key={`${item}-${index}`}>{item}</li>
          ))}
        </ul>
      ) : null}
      {watch && watch.items.length === 0 ? <p className="empty">보유 종목이 없습니다.</p> : null}
      {watch && watch.items.length > 0 ? (
        <div className="table-wrap">
          <table className="table order-table stack-on-narrow">
            <thead>
              <tr>
                <th>종목</th>
                <th>보유(주문가능)</th>
                <th>평균 매입가</th>
                <th>현재가</th>
                <th>수익률</th>
                <th>손절가</th>
                <th>익절가</th>
                <th className="reason">상태</th>
              </tr>
            </thead>
            <tbody>
              {watch.items.map((item) => (
                <tr key={item.code}>
                  <td data-label="종목">
                    {item.name} {item.code}
                  </td>
                  <td data-label="보유(주문가능)">
                    {item.quantity}({item.orderable})
                  </td>
                  <td data-label="평균 매입가">{won(item.avg_price)}</td>
                  <td data-label="현재가">{won(item.last_price)}</td>
                  <td data-label="수익률" className={item.pnl_rate > 0 ? "side-buy" : item.pnl_rate < 0 ? "side-sell" : ""}>
                    {item.pnl_rate == null ? "—" : `${item.pnl_rate > 0 ? "+" : ""}${item.pnl_rate}%`}
                  </td>
                  <td data-label="손절가">{won(item.stop_price)}</td>
                  <td data-label="익절가">{won(item.take_price)}</td>
                  <td className="reason" data-label="상태">
                    <span className={`exit-state ${STATE_TONES[item.state] || ""}`}>{item.state_label}</span>
                    {item.note ? ` ${item.note}` : ""}
                    {item.last_exit ? ` (오늘 마지막 손절·익절 주문 #${item.last_exit.id}: ${ORDER_STATUS[item.last_exit.status] || item.last_exit.status})` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
