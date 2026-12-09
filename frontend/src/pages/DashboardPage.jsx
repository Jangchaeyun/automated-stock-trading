/**
 * 홈 대시보드: 모의 잔고·보유·오늘 체결·차트·모의/실전/무인 상태 요약.
 * 모의 자동매매 시작·중지를 여기서도 할 수 있다.
 */
import { useEffect, useState } from "react";
import AccountOverview from "../components/AccountOverview.jsx";
import CandleChart from "../components/CandleChart.jsx";
import {
  fetchAccountBalance,
  fetchCandles,
  fetchOrders,
  fetchPositions,
  fetchSignals,
  fetchNotifications,
  fetchStatus,
  fetchStrategy,
  fetchSymbols,
  fetchTradingStatus,
  holdingsFromBalance,
  resumeOrders,
  startTrading,
  stopTrading,
  toUserMessage,
} from "../services/api.js";

function formatWon(value) {
  return `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${formatWon(value)}`;
}

function seoulDay(value) {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Seoul",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(value instanceof Date ? value : new Date(value));
}

function formatTime(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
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

export default function DashboardPage({ onNavigate }) {
  const [symbols, setSymbols] = useState(null);
  const [selected, setSelected] = useState("");
  const [strategy, setStrategy] = useState(null);
  const [status, setStatus] = useState(null);
  const [positions, setPositions] = useState([]);
  const [balance, setBalance] = useState(null);
  const [liveAuto, setLiveAuto] = useState(null);
  const [orders, setOrders] = useState([]);
  const [signals, setSignals] = useState([]);
  const [candles, setCandles] = useState([]);
  const [notes, setNotes] = useState([]);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [notifyConfigured, setNotifyConfigured] = useState(false);

  async function loadSymbol(code) {
    if (!code) {
      setSignals([]);
      setCandles([]);
      return;
    }
    const [nextSignals, page] = await Promise.all([fetchSignals(code), fetchCandles(code, "1d", 80)]);
    setSignals(nextSignals);
    setCandles(page.items || []);
  }

  async function loadBalance(nextStatus) {
    if (nextStatus.broker === "local-paper") {
      setBalance(null);
      return;
    }
    try {
      // 계좌 잔고 패널과 같은 조회 경로를 쓴다. 당일 실현손익을 받으려고 기간은 1일이다.
      setBalance(await fetchAccountBalance("paper", 1));
    } catch (balanceError) {
      setBalance(null);
      setError(toUserMessage(balanceError));
    }
  }

  async function loadLiveAuto() {
    try {
      setLiveAuto(await fetchTradingStatus("live"));
    } catch {
      setLiveAuto(null);
    }
  }

  async function refresh(code) {
    const [nextStatus, nextPositions, nextOrders] = await Promise.all([fetchStatus(), fetchPositions(), fetchOrders("paper")]);
    setStatus(nextStatus);
    setPositions(nextPositions);
    setOrders(nextOrders);
    await Promise.all([loadBalance(nextStatus), loadLiveAuto()]);
    await loadSymbol(code);
  }

  useEffect(() => {
    let ignore = false;
    Promise.all([fetchSymbols(), fetchStrategy(), fetchStatus(), fetchPositions(), fetchOrders("paper")])
      .then(([nextSymbols, nextStrategy, nextStatus, nextPositions, nextOrders]) => {
        if (ignore) {
          return;
        }
        setSymbols(nextSymbols);
        setStrategy(nextStrategy);
        setStatus(nextStatus);
        setPositions(nextPositions);
        setOrders(nextOrders);
        setSelected(nextSymbols[0]?.code || "");
        loadBalance(nextStatus);
        loadLiveAuto();
      })
      .catch((loadError) => {
        if (!ignore) {
          setSymbols([]);
          setError(toUserMessage(loadError));
        }
      });
    fetchNotifications()
      .then((nextNotify) => {
        if (!ignore) {
          setNotifyConfigured(Boolean(nextNotify?.configured && nextNotify?.enabled));
        }
      })
      .catch(() => {
        if (!ignore) {
          setNotifyConfigured(false);
        }
      });
    return () => {
      ignore = true;
    };
  }, []);

  useEffect(() => {
    if (!selected || symbols === null) {
      return undefined;
    }
    let ignore = false;
    Promise.all([fetchSignals(selected), fetchCandles(selected, "1d", 80)])
      .then(([nextSignals, page]) => {
        if (!ignore) {
          setSignals(nextSignals);
          setCandles(page.items || []);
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
  }, [selected, symbols]);

  async function onStart() {
    setBusy(true);
    setError("");
    setNotice("");
    setNotes([]);
    try {
      const result = await startTrading();
      const messages = result.placed.map((item) => item.message);
      setNotice(messages.length > 0 ? messages.join(" ") : "이번 실행에서 새 주문은 없습니다.");
      setNotes(result.notes);
      await refresh(selected);
    } catch (startError) {
      setError(toUserMessage(startError));
    } finally {
      setBusy(false);
    }
  }

  async function onStop() {
    setBusy(true);
    setError("");
    setNotice("");
    setNotes([]);
    try {
      const result = await stopTrading();
      setNotice(result.notes[0] || "자동매매를 중지했습니다.");
      setNotes([]);
      await refresh(selected);
    } catch (stopError) {
      setError(toUserMessage(stopError));
    } finally {
      setBusy(false);
    }
  }

  async function onRefresh() {
    setBusy(true);
    setError("");
    try {
      await refresh(selected);
    } catch (refreshError) {
      setError(toUserMessage(refreshError));
    } finally {
      setBusy(false);
    }
  }

  async function onResume() {
    setBusy(true);
    setError("");
    try {
      await resumeOrders();
      setNotice("새 주문을 다시 받을 수 있습니다.");
      await refresh(selected);
    } catch (resumeError) {
      setError(toUserMessage(resumeError));
    } finally {
      setBusy(false);
    }
  }

  const halted = status ? !status.new_orders_allowed : false;
  const running = status ? status.auto_trading_enabled : false;
  const today = seoulDay(new Date());
  const todayOrders = orders.filter((item) => seoulDay(item.created_at) === today);
  const todayFilled = todayOrders.filter((item) => item.status === "filled" || item.status === "partial");
  const shown = balance ? holdingsFromBalance(balance) : positions;
  const marketValue = shown.reduce((sum, item) => sum + (item.last_price == null ? 0 : item.last_price * item.quantity), 0);
  const unrealized = balance ? balance.eval_pnl : shown.reduce((sum, item) => sum + (item.unrealized_pnl == null ? 0 : item.unrealized_pnl), 0);
  const cash = balance ? balance.deposit : status?.cash || 0;
  const equity = balance ? balance.total_asset : status ? status.cash + marketValue : 0;
  // KIS 매수가능조회가 실패하면 null이다. 그때는 0원이 아니라 「—」로 보여 준다.
  const orderable = balance ? balance.orderable_cash : status?.cash ?? 0;
  const realizedToday = balance ? balance.realized_pnl : null;
  const liveRunning = liveAuto ? liveAuto.enabled : false;
  const selectedSymbol = symbols?.find((item) => item.code === selected);
  const timeframeLabel = strategy?.timeframe === "1m" ? "분봉" : "일봉";

  // 처음 쓰는 사람이 순서대로 따라 할 수 있도록, 이미 불러온 상태로 완료 여부만 계산한다.
  const guideSteps = [
    {
      key: "kis",
      title: "KIS 모의투자 키 등록 (선택)",
      help: "키를 등록하면 증권사 서버 기준으로 체결과 잔고가 보입니다. 키가 없어도 로컬 모의로 연습할 수 있습니다.",
      done: Boolean(status?.kis_paper_ready),
      tab: "status",
      action: "계좌 보기",
    },
    {
      key: "notify",
      title: "휴대폰 알림 연결 (선택)",
      help: "텔레그램 봇을 연결하면 자동매매 주문·오류를 휴대폰으로 받을 수 있습니다. 계좌 화면 아래 「휴대폰 알림」에서 설정합니다.",
      done: notifyConfigured,
      tab: "status",
      action: "알림 설정",
    },
    {
      key: "symbol",
      title: "관심 종목 등록",
      help: "사고 싶은 종목을 하나 이상 등록합니다.",
      done: (symbols?.length || 0) > 0,
      tab: "stocks",
      action: "종목 찾기",
    },
    {
      key: "strategy",
      title: "매매 전략 켜기",
      help: "자동매매가 따를 매수·매도 규칙을 켭니다.",
      done: Boolean(strategy?.enabled),
      tab: "auto",
      action: "자동매매 설정",
    },
    {
      key: "order",
      title: "주문 한 번 연습하기",
      help: "모의투자로 1주만 사 보면 흐름을 익힐 수 있습니다.",
      done: orders.length > 0,
      tab: "orders",
      action: "주문하기",
    },
    {
      key: "auto",
      title: "모의 자동매매 실행",
      help: "설정이 끝나면 실행하고, 필요할 때 언제든 중지할 수 있습니다.",
      done: running,
      tab: "auto",
      action: "자동매매 열기",
    },
  ];
  const guideDone = guideSteps.filter((item) => item.done).length;

  return (
    <section className="dashboard">
      <section className="guide" aria-labelledby="guide-title">
        <div className="panel-head">
          <h2 id="guide-title">시작 가이드</h2>
          <span className="card-hint">
            {guideDone} / {guideSteps.length} 완료
          </span>
        </div>
        <ol className="guide-steps">
          {guideSteps.map((item, index) => (
            <li key={item.key} className={`guide-step ${item.done ? "is-done" : ""}`}>
              <span className="guide-mark" aria-hidden="true">
                {item.done ? "✓" : index + 1}
              </span>
              <div className="guide-text">
                <strong>{item.title}</strong>
                <span>{item.help}</span>
              </div>
              {item.done ? (
                <span className="card-hint">완료</span>
              ) : (
                <button type="button" onClick={() => onNavigate && onNavigate(item.tab)}>
                  {item.action}
                </button>
              )}
            </li>
          ))}
        </ol>
        <details className="glossary">
          <summary>처음 보는 용어 설명</summary>
          <dl>
            <dt>모의투자</dt>
            <dd>실제 돈이 아닌 가상의 돈으로 연습하는 계좌입니다.</dd>
            <dt>신호</dt>
            <dd>전략 규칙이 맞을 때 생기는 매수·매도 시점입니다.</dd>
            <dt>골든크로스</dt>
            <dd>짧은 평균선이 긴 평균선을 위로 뚫는 순간입니다. 보통 오를 신호로 봅니다.</dd>
            <dt>손절</dt>
            <dd>손실이 정해 둔 % 이상 나면 파는 것입니다. 손실을 일정하게 끊는 장치입니다.</dd>
            <dt>익절</dt>
            <dd>수익이 정해 둔 % 이상 나면 파는 것입니다.</dd>
            <dt>예수금</dt>
            <dd>계좌에 있는 현금입니다.</dd>
            <dt>주문 가능 금액</dt>
            <dd>지금 바로 살 수 있는 금액입니다. 예수금과 다를 수 있습니다.</dd>
            <dt>평가 손익</dt>
            <dd>가진 주식을 현재가로 계산한 손익입니다. 팔기 전까지는 확정되지 않습니다.</dd>
            <dt>실현 손익</dt>
            <dd>이미 팔아서 확정된 손익입니다.</dd>
            <dt>체결</dt>
            <dd>주문이 실제로 거래된 것입니다. 주문을 냈어도 아직 체결되지 않았을 수 있습니다.</dd>
          </dl>
        </details>
      </section>
      <p className="note">
        {status === null
          ? "계좌 상태를 불러오는 중입니다."
          : status.broker === "kis-paper"
            ? "실행하면 바로 한 번 돌고, 이후 자동매매 화면의 매매 시간과 간격대로 반복합니다. 매번 KIS 체결을 맞추고 KIS 잔고로 손절·익절을 확인한 뒤, 최신 봉에 새 신호가 있을 때만 KIS 모의투자로 시장가 주문을 접수합니다. 중지는 보유 종목을 팔지 않습니다."
            : "실행하면 바로 한 번 돌고, 이후 자동매매 화면의 매매 시간과 간격대로 반복합니다. 최신 봉에 새 신호가 있을 때만 저장된 종가로 모의 체결합니다. 중지는 보유 종목을 팔지 않습니다. 증권사 주문은 나가지 않습니다."}
      </p>
      <p className="note">
        이 화면의 잔고와 손익은 모의투자 계좌 기준입니다. 실전 계좌는 아래 「계좌 잔고」에서 「실전」을 골라 확인합니다.
        {status?.live_switch_on ? " 실전 주문은 주문 화면에서 계좌를 「실전」으로 바꿔 직접 냅니다." : " 실전 주문 스위치는 꺼져 있습니다."}
      </p>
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
      {halted ? (
        <div className="banner" role="alert">
          새 주문이 중지되어 있습니다.
          <button type="button" onClick={onResume} disabled={busy}>
            주문 재개
          </button>
        </div>
      ) : null}
      {status ? <AccountOverview paperOpen={status.broker !== "local-paper"} liveOpen={Boolean(status.live_switch_on)} /> : null}
      {status === null ? <p className="loading">대시보드를 불러오는 중</p> : null}
      {status ? (
        <>
          <p className="note refresh-state" aria-live="polite">
            {balance ? `모의투자 계좌 · KIS 잔고 조회 ${formatTime(balance.fetched_at)}` : "모의투자 계좌 · 로컬 모의 값(KIS 잔고 아님)"}
            {balance && balance.notes?.length ? ` · ${balance.notes.join(" ")}` : ""}
          </p>
          <div className="grid">
            <article className="card">
              <p className="card-label">총 계좌 자산</p>
              <p className="card-value">{formatWon(equity)}</p>
            </article>
            <article className="card">
              <p className="card-label">예수금</p>
              <p className="card-value">{formatWon(cash)}</p>
            </article>
            <article className="card">
              <p className="card-label">주문 가능 금액</p>
              <p className="card-value">{balance && balance.orderable_cash == null ? "—" : formatWon(orderable)}</p>
              {balance && balance.orderable_cash == null ? <p className="card-hint">조회 실패</p> : null}
            </article>
            <article className="card">
              <p className="card-label">총 평가 손익</p>
              <p className={`card-value ${pnlClass(unrealized)}`}>{formatSignedWon(unrealized)}</p>
            </article>
            <article className="card">
              <p className="card-label">당일 실현 손익</p>
              <p className={`card-value ${pnlClass(realizedToday || 0)}`}>{realizedToday == null ? "—" : formatSignedWon(realizedToday)}</p>
              <p className="card-hint">{balance ? "앱 체결 기준, 수수료 제외" : "KIS 연결 후 표시"}</p>
            </article>
            <article className="card">
              <p className="card-label">보유 종목</p>
              <p className="card-value">{shown.length}개</p>
            </article>
            <article className={`card ${running ? "tone-ok" : "tone-off"}`}>
              <p className="card-label">모의 자동매매</p>
              <p className="card-value">{running ? "실행 중" : "중지"}</p>
            </article>
            <article className={`card ${liveRunning ? "tone-ok" : "tone-off"}`}>
              <p className="card-label">실전 자동매매</p>
              <p className="card-value">{liveAuto ? (liveRunning ? "실행 중" : "중지") : "—"}</p>
              {liveAuto?.hands_free ? <p className="card-hint">무인 허용 중</p> : null}
            </article>
            <article className="card">
              <p className="card-label">오늘 체결</p>
              <p className="card-value">{todayFilled.length}건</p>
            </article>
            <article className={`card ${status.hands_free ? "tone-warn" : "tone-off"}`}>
              <p className="card-label">무인 자동매매</p>
              <p className="card-value">{status.hands_free ? "허용" : "꺼짐"}</p>
            </article>
          </div>
        </>
      ) : null}
      <div className="actions">
        <button type="button" onClick={onRefresh} disabled={busy}>
          새로고침
        </button>
        <button type="button" className="primary" onClick={onStart} disabled={busy || halted}>
          모의 실행
        </button>
        <button type="button" onClick={onStop} disabled={busy || !running}>
          모의 중지
        </button>
      </div>
      {strategy ? (
        <p className="note">
          {strategy.name} · {timeframeLabel}
          {strategy.enabled ? "" : " · 전략이 꺼져 있습니다"}
        </p>
      ) : null}
      {symbols && symbols.length === 0 ? <p className="empty">등록된 종목이 없습니다. 시세 화면에서 종목을 등록해 주세요.</p> : null}
      {symbols && symbols.length > 0 ? (
        <div className="symbol-list">
          {symbols.map((item) => (
            <button type="button" key={item.code} aria-pressed={item.code === selected} onClick={() => setSelected(item.code)}>
              {item.name} {item.code}
            </button>
          ))}
        </div>
      ) : null}
      {selected ? (
        <section className="section">
          <h2>{selectedSymbol ? selectedSymbol.name : selected} 일봉</h2>
          {candles.length > 0 ? <CandleChart candles={candles} /> : <p className="empty">표시할 일봉이 없습니다.</p>}
          <p className="note">차트는 저장된 일봉입니다. 시세 화면에서 KIS 일봉을 가져온 종목은 실제 가격이고, 아니면 샘플 가격입니다.</p>
        </section>
      ) : null}
      <section className="section">
        <h2>보유</h2>
        {shown.length === 0 ? <p className="empty">보유 종목이 없습니다.</p> : null}
        {shown.length > 0 ? (
          <div className="table-wrap">
            <table className="table order-table stack-on-narrow">
              <thead>
                <tr>
                  <th>종목</th>
                  <th>수량</th>
                  <th>평균가</th>
                  <th>현재가</th>
                  <th>평가손익</th>
                  <th className="reason">기준</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((item) => (
                  <tr key={item.symbol_code}>
                    <td data-label="종목">{item.name ? `${item.name} ${item.symbol_code}` : item.symbol_code}</td>
                    <td data-label="수량">{item.quantity}</td>
                    <td data-label="평균가">{formatWon(item.avg_price)}</td>
                    <td data-label="현재가">{item.last_price == null ? "—" : formatWon(item.last_price)}</td>
                    <td data-label="평가손익" className={pnlClass(item.unrealized_pnl || 0)}>
                      {item.unrealized_pnl == null ? "—" : formatSignedWon(item.unrealized_pnl)}
                    </td>
                    <td className="reason" data-label="기준">
                      {balance ? "KIS 잔고" : "저장된 종가"}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>
      <section className="section">
        <h2>오늘 체결</h2>
        {todayOrders.length === 0 ? <p className="empty">오늘 체결이 없습니다.</p> : null}
        {todayOrders.length > 0 ? (
          <div className="table-wrap">
            <table className="table order-table stack-on-narrow">
              <thead>
                <tr>
                  <th>시각</th>
                  <th>종목</th>
                  <th>구분</th>
                  <th>수량</th>
                  <th>가격</th>
                  <th className="reason">내용</th>
                </tr>
              </thead>
              <tbody>
                {todayOrders.map((item) => (
                  <tr key={item.id}>
                    <td data-label="시각">{formatTime(item.created_at)}</td>
                    <td data-label="종목">
                      {item.symbol_name ? `${item.symbol_name} (${item.symbol_code})` : item.symbol_code}
                    </td>
                    <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                      {sideLabel(item.side)}
                    </td>
                    <td data-label="수량">{item.quantity}</td>
                    <td data-label="가격">{formatWon(item.price)}</td>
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
      {selected ? (
        <section className="section">
          <h2>저장된 신호</h2>
          {signals.length === 0 ? (
            <p className="empty">저장된 신호가 없습니다. 실행은 최신 봉에 새 신호가 있을 때만 주문합니다.</p>
          ) : null}
          {signals.length > 0 ? (
            <div className="table-wrap">
              <table className="table signal-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>시각</th>
                    <th>구분</th>
                    <th>가격</th>
                    <th className="reason">이유</th>
                  </tr>
                </thead>
                <tbody>
                  {signals.map((item) => (
                    <tr key={item.id}>
                      <td data-label="시각">{formatTime(item.timestamp)}</td>
                      <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                        {sideLabel(item.side)}
                      </td>
                      <td data-label="가격">{formatWon(item.price)}</td>
                      <td className="reason" data-label="이유">
                        {item.reason}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </section>
      ) : null}
    </section>
  );
}
