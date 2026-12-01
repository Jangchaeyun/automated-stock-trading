import { useEffect, useState } from "react";
import IndicatorPanel from "../components/IndicatorPanel.jsx";
import {
  createSampleCandles,
  createSampleSymbols,
  createSymbol,
  fetchCandles,
  fetchIndicators,
  fetchKisQuote,
  fetchStatus,
  fetchSymbols,
  hideSymbol,
  importKisDaily,
  toUserMessage,
} from "../services/api.js";

function formatNumber(value) {
  return new Intl.NumberFormat("ko-KR").format(value);
}

function formatBarTime(value, timeframe) {
  const options =
    timeframe === "1d"
      ? { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" }
      : {
          timeZone: "Asia/Seoul",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        };
  return new Intl.DateTimeFormat("ko-KR", options).format(new Date(value));
}

export default function MarketPage() {
  const [symbols, setSymbols] = useState(null);
  const [selected, setSelected] = useState("");
  const [timeframe, setTimeframe] = useState("1d");
  const [candles, setCandles] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");
  const [market, setMarket] = useState("KOSPI");
  const [indicators, setIndicators] = useState(null);
  const [indicatorError, setIndicatorError] = useState("");
  const [draft, setDraft] = useState({ maShort: "5", maLong: "20", rsiPeriod: "14" });
  const [applied, setApplied] = useState({ ma_short: 5, ma_long: 20, rsi_period: 14 });
  const [kisReady, setKisReady] = useState(false);
  const [kisQuote, setKisQuote] = useState(null);

  useEffect(() => {
    let ignore = false;
    fetchStatus()
      .then((data) => {
        if (!ignore) {
          setKisReady(data.kis_paper_ready || (data.live_switch_on && data.live_keys_ready));
        }
      })
      .catch(() => {
        if (!ignore) {
          setKisReady(false);
        }
      });
    return () => {
      ignore = true;
    };
  }, []);

  useEffect(() => {
    setKisQuote(null);
  }, [selected]);

  useEffect(() => {
    let ignore = false;
    fetchSymbols()
      .then((data) => {
        if (ignore) {
          return;
        }
        setSymbols(data);
        setSelected((current) => current || data[0]?.code || "");
      })
      .catch((loadError) => {
        if (!ignore) {
          setSymbols([]);
          setError(toUserMessage(loadError));
        }
      });
    return () => {
      ignore = true;
    };
  }, []);

  useEffect(() => {
    if (!selected) {
      setCandles(null);
      return undefined;
    }
    let ignore = false;
    setCandles(null);
    fetchCandles(selected, timeframe, 30)
      .then((page) => {
        if (!ignore) {
          setCandles(page);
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
  }, [selected, timeframe]);

  useEffect(() => {
    if (!selected) {
      setIndicators(null);
      return undefined;
    }
    let ignore = false;
    setIndicators(null);
    setIndicatorError("");
    fetchIndicators(selected, timeframe, applied)
      .then((data) => {
        if (!ignore) {
          setIndicators(data);
        }
      })
      .catch((loadError) => {
        if (!ignore) {
          setIndicatorError(toUserMessage(loadError));
        }
      });
    return () => {
      ignore = true;
    };
  }, [selected, timeframe, applied]);

  function applyIndicators(event) {
    event.preventDefault();
    const next = {
      ma_short: Number(draft.maShort),
      ma_long: Number(draft.maLong),
      rsi_period: Number(draft.rsiPeriod),
    };
    const values = [next.ma_short, next.ma_long, next.rsi_period];
    if (!values.every((value) => Number.isInteger(value) && value >= 2 && value <= 200)) {
      setIndicatorError("기간은 2 이상 200 이하의 정수로 입력해 주세요.");
      return;
    }
    setIndicatorError("");
    setApplied(next);
  }

  async function reloadSymbols(nextCode) {
    const data = await fetchSymbols();
    setSymbols(data);
    setSelected(nextCode);
    const page = await fetchCandles(nextCode, timeframe, 30);
    setCandles(page);
  }

  async function onCreate(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const created = await createSymbol({ code, name, market });
      setCode("");
      setName("");
      await reloadSymbols(created.code);
      setNotice(`${created.name} (${created.code}) 종목을 등록했습니다.`);
    } catch (createError) {
      setError(toUserMessage(createError));
    } finally {
      setBusy(false);
    }
  }

  async function onSampleSymbols() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const results = await createSampleSymbols();
      const first = results[0];
      await reloadSymbols(first.symbol_code);
      setNotice(first.note);
    } catch (sampleError) {
      setError(toUserMessage(sampleError));
    } finally {
      setBusy(false);
    }
  }

  async function onSampleCandles() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await createSampleCandles(selected);
      await reloadSymbols(selected);
      setNotice(`${result.note} 일봉 ${result.daily_stored}개, 분봉 ${result.minute_stored}개를 저장했습니다.`);
    } catch (sampleError) {
      setError(toUserMessage(sampleError));
    } finally {
      setBusy(false);
    }
  }

  async function onKisDaily() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await importKisDaily(selected);
      await reloadSymbols(selected);
      setNotice(`${result.note} ${result.first_day} ~ ${result.last_day}, 일봉 ${result.stored}개.`);
    } catch (kisError) {
      setError(toUserMessage(kisError));
    } finally {
      setBusy(false);
    }
  }

  async function onKisQuote() {
    setBusy(true);
    setError("");
    try {
      setKisQuote(await fetchKisQuote(selected));
    } catch (kisError) {
      setError(toUserMessage(kisError));
    } finally {
      setBusy(false);
    }
  }

  async function onHide(symbolCode) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await hideSymbol(symbolCode);
      const data = await fetchSymbols();
      setSymbols(data);
      setSelected(data[0]?.code || "");
      if (!data[0]) {
        setCandles(null);
      }
      setNotice("종목을 목록에서 숨겼습니다. 저장된 봉은 남아 있습니다.");
    } catch (hideError) {
      setError(toUserMessage(hideError));
    } finally {
      setBusy(false);
    }
  }

  const selectedSymbol = symbols?.find((item) => item.code === selected);

  return (
    <section className="market">
      <p className="note">샘플 봉과 샘플 종목의 가격은 실제 시장 체결가가 아닙니다.</p>

      <form className="form" onSubmit={onCreate}>
        <label>
          종목코드
          <input
            value={code}
            onChange={(event) => setCode(event.target.value)}
            inputMode="numeric"
            maxLength={6}
            placeholder="035420"
            required
          />
        </label>
        <label>
          종목명
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            placeholder="NAVER"
            required
          />
        </label>
        <label>
          시장
          <select value={market} onChange={(event) => setMarket(event.target.value)}>
            <option value="KOSPI">KOSPI</option>
            <option value="KOSDAQ">KOSDAQ</option>
            <option value="KRX">KRX</option>
          </select>
        </label>
        <button type="submit" className="primary" disabled={busy}>
          종목 등록
        </button>
      </form>

      <div className="actions">
        <button type="button" onClick={onSampleSymbols} disabled={busy}>
          샘플 종목 불러오기
        </button>
        <button type="button" onClick={onSampleCandles} disabled={busy || !selected}>
          선택 종목 샘플 봉 만들기
        </button>
        <button type="button" onClick={onKisDaily} disabled={busy || !selected || !kisReady}>
          KIS 일봉 가져오기
        </button>
        <button type="button" onClick={onKisQuote} disabled={busy || !selected || !kisReady}>
          KIS 현재가
        </button>
      </div>
      {!kisReady ? (
        <p className="note">KIS 키가 없어 한국투자증권 시세 버튼은 꺼져 있습니다. .env에 모의투자 키를 넣고 서버를 다시 켜면 열립니다.</p>
      ) : null}
      {kisQuote && kisQuote.symbol_code === selected ? (
        <p className="note">
          KIS {kisQuote.mode === "live" ? "실전" : "모의투자"} 현재가 {formatNumber(kisQuote.price)}원 (
          {formatBarTime(kisQuote.fetched_at, "1m")} 조회). 실시간이 아니라 조회 시점 값입니다.
        </p>
      ) : null}

      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}

      {symbols === null ? <p className="loading">종목을 불러오는 중</p> : null}
      {symbols && symbols.length === 0 ? <p className="empty">등록된 종목이 없습니다.</p> : null}

      {symbols && symbols.length > 0 ? (
        <div className="symbol-list">
          {symbols.map((item) => (
            <button
              type="button"
              key={item.code}
              aria-pressed={item.code === selected}
              onClick={() => setSelected(item.code)}
            >
              {item.name} {item.code}
              <span>
                일봉 {item.daily_count} · 분봉 {item.minute_count}
              </span>
            </button>
          ))}
        </div>
      ) : null}

      {selectedSymbol ? (
        <div className="candle-panel">
          <div className="panel-head">
            <h2>
              {selectedSymbol.name} {selectedSymbol.code}
            </h2>
            <div className="actions">
              <button type="button" aria-pressed={timeframe === "1d"} onClick={() => setTimeframe("1d")}>
                일봉
              </button>
              <button type="button" aria-pressed={timeframe === "1m"} onClick={() => setTimeframe("1m")}>
                분봉
              </button>
              <button type="button" onClick={() => onHide(selectedSymbol.code)} disabled={busy}>
                숨기기
              </button>
            </div>
          </div>

          <IndicatorPanel
            data={indicators}
            loading={Boolean(selected) && indicators === null && !indicatorError}
            error={indicatorError}
            draft={draft}
            onDraft={setDraft}
            onApply={applyIndicators}
            formatTime={(value) => formatBarTime(value, timeframe)}
          />

          {selected && (!candles || candles.timeframe !== timeframe || candles.symbol_code !== selected) ? (
            <p className="loading">봉을 불러오는 중</p>
          ) : null}
          {candles && candles.timeframe === timeframe && candles.symbol_code === selected && candles.total === 0 ? (
            <p className="empty">저장된 봉이 없습니다.</p>
          ) : null}
          {candles && candles.timeframe === timeframe && candles.symbol_code === selected && candles.total > 0 ? (
            <>
              <p className="note">
                저장된 {timeframe === "1d" ? "일봉" : "분봉"} {formatNumber(candles.total)}개 중 최근{" "}
                {formatNumber(candles.items.length)}개
              </p>
              <div className="table-wrap">
                <table className="table">
                  <caption>{timeframe === "1d" ? "일봉" : "분봉"}</caption>
                  <thead>
                    <tr>
                      <th>시각</th>
                      <th>시가</th>
                      <th>고가</th>
                      <th>저가</th>
                      <th>종가</th>
                      <th>거래량</th>
                    </tr>
                  </thead>
                  <tbody>
                    {candles.items.map((item) => (
                      <tr key={item.timestamp}>
                        <td>{formatBarTime(item.timestamp, timeframe)}</td>
                        <td>{formatNumber(item.open)}</td>
                        <td>{formatNumber(item.high)}</td>
                        <td>{formatNumber(item.low)}</td>
                        <td>{formatNumber(item.close)}</td>
                        <td>{formatNumber(item.volume)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
