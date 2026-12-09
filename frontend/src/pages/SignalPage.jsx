import { useEffect, useRef, useState } from "react";
import BacktestCompare from "../components/BacktestCompare.jsx";
import BacktestResult from "../components/BacktestResult.jsx";
import {
  compareBacktests,
  compareBuyRules,
  compareExits,
  createBacktest,
  createSignals,
  fetchSignals,
  fetchStrategy,
  fetchSymbols,
  fetchTradingSettings,
  toUserMessage,
  updateStrategy,
  updateTradingSettings,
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

export default function SignalPage({ onNavigate }) {
  const [symbols, setSymbols] = useState(null);
  const [selected, setSelected] = useState("");
  const [form, setForm] = useState(EMPTY_FORM);
  const [signals, setSignals] = useState(null);
  const [skipped, setSkipped] = useState([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [backtest, setBacktest] = useState(null);
  const [comparison, setComparison] = useState(null);
  const [ruleReport, setRuleReport] = useState(null);
  const [exitReport, setExitReport] = useState(null);
  const [busy, setBusy] = useState(false);
  const [applyingLabel, setApplyingLabel] = useState("");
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
    return payloadFrom(form);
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

  async function onCompare(mode = "ma") {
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
      const result = await compareBacktests(code, { mode });
      if (requestId.current !== current) {
        return;
      }
      setComparison(result);
      setExitReport(null);
    } catch (compareError) {
      setError(toUserMessage(compareError));
    } finally {
      setBusy(false);
    }
  }

  async function onRuleUniverseCompare() {
    setBusy(true);
    setError("");
    try {
      setRuleReport(await compareBuyRules("paper"));
    } catch (compareError) {
      setError(toUserMessage(compareError));
    } finally {
      setBusy(false);
    }
  }

  async function onExitCompare() {
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await updateStrategy(payload());
      setExitReport(await compareExits(selected, "paper"));
      setComparison(null);
    } catch (compareError) {
      setError(toUserMessage(compareError));
    } finally {
      setBusy(false);
    }
  }

  async function applyToAuto(row) {
    if (!row?.buy_rule) {
      return;
    }
    setApplyingLabel(row.label);
    setError("");
    try {
      const nextForm = {
        ...form,
        ma_short: row.ma_short != null ? String(row.ma_short) : form.ma_short,
        ma_long: row.ma_long != null ? String(row.ma_long) : form.ma_long,
      };
      setForm(nextForm);
      await updateStrategy({
        ...payloadFrom(nextForm),
        buy_rule: row.buy_rule,
        sell_rule: row.sell_rule || undefined,
      });
      const settings = await fetchTradingSettings("paper");
      await updateTradingSettings(
        {
          buy_rule: row.buy_rule,
          sell_rule: row.sell_rule || settings.sell_rule,
          order_amount: settings.order_amount,
          max_quantity: settings.max_quantity,
          stop_loss_percent: settings.stop_loss_percent,
          take_profit_percent: settings.take_profit_percent,
          max_daily_buys: settings.max_daily_buys,
          max_invest_amount: settings.max_invest_amount,
          max_holdings: settings.max_holdings,
          window_start: settings.window_start,
          window_end: settings.window_end,
          interval_seconds: settings.interval_seconds,
          stop_policy: settings.stop_policy,
          auto_pick: settings.auto_pick,
          pick_count: settings.pick_count,
          balance_sized: settings.balance_sized,
          symbols: (settings.symbols || []).map((item) => ({
            code: item.code,
            enabled: item.enabled,
            order_amount: item.order_amount,
            weight_percent: item.weight_percent,
          })),
        },
        "paper",
      );
      setNotice(`「${row.label}」설정을 모의투자 자동매매에 넣었습니다. 자동매매 화면에서 확인하세요.`);
      onNavigate?.("auto");
    } catch (applyError) {
      setError(toUserMessage(applyError));
    } finally {
      setApplyingLabel("");
    }
  }

  function payloadFrom(source) {
    return {
      enabled: source.enabled,
      timeframe: source.timeframe,
      ma_short: Number(source.ma_short),
      ma_long: Number(source.ma_long),
      rsi_period: Number(source.rsi_period),
      rsi_oversold: Number(source.rsi_oversold),
      rsi_overbought: Number(source.rsi_overbought),
      use_rsi_filter: source.use_rsi_filter,
      volume_period: Number(source.volume_period),
      volume_ratio_min: Number(source.volume_ratio_min),
      use_volume_filter: source.use_volume_filter,
      auto_select: source.auto_select,
    };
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
          자동매매의 매수·매도 규칙은 각자 다릅니다. 이평·MACD는 추세를 따라가고, RSI·볼린저는 과하게 빠진 뒤 되돌림을 노립니다.
        </p>
        <ul className="rule-glossary-inline">
          <li>
            <strong>이평 골든크로스</strong> — 짧은 평균이 긴 평균을 위로 뚫을 때 매수
          </li>
          <li>
            <strong>MACD 상향 돌파</strong> — MACD선이 시그널선을 위로 넘을 때 매수
          </li>
          <li>
            <strong>RSI 과매도 탈출</strong> — 너무 낮았던 RSI가 다시 올라올 때 매수
          </li>
          <li>
            <strong>볼린저 하단 복귀</strong> — 하단 밴드 밖으로 나갔다가 다시 들어올 때 매수
          </li>
        </ul>
        <p className="note">자세한 뜻은 자동매매 설정의 매수·매도 칸과 「규칙이 뭔지 모두 보기」에도 있습니다.</p>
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
          <button type="button" disabled={busy || !selected} onClick={() => onCompare("ma")}>
            이평 설정 비교
          </button>
          <button type="button" disabled={busy || !selected} onClick={() => onCompare("buy_rules")}>
            매수 규칙 비교
          </button>
          <button type="button" disabled={busy || !selected} onClick={onExitCompare}>
            손절·익절 비교
          </button>
          <button type="button" disabled={busy} onClick={onRuleUniverseCompare}>
            잔고 후보 규칙 비교
          </button>
        </div>
        <p className="field-hint">
          과거 성적 보기는 찾은 신호대로 과거에 사고팔았다면 얼마를 벌었거나 잃었을지 계산합니다. 실제 주문은 나가지 않습니다.
          비교 표에서 「자동매매에 넣기」로 모의투자 자동매매 설정을 채울 수 있습니다.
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
      <BacktestCompare result={comparison} onApply={applyToAuto} applyingLabel={applyingLabel} />
      {ruleReport ? (
        <section className="backtest compare">
          <h2>잔고 후보 · 매수 규칙 비교</h2>
          <p className="note">
            종목당 {new Intl.NumberFormat("ko-KR").format(ruleReport.per_order)}원 · 후보 {ruleReport.symbols.length}개.
            {ruleReport.best_buy_rule ? ` 가장 나은 규칙: ${ruleReport.best_buy_rule}.` : ""} {ruleReport.note}
          </p>
          {ruleReport.rows.length === 0 ? (
            <p className="empty">비교할 결과가 없습니다.</p>
          ) : (
            <div className="table-wrap">
              <table className="table compare-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>매수 규칙</th>
                    <th>신호 있는 종목</th>
                    <th>매수 신호</th>
                    <th>청산</th>
                    <th>평균 순수익률</th>
                    <th>적용</th>
                  </tr>
                </thead>
                <tbody>
                  {ruleReport.rows.map((row) => (
                    <tr key={row.buy_rule} className={row.buy_rule === ruleReport.best_buy_rule ? "is-best" : ""}>
                      <td data-label="매수 규칙">
                        <strong>{row.label}</strong>
                        <span className="compare-desc">{row.description}</span>
                      </td>
                      <td data-label="신호 있는 종목">
                        {row.symbols_with_signal}/{row.symbols_scanned}
                      </td>
                      <td data-label="매수 신호">{row.buy_signals}</td>
                      <td data-label="청산">{row.closed_trades}</td>
                      <td data-label="평균 순수익률">{row.avg_net_return_percent}%</td>
                      <td data-label="적용">
                        <button
                          type="button"
                          disabled={Boolean(applyingLabel)}
                          onClick={() => applyToAuto({ label: row.label, buy_rule: row.buy_rule })}
                        >
                          {applyingLabel === row.label ? "적용 중…" : "자동매매에 넣기"}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      ) : null}
      {exitReport ? (
        <section className="backtest compare">
          <h2>손절·익절 비교 ({exitReport.symbol_code})</h2>
          <p className="note">
            {exitReport.best_label ? `가장 나은 조합: ${exitReport.best_label}. ` : ""}
            {exitReport.note}
          </p>
          <div className="table-wrap">
            <table className="table compare-table stack-on-narrow">
              <thead>
                <tr>
                  <th>조합</th>
                  <th>청산</th>
                  <th>순손익</th>
                  <th>순수익률</th>
                </tr>
              </thead>
              <tbody>
                {exitReport.rows.map((row) => (
                  <tr key={row.label} className={row.label === exitReport.best_label ? "is-best" : ""}>
                    <td data-label="조합">{row.label}</td>
                    <td data-label="청산">{row.closed_trades}회</td>
                    <td data-label="순손익">{row.net_pnl.toLocaleString("ko-KR")}원</td>
                    <td data-label="순수익률">{row.net_return_percent}%</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      ) : null}
    </section>
  );
}
