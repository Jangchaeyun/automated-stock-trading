import { useEffect, useState } from "react";
import AccountPanel from "../components/AccountPanel.jsx";
import KisKeyPanel from "../components/KisKeyPanel.jsx";
import NotificationPanel from "../components/NotificationPanel.jsx";
import StatusCard from "../components/StatusCard.jsx";
import { approveLive, fetchAccountStatus, fetchStatus, revokeLive, toUserMessage } from "../services/api.js";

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
  const [confirm, setConfirm] = useState("");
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

  async function onApprove(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await approveLive(confirm);
      setConfirm("");
      setStatus(await fetchStatus());
      setNotice("실주문을 승인했습니다. 오늘 자정(한국 시각)까지만 유효합니다.");
    } catch (approveError) {
      setError(toUserMessage(approveError));
    } finally {
      setBusy(false);
    }
  }

  async function onRevoke() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await revokeLive();
      setStatus(await fetchStatus());
      setNotice("실주문 승인을 해제했습니다.");
    } catch (revokeError) {
      setError(toUserMessage(revokeError));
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
              value={!status.live_switch_on ? "꺼짐" : status.live_trading_enabled ? "오늘 승인됨" : "켜짐 · 승인 전"}
              tone={status.live_trading_enabled ? "warn" : "off"}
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
            <h2>실주문 승인</h2>
            <ul className="note">
              <li>실주문 스위치(.env): {status.live_switch_on ? "켜짐" : "꺼짐"}</li>
              <li>실전 KIS 키: {status.live_keys_ready ? "설정됨" : "없음"}</li>
              <li>
                오늘 승인:{" "}
                {status.live_trading_enabled && status.live_approved_until
                  ? `${formatTime(status.live_approved_until)}까지 유효`
                  : "없음"}
              </li>
            </ul>
            {!status.live_switch_on ? (
              <p className="note">
                실전 계좌는 꺼져 있습니다. 켜려면 .env에서 TRADING_MODE=live, LIVE_TRADING_ENABLED=true로 바꾸고 실전 키를 넣은 뒤 서버를
                다시 켜야 합니다. 켜도 모의투자는 그대로 쓸 수 있고, 여기서 승인해야 실전 주문이 나갑니다.
              </p>
            ) : null}
            {status.live_switch_on && !status.live_trading_enabled ? (
              <form className="indicator-form" onSubmit={onApprove}>
                <label className="wide">
                  확인 문구 「{status.live_confirm_text}」
                  <input value={confirm} onChange={(event) => setConfirm(event.target.value)} />
                </label>
                <button type="submit" className="primary" disabled={busy || !status.live_keys_ready}>
                  실주문 승인
                </button>
              </form>
            ) : null}
            {status.live_trading_enabled ? (
              <div className="actions">
                <button type="button" onClick={onRevoke} disabled={busy}>
                  승인 해제
                </button>
              </div>
            ) : null}
          </section>
        </>
      ) : null}
      <AccountPanel user={user} />
    </section>
  );
}
