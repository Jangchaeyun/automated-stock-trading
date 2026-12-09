import { useEffect, useState } from "react";
import AccountSwitch from "../components/AccountSwitch.jsx";
import {
  cancelOrder,
  checkOrder,
  createOrder,
  modifyOrder,
  fetchCandles,
  fetchKisBalance,
  fetchOrders,
  fetchPositions,
  fetchRisk,
  fetchStatus,
  fetchSymbols,
  holdingsFromBalance,
  resumeOrders,
  runExits,
  syncKisOrders,
  toUserMessage,
  updateRisk,
} from "../services/api.js";

function formatWon(value) {
  return `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${formatWon(value)}`;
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

const BROKER_NOTES = {
  "local-paper":
    "연습용 모의 계좌입니다. 사거나 팔면 저장된 마지막 종가로 바로 거래된 것으로 처리하고, 증권사로는 주문이 나가지 않습니다. 같은 주문을 실수로 두 번 눌러도 한 번만 반영됩니다.",
  "kis-paper":
    "한국투자증권 모의투자(가짜 돈)로 주문합니다. 주문하면 먼저 '접수'되고, 실제로 사고팔린 것(체결)은 「체결 확인」 버튼으로 맞춰 봅니다. 아직 체결되지 않은 주문은 가격을 고치거나(정정) 취소할 수 있습니다. 사기 전에는 살 수 있는 금액을 먼저 확인합니다.",
  "kis-live":
    "실전 계좌입니다. 매도는 당일 매도 승인, 매수는 매도 승인 뒤 매수 승인이 있어야 나갑니다. 먼저 「주문 확인」으로 내용을 보고, 「이대로 실전 주문」을 눌러야 합니다. 주문 후 「체결 확인」으로 맞춰 보세요.",
};

const STATUS_LABELS = {
  filled: "체결",
  partial: "일부 체결",
  sending: "전송 중",
  submitted: "접수",
  rejected: "거절",
  cancelled: "미체결 종료",
  cancel_requested: "취소 접수",
  replaced: "정정됨",
  unknown: "확인 필요",
};

const REVISABLE = ["submitted", "partial"];

function statusLabel(status) {
  return STATUS_LABELS[status] || status;
}

const EMPTY_RISK = {
  order_amount: "1000000",
  max_quantity: "",
  stop_loss_percent: "5",
  take_profit_percent: "10",
  max_daily_buys: "3",
};

function riskToForm(risk) {
  return {
    order_amount: String(risk.order_amount),
    max_quantity: risk.max_quantity == null ? "" : String(risk.max_quantity),
    stop_loss_percent: String(risk.stop_loss_percent),
    take_profit_percent: String(risk.take_profit_percent),
    max_daily_buys: String(risk.max_daily_buys),
  };
}

function routeOf(status, target) {
  if (target === "live") {
    return "kis-live";
  }
  return status?.broker || "local-paper";
}

export default function OrderPage({ initialCode = "" }) {
  const [target, setTarget] = useState("paper");
  const [symbols, setSymbols] = useState(null);
  const [selected, setSelected] = useState("");
  const [quote, setQuote] = useState(null);
  const [quantity, setQuantity] = useState("1");
  const [sizeBy, setSizeBy] = useState("quantity");
  const [amount, setAmount] = useState("");
  const [check, setCheck] = useState(null);
  const [checkInput, setCheckInput] = useState(null);
  const [orderType, setOrderType] = useState("market");
  const [limitPrice, setLimitPrice] = useState("");
  const [modifyPrices, setModifyPrices] = useState({});
  const [riskForm, setRiskForm] = useState(EMPTY_RISK);
  const [orders, setOrders] = useState([]);
  const [positions, setPositions] = useState([]);
  const [balance, setBalance] = useState(null);
  const [brokerOrders, setBrokerOrders] = useState(null);
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  async function loadBalance(nextStatus, account) {
    if (routeOf(nextStatus, account) === "local-paper") {
      setBalance(null);
      return;
    }
    try {
      setBalance(await fetchKisBalance(account));
    } catch (balanceError) {
      setBalance(null);
      setError(toUserMessage(balanceError));
    }
  }

  async function refresh() {
    const [nextOrders, nextPositions, nextStatus] = await Promise.all([
      fetchOrders(target),
      fetchPositions(),
      fetchStatus(),
    ]);
    setOrders(nextOrders);
    setPositions(nextPositions);
    setStatus(nextStatus);
    await loadBalance(nextStatus, target);
  }

  async function onSync() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await syncKisOrders(target);
      setBrokerOrders(result.broker_orders);
      setNotice(
        result.checked === 0
          ? `맞출 접수 주문이 없습니다. ${result.note}`
          : `접수 주문 ${result.checked}건 중 체결 ${result.filled}건, 일부 체결 ${result.partial}건, 미체결 종료 ${result.closed}건, 대기 ${result.waiting}건. ${result.note}`,
      );
      await refresh();
    } catch (syncError) {
      setError(toUserMessage(syncError));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    let ignore = false;
    fetchSymbols()
      .then((nextSymbols) => {
        if (!ignore) {
          setSymbols(nextSymbols);
          const preferred = nextSymbols.find((item) => item.code === initialCode);
          setSelected(preferred ? preferred.code : nextSymbols[0]?.code || "");
        }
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
  }, [initialCode]);

  useEffect(() => {
    let ignore = false;
    setBalance(null);
    setBrokerOrders(null);
    setCheck(null);
    setError("");
    setNotice("");
    Promise.all([fetchRisk(target), fetchOrders(target), fetchPositions(), fetchStatus()])
      .then(([risk, nextOrders, nextPositions, nextStatus]) => {
        if (ignore) {
          return;
        }
        setRiskForm(riskToForm(risk));
        setOrders(nextOrders);
        setPositions(nextPositions);
        setStatus(nextStatus);
        loadBalance(nextStatus, target);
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

  useEffect(() => {
    if (!selected) {
      setQuote(null);
      return undefined;
    }
    let ignore = false;
    setQuote(undefined);
    setCheck(null);
    fetchCandles(selected, "1d", 1)
      .then((page) => {
        if (!ignore) {
          setQuote(page.items[0] || null);
        }
      })
      .catch((loadError) => {
        if (!ignore) {
          setQuote(null);
          setError(toUserMessage(loadError));
        }
      });
    return () => {
      ignore = true;
    };
  }, [selected]);

  function updateRiskField(key, value) {
    setRiskForm((current) => ({ ...current, [key]: value }));
  }

  function orderSize(side) {
    if (side === "buy" && sizeBy === "amount") {
      return { quantity: null, amount: Number(amount) };
    }
    return { quantity: Number(quantity), amount: null };
  }

  async function onCheck(side) {
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    setCheck(null);
    try {
      const payload = {
        code: selected,
        side,
        ...orderSize(side),
        target,
        order_type: orderType,
        price: orderType === "limit" ? Number(limitPrice) : null,
      };
      setCheckInput(payload);
      setCheck(await checkOrder(payload));
    } catch (checkError) {
      setError(toUserMessage(checkError));
    } finally {
      setBusy(false);
    }
  }

  async function onConfirmLive() {
    if (!check?.confirm_token || !checkInput) {
      setError("주문 확인을 먼저 해 주세요.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await createOrder(checkInput.code, {
        side: checkInput.side,
        quantity: check.quantity,
        amount: null,
        idempotency_key: crypto.randomUUID(),
        target: "live",
        order_type: checkInput.order_type,
        price: checkInput.price,
        confirm_token: check.confirm_token,
      });
      setCheck(null);
      setCheckInput(null);
      setNotice(result.duplicate ? `이미 처리된 주문입니다. ${result.message}` : result.message);
      await refresh();
    } catch (orderError) {
      setError(toUserMessage(orderError));
    } finally {
      setBusy(false);
    }
  }

  async function onOrder(side) {
    if (!selected) {
      setError("종목을 먼저 등록해 주세요.");
      return;
    }
    if (target === "live") {
      setError("실전 주문은 「주문 확인」을 먼저 하고, 확인 결과의 「이대로 실전 주문」으로만 나갑니다.");
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    setCheck(null);
    try {
      const result = await createOrder(selected, {
        side,
        ...orderSize(side),
        idempotency_key: crypto.randomUUID(),
        target,
        order_type: orderType,
        price: orderType === "limit" ? Number(limitPrice) : null,
      });
      const sized = side === "buy" && sizeBy === "amount" ? `주문 금액으로 ${result.quantity}주를 계산했습니다. ` : "";
      setNotice(result.duplicate ? `이미 처리된 주문입니다. ${result.message}` : `${sized}${result.message}`);
      await refresh();
    } catch (orderError) {
      setError(toUserMessage(orderError));
    } finally {
      setBusy(false);
    }
  }

  async function onSaveRisk(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const saved = await updateRisk(
        {
          order_amount: Number(riskForm.order_amount),
          max_quantity: riskForm.max_quantity === "" ? null : Number(riskForm.max_quantity),
          stop_loss_percent: Number(riskForm.stop_loss_percent),
          take_profit_percent: Number(riskForm.take_profit_percent),
          max_daily_buys: Number(riskForm.max_daily_buys),
        },
        target,
      );
      setRiskForm(riskToForm(saved));
      setNotice(`${target === "live" ? "실전" : "모의투자"} 주문 한도를 저장했습니다.`);
    } catch (riskError) {
      setError(toUserMessage(riskError));
    } finally {
      setBusy(false);
    }
  }

  async function onExits() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await runExits(target);
      const messages = [...result.orders.map((item) => item.message), ...(result.notes || [])];
      setNotice(messages.length === 0 ? "손절·익절 기준에 닿은 보유가 없습니다." : messages.join(" "));
      await refresh();
    } catch (exitError) {
      setError(toUserMessage(exitError));
    } finally {
      setBusy(false);
    }
  }

  async function onRevise(order, action) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result =
        action === "cancel" ? await cancelOrder(order.id) : await modifyOrder(order.id, Number(modifyPrices[order.id] || 0));
      setNotice(result.message);
      await refresh();
    } catch (reviseError) {
      setError(toUserMessage(reviseError));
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
      await refresh();
    } catch (resumeError) {
      setError(toUserMessage(resumeError));
    } finally {
      setBusy(false);
    }
  }

  const halted = status ? !status.new_orders_allowed : false;
  const broker = routeOf(status, target);
  const isKis = broker !== "local-paper";
  const isLive = target === "live";
  const shown = balance ? holdingsFromBalance(balance) : isKis ? [] : positions;
  const typeLabel = orderType === "limit" ? "지정가" : "시장가";
  const symbolName = symbols?.find((item) => item.code === selected)?.name || selected;
  const priceText = orderType === "limit" ? `${formatWon(Number(limitPrice) || 0)}에` : "지금 가격으로";
  const buyAmount = Number(amount);
  const buyQuantity = Number(quantity);
  let buyText = "";
  if (sizeBy === "amount") {
    buyText = buyAmount > 0 ? `약 ${formatWon(buyAmount)}어치` : "";
  } else {
    buyText = buyQuantity > 0 ? `${new Intl.NumberFormat("ko-KR").format(buyQuantity)}주` : "";
  }
  const sellText = buyQuantity > 0 ? `${new Intl.NumberFormat("ko-KR").format(buyQuantity)}주` : "";
  const orderSummary =
    selected && (buyText || sellText)
      ? `${symbolName}을(를) ${priceText} ${buyText || "(수량을 입력해 주세요)"} 사거나, ${sellText || "(수량을 입력해 주세요)"} 팔 수 있습니다. 아래 버튼을 누르기 전에는 주문되지 않습니다.${isLive ? " 실전 계좌는 '사기 전 확인'을 먼저 거쳐야 합니다." : ""}`
      : "";

  useEffect(() => {
    if (!isKis) {
      setOrderType("market");
    }
  }, [isKis]);

  return (
    <section className="orders">
      <AccountSwitch value={target} onChange={setTarget} liveOpen={Boolean(status?.live_switch_on)} disabled={busy} />
      <p className="note">{BROKER_NOTES[broker] || BROKER_NOTES["local-paper"]}</p>
      <details className="glossary">
        <summary>처음이라면: 주문 용어 쉽게 보기</summary>
        <dl>
          <dt>시장가</dt>
          <dd>지금 시장에서 거래되는 가격으로 바로 사고팝니다. 빠르지만 가격은 약간 달라질 수 있습니다.</dd>
          <dt>지정가</dt>
          <dd>내가 정한 가격으로만 거래합니다. 그 가격이 되지 않으면 체결되지 않고 기다립니다.</dd>
          <dt>접수와 체결</dt>
          <dd>접수는 주문서를 받았다는 뜻이고, 체결은 실제로 사고팔렸다는 뜻입니다.</dd>
          <dt>손절 · 익절</dt>
          <dd>손절은 손실이 이만큼 나면 더 커지기 전에 파는 것, 익절은 이익이 이만큼 나면 챙겨서 파는 것입니다.</dd>
          <dt>주문 확인</dt>
          <dd>실제로 주문하기 전에 가능한지, 얼마가 드는지 미리 보여 주는 단계입니다. 이때는 주문이 나가지 않습니다.</dd>
        </dl>
      </details>
      {isLive && status && !status.live_sell_approved ? (
        <p className="banner" role="alert">
          오늘 실전 매도 승인이 없습니다. 잔고와 체결은 볼 수 있지만, 계좌 화면에서 매도→매수 순으로 승인한 뒤에만 실전 주문이 나갑니다.
        </p>
      ) : null}
      {isLive && status?.live_sell_approved && !status.live_buy_approved ? (
        <p className="notice">
          매도만 승인된 상태입니다. 매수는 계좌 화면에서 매수 승인을 추가로 해야 나갈 수 있습니다.
        </p>
      ) : null}
      {isLive && status ? (
        <p className="note">실전 최대 투자 금액 {formatWon(status.live_max_invest_amount)} (.env의 LIVE_MAX_INVEST_AMOUNT)</p>
      ) : null}
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}
      {halted ? (
        <div className="banner" role="alert">
          새 주문이 중지되어 있습니다.
          <button type="button" onClick={onResume} disabled={busy}>
            주문 재개
          </button>
        </div>
      ) : null}
      {status && !isKis ? <p className="note">보유 현금 {formatWon(status.cash)}</p> : null}
      {balance ? (
        <p className="note">
          KIS 예수금 {formatWon(balance.cash)} · 총평가 {formatWon(balance.total_value)} · 평가 손익 {formatSignedWon(balance.pnl)}
        </p>
      ) : null}
      {symbols === null ? <p className="loading">주문을 불러오는 중</p> : null}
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

      <form
        className="indicator-form"
        onSubmit={(event) => {
          event.preventDefault();
          onOrder("buy");
        }}
      >
        <label>
          살 때 정하는 방법
          <span className="field-hint">몇 주 살지, 또는 얼마어치 살지 고릅니다.</span>
          <select value={sizeBy} onChange={(event) => setSizeBy(event.target.value)}>
            <option value="quantity">몇 주 살지 정하기</option>
            <option value="amount">쓸 금액 정하기(주 수는 자동 계산)</option>
          </select>
        </label>
        {sizeBy === "amount" ? (
          <label>
            살 금액(원)
            <span className="field-hint">예: 500000 = 50만 원어치</span>
            <input value={amount} onChange={(event) => setAmount(event.target.value)} inputMode="numeric" />
          </label>
        ) : null}
        <label>
          {sizeBy === "amount" ? "팔 주 수" : "몇 주"}
          <span className="field-hint">{sizeBy === "amount" ? "팔 때는 금액이 아니라 주 수로 정합니다." : "사거나 팔 주 수입니다."}</span>
          <input value={quantity} onChange={(event) => setQuantity(event.target.value)} inputMode="numeric" />
        </label>
        <label>
          어떤 가격으로
          <span className="field-hint">
            {isKis ? "처음이라면 '지금 가격으로 바로'를 추천합니다." : "모의 계좌는 저장된 종가로 바로 거래되어 '지금 가격으로 바로'만 쓸 수 있습니다."}
          </span>
          <select value={orderType} onChange={(event) => setOrderType(event.target.value)} disabled={!isKis}>
            <option value="market">지금 가격으로 바로 (시장가)</option>
            <option value="limit">내가 정한 가격으로 (지정가)</option>
          </select>
        </label>
        {orderType === "limit" ? (
          <label>
            내가 정한 가격(원)
            <span className="field-hint">이 가격이 되어야만 거래됩니다.</span>
            <input value={limitPrice} onChange={(event) => setLimitPrice(event.target.value)} inputMode="numeric" />
          </label>
        ) : null}
        <button type="submit" className="primary" disabled={busy || !selected || halted || isLive}>
          {isLive ? "실전 " : ""}
          {typeLabel} 매수
        </button>
        <button type="button" disabled={busy || !selected || halted || isLive} onClick={() => onOrder("sell")}>
          {isLive ? "실전 " : ""}
          {typeLabel} 매도
        </button>
        <button type="button" disabled={busy || !selected} onClick={() => onCheck("buy")} title="실제 주문 없이 살 수 있는지, 얼마가 드는지만 미리 봅니다">
          사기 전 확인
        </button>
        <button type="button" disabled={busy || !selected} onClick={() => onCheck("sell")} title="실제 주문 없이 팔 수 있는지만 미리 봅니다">
          팔기 전 확인
        </button>
        <button type="button" disabled={busy} onClick={onExits} title="손절·익절 기준에 닿은 보유가 있으면 정리합니다">
          손절·익절 기준 점검
        </button>
        {isKis ? (
          <button type="button" disabled={busy} onClick={onSync}>
            체결 확인(실제로 거래됐는지)
          </button>
        ) : null}
      </form>
      {orderSummary ? <p className="order-summary">{orderSummary}</p> : null}
      {check ? (
        <div className={`order-check ${check.ok ? "is-ok" : "is-blocked"}`} role="status">
          <p className="order-check-title">
            {check.name} {check.code} {check.side === "buy" ? "매수" : "매도"} 주문 확인 ·{" "}
            {check.ok ? "주문할 수 있습니다" : "이대로는 주문되지 않습니다"} (주문은 나가지 않았습니다)
          </p>
          <p className="note">
            {check.order_type === "limit" ? `지정가 ${formatWon(check.basis_price)}` : `현재가 ${formatWon(check.price)} 기준 시장가`} ·{" "}
            {check.quantity}주 · 약 {formatWon(check.order_amount)}
            {check.change_rate != null ? ` · 전일 대비 ${check.change_rate > 0 ? "+" : ""}${check.change_rate.toFixed(2)}%` : ""}
            {check.upper_limit ? ` · 상한가 ${formatWon(check.upper_limit)} / 하한가 ${formatWon(check.lower_limit)}` : ""}
          </p>
          <p className="note">
            {check.orderable_cash != null ? `주문가능현금 ${formatWon(check.orderable_cash)} · 최대 ${check.buyable_quantity}주 · ` : ""}
            {check.sellable != null ? `매도 가능 ${check.sellable}주 · ` : ""}
            {check.invested != null ? `투자 중 ${formatWon(check.invested)} / ` : ""}
            {check.max_invest != null ? `최대 투자 ${formatWon(check.max_invest)}` : ""}
          </p>
          {isLive && check.ok && check.confirm_token ? (
            <div className="actions">
              <button type="button" className="primary" disabled={busy} onClick={onConfirmLive}>
                이대로 실전 {check.side === "buy" ? "매수" : "매도"}
              </button>
              <span className="note">{check.confirm_seconds}초 안에 눌러 주세요. 지나면 다시 주문 확인을 해야 합니다.</span>
            </div>
          ) : null}
          {check.blocks.length > 0 ? (
            <ul className="notes">
              {check.blocks.map((item, index) => (
                <li key={`${item}-${index}`}>{item}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {selected && quote && broker === "local-paper" ? (
        <p className="note">기준 가격 {formatWon(quote.close)}. 저장된 마지막 일봉이며 실제 체결가가 아닙니다.</p>
      ) : null}
      {selected && quote && broker !== "local-paper" ? (
        <p className="note">
          저장된 마지막 일봉 종가 {formatWon(quote.close)}. 한도 확인과 금액 주문의 수량 계산에는 주문 직전 KIS 현재가(지정가면 지정가)를
          씁니다.
        </p>
      ) : null}
      {selected && quote === null && broker === "local-paper" ? (
        <p className="note">이 종목의 일봉이 없으면 분봉 종가를 쓰고, 봉이 전혀 없으면 체결하지 않습니다.</p>
      ) : null}

      <form className="indicator-form" onSubmit={onSaveRisk}>
        <label className="wide">
          한 번에 쓸 금액(원)
          <span className="field-hint">금액으로 주문할 때와 자동매매가 한 번 살 때 쓰는 금액입니다. 예: 1000000 = 100만 원.</span>
          <input value={riskForm.order_amount} onChange={(event) => updateRiskField("order_amount", event.target.value)} inputMode="numeric" />
        </label>
        <label>
          한 번에 살 최대 주수
          <span className="field-hint">비워 두면 제한이 없습니다.</span>
          <input
            value={riskForm.max_quantity}
            onChange={(event) => updateRiskField("max_quantity", event.target.value)}
            inputMode="numeric"
            placeholder="제한 없음"
          />
        </label>
        <label>
          손절 기준(%)
          <span className="field-hint">산 가격보다 이만큼 떨어지면 팝니다. 예: 5 = 5% 하락.</span>
          <input
            value={riskForm.stop_loss_percent}
            onChange={(event) => updateRiskField("stop_loss_percent", event.target.value)}
            inputMode="decimal"
          />
        </label>
        <label>
          익절 기준(%)
          <span className="field-hint">산 가격보다 이만큼 오르면 팝니다. 예: 10 = 10% 상승.</span>
          <input
            value={riskForm.take_profit_percent}
            onChange={(event) => updateRiskField("take_profit_percent", event.target.value)}
            inputMode="decimal"
          />
        </label>
        <label>
          하루 최대 매수 횟수
          <span className="field-hint">하루에 이 횟수까지만 삽니다.</span>
          <input
            value={riskForm.max_daily_buys}
            onChange={(event) => updateRiskField("max_daily_buys", event.target.value)}
            inputMode="numeric"
          />
        </label>
        <button type="submit" disabled={busy}>
          안전 한도 저장
        </button>
      </form>

      <h2>{isKis ? "KIS 보유" : "보유"}</h2>
      {shown.length === 0 ? <p className="empty">보유 종목이 없습니다.</p> : null}
      {shown.length > 0 ? (
        <div className="table-wrap">
          <table className="table stack-on-narrow">
            <caption>{isKis ? "KIS 잔고" : "모의 보유"}</caption>
            <thead>
              <tr>
                <th>종목</th>
                <th>수량</th>
                {isKis ? <th>주문가능</th> : null}
                <th>평균가</th>
                <th>현재가</th>
                <th>평가 손익</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((item) => (
                <tr key={item.symbol_code}>
                  <td data-label="종목">{item.name ? `${item.name} ${item.symbol_code}` : item.symbol_code}</td>
                  <td data-label="수량">{new Intl.NumberFormat("ko-KR").format(item.quantity)}</td>
                  {isKis ? <td data-label="주문가능">{new Intl.NumberFormat("ko-KR").format(item.orderable)}</td> : null}
                  <td data-label="평균가">{formatWon(item.avg_price)}</td>
                  <td data-label="현재가">{item.last_price == null ? "—" : formatWon(item.last_price)}</td>
                  <td data-label="평가 손익" className={item.unrealized_pnl == null ? "" : pnlClass(item.unrealized_pnl)}>
                    {item.unrealized_pnl == null ? "—" : formatSignedWon(item.unrealized_pnl)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {brokerOrders ? (
        <>
          <h2>오늘 KIS 주문·체결</h2>
          {brokerOrders.length === 0 ? <p className="empty">오늘 KIS 주문 내역이 없습니다.</p> : null}
          {brokerOrders.length > 0 ? (
            <div className="table-wrap">
              <table className="table order-table stack-on-narrow">
                <caption>KIS 주문체결 조회</caption>
                <thead>
                  <tr>
                    <th>주문번호</th>
                    <th>종목</th>
                    <th>구분</th>
                    <th>주문</th>
                    <th>체결</th>
                    <th>평균가</th>
                  </tr>
                </thead>
                <tbody>
                  {brokerOrders.map((item) => (
                    <tr key={item.order_no}>
                      <td data-label="주문번호">{item.order_no}</td>
                      <td data-label="종목">
                        {item.name} {item.code}
                      </td>
                      <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                        {sideLabel(item.side)}
                      </td>
                      <td data-label="주문">{item.ordered}주</td>
                      <td data-label="체결">
                        {item.filled}주{item.cancelled ? " · 취소" : ""}
                        {item.rejected > 0 ? ` · 거부 ${item.rejected}주` : ""}
                      </td>
                      <td data-label="평균가">{item.filled > 0 ? formatWon(item.avg_price) : "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}
        </>
      ) : null}

      <h2>주문</h2>
      {orders.length === 0 ? <p className="empty">주문 내역이 없습니다.</p> : null}
      {orders.length > 0 ? (
        <div className="table-wrap">
          <table className="table order-table stack-on-narrow">
            <caption>{isKis ? "주문 기록" : "모의 체결"}</caption>
            <thead>
              <tr>
                <th>시각</th>
                <th>종목</th>
                <th>구분</th>
                <th>수량</th>
                <th>가격</th>
                <th>내용</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((item) => (
                <tr key={item.id}>
                  <td data-label="시각">{formatTime(item.created_at)}</td>
                  <td data-label="종목">
                    {item.symbol_name ? `${item.symbol_name} (${item.symbol_code})` : item.symbol_code}
                  </td>
                  <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                    {sideLabel(item.side)}
                  </td>
                  <td data-label="수량">{new Intl.NumberFormat("ko-KR").format(item.quantity)}</td>
                  <td data-label="가격">
                    {formatWon(item.price)}
                    {item.order_type === "limit" ? " · 지정가" : ""}
                  </td>
                  <td data-label="내용" className="reason">
                    <span className={`order-status status-${item.status}`}>{statusLabel(item.status)}</span> {item.message}
                    {item.broker_order_id && REVISABLE.includes(item.status) ? (
                      <span className="revise">
                        <input
                          aria-label="정정 가격"
                          placeholder="정정 가격"
                          inputMode="numeric"
                          value={modifyPrices[item.id] || ""}
                          onChange={(event) => setModifyPrices((current) => ({ ...current, [item.id]: event.target.value }))}
                        />
                        <button type="button" disabled={busy || !modifyPrices[item.id]} onClick={() => onRevise(item, "modify")}>
                          정정
                        </button>
                        <button type="button" disabled={busy} onClick={() => onRevise(item, "cancel")}>
                          취소
                        </button>
                      </span>
                    ) : null}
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
