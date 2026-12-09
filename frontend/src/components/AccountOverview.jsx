import { useCallback, useEffect, useRef, useState } from "react";
import AccountSwitch from "./AccountSwitch.jsx";
import { fetchAccountBalance, toUserMessage } from "../services/api.js";

const AUTO_SECONDS = 60;
const PERIODS = [
  { days: 1, label: "오늘" },
  { days: 7, label: "7일" },
  { days: 30, label: "30일" },
  { days: 90, label: "90일" },
];

function won(value) {
  return value == null ? "—" : `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function signedWon(value) {
  if (value == null) {
    return "—";
  }
  return `${value > 0 ? "+" : ""}${won(value)}`;
}

function rate(value) {
  if (value == null) {
    return "—";
  }
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function tone(value) {
  if (value > 0) {
    return "pnl-plus";
  }
  if (value < 0) {
    return "pnl-minus";
  }
  return "";
}

function clock(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

export default function AccountOverview({ paperOpen, liveOpen }) {
  const [target, setTarget] = useState(paperOpen ? "paper" : "live");
  const [days, setDays] = useState(30);
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [auto, setAuto] = useState(false);

  const latest = useRef(0);

  const load = useCallback(async () => {
    const request = latest.current + 1;
    latest.current = request;
    setLoading(true);
    setError("");
    try {
      const next = await fetchAccountBalance(target, days);
      if (latest.current === request) {
        setData(next);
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
  }, [target, days]);

  useEffect(() => {
    setData((current) => (current && current.target === target ? current : null));
    load();
  }, [load, target]);

  useEffect(() => {
    if (!auto) {
      return undefined;
    }
    const timer = setInterval(load, AUTO_SECONDS * 1000);
    return () => clearInterval(timer);
  }, [auto, load]);

  if (!paperOpen && !liveOpen) {
    return (
      <section className="section account-overview">
        <h2>계좌 잔고</h2>
        <p className="empty">KIS 계좌가 연결되어 있지 않습니다. .env에 KIS 모의 키를 넣고 주문 경로를 KIS로 바꾸면 실제 잔고가 보입니다.</p>
      </section>
    );
  }

  const stale = data && data.target !== target;
  const holdingNames = data?.holdings?.length
    ? data.holdings.map((item) => item.name || item.code).join(", ")
    : null;
  // 앱 체결 기록 기준(전량 매도해도 이름 유지). 없으면 보유 잔고의 오늘 수량으로 보조.
  const todayBuyNames =
    (data?.today_buy_names || []).join(", ") ||
    (data?.holdings || [])
      .filter((item) => item.today_buy_qty > 0)
      .map((item) => item.name || item.code)
      .join(", ");
  const todaySellNames =
    (data?.today_sell_names || []).join(", ") ||
    (data?.holdings || [])
      .filter((item) => item.today_sell_qty > 0)
      .map((item) => item.name || item.code)
      .join(", ");
  const cards = data
    ? [
        { label: "총자산", value: won(data.total_asset), hint: `순자산 ${won(data.net_asset)}` },
        { label: "주문 가능 금액", value: won(data.orderable_cash), hint: "KIS 매수가능조회(시장가)" },
        { label: "예수금", value: won(data.deposit), hint: `D+2 ${won(data.settlement_cash)}` },
        { label: "매입금액", value: won(data.purchase_amount) },
        { label: "평가금액", value: won(data.eval_amount) },
        {
          label: "평가손익",
          value: signedWon(data.eval_pnl),
          hint: rate(data.eval_return_rate),
          className: tone(data.eval_pnl),
        },
        {
          label: `실현손익(${PERIODS.find((item) => item.days === days)?.label || `${days}일`})`,
          value: signedWon(data.realized_pnl),
          hint: data.realized_rate == null ? "수익률 미제공" : rate(data.realized_rate),
          className: tone(data.realized_pnl || 0),
        },
        {
          label: "전일 대비 자산",
          value: signedWon(data.asset_change),
          hint: rate(data.asset_change_rate),
          className: tone(data.asset_change),
        },
        {
          label: "보유 종목",
          value: `${data.holding_count}개`,
          hint: holdingNames || "보유 없음",
        },
      ]
    : [];

  return (
    <section className={`section account-overview ${target === "live" ? "is-live" : ""}`}>
      <div className="overview-head">
        <h2>계좌 잔고</h2>
        <AccountSwitch value={target} onChange={setTarget} liveOpen={liveOpen} disabled={loading || !paperOpen} />
        <div className="period-switch" role="group" aria-label="실현손익 기간">
          {PERIODS.map((item) => (
            <button key={item.days} type="button" aria-pressed={item.days === days} onClick={() => setDays(item.days)} disabled={loading}>
              {item.label}
            </button>
          ))}
        </div>
        <button type="button" onClick={load} disabled={loading}>
          {loading ? "조회 중" : "새로고침"}
        </button>
        <label className="auto-refresh">
          <input type="checkbox" checked={auto} onChange={(event) => setAuto(event.target.checked)} />
          {AUTO_SECONDS}초마다 자동 갱신
        </label>
      </div>
      <p className="note refresh-state" aria-live="polite">
        {target === "live" ? "실전 계좌" : "모의투자 계좌"}
        {data && !stale ? ` ${data.account} · 조회 ${clock(data.fetched_at)}` : ""}
        {loading ? " · 조회 중…" : ""}
        {error ? " · 마지막 조회 실패" : ""}
        {auto ? ` · 자동 갱신 켜짐` : ""}
      </p>
      {error ? (
        <p className="banner" role="alert">
          {error}
          {data && !stale ? " 아래는 이전에 받은 잔고입니다." : ""}
        </p>
      ) : null}
      {!data && loading ? <p className="loading">KIS 잔고를 불러오는 중</p> : null}
      {data && !stale ? (
        <>
          <div className="grid">
            {cards.map((card) => (
              <article className="card" key={card.label}>
                <p className="card-label">{card.label}</p>
                <p className={`card-value ${card.className || ""}`}>{card.value}</p>
                {card.hint ? <p className="card-hint">{card.hint}</p> : null}
              </article>
            ))}
          </div>
          <p className="note">
            오늘 매수 {won(data.today_buy_amount)}
            {todayBuyNames ? ` (${todayBuyNames})` : ""} · 오늘 매도 {won(data.today_sell_amount)}
            {todaySellNames ? ` (${todaySellNames})` : ""} · 오늘 비용 {won(data.today_cost)} · 실현손익 기준:{" "}
            {data.realized_source} ({data.realized_start} ~ {data.realized_end})
          </p>
          {data.notes.length > 0 ? (
            <ul className="notes">
              {data.notes.map((item, index) => (
                <li key={`${item}-${index}`}>{item}</li>
              ))}
            </ul>
          ) : null}
          <h3>보유 종목 상세</h3>
          {data.holdings.length === 0 ? <p className="empty">KIS 계좌에 보유 종목이 없습니다.</p> : null}
          {data.holdings.length > 0 ? (
            <div className="table-wrap">
              <table className="table holdings-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>종목</th>
                    <th>보유</th>
                    <th>매도가능</th>
                    <th>평균가</th>
                    <th>현재가</th>
                    <th>등락률</th>
                    <th>매입금액</th>
                    <th>평가금액</th>
                    <th>평가손익</th>
                    <th>수익률</th>
                    <th>비중</th>
                    <th>오늘 매수/매도</th>
                  </tr>
                </thead>
                <tbody>
                  {data.holdings.map((item) => (
                    <tr key={item.code}>
                      <td data-label="종목">
                        {item.name} {item.code}
                      </td>
                      <td data-label="보유">{item.quantity}</td>
                      <td data-label="매도가능">{item.orderable}</td>
                      <td data-label="평균가">{won(item.avg_price)}</td>
                      <td data-label="현재가">{won(item.last_price)}</td>
                      <td data-label="등락률" className={tone(item.change_rate)}>
                        {rate(item.change_rate)}
                      </td>
                      <td data-label="매입금액">{won(item.purchase_amount)}</td>
                      <td data-label="평가금액">{won(item.eval_amount)}</td>
                      <td data-label="평가손익" className={tone(item.pnl)}>
                        {signedWon(item.pnl)}
                      </td>
                      <td data-label="수익률" className={tone(item.pnl_rate)}>
                        {rate(item.pnl_rate)}
                      </td>
                      <td data-label="비중">{item.weight.toFixed(2)}%</td>
                      <td data-label="오늘 매수/매도">
                        {item.today_buy_qty} / {item.today_sell_qty}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
