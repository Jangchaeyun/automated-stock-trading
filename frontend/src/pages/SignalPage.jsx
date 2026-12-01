import { useEffect, useRef, useState } from "react";
import BacktestCompare from "../components/BacktestCompare.jsx";
import BacktestResult from "../components/BacktestResult.jsx";
import {
  compareBacktests,
  createBacktest,
  createSignals,
  fetchSignals,
  fetchStrategy,
  fetchSymbols,
  toUserMessage,
  updateStrategy,
} from "../services/api.js";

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

function sideLabel(side) {
  return side === "buy" ? "매수" : "매도";
}

// 현재 설정을 일반 사용자가 읽을 수 있는 한 문장으로 풀어 쓴다.
function describeStrategy(form) {
  if (!form.enabled) {
    return "전략이 꺼져 있어 신호를 만들지 않습니다.";
  }
  const head = form.auto_select
    ? "자동 선택 켜짐: 종목마다 과거 성적이 가장 좋은 이평 설정을 골라 씁니다. 아래 값은 고를 수 없을 때 쓰는 기본값입니다. "
    : "";
  const unit = form.timeframe === "1d" ? "일" : "분";
  const parts = [
    `${form.ma_short}${unit} 평균선이 ${form.ma_long}${unit} 평균선을 위로 뚫으면 매수, 아래로 뚫으면 매도 신호로 봅니다.`,
  ];
  parts.push(
    form.use_rsi_filter
      ? `RSI가 ${form.rsi_oversold} 이하일 때만 매수하고, ${form.rsi_overbought} 이상일 때만 매도합니다.`
      : "과열·침체 구간은 따지지 않습니다.",
  );
  parts.push(
    form.use_volume_filter
      ? `거래량이 평소의 ${form.volume_ratio_min}배 이상일 때만 신호로 봅니다.`
      : "거래량은 따지지 않습니다.",
  );
  return head + parts.join(" ");
}

const EMPTY_FORM = {
  enabled: true,
  timeframe: "1d",
  ma_short: "5",
  ma_long: "20",
  rsi_period: "14",
  rsi_oversold: "30",
  rsi_overbought: "70",
  use_rsi_filter: true,
  volume_period: "20",
  volume_ratio_min: "1",
  use_volume_filter: false,
  auto_select: false,
};

export default function SignalPage() {
  const [symbols, setSymbols] = useState(null);
  const [selected, setSelected] = useState("");
  const [form, setForm] = useState(EMPTY_FORM);
  const [signals, setSignals] = useState(null);
  const [skipped, setSkipped] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [backtest, setBacktest] = useState(null);
  const [comparison, setComparison] = useState(null);
  const [busy, setBusy] = useState(false);
  const requestId = useRef(0);

  useEffect(() => {
    let ignore = false;
    Promise.all([fetchStrategy(), fetchSymbols()])
      .then(([strategy, items]) => {
        if (ignore) {
          return;
        }
        setForm({
          enabled: strategy.enabled,
          timeframe: strategy.timeframe,
          ma_short: String(strategy.ma_short),
          ma_long: String(strategy.ma_long),
          rsi_period: String(strategy.rsi_period),
          rsi_oversold: String(strategy.rsi_oversold),
          rsi_overbought: String(strategy.rsi_overbought),
          use_rsi_filter: strategy.use_rsi_filter,
          volume_period: String(strategy.volume_period),
          volume_ratio_min: String(strategy.volume_ratio_min),
          use_volume_filter: strategy.use_volume_filter,
          auto_select: strategy.auto_select,
        });
        setSymbols(items);
        setSelected(items[0]?.code || "");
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
      setSignals(null);
      setSkipped([]);
      setNotice("");
      setBacktest(null);
      setComparison(null);
      return undefined;
    }
    setNotice("");
    setBacktest(null);
    setComparison(null);
    const current = requestId.current + 1;
    requestId.current = current;
    fetchSignals(selected)
      .then((items) => {
        if (requestId.current === current) {
          setSignals(items);
          setSkipped([]);
        }
      })
      .catch((loadError) => {
        if (requestId.current === current) {
          setError(toUserMessage(loadError));
        }
      });
    return () => {
      if (requestId.current === current) {
        requestId.current += 1;
      }
    };
  }, [selected]);

  function updateField(key, value) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function payload() {
    return {
      enabled: form.enabled,
      timeframe: form.timeframe,
      ma_short: Number(form.ma_short),
      ma_long: Number(form.ma_long),
      rsi_period: Number(form.rsi_period),
      rsi_oversold: Number(form.rsi_oversold),
      rsi_overbought: Number(form.rsi_overbought),
      use_rsi_filter: form.use_rsi_filter,
      volume_period: Number(form.volume_period),
      volume_ratio_min: Number(form.volume_ratio_min),
      use_volume_filter: form.use_volume_filter,
      auto_select: form.auto_select,
    };
  }

  async function onCalculate(event) {
    event.preventDefault();
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    const current = requestId.current + 1;
    requestId.current = current;
    const code = selected;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await updateStrategy(payload());
      const result = await createSignals(code);
      if (requestId.current !== current) {
        return;
      }
      setSignals(result.signals);
      setSkipped(result.skipped);
      setNotice(`신호 ${result.saved}건을 저장했습니다. 제외된 돌파는 ${result.skipped.length}건입니다.`);
    } catch (calculateError) {
      setError(toUserMessage(calculateError));
    } finally {
      setBusy(false);
    }
  }

  async function onBacktest() {
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    const current = requestId.current + 1;
    requestId.current = current;
    const code = selected;
    setBusy(true);
    setError("");
    try {
      await updateStrategy(payload());
      const result = await createBacktest(code);
      if (requestId.current !== current) {
        return;
      }
      setBacktest(result);
    } catch (backtestError) {
      setError(toUserMessage(backtestError));
    } finally {
      setBusy(false);
    }
  }

  async function onCompare() {
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    const current = requestId.current + 1;
    requestId.current = current;
    const code = selected;
    setBusy(true);
    setError("");
    try {
      await updateStrategy(payload());
      const result = await compareBacktests(code);
      if (requestId.current !== current) {
        return;
      }
      setComparison(result);
    } catch (compareError) {
      setError(toUserMessage(compareError));
    } finally {
      setBusy(false);
    }
  }

﻿  const buyCount = signals ? signals.filter((item) => item.side === "buy").length : 0;
  const sellCount = signals ? signals.filter((item) => item.side === "sell").length : 0;

  return (
    <section className="signals">
      <div className="signal-guide">
        <p className="signal-guide-title">이 화면은 무엇을 하나요?</p>
        <p className="note">
          주가의 흐름을 보고 <strong>언제 사고 언제 팔지</strong>를 알려 줍니다. 주문은 나가지 않고, 신호 목록만 만듭니다.
        </p>
        <p className="note">
          짧은 평균선이 긴 평균선을 아래에서 위로 뚫으면 <strong>매수</strong> 신호, 위에서 아래로 뚫으면 <strong>매도</strong> 신호입니다.
        </p>
        <p className="signal-current">
          <span className="signal-current-label">지금 설정</span>
          {describeStrategy(form)}
        </p>
      </div>

      <h3 className="signal-step">1. 종목 고르기</h3>
      {symbols === null ? <p className="loading">종목을 불러오는 중</p> : null}
      {symbols && symbols.length === 0 ? <p className="empty">등록된 종목이 없습니다. 시세 화면에서 종목을 등록해 주세요.</p> : null}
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
            </button>
          ))}
        </div>
      ) : null}

      <h3 className="signal-step">2. 신호 찾기</h3>
      <form className="signal-run" onSubmit={onCalculate}>
        <label className="check">
          <input
            type="checkbox"
            checked={form.auto_select}
            onChange={(event) => updateField("auto_select", event.target.checked)}
          />
          AI가 알아서 고르기
        </label>
        <p className="field-hint">
          켜면 종목마다 과거 성적이 가장 좋은 이평 설정을 골라 신호를 만듭니다. 과거 결과일 뿐 앞으로의 수익을 보장하지 않습니다.
        </p>
        <label className="check">
          <input type="checkbox" checked={form.enabled} onChange={(event) => updateField("enabled", event.target.checked)} />
          이 전략 사용
        </label>
        <p className="field-hint">끄면 신호를 만들지 않습니다.</p>
        <div className="signal-actions">
          <button type="submit" className="primary" disabled={busy || !selected}>
            신호 찾기
          </button>
          <button type="button" disabled={busy || !selected} onClick={onBacktest}>
            과거 성적 보기
          </button>
          <button type="button" disabled={busy || !selected} onClick={onCompare}>
            설정 여러 개 비교
          </button>
        </div>
        <p className="field-hint">
          과거 성적 보기는 찾은 신호대로 과거에 사고팔았다면 얼마를 벌었거나 잃었을지 계산합니다. 실제 주문은 나가지 않습니다.
        </p>

        <details className="advanced-settings">
          <summary>고급 설정 (잘 모르면 그대로 두세요)</summary>
          <div className="indicator-form">
            <label>
              주기
              <span className="field-hint">일봉은 하루 한 번, 분봉은 몇 분 단위로 봅니다.</span>
              <select value={form.timeframe} onChange={(event) => updateField("timeframe", event.target.value)}>
                <option value="1d">일봉</option>
                <option value="1m">분봉</option>
              </select>
            </label>
            <label>
              짧은 평균선 (일)
              <span className="field-hint">최근 며칠의 평균. 기본 5.</span>
              <input value={form.ma_short} onChange={(event) => updateField("ma_short", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              긴 평균선 (일)
              <span className="field-hint">더 긴 기간의 평균. 기본 20.</span>
              <input value={form.ma_long} onChange={(event) => updateField("ma_long", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              RSI 기간
              <span className="field-hint">과열·침체를 재는 기간. 기본 14.</span>
              <input value={form.rsi_period} onChange={(event) => updateField("rsi_period", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              침체 기준
              <span className="field-hint">RSI가 이 값 이하면 많이 떨어진 상태. 기본 30.</span>
              <input value={form.rsi_oversold} onChange={(event) => updateField("rsi_oversold", event.target.value)} inputMode="decimal" />
            </label>
            <label>
              과열 기준
              <span className="field-hint">RSI가 이 값 이상이면 많이 오른 상태. 기본 70.</span>
              <input value={form.rsi_overbought} onChange={(event) => updateField("rsi_overbought", event.target.value)} inputMode="decimal" />
            </label>
            <label>
              거래량 배수
              <span className="field-hint">평소보다 이만큼 거래가 많을 때만 신호로 봅니다. 기본 1.</span>
              <input value={form.volume_ratio_min} onChange={(event) => updateField("volume_ratio_min", event.target.value)} inputMode="decimal" />
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={form.use_rsi_filter}
                onChange={(event) => updateField("use_rsi_filter", event.target.checked)}
              />
              과열·침체 구간 거르기 (RSI)
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={form.use_volume_filter}
                onChange={(event) => updateField("use_volume_filter", event.target.checked)}
              />
              거래량이 많을 때만 보기
            </label>
          </div>
        </details>
      </form>

      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <h3 className="signal-step">3. 찾은 신호</h3>
      {signals && signals.length > 0 ? (
        <>
          <p className="signal-summary">
            매수 <strong className="side-buy">{buyCount}건</strong> · 매도 <strong className="side-sell">{sellCount}건</strong>
          </p>
          <div className="table-wrap">
            <table className="table signal-table">
              <caption>찾은 신호 목록</caption>
              <thead>
                <tr>
                  <th>날짜</th>
                  <th>종류</th>
                  <th>가격(원)</th>
                  <th className="reason">이유</th>
                </tr>
              </thead>
              <tbody>
                {signals.map((item) => (
                  <tr key={item.id}>
                    <td>{formatBarTime(item.timestamp, form.timeframe)}</td>
                    <td className={item.side === "buy" ? "side-buy" : "side-sell"}>{sideLabel(item.side)}</td>
                    <td>{new Intl.NumberFormat("ko-KR").format(item.price)}</td>
                    <td className="reason">{item.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
      {signals && signals.length === 0 ? (
        <p className="empty">
          아직 조건에 맞는 신호가 없습니다. 평균선이 뚫리고 조건까지 맞아야 신호가 생기며, 신호가 없는 것은 오류가 아닙니다.
        </p>
      ) : null}

      {skipped.length > 0 ? (
        <>
          <p className="field-hint">
            평균선은 뚫렸지만 RSI나 거래량 조건에 안 맞아 신호로 저장하지 않은 날입니다.
          </p>
          <div className="table-wrap">
            <table className="table signal-table">
              <caption>조건에 안 맞아 무시한 신호</caption>
              <thead>
                <tr>
                  <th>날짜</th>
                  <th>종류</th>
                  <th>가격(원)</th>
                  <th className="reason">이유</th>
                </tr>
              </thead>
              <tbody>
                {skipped.map((item) => (
                  <tr key={`${item.timestamp}-${item.side}`}>
                    <td>{formatBarTime(item.timestamp, form.timeframe)}</td>
                    <td className={item.side === "buy" ? "side-buy" : "side-sell"}>{sideLabel(item.side)}</td>
                    <td>{new Intl.NumberFormat("ko-KR").format(item.price)}</td>
                    <td className="reason">{item.reason}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
      <BacktestResult result={backtest} />
      <BacktestCompare result={comparison} />
    </section>
  );
}
