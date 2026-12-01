import { useEffect, useState } from "react";
import StockChart from "../components/StockChart.jsx";
import {
  addWatch,
  fetchStockChart,
  fetchStockQuote,
  fetchWatchlist,
  refreshStockMaster,
  removeWatch,
  searchStocks,
  toUserMessage,
} from "../services/api.js";
import { useRealtime } from "../services/realtime.js";

const REALTIME_STATES = {
  idle: "대기",
  connecting: "연결 중",
  connected: "연결됨",
  error: "오류",
};

function formatNumber(value) {
  return new Intl.NumberFormat("ko-KR").format(value);
}

function formatAmount(value) {
  if (value >= 100_000_000) {
    return `${formatNumber(Math.round(value / 100_000_000))}억원`;
  }
  return `${formatNumber(value)}원`;
}

function formatTime(value) {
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

function formatDay(value) {
  return new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date(value));
}

function changeClass(value) {
  if (value > 0) {
    return "pnl-plus";
  }
  return value < 0 ? "pnl-minus" : "";
}

function flagsOf(item) {
  const flags = [];
  if (item.halted) {
    flags.push("거래정지");
  }
  if (item.liquidation) {
    flags.push("정리매매");
  }
  if (item.administrative) {
    flags.push("관리종목");
  }
  if (item.warning) {
    flags.push(item.warning);
  }
  return flags.join(" · ");
}

export default function StockPage({ onOrder }) {
  const [query, setQuery] = useState("");
  const [market, setMarket] = useState("");
  const [results, setResults] = useState(null);
  const [masterInfo, setMasterInfo] = useState(null);
  const [watchlist, setWatchlist] = useState(null);
  const [selected, setSelected] = useState("");
  const [quote, setQuote] = useState(null);
  const [candles, setCandles] = useState(null);
  const [detailError, setDetailError] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const realtime = useRealtime(quote ? [quote.code] : []);

  function loadWatchlist() {
    return fetchWatchlist()
      .then(setWatchlist)
      .catch((loadError) => {
        setWatchlist([]);
        setError(toUserMessage(loadError));
      });
  }

  useEffect(() => {
    loadWatchlist();
  }, []);

  async function loadDetail(code) {
    setSelected(code);
    setQuote(null);
    setCandles(null);
    setDetailError("");
    const [quoteResult, candleResult] = await Promise.allSettled([fetchStockQuote(code), fetchStockChart(code)]);
    if (quoteResult.status === "fulfilled") {
      setQuote(quoteResult.value);
    }
    if (candleResult.status === "fulfilled") {
      setCandles(candleResult.value);
    }
    const failures = [quoteResult, candleResult].filter((item) => item.status === "rejected");
    if (failures.length > 0) {
      setDetailError(failures.map((item) => toUserMessage(item.reason)).join(" "));
    }
  }

  async function onSearch(event) {
    event.preventDefault();
    if (!query.trim()) {
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const found = await searchStocks(query.trim(), market);
      setResults(found.items);
      setMasterInfo({ updatedAt: found.master_updated_at, note: found.note });
      await loadWatchlist();
    } catch (searchError) {
      setError(toUserMessage(searchError));
    } finally {
      setBusy(false);
    }
  }

  async function onRefreshMaster() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await refreshStockMaster();
      setMasterInfo({ updatedAt: result.updated_at, note: "" });
      setNotice(`종목 마스터를 새로 받았습니다. 코스피 ${formatNumber(result.counts.KOSPI)}개, 코스닥 ${formatNumber(result.counts.KOSDAQ)}개.`);
    } catch (refreshError) {
      setError(toUserMessage(refreshError));
    } finally {
      setBusy(false);
    }
  }

  async function onToggleWatch(code, watched) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (watched) {
        await removeWatch(code);
        setNotice(`${code}를 관심종목에서 뺐습니다.`);
      } else {
        await addWatch(code);
        setNotice(`${code}를 관심종목에 넣었습니다. 시세·신호·주문 화면에서 쓸 수 있습니다.`);
      }
      await loadWatchlist();
      setResults((current) => current && current.map((item) => (item.code === code ? { ...item, watchlisted: !watched } : item)));
      setQuote((current) => (current && current.code === code ? { ...current, watchlisted: !watched } : current));
    } catch (watchError) {
      setError(toUserMessage(watchError));
    } finally {
      setBusy(false);
    }
  }

  const tradable = quote?.tradability;
  const live = realtime.ticks[selected] || null;
  const realtimeNotice = realtime.notices[selected] || null;
  const shown =
    quote && live
      ? {
          ...quote,
          price: live.price,
          change: live.change,
          change_rate: live.change_rate,
          volume: live.acc_volume,
          trade_amount: live.acc_amount,
          open: live.open,
          high: live.high,
          low: live.low,
        }
      : quote;
  const selectedName =
    quote?.name || [...(results || []), ...(watchlist || [])].find((item) => item.code === selected)?.name || "";

  return (
    <section className="market stocks">
      <form className="form stock-search" onSubmit={onSearch}>
        <label>
          종목명 또는 코드
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="삼성전자, 005930" maxLength={40} required />
        </label>
        <label>
          시장
          <select value={market} onChange={(event) => setMarket(event.target.value)}>
            <option value="">전체</option>
            <option value="KOSPI">KOSPI</option>
            <option value="KOSDAQ">KOSDAQ</option>
          </select>
        </label>
        <button type="submit" className="primary" disabled={busy}>
          검색
        </button>
        <button type="button" onClick={onRefreshMaster} disabled={busy}>
          마스터 새로 받기
        </button>
      </form>
      <p className="note">
        종목 목록은 한국투자증권 종목 마스터 파일(코스피·코스닥)이며 하루 한 번 새로 받습니다.
        {masterInfo?.updatedAt ? ` 받은 시각 ${formatTime(masterInfo.updatedAt)}.` : ""}
        {" "}목록의 기준가·전일 거래량은 마스터 값이고, 현재가는 종목을 누르면 KIS에서 조회합니다.
      </p>
      {masterInfo?.note ? <p className="note">{masterInfo.note}</p> : null}

      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <div className="section">
        <h2>관심종목</h2>
        {watchlist === null ? <p className="loading">불러오는 중</p> : null}
        {watchlist && watchlist.length === 0 ? <p className="empty">관심종목이 없습니다. 검색해서 넣어 주세요.</p> : null}
        {watchlist && watchlist.length > 0 ? (
          <div className="symbol-list">
            {watchlist.map((item) => (
              <button type="button" key={item.code} aria-pressed={item.code === selected} onClick={() => loadDetail(item.code)}>
                {item.name} {item.code}
                <span>
                  {item.market}
                  {item.kind ? ` · ${item.kind}` : ""} · 저장 일봉 {item.daily_count}
                  {item.in_master ? "" : " · 마스터에 없음"}
                </span>
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {results ? (
        <div className="section">
          <h2>검색 결과 {results.length}개</h2>
          {results.length === 0 ? <p className="empty">맞는 종목이 없습니다.</p> : null}
          {results.length > 0 ? (
            <div className="table-wrap">
              <table className="table stock-table">
                <thead>
                  <tr>
                    <th>종목</th>
                    <th>시장</th>
                    <th>구분</th>
                    <th>기준가</th>
                    <th>전일 거래량</th>
                    <th>시가총액</th>
                    <th>상태</th>
                    <th>관심</th>
                  </tr>
                </thead>
                <tbody>
                  {results.map((item) => (
                    <tr key={item.code} className={item.code === selected ? "selected-row" : ""}>
                      <td>
                        <button type="button" className="link" onClick={() => loadDetail(item.code)}>
                          {item.name} <span className="note">{item.code}</span>
                        </button>
                      </td>
                      <td>{item.market}</td>
                      <td>{item.kind}</td>
                      <td>{formatNumber(item.base_price)}</td>
                      <td>{formatNumber(item.previous_volume)}</td>
                      <td>{item.market_cap ? `${formatNumber(item.market_cap)}억` : "-"}</td>
                      <td className={flagsOf(item) ? "pnl-minus" : ""}>{flagsOf(item) || "정상"}</td>
                      <td>
                        <button type="button" onClick={() => onToggleWatch(item.code, item.watchlisted)} disabled={busy}>
                          {item.watchlisted ? "빼기" : "넣기"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </div>
      ) : null}

      {selected ? (
        <div className="candle-panel">
          <div className="panel-head">
            <h2>
              {selectedName} {selected}
            </h2>
            <div className="actions">
              <button type="button" onClick={() => loadDetail(selected)} disabled={busy}>
                다시 조회
              </button>
              {quote ? (
                <button type="button" onClick={() => onToggleWatch(quote.code, quote.watchlisted)} disabled={busy}>
                  {quote.watchlisted ? "관심종목 빼기" : "관심종목 넣기"}
                </button>
              ) : null}
              {quote?.watchlisted ? (
                <button type="button" className="primary" onClick={() => onOrder(quote.code)} disabled={!tradable?.can_buy && !tradable?.can_sell}>
                  주문 화면으로
                </button>
              ) : null}
            </div>
          </div>
          {detailError ? (
            <p className="banner" role="alert">
              {detailError}
            </p>
          ) : null}
          {!quote && !detailError ? <p className="loading">KIS 현재가를 조회하는 중</p> : null}
          {quote ? (
            <>
              <div className="grid">
                <section className="card">
                  <p className="card-label">
                    현재가 · {quote.market} {quote.kind}
                  </p>
                  <p className="card-value">{formatNumber(shown.price)}원</p>
                  <p className={changeClass(shown.change)}>
                    {shown.change > 0 ? "+" : ""}
                    {formatNumber(shown.change)}원 ({shown.change_rate > 0 ? "+" : ""}
                    {shown.change_rate.toFixed(2)}%)
                  </p>
                </section>
                <section className="card">
                  <p className="card-label">거래량 · 거래대금</p>
                  <p className="card-value">{formatNumber(shown.volume)}주</p>
                  <p>{formatAmount(shown.trade_amount)}</p>
                </section>
                <section className={`card ${tradable.can_buy && tradable.can_sell ? "tone-ok" : "tone-warn"}`}>
                  <p className="card-label">주문 가능 여부</p>
                  <p className="card-value">
                    매수 {tradable.can_buy ? "가능" : "불가"} · 매도 {tradable.can_sell ? "가능" : "불가"}
                  </p>
                  {tradable.blocks.map((text) => (
                    <p key={text} className="pnl-minus">
                      {text}
                    </p>
                  ))}
                  {tradable.notices.map((text) => (
                    <p key={text}>{text}</p>
                  ))}
                </section>
              </div>
              <p className="note">
                시가 {formatNumber(shown.open)} · 고가 {formatNumber(shown.high)} · 저가 {formatNumber(shown.low)} · 상한가{" "}
                {formatNumber(quote.upper_limit)} · 하한가 {formatNumber(quote.lower_limit)} · 호가단위 {formatNumber(quote.tick_size)}원
              </p>
              <p className="note">
                {live
                  ? `KIS 실시간 체결 ${live.time.slice(0, 2)}:${live.time.slice(2, 4)}:${live.time.slice(4, 6)} 기준입니다.`
                  : `KIS ${quote.mode === "live" ? "실전" : "모의투자"} 시세, ${formatTime(quote.fetched_at)} 조회 값입니다.`}
                {quote.watchlisted ? "" : " 주문하려면 먼저 관심종목에 넣어 주세요."}
              </p>
              <p className={`note realtime-state realtime-${realtime.status?.state || "idle"}`}>
                실시간: {REALTIME_STATES[realtime.status?.state] || "연결 준비 중"}
                {realtime.status?.message ? ` · ${realtime.status.message}` : ""}
                {realtimeNotice ? ` · 구독 ${realtimeNotice.ok ? "완료" : "실패"}(${realtimeNotice.message})` : ""}
                {realtime.status?.state === "connected" && !live ? " · 아직 받은 체결이 없습니다. 장중(09:00~15:30)에만 들어옵니다." : ""}
                {realtime.error ? ` · ${realtime.error}` : ""}
              </p>
            </>
          ) : null}
          {candles ? (
            <>
              {candles.bars.length > 0 ? <StockChart chart={candles} tick={live} /> : <p className="empty">일봉이 없습니다.</p>}
              <p className="note">
                일봉 {candles.bars.length}개
                {candles.bars.length > 0 ? `(마지막 봉 ${formatDay(candles.bars[candles.bars.length - 1].timestamp)})` : ""}. {candles.note} 지표는 조회 시점 일봉으로 계산했고, 실시간 체결은 마지막 봉과 거래량만
                바꿉니다.
              </p>
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
