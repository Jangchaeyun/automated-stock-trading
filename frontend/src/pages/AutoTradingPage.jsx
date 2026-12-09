/**
 * 자동매매 설정·실행 화면.
 * - 모의/실전 전환, 「알아서 모드」(suggestFromBalance), 잔고 맞춤, 긴급 중지
 * - 실전은 매도 자동→매수 자동 확인 문구. 무인 모드면 게이트 UI를 단순화한다.
 */
import { useCallback, useEffect, useState } from "react";
import AccountSwitch from "../components/AccountSwitch.jsx";
import ExitWatch from "../components/ExitWatch.jsx";
import Recommendations from "../components/Recommendations.jsx";
import {
  fetchAccountBalance,
  fetchOrders,
  fetchStatus,
  fetchTradingLogs,
  fetchTradingSettings,
  emergencyStop,
  fetchTradingStatus,
  startTrading,
  stopTrading,
  toUserMessage,
  updateTradingSettings,
} from "../services/api.js";
import { BUY_RULE_HELP, SELL_RULE_HELP, buyRuleHelp, sellRuleHelp } from "../strategyHelp.js";
import { suggestFromBalance } from "../suggestFromBalance.js";

const POLL_MS = 10000;
const SOURCE_LABELS = { auto: "신호", exit: "손절·익절", manual: "직접" };
const STATUS_LABELS = {
  filled: "체결",
  partial: "일부 체결",
  submitted: "접수",
  sending: "보내는 중",
  rejected: "거절",
  cancelled: "취소",
  cancel_requested: "취소 요청",
  unknown: "확인 필요",
  replaced: "정정됨",
};

function won(value) {
  return value == null ? "—" : `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function amountText(value) {
  return Number.isFinite(value) && value > 0 ? won(value) : "—";
}

function percentText(value) {
  return Number.isFinite(value) ? `${value}%` : "—";
}

// 입력값을 한 문장으로 풀어서 보여준다(저장 전에도 바로 바뀜).
function plainSummary(form) {
  const amount = Number(form.order_amount);
  const invest = Number(form.max_invest_amount);
  const stop = Number(form.stop_loss_percent);
  const take = Number(form.take_profit_percent);
  return [
    `기본으로 종목 하나를 살 때 ${amountText(amount)}까지 씁니다`,
    `모든 종목을 합쳐 ${amountText(invest)}을 넘기지 않습니다`,
    `매수가보다 ${percentText(stop)} 떨어지면 팔고, ${percentText(take)} 오르면 이익을 챙겨 팝니다`,
  ].join(", ") + ".";
}

function clock(value) {
  if (!value) {
    return "—";
  }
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

function toForm(settings) {
  return {
    buy_rule: settings.buy_rule,
    sell_rule: settings.sell_rule,
    order_amount: String(settings.order_amount),
    max_quantity: settings.max_quantity == null ? "" : String(settings.max_quantity),
    stop_loss_percent: String(settings.stop_loss_percent),
    take_profit_percent: String(settings.take_profit_percent),
    max_daily_buys: String(settings.max_daily_buys),
    max_invest_amount: String(settings.max_invest_amount),
    max_holdings: String(settings.max_holdings),
    window_start: settings.window_start,
    window_end: settings.window_end,
    interval_seconds: String(settings.interval_seconds),
    stop_policy: settings.stop_policy,
    auto_pick: Boolean(settings.auto_pick),
    pick_count: String(settings.pick_count ?? 30),
    balance_sized: Boolean(settings.balance_sized),
    symbols: settings.symbols.map((item) => ({
      code: item.code,
      name: item.name,
      enabled: item.enabled,
      order_amount: item.order_amount == null ? "" : String(item.order_amount),
      weight_percent: item.weight_percent == null ? "" : String(item.weight_percent),
    })),
  };
}

function toPayload(form) {
  const optional = (value) => (value === "" ? null : Number(value));
  return {
    buy_rule: form.buy_rule,
    sell_rule: form.sell_rule,
    order_amount: Number(form.order_amount),
    max_quantity: optional(form.max_quantity),
    stop_loss_percent: Number(form.stop_loss_percent),
    take_profit_percent: Number(form.take_profit_percent),
    max_daily_buys: Number(form.max_daily_buys),
    max_invest_amount: Number(form.max_invest_amount),
    max_holdings: Number(form.max_holdings),
    window_start: form.window_start,
    window_end: form.window_end,
    interval_seconds: Number(form.interval_seconds),
    stop_policy: form.stop_policy,
    auto_pick: Boolean(form.auto_pick),
    pick_count: Number(form.pick_count),
    balance_sized: Boolean(form.balance_sized),
    symbols: form.symbols.map((item) => ({
      code: item.code,
      enabled: item.enabled,
      order_amount: optional(item.order_amount),
      weight_percent: optional(item.weight_percent),
    })),
  };
}

export default function AutoTradingPage() {
  const [target, setTarget] = useState("paper");
  const [app, setApp] = useState(null);
  const [status, setStatus] = useState(null);
  const [settings, setSettings] = useState(null);
  const [form, setForm] = useState(null);
  const [orders, setOrders] = useState([]);
  const [logs, setLogs] = useState([]);
  const [policy, setPolicy] = useState("cancel_all");
  const [liveSellConfirm, setLiveSellConfirm] = useState("");
  const [liveBuyConfirm, setLiveBuyConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [notes, setNotes] = useState([]);

  const loadLive = useCallback(async () => {
    const [nextStatus, nextOrders, nextLogs, nextApp] = await Promise.all([
      fetchTradingStatus(target),
      fetchOrders(target),
      fetchTradingLogs(30),
      fetchStatus(),
    ]);
    setStatus(nextStatus);
    setOrders(nextOrders.filter((item) => item.source !== "manual").slice(0, 20));
    setLogs(nextLogs);
    setApp(nextApp);
  }, [target]);

  useEffect(() => {
    let ignore = false;
    setSettings(null);
    setForm(null);
    setError("");
    fetchTradingSettings(target)
      .then((next) => {
        if (!ignore) {
          setSettings(next);
          setForm(toForm(next));
          setPolicy(next.stop_policy);
        }
      })
      .catch((loadError) => !ignore && setError(toUserMessage(loadError)));
    loadLive().catch((loadError) => !ignore && setError(toUserMessage(loadError)));
    const timer = setInterval(() => loadLive().catch(() => {}), POLL_MS);
    return () => {
      ignore = true;
      clearInterval(timer);
    };
  }, [target, loadLive]);

  function field(key, value) {
    setForm((current) => ({ ...current, [key]: value }));
  }

  function symbolField(code, key, value) {
    setForm((current) => ({
      ...current,
      symbols: current.symbols.map((item) => (item.code === code ? { ...item, [key]: value } : item)),
    }));
  }

  // 「알아서 모드」: 잔고·매수/매도 규칙·종목 자동 선정·잔고 맞춤·한도를 채운다. 저장하기 전에는 적용되지 않는다.
  async function applyAutoMode() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      let cash = app?.cash ?? 0;
      let held = 0;
      let invested = 0;
      try {
        const balance = await fetchAccountBalance(target, 1);
        // 추천·잔고 맞춤과 같이 예수금을 쓴다(주문가능현금과 다를 수 있음).
        cash = balance.deposit ?? balance.orderable_cash ?? cash;
        held = balance.holding_count ?? balance.holdings?.length ?? 0;
        invested = balance.purchase_amount ?? balance.eval_amount ?? 0;
      } catch (balanceError) {
        // KIS 잔고를 못 받으면 앱 상태의 현금만으로라도 채운다.
        if (!(Number(cash) > 0)) {
          throw balanceError;
        }
      }
      const suggested = suggestFromBalance({
        cash,
        held,
        invested,
        isLive,
        maxInvestCap: settings?.max_invest_cap || null,
      });
      const buyLabel = settings?.buy_rules?.[suggested.buyRule] || suggested.buyRule;
      const sellLabel = settings?.sell_rules?.[suggested.sellRule] || suggested.sellRule;
      setForm((current) => ({
        ...current,
        buy_rule: suggested.buyRule,
        sell_rule: suggested.sellRule,
        auto_pick: true,
        pick_count: String(suggested.pickCount),
        balance_sized: true,
        order_amount: String(Math.max(suggested.orderAmount, 0)),
        max_quantity: "",
        max_holdings: String(suggested.maxHoldings),
        max_daily_buys: String(suggested.maxDailyBuys),
        max_invest_amount: String(Math.max(suggested.maxInvest, 0)),
        stop_loss_percent: suggested.stopLossPercent,
        take_profit_percent: suggested.takeProfitPercent,
        window_start: "09:30",
        window_end: "14:50",
        interval_seconds: current.interval_seconds || "300",
      }));
      setNotice(
        `예수금 ${won(suggested.safeCash)} → ${suggested.strategyLabel}. 매수「${buyLabel}」·매도「${sellLabel}」, 손절 ${suggested.stopLossPercent}%·익절 ${suggested.takeProfitPercent}%. 예비금 5%를 뺀 ${won(suggested.usable)}을 새 자리 ${suggested.freeSlots}개에 나눠 종목당 약 ${won(suggested.orderAmount)}, 동시 보유 ${suggested.maxHoldings}개입니다. 「설정 저장」을 눌러야 적용됩니다.`,
      );
    } catch (loadError) {
      setError(toUserMessage(loadError));
    } finally {
      setBusy(false);
    }
  }

  function setAllSymbols(enabled) {
    setForm((current) => ({
      ...current,
      symbols: current.symbols.map((item) => ({ ...item, enabled })),
    }));
  }

  async function run(action) {
    setBusy(true);
    setError("");
    setNotice("");
    setNotes([]);
    try {
      await action();
      await loadLive();
    } catch (actionError) {
      setError(toUserMessage(actionError));
    } finally {
      setBusy(false);
    }
  }

  function onStart(side = null) {
    return run(async () => {
      const confirm =
        target === "live" ? (side === "buy" ? liveBuyConfirm.trim() : liveSellConfirm.trim()) : null;
      const result = await startTrading(target, confirm, target === "live" ? side || "sell" : null);
      if (side === "buy") {
        setLiveBuyConfirm("");
      } else {
        setLiveSellConfirm("");
      }
      const label = target === "live" ? (side === "buy" ? "매수 " : "매도 ") : "";
      setNotice(
        result.placed.length > 0
          ? `자동매매 ${label}시작. 첫 실행에서 주문 ${result.placed.length}건: ${result.placed.map((item) => item.message).join(" ")}`
          : `자동매매 ${label}시작. 첫 실행에서 새 주문은 없습니다.`,
      );
      setNotes(result.notes);
    });
  }

  function onStop(side = null) {
    return run(async () => {
      const result = await stopTrading(target, policy, target === "live" ? side : null);
      setNotice(result.notes[0] || "자동매매를 중지했습니다.");
      setNotes(result.notes.slice(1));
    });
  }

  function onEmergency() {
    if (!window.confirm("긴급 중지: 모의투자·실전 자동매매를 모두 끄고, 자동매매가 낸 미체결 주문을 취소 요청하고, 새 주문을 막습니다. 보유 종목은 팔지 않습니다. 진행할까요?")) {
      return;
    }
    return run(async () => {
      const result = await emergencyStop();
      setNotice(result.notes[0] || "긴급 중지했습니다.");
      setNotes(result.notes.slice(1));
    });
  }

  function onSave(event) {
    event.preventDefault();
    return run(async () => {
      const saved = await updateTradingSettings(toPayload(form), target);
      setSettings(saved);
      setForm(toForm(saved));
      setNotice(`${target === "live" ? "실전" : "모의투자"} 자동매매 설정을 저장했습니다.`);
    });
  }

  const running = Boolean(status?.enabled);
  const isLive = target === "live";
  const autoSellOn = Boolean(status?.live_auto_sell_enabled);
  const autoBuyOn = Boolean(status?.live_auto_buy_enabled);
  const settingsLocked = running;
  const last = status?.last_cycle;

  return (
    <section className="auto-trading">
      <AccountSwitch value={target} onChange={setTarget} liveOpen={Boolean(app?.live_switch_on)} disabled={busy} />
      {isLive ? (
        <p className="notice">
          {status?.hands_free
            ? "무인 자동매매가 켜져 있습니다. 당일 승인·매도/매수 자동을 서버가 유지하므로 시작 문구를 넣을 필요가 없습니다. 멈추려면 「전부 중지」또는 계좌에서 무인을 해제하세요."
            : "실전 자동매매는 매도→매수 순으로 켭니다. 계좌에서 무인 자동매매를 허용하면 매일 승인·시작 없이 이어집니다. 종목은 직접 고르거나 자동 선정을 켠 뒤 저장해야 돕니다."}
        </p>
      ) : null}
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}
      {notes.length > 0 ? (
        <ul className="notes">
          {notes.map((item, index) => (
            <li key={`${item}-${index}`}>{item}</li>
          ))}
        </ul>
      ) : null}

      <section className="section">
        <h2>현재 상태</h2>
        {status === null ? <p className="loading">상태를 불러오는 중</p> : null}
        {status ? (
          <div className="grid">
            <article className={`card ${running ? "tone-ok" : "tone-off"}`}>
              <p className="card-label">자동매매</p>
              <p className="card-value">
                {isLive
                  ? autoSellOn || autoBuyOn
                    ? `매도 ${autoSellOn ? "ON" : "OFF"} · 매수 ${autoBuyOn ? "ON" : "OFF"}`
                    : "중지"
                  : running
                    ? "실행 중"
                    : "중지"}
              </p>
              <p className="card-hint">{status.loop_running ? `${status.interval_seconds}초마다 반복` : "반복 실행기가 꺼져 있습니다"}</p>
            </article>
            <article className={`card ${status.in_window ? "tone-ok" : "tone-off"}`}>
              <p className="card-label">매매 가능 시간</p>
              <p className="card-value">{status.in_window ? "지금 가능" : "지금 아님"}</p>
              <p className="card-hint">{status.window_note}</p>
            </article>
            <article className={`card ${status.new_orders_allowed ? "" : "tone-off"}`}>
              <p className="card-label">새 주문</p>
              <p className="card-value">{status.new_orders_allowed ? "허용" : "중지됨"}</p>
              <p className="card-hint">{status.strategy_enabled ? status.strategy_text : "전략이 꺼져 있습니다"}</p>
            </article>
            <article className="card">
              <p className="card-label">다음 실행</p>
              <p className="card-value">{!running ? "—" : status.in_window ? clock(status.next_run_at) : "매매 시간에"}</p>
              <p className="card-hint">상태 확인 {clock(status.checked_at)}</p>
            </article>
          </div>
        ) : null}
        {last ? (
          <div className={`order-check ${last.error ? "is-blocked" : "is-ok"}`}>
            <p className="order-check-title">
              마지막 실행 {clock(last.started_at)} ({last.source === "schedule" ? "자동 반복" : "시작 버튼"}) ·{" "}
              {last.error ? "실패" : `새 주문 ${last.placed.length}건`}
            </p>
            {last.error ? <p className="note">{last.error}</p> : null}
            {last.placed.length + last.notes.length > 0 ? (
              <ul className="notes">
                {[...last.placed, ...last.notes].map((item, index) => (
                  <li key={`${item}-${index}`}>{item}</li>
                ))}
              </ul>
            ) : null}
          </div>
        ) : null}
        {isLive ? (
          <div className="live-auto-confirm">
            {status?.hands_free ? (
              <p className="notice">
                무인 모드로 자동 유지 중 — 매도 {autoSellOn ? "ON" : "준비"} · 매수 {autoBuyOn ? "ON" : "준비"}. 당일
                승인: 매도 {status.live_sell_approved ? "OK" : "대기"} / 매수 {status.live_buy_approved ? "OK" : "대기"}.
              </p>
            ) : (
              <>
                <p className="note">
                  당일 매도 승인:{" "}
                  {status?.live_sell_approved
                    ? `${clock(status.live_sell_approved_until)}까지`
                    : "없음 (계좌 화면에서 「실전 매도를 승인합니다」)"}
                  {" · "}
                  당일 매수 승인:{" "}
                  {status?.live_buy_approved
                    ? `${clock(status.live_buy_approved_until)}까지`
                    : "없음 (매도 승인 후 「실전 매수를 승인합니다」)"}
                </p>
                {!autoSellOn ? (
                  <label className="inline-field">
                    1. 매도 자동매매 확인 (&quot;{status?.live_auto_sell_confirm_text}&quot;)
                    <input
                      value={liveSellConfirm}
                      onChange={(event) => setLiveSellConfirm(event.target.value)}
                      placeholder={status?.live_auto_sell_confirm_text}
                      autoComplete="off"
                      maxLength={80}
                    />
                  </label>
                ) : (
                  <p className="note">매도 자동매매 ON — 손절·익절·매도 신호만 처리합니다.</p>
                )}
                {autoSellOn && !autoBuyOn ? (
                  <label className="inline-field">
                    2. 매수 자동매매 확인 (&quot;{status?.live_auto_buy_confirm_text}&quot;)
                    <input
                      value={liveBuyConfirm}
                      onChange={(event) => setLiveBuyConfirm(event.target.value)}
                      placeholder={status?.live_auto_buy_confirm_text}
                      autoComplete="off"
                      maxLength={80}
                    />
                  </label>
                ) : null}
                {autoBuyOn ? <p className="note">매수 자동매매 ON — 매수 신호도 처리합니다.</p> : null}
              </>
            )}
          </div>
        ) : null}
        <div className="actions">
          {!isLive ? (
            <button
              type="button"
              className="primary"
              onClick={() => onStart()}
              disabled={busy || running || !status?.new_orders_allowed}
            >
              자동매매 시작
            </button>
          ) : status?.hands_free ? null : (
            <>
              <button
                type="button"
                className="primary"
                onClick={() => onStart("sell")}
                disabled={
                  busy ||
                  autoSellOn ||
                  !status?.new_orders_allowed ||
                  !status?.live_sell_approved ||
                  liveSellConfirm.trim() !== status?.live_auto_sell_confirm_text
                }
              >
                실전 자동매매 매도 시작
              </button>
              <button
                type="button"
                className="primary"
                onClick={() => onStart("buy")}
                disabled={
                  busy ||
                  autoBuyOn ||
                  !autoSellOn ||
                  !status?.new_orders_allowed ||
                  !status?.live_buy_approved ||
                  liveBuyConfirm.trim() !== status?.live_auto_buy_confirm_text
                }
              >
                실전 자동매매 매수 시작
              </button>
            </>
          )}
          <label className="inline-field">
            중지할 때 미체결 주문
            <select value={policy} onChange={(event) => setPolicy(event.target.value)} disabled={busy}>
              {Object.entries(settings?.stop_policies || { cancel_all: "모두 취소", keep: "그대로 두기" }).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {isLive && autoBuyOn ? (
            <button type="button" onClick={() => onStop("buy")} disabled={busy}>
              매수 자동만 중지
            </button>
          ) : null}
          <button type="button" onClick={() => onStop()} disabled={busy || !running}>
            {isLive ? "자동매매 전부 중지" : "자동매매 중지"}
          </button>
          <button type="button" onClick={onEmergency} disabled={busy}>
            긴급 중지
          </button>
        </div>
        <p className="note">
          시작하면 바로 한 번 돌고, 그 뒤로 매매 가능 시간 안에서 설정한 간격마다 KIS 체결 확인 → 손절·익절 → 최신 KIS 일봉 → 신호 →
          주문 순서로 돕니다. 같은 봉의 같은 신호는 한 번만 주문하고, 같은 종목에 체결 확인 전 주문이 있으면 새로 내지 않습니다.
        </p>
      </section>

      <ExitWatch target={target} onRun={() => loadLive().catch(() => {})} />
      <Recommendations target={target} />

      {form ? (
        <form className="section" onSubmit={onSave}>
          <h2>{isLive ? "실전" : "모의투자"} 자동매매 설정</h2>
          <div className="setup-guide">
            <p className="setup-guide-title">처음이라면 이 순서로 설정하세요</p>
            <ol className="setup-guide-steps">
              <li>아래 「종목별 설정」에서 자동으로 사고팔 종목에 체크합니다.</li>
              <li>투자 금액과 전체 한도를 확인합니다. 처음에는 작은 금액으로 시작하세요.</li>
              <li>맨 아래 「설정 저장」을 누른 뒤, 위의 「자동매매 시작」을 누릅니다.</li>
            </ol>
            <p className="setup-summary">
              <strong>지금 설정은 이런 뜻입니다:</strong> {plainSummary(form)}
            </p>
            <p className="note">
              {isLive
                ? "실전은 실제 돈으로 주문합니다. 당일 매도·매수 승인과 자동매매 확인 문구가 단계적으로 있어야 시작됩니다."
                : "모의투자는 가짜 돈으로 연습합니다. 실제 돈이 나가지 않습니다."}
            </p>
          </div>
          {settingsLocked ? (
            <p className="note">
              {isLive ? "실전" : "모의투자"} 자동매매가 도는 중에는 이 계좌 설정을 바꿀 수 없습니다. 먼저 중지해 주세요.
            </p>
          ) : null}
          <div className="auto-mode">
            <div>
              <p className="auto-mode-title">알아서 모드</p>
              <p className="note">
                지금 {isLive ? "실전" : "모의투자"} 예수금 규모에 맞춰 매수·매도 규칙·손절·익절·한 번 살 금액·동시 보유 수를 채웁니다.
                소액은 방어형(RSI 반등+이평 매도), 중형은 안정형, 고액은 추세형(이평 교차)으로 바꿉니다. 종목 자동 선정·잔고 맞춤도 켜
                둡니다. 버튼은 설정 칸만 채우며, 「설정 저장」을 눌러야 적용됩니다.
              </p>
            </div>
            <button type="button" onClick={() => applyAutoMode()} disabled={busy || settingsLocked}>
              {busy ? "잔고 확인 중..." : "추천 값으로 채우기"}
            </button>
          </div>
          <div className="indicator-form">
            <label>
              언제 살지 (매수 전략)
              <span className="field-hint">정해진 신호가 뜨면 삽니다. 고른 규칙의 뜻이 아래에 나옵니다.</span>
              <select
                value={form.buy_rule}
                onChange={(event) => field("buy_rule", event.target.value)}
                disabled={settingsLocked}
              >
                {Object.entries(settings.buy_rules).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
              <p className="rule-help" role="note">
                {buyRuleHelp(form.buy_rule)}
              </p>
            </label>
            <label>
              언제 팔지 (매도 전략)
              <span className="field-hint">매도 신호가 뜨면 팝니다. '신호 없음'을 고르면 손절·익절에서만 팝니다.</span>
              <select
                value={form.sell_rule}
                onChange={(event) => field("sell_rule", event.target.value)}
                disabled={settingsLocked}
              >
                {Object.entries(settings.sell_rules).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
              <p className="rule-help" role="note">
                {sellRuleHelp(form.sell_rule)}
              </p>
            </label>
            <details className="rule-glossary">
              <summary>매수·매도 규칙이 뭔지 모두 보기</summary>
              <div className="rule-glossary-grid">
                <div>
                  <p className="rule-glossary-title">매수</p>
                  <ul>
                    {Object.entries(settings.buy_rules).map(([key, label]) => (
                      <li key={key}>
                        <strong>{label}</strong>
                        <span>{BUY_RULE_HELP[key] || ""}</span>
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <p className="rule-glossary-title">매도</p>
                  <ul>
                    {Object.entries(settings.sell_rules).map(([key, label]) => (
                      <li key={key}>
                        <strong>{label}</strong>
                        <span>{SELL_RULE_HELP[key] || ""}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              </div>
            </details>
            <label>
              한 번 살 때 쓸 돈(원)
              <span className="field-hint">종목 하나를 한 번 살 때 쓰는 금액입니다. 예: 1000000 = 100만 원.</span>
              <input value={form.order_amount} onChange={(event) => field("order_amount", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              한 번에 살 최대 주수
              <span className="field-hint">비워 두면 금액만 보고 계산합니다. 예: 10 = 한 번에 최대 10주.</span>
              <input
                value={form.max_quantity}
                onChange={(event) => field("max_quantity", event.target.value)}
                inputMode="numeric"
                placeholder="제한 없음"
              />
            </label>
            <label>
              전체 투자 한도(원)
              <span className="field-hint">모든 종목을 합쳐 이 금액을 넘기지 않습니다.</span>
              <input value={form.max_invest_amount} onChange={(event) => field("max_invest_amount", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              동시에 가질 종목 수
              <span className="field-hint">이 수만큼 종목을 이미 가지고 있으면 새로 사지 않습니다.</span>
              <input value={form.max_holdings} onChange={(event) => field("max_holdings", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              하루 최대 매수 횟수
              <span className="field-hint">하루에 자동으로 사는 횟수의 상한입니다.</span>
              <input value={form.max_daily_buys} onChange={(event) => field("max_daily_buys", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              손절 % (손실 제한)
              <span className="field-hint">매수가보다 이만큼 떨어지면 자동으로 팝니다. 5 = 5% 하락 시.</span>
              <input value={form.stop_loss_percent} onChange={(event) => field("stop_loss_percent", event.target.value)} inputMode="decimal" />
            </label>
            <label>
              익절 % (이익 확정)
              <span className="field-hint">매수가보다 이만큼 오르면 이익을 확정하려고 자동으로 팝니다. 10 = 10% 상승 시.</span>
              <input
                value={form.take_profit_percent}
                onChange={(event) => field("take_profit_percent", event.target.value)}
                inputMode="decimal"
              />
            </label>
            <label>
              매매 시작 시각
              <span className="field-hint">이 시각부터 주문을 냅니다. 24시간제(예: 09:05).</span>
              <input value={form.window_start} onChange={(event) => field("window_start", event.target.value)} placeholder="09:05" maxLength={5} />
            </label>
            <label>
              매매 종료 시각
              <span className="field-hint">이 시각이 지나면 새 주문을 내지 않습니다(예: 15:15).</span>
              <input value={form.window_end} onChange={(event) => field("window_end", event.target.value)} placeholder="15:15" maxLength={5} />
            </label>
            <label>
              확인 간격(초)
              <span className="field-hint">몇 초마다 신호를 확인할지입니다. 60 = 1분마다.</span>
              <input value={form.interval_seconds} onChange={(event) => field("interval_seconds", event.target.value)} inputMode="numeric" />
            </label>
            <label>
              멈출 때 체결 안 된 주문
              <span className="field-hint">'모두 취소'는 자동매매가 낸 미체결 주문만 취소하고, '그대로 두기'는 주문을 남깁니다.</span>
              <select value={form.stop_policy} onChange={(event) => field("stop_policy", event.target.value)}>
                {Object.entries(settings.stop_policies).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </select>
            </label>
          </div>
          {settings.max_invest_cap ? (
            <p className="note">실전 최대 투자 금액은 .env의 LIVE_MAX_INVEST_AMOUNT {won(settings.max_invest_cap)}을 넘을 수 없습니다.</p>
          ) : null}
          <h3>종목 자동 선정</h3>
          <label className="check">
            <input
              type="checkbox"
              checked={Boolean(form.auto_pick)}
              onChange={(event) => field("auto_pick", event.target.checked)}
              disabled={busy || settingsLocked}
            />
            종목을 고르지 않아도 앱이 알아서 고르게 하기
          </label>
          <p className="note">
            코스피·코스닥 시가총액 상위 종목(거래정지·관리종목·정리매매·시장경고 제외) 중, 잔고 맞춤이 켜져 있으면 종목당 쓸 금액으로 살 수 있는 종목만 후보로 두고, 지금 매수 신호가 막 뜬 종목을 골라 관심종목에 올리고 자동 주문합니다.
            일봉 전략에서만 동작하고, 10분마다 후보를 다시 확인합니다. 아래 한도(1회 금액, 동시에 가질 종목 수, 하루 매수 횟수, 전체 투자 한도, 손절·익절)를 그대로 지킵니다.
            신호가 없으면 아무것도 사지 않습니다.
          </p>
          {form.auto_pick ? (
            <div className="indicator-form">
              <label>
                후보 종목 수 (5~50)
                <span className="field-hint">시가총액 상위 몇 개를 확인할지입니다. 클수록 증권사 조회가 늘어납니다. 기본 30.</span>
                <input value={form.pick_count} onChange={(event) => field("pick_count", event.target.value)} inputMode="numeric" />
              </label>
            </div>
          ) : null}
          {isLive && form.auto_pick ? (
            <p className="note">
              실전은 매도 승인·매도 자동 → 매수 승인·매수 자동 순으로 켭니다. 처음에는 한 번 살 때 쓸 돈을 작게 두고 지켜보는 것을 권합니다.
            </p>
          ) : null}
          <label className="check">
            <input
              type="checkbox"
              checked={Boolean(form.balance_sized)}
              onChange={(event) => field("balance_sized", event.target.checked)}
              disabled={busy || settingsLocked}
            />
            내 잔고에 맞춰 종목당 금액 나누기
          </label>
          <p className="note">
            매번 주문 가능 현금에서 예비금 5%를 남기고, 남은 투자 한도 안에서 새로 살 수 있는 종목 수로 나눠 종목당 금액을 정합니다.
            「한 번 살 때 쓸 돈」은 상한으로 그대로 지켜지고, 잔고가 모자라면 금액이 줄거나 사지 않습니다. 종목 자동 선정과 함께 쓰면 내 돈으로 살 수 없는 비싼 종목은 고르지 않습니다.
          </p>
          <h3>종목별 설정</h3>
          <p className="note">
            {settings.configured_symbols
              ? "체크한 종목만 자동매매합니다."
              : "아직 종목을 고르지 않았습니다. 지금은 등록된 종목 전체가 자동매매 대상이며, 저장하면 체크한 종목만 대상이 됩니다."}
          </p>
          <p className="note">
            「1회 투자 금액」을 비우면 위의 「한 번 살 때 쓸 돈」을 씁니다. 「최대 비중」은 전체 투자 한도 중 이 종목에 넣을 최대 비율(%)입니다.
          </p>
          {form.symbols.length === 0 ? <p className="empty">등록된 종목이 없습니다. 종목 화면에서 관심종목을 추가해 주세요.</p> : null}
          {form.symbols.length > 0 ? (
            <div className="actions symbol-bulk">
              <button type="button" onClick={() => setAllSymbols(true)} disabled={busy || settingsLocked}>
                전체 선택
              </button>
              <button type="button" onClick={() => setAllSymbols(false)} disabled={busy || settingsLocked}>
                전체 해제
              </button>
              <span className="note">
                {form.symbols.filter((item) => item.enabled).length} / {form.symbols.length}개 선택됨. 전체를 골라도 「동시에 가질 종목 수」와 「전체 투자 한도」는 그대로 지켜집니다.
                {isLive ? " 실전은 처음에는 한두 종목만 고르는 것을 권합니다." : ""}
              </span>
            </div>
          ) : null}
          {form.symbols.length > 0 ? (
            <div className="table-wrap">
              <table className="table order-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>사용</th>
                    <th>종목</th>
                    <th>1회 투자 금액(원) · 비우면 기본값</th>
                    <th>최대 비중(%) · 비우면 제한 없음</th>
                  </tr>
                </thead>
                <tbody>
                  {form.symbols.map((item) => (
                    <tr key={item.code}>
                      <td data-label="사용">
                        <input
                          type="checkbox"
                          checked={item.enabled}
                          onChange={(event) => symbolField(item.code, "enabled", event.target.checked)}
                          aria-label={`${item.name} 자동매매 사용`}
                        />
                      </td>
                      <td data-label="종목">
                        {item.name} {item.code}
                      </td>
                      <td data-label="1회 투자 금액(원)">
                        <input
                          value={item.order_amount}
                          onChange={(event) => symbolField(item.code, "order_amount", event.target.value)}
                          inputMode="numeric"
                          placeholder={`기본 ${form.order_amount}`}
                          aria-label={`${item.name} 1회 투자 금액`}
                        />
                      </td>
                      <td data-label="최대 비중(%)">
                        <input
                          value={item.weight_percent}
                          onChange={(event) => symbolField(item.code, "weight_percent", event.target.value)}
                          inputMode="decimal"
                          placeholder="제한 없음"
                          aria-label={`${item.name} 최대 비중`}
                        />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
          <div className="actions">
            <button type="submit" className="primary" disabled={busy || settingsLocked}>
              설정 저장
            </button>
          </div>
        </form>
      ) : null}

      <section className="section">
        <h2>최근 자동 매수·매도</h2>
        {orders.length === 0 ? <p className="empty">자동매매나 손절·익절로 낸 주문이 없습니다.</p> : null}
        {orders.length > 0 ? (
          <div className="table-wrap">
            <table className="table order-table stack-on-narrow">
              <thead>
                <tr>
                  <th>시각</th>
                  <th>종목</th>
                  <th>구분</th>
                  <th>수량</th>
                  <th>가격</th>
                  <th>상태</th>
                  <th className="reason">내용</th>
                </tr>
              </thead>
              <tbody>
                {orders.map((item) => (
                  <tr key={item.id}>
                    <td data-label="시각">{clock(item.created_at)}</td>
                    <td data-label="종목">
                      {item.symbol_name ? `${item.symbol_name} (${item.symbol_code})` : item.symbol_code}
                    </td>
                    <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                      {SOURCE_LABELS[item.source]} {item.side === "buy" ? "매수" : "매도"}
                    </td>
                    <td data-label="수량">{item.quantity}</td>
                    <td data-label="가격">{won(item.price)}</td>
                    <td data-label="상태">{STATUS_LABELS[item.status] || item.status}</td>
                    <td className="reason" data-label="내용">
                      {item.message}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>

      <section className="section">
        <h2>오류·주문 기록</h2>
        {logs.length === 0 ? <p className="empty">기록이 없습니다.</p> : null}
        {logs.length > 0 ? (
          <ul className="log-list">
            {logs.map((item) => (
              <li key={item.id} className={`log-${item.level}`}>
                <span className="log-time">{clock(item.created_at)}</span>
                <span className="log-tag">{item.level === "error" ? "오류" : item.category === "order" ? "주문" : item.category === "settings" ? "설정" : "실행"}</span>
                <span>{item.message}</span>
                {item.detail ? <details><summary>자세히</summary><pre>{item.detail}</pre></details> : null}
              </li>
            ))}
          </ul>
        ) : null}
      </section>
    </section>
  );
}
