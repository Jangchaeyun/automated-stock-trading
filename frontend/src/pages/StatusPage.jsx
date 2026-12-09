/**
 * 계좌 화면: KIS 연결 · 실주문 스위치 표시 · 당일 매도→매수 승인 · 무인 자동매매 · 알림.
 * 승인/무인 API만 호출하고, 실제 게이트 판정은 서버 live_gate가 한다.
 */
import { useEffect, useState } from "react";
import AccountPanel from "../components/AccountPanel.jsx";
import KisKeyPanel from "../components/KisKeyPanel.jsx";
import NotificationPanel from "../components/NotificationPanel.jsx";
import StatusCard from "../components/StatusCard.jsx";
import {
  approveLive,
  disableHandsFree,
  enableHandsFree,
  fetchAccountStatus,
  fetchStatus,
  revokeLive,
  toUserMessage,
} from "../services/api.js";

const BROKER_LABELS = {
  "local-paper": "로컬 모의체결",
  "kis-paper": "KIS 모의투자",
  "kis-live": "KIS 실전",
};

function formatWon(amount) {
  return `${new Intl.NumberFormat("ko-KR").format(amount)}원`;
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

function ConnectionRow({ title, info, busy, onCheck }) {
  if (!info) {
    return <li>{title}: 불러오는 중</li>;
  }
  const state =
    info.connected === true ? "연결됨" : info.connected === false ? "연결 실패" : info.configured ? "확인 전" : "키 없음";
  return (
    <li className="connection-row">
      <strong>{title}</strong> · {state}
      {info.account ? ` · 계좌 ${info.account}` : ""}
      {info.token_expires_at ? ` · 토큰 ${formatTime(info.token_expires_at)}까지` : info.configured ? " · 토큰 없음" : ""}
      <br />
      <span className="note">
        {info.message} (조회 {formatTime(info.checked_at)})
      </span>
      {info.configured && info.enabled && info.route !== "local-paper" ? (
        <button type="button" onClick={onCheck} disabled={busy}>
          연결 확인
        </button>
      ) : null}
    </li>
  );
}

export default function StatusPage({ user }) {
  const [connections, setConnections] = useState({ paper: null, live: null });
  const [status, setStatus] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sellConfirm, setSellConfirm] = useState("");
  const [buyConfirm, setBuyConfirm] = useState("");
  const [handsConfirm, setHandsConfirm] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let ignore = false;
    fetchStatus()
      .then((data) => {
        if (!ignore) {
          setStatus(data);
        }
      })
      .catch((loadError) => {
        if (!ignore) {
          setError(toUserMessage(loadError));
        }
      });
    Promise.all([fetchAccountStatus("paper"), fetchAccountStatus("live")])
      .then(([paper, live]) => {
        if (!ignore) {
          setConnections({ paper, live });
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
  }, []);

  async function onCheck(target) {
    setBusy(true);
    setError("");
    try {
      const info = await fetchAccountStatus(target, true);
      setConnections((current) => ({ ...current, [target]: info }));
    } catch (checkError) {
      setError(toUserMessage(checkError));
    } finally {
      setBusy(false);
    }
  }

  async function onApprove(side) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const text = side === "sell" ? sellConfirm : buyConfirm;
      await approveLive(text, side);
      if (side === "sell") {
        setSellConfirm("");
      } else {
        setBuyConfirm("");
      }
      setStatus(await fetchStatus());
      setNotice(
        side === "sell"
          ? "실전 매도를 승인했습니다. 오늘 자정(한국 시각)까지 유효합니다. 이제 매수 승인을 할 수 있습니다."
          : "실전 매수를 승인했습니다. 오늘 자정(한국 시각)까지 유효합니다.",
      );
    } catch (approveError) {
      setError(toUserMessage(approveError));
    } finally {
      setBusy(false);
    }
  }

  async function onRevoke(side) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await revokeLive(side);
      setStatus(await fetchStatus());
      setNotice(
        side === "sell"
          ? "매도 승인을 해제했습니다. 매수 승인과 실전 자동매매·무인도 함께 꺼집니다."
          : "매수 승인을 해제했습니다. 실전 자동매매 매수도 함께 꺼집니다.",
      );
    } catch (revokeError) {
      setError(toUserMessage(revokeError));
    } finally {
      setBusy(false);
    }
  }

  async function onHandsFreeOn(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await enableHandsFree(handsConfirm);
      setHandsConfirm("");
      setStatus(await fetchStatus());
      setNotice("무인 자동매매를 허용했습니다. 서버만 켜 두면 매일 승인·시작 없이 매수·매도가 이어집니다.");
    } catch (handsError) {
      setError(toUserMessage(handsError));
    } finally {
      setBusy(false);
    }
  }

  async function onHandsFreeOff() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await disableHandsFree();
      setStatus(await fetchStatus());
      setNotice("무인 자동매매를 해제했습니다. 이후에는 다시 승인·시작이 필요합니다.");
    } catch (handsError) {
      setError(toUserMessage(handsError));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section>
      <KisKeyPanel />
      <NotificationPanel />
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}

      {!status && !error ? <p className="loading">상태를 불러오는 중</p> : null}

      {status ? (
        <>
          <div className="grid">
            <StatusCard label="서버" value="연결됨" tone="ok" />
            <StatusCard label="데이터베이스" value="연결됨" tone="ok" />
            <StatusCard label="모의투자 계좌" value={BROKER_LABELS[status.broker] || status.broker} tone="ok" />
            <StatusCard
              label="실전 계좌"
              value={
                !status.live_switch_on
                  ? "꺼짐"
                  : status.live_buy_approved
                    ? "매도·매수 승인"
                    : status.live_sell_approved
                      ? "매도만 승인"
                      : "켜짐 · 승인 전"
              }
              tone={status.live_sell_approved || status.live_buy_approved ? "warn" : "off"}
            />
            <StatusCard
              label="무인 자동매매"
              value={status.hands_free ? "허용됨" : "꺼짐"}
              tone={status.hands_free ? "warn" : "off"}
            />
            <StatusCard
              label="자동매매 (모의투자)"
              value={status.auto_trading_enabled ? "실행 중" : "중지"}
              tone={status.auto_trading_enabled ? "warn" : "off"}
            />
            <StatusCard label="KIS 모의투자 키" value={status.kis_paper_ready ? "설정됨" : "없음"} tone="neutral" />
            <StatusCard label="로컬 모의 현금" value={formatWon(status.cash)} />
            <StatusCard label="모의 최대 투자 금액" value={formatWon(status.max_invest_amount)} />
            <StatusCard label="실전 최대 투자 금액" value={formatWon(status.live_max_invest_amount)} />
          </div>

          <section className="live-panel">
            <h2>계좌 연결</h2>
            <ul className="note connections">
              <ConnectionRow title="모의투자" info={connections.paper} busy={busy} onCheck={() => onCheck("paper")} />
              <ConnectionRow title="실전" info={connections.live} busy={busy} onCheck={() => onCheck("live")} />
            </ul>
          </section>

          <section className="live-panel">
            <h2>실주문 승인 (매도 → 매수)</h2>
            <p className="note">
              보유 보호를 위해 매도 승인을 먼저 한 뒤, 필요할 때 매수 승인을 합니다. 승인은 오늘 자정(한국 시각)까지입니다.
            </p>
            <ul className="note">
              <li>실주문 스위치(.env): {status.live_switch_on ? "켜짐" : "꺼짐"}</li>
              <li>실전 KIS 키: {status.live_keys_ready ? "설정됨" : "없음"}</li>
              <li>
                매도 승인:{" "}
                {status.live_sell_approved && status.live_sell_approved_until
                  ? `${formatTime(status.live_sell_approved_until)}까지`
                  : "없음"}
              </li>
              <li>
                매수 승인:{" "}
                {status.live_buy_approved && status.live_buy_approved_until
                  ? `${formatTime(status.live_buy_approved_until)}까지`
                  : "없음"}
              </li>
            </ul>
            {!status.live_switch_on ? (
              <p className="note">
                실전 계좌는 꺼져 있습니다. 켜려면 .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾸고 실전 키를 넣은 뒤 서버를
                다시 켜야 합니다. 켜도 모의투자는 그대로 쓸 수 있고, 여기서 승인해야 실전 주문이 나갑니다.
              </p>
            ) : null}
            {status.live_switch_on ? (
              <div className="indicator-form">
                <div className="wide">
                  <h3>1. 매도 승인</h3>
                  {status.live_sell_approved ? (
                    <div className="actions">
                      <p className="note">매도 승인됨. 손절·익절·매도 주문이 가능합니다.</p>
                      <button type="button" onClick={() => onRevoke("sell")} disabled={busy}>
                        매도 승인 해제
                      </button>
                    </div>
                  ) : (
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        onApprove("sell");
                      }}
                    >
                      <label className="wide">
                        확인 문구 「{status.live_sell_confirm_text}」
                        <input value={sellConfirm} onChange={(event) => setSellConfirm(event.target.value)} />
                      </label>
                      <button
                        type="submit"
                        className="primary"
                        disabled={busy || !status.live_keys_ready || sellConfirm.trim() !== status.live_sell_confirm_text}
                      >
                        매도 승인
                      </button>
                    </form>
                  )}
                </div>
                <div className="wide">
                  <h3>2. 매수 승인</h3>
                  {!status.live_sell_approved ? (
                    <p className="note">보유 보호(매도)를 먼저 켠 뒤 매수 승인을 할 수 있습니다.</p>
                  ) : status.live_buy_approved ? (
                    <div className="actions">
                      <p className="note">매수 승인됨. 신규 매수 주문이 가능합니다.</p>
                      <button type="button" onClick={() => onRevoke("buy")} disabled={busy}>
                        매수 승인 해제
                      </button>
                    </div>
                  ) : (
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        onApprove("buy");
                      }}
                    >
                      <label className="wide">
                        확인 문구 「{status.live_buy_confirm_text}」
                        <input value={buyConfirm} onChange={(event) => setBuyConfirm(event.target.value)} />
                      </label>
                      <button
                        type="submit"
                        className="primary"
                        disabled={busy || !status.live_keys_ready || buyConfirm.trim() !== status.live_buy_confirm_text}
                      >
                        매수 승인
                      </button>
                    </form>
                  )}
                </div>
              </div>
            ) : null}
          </section>

          <section className="live-panel">
            <h2>무인 자동매매</h2>
            <p className="note">
              한 번 허용하면 매일 매도·매수 승인과 자동매매 시작을 서버가 대신합니다. 전략·한도·종목(또는 자동 선정)을 먼저 저장해
              두고, PC/서버만 켜 두면 장중에 손 없이 사고팝니다. .env 실주문 스위치와 긴급 중지는 그대로입니다.
            </p>
            {!status.live_switch_on ? (
              <p className="note">실주문 스위치가 꺼져 있으면 무인을 켤 수 없습니다.</p>
            ) : status.hands_free ? (
              <div className="actions">
                <p className="notice">무인 자동매매 허용 중 — 당일 승인·매도/매수 자동을 서버가 유지합니다.</p>
                <button type="button" onClick={onHandsFreeOff} disabled={busy}>
                  무인 해제
                </button>
              </div>
            ) : (
              <form className="indicator-form" onSubmit={onHandsFreeOn}>
                <label className="wide">
                  확인 문구 「{status.hands_free_confirm_text}」
                  <input value={handsConfirm} onChange={(event) => setHandsConfirm(event.target.value)} />
                </label>
                <button
                  type="submit"
                  className="primary"
                  disabled={
                    busy || !status.live_keys_ready || handsConfirm.trim() !== status.hands_free_confirm_text
                  }
                >
                  무인 자동매매 허용
                </button>
              </form>
            )}
          </section>
        </>
      ) : null}
      <AccountPanel user={user} />
    </section>
  );
}
