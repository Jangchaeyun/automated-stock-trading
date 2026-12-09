import { useEffect, useState } from "react";
import {
  deleteNotifications,
  fetchNotifications,
  fetchRecentNotifications,
  saveNotifications,
  testNotifications,
  toUserMessage,
} from "../services/api.js";
import {
  isWebNotifyEnabled,
  requestWebNotifyPermission,
  setWebNotifyEnabled,
  setWebNotifyLastId,
  webNotifyPermission,
  webNotifySupported,
} from "../services/webNotify.js";

const KIND_LABELS = { order: "매수·매도", daily: "오늘 성과", report: "분석 리포트", alert: "알림" };

function permissionLabel(value) {
  if (value === "unsupported") return "이 브라우저는 웹 알림을 지원하지 않습니다";
  if (value === "granted") return "허용됨";
  if (value === "denied") return "차단됨 · 브라우저 사이트 설정에서 알림을 허용해 주세요";
  return "아직 묻지 않음";
}

function sentAt(value) {
  if (!value) {
    return "";
  }
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

export default function NotificationPanel() {
  const [info, setInfo] = useState(null);
  const [recent, setRecent] = useState([]);
  const [token, setToken] = useState("");
  const [chatId, setChatId] = useState("");
  const [orders, setOrders] = useState(true);
  const [alerts, setAlerts] = useState(true);
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [webEnabled, setWebEnabled] = useState(isWebNotifyEnabled());
  const [webPermission, setWebPermission] = useState(webNotifyPermission());

  function apply(next) {
    setInfo(next);
    setOrders(next.notify_orders);
    setAlerts(next.notify_alerts);
    setEnabled(next.configured ? next.enabled : true);
  }

  async function loadRecent() {
    try {
      setRecent(await fetchRecentNotifications(20));
    } catch {
      /* 최근 목록 실패는 설정 화면을 막지 않는다 */
    }
  }

  useEffect(() => {
    let ignore = false;
    Promise.all([fetchNotifications(), fetchRecentNotifications(20)])
      .then(([data, items]) => {
        if (!ignore) {
          apply(data);
          setRecent(items);
        }
      })
      .catch((caught) => {
        if (!ignore) setError(toUserMessage(caught));
      });
    return () => {
      ignore = true;
    };
  }, []);

  async function run(action) {
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  function handleSave(event) {
    event.preventDefault();
    return run(async () => {
      const saved = await saveNotifications({
        bot_token: token.trim() || null,
        chat_id: chatId.trim() || null,
        enabled,
        notify_orders: orders,
        notify_alerts: alerts,
      });
      setToken("");
      setChatId("");
      apply(saved);
      setNotice("알림 설정을 저장했습니다. 「시험 메시지 보내기」로 휴대폰에 오는지 확인해 보세요.");
      await loadRecent();
    });
  }

  function handleTest() {
    return run(async () => {
      const result = await testNotifications();
      setNotice(result.message);
    }).then(async () => {
      try {
        apply(await fetchNotifications());
        await loadRecent();
      } catch {
        /* 무시 */
      }
    });
  }

  function handleRemove() {
    if (!window.confirm("텔레그램 알림 설정을 지울까요? 저장된 봇 토큰과 채팅 ID가 삭제되고 알림이 오지 않습니다.")) {
      return undefined;
    }
    return run(async () => {
      apply(await deleteNotifications());
      setNotice("알림 설정을 지웠습니다.");
    });
  }

  async function handleWebEnable(on) {
    setError("");
    setNotice("");
    if (!on) {
      setWebNotifyEnabled(false);
      setWebEnabled(false);
      window.dispatchEvent(new Event("web-notify-preference"));
      setNotice("웹 알림을 껐습니다.");
      return;
    }
    if (!webNotifySupported()) {
      setError("이 브라우저는 웹 알림을 지원하지 않습니다.");
      return;
    }
    const permission = await requestWebNotifyPermission();
    setWebPermission(permission);
    if (permission !== "granted") {
      setWebNotifyEnabled(false);
      setWebEnabled(false);
      setError(
        permission === "denied"
          ? "브라우저에서 알림이 차단되어 있습니다. 주소창 왼쪽 자물쇠(또는 사이트 설정)에서 알림을 허용한 뒤 다시 켜 주세요."
          : "웹 알림을 켜려면 브라우저에서 알림을 허용해 주세요.",
      );
      return;
    }
    try {
      const items = await fetchRecentNotifications(1);
      if (items[0]) {
        setWebNotifyLastId(items[0].id);
      }
    } catch {
      /* 무시 */
    }
    setWebNotifyEnabled(true);
    setWebEnabled(true);
    window.dispatchEvent(new Event("web-notify-preference"));
    setNotice("웹 알림을 켰습니다. 자동매매 주문·오류가 생기면 브라우저와 화면에도 표시됩니다.");
  }

  function handleWebTest() {
    setError("");
    setNotice("");
    if (!webNotifySupported()) {
      setError("이 브라우저는 웹 알림을 지원하지 않습니다.");
      return;
    }
    if (webNotifyPermission() !== "granted") {
      setError("먼저 「웹 알림 켜기」로 브라우저 알림을 허용해 주세요.");
      return;
    }
    if (!isWebNotifyEnabled()) {
      setWebNotifyEnabled(true);
      setWebEnabled(true);
      window.dispatchEvent(new Event("web-notify-preference"));
    }
    window.dispatchEvent(
      new CustomEvent("web-notify-demo", {
        detail: {
          id: Date.now(),
          kind: "alert",
          message: "웹 알림 시험입니다. 이 메시지와 브라우저 알림이 보이면 연결되었습니다.",
          created_at: new Date().toISOString(),
        },
      }),
    );
    setNotice("웹 알림 시험을 보냈습니다. 화면 오른쪽 위와 브라우저 알림을 확인해 보세요.");
  }

  if (!info) {
    return (
      <section className="section">
        {error ? (
          <p className="banner" role="alert">
            {error}
          </p>
        ) : (
          <p className="loading">알림 설정을 불러오는 중</p>
        )}
      </section>
    );
  }

  return (
    <section className="section notify-panel">
      <div className="panel-head">
        <h2>웹 브라우저 알림</h2>
      </div>
      <p className="card-hint">
        이 사이트가 열린 동안 매수·매도, 장 마감 전 오늘 성과 요약, 분석 리포트를 브라우저 알림과 화면 토스트로 보여 줍니다. 탭을 닫으면 웹
        알림은 오지 않으니, 자리를 비울 때는 아래 텔레그램도 함께 켜 두는 것이 좋습니다.
      </p>
      <p className="card-hint">
        상태: {webEnabled ? "켜짐" : "꺼짐"} · 브라우저 권한: {permissionLabel(webPermission)}
      </p>
      <div className="actions">
        <button type="button" className="primary" disabled={busy || !webNotifySupported()} onClick={() => handleWebEnable(true)}>
          웹 알림 켜기
        </button>
        <button type="button" disabled={busy || !webEnabled} onClick={() => handleWebEnable(false)}>
          웹 알림 끄기
        </button>
        <button type="button" disabled={busy || !webNotifySupported()} onClick={handleWebTest}>
          웹 알림 시험
        </button>
      </div>

      <div className="panel-head notify-telegram-head">
        <h2>휴대폰 알림 (텔레그램)</h2>
      </div>
      <p className="card-hint">
        매수·매도(직접·자동·손절·익절)와, 평일 15:00~15:25에 오늘 성과 요약과 분석 리포트를 텔레그램으로 알려 줍니다. 화면을 열어 두지 않아도
        됩니다. 봇 토큰은 서버에서 암호화해 저장합니다.
      </p>
      {info.encryption_ready ? null : (
        <p className="banner" role="alert">
          서버 .env에 CREDENTIAL_KEY가 없어 알림 정보를 저장할 수 없습니다. 키를 넣고 서버를 다시 켜 주세요.
        </p>
      )}

      <details className="glossary" open={!info.configured}>
        <summary>처음 설정하는 방법 (3분)</summary>
        <ol className="notify-steps">
          <li>
            텔레그램 앱에서 <strong>@BotFather</strong>를 검색해 대화를 시작하고 <code>/newbot</code>을 보냅니다. 안내대로 봇
            이름을 정하면 <strong>봇 토큰</strong>(123456789:ABC… 모양)을 줍니다.
          </li>
          <li>
            방금 만든 <strong>내 봇을 검색해 들어가서 아무 말이나 한 번 보냅니다</strong>. 이걸 안 하면 봇이 나에게 메시지를 보낼 수
            없습니다.
          </li>
          <li>
            <strong>@userinfobot</strong>에게 말을 걸면 내 <strong>채팅 ID</strong>(숫자)를 알려 줍니다.
          </li>
          <li>아래에 봇 토큰과 채팅 ID를 붙여 넣고 저장한 뒤, 「시험 메시지 보내기」를 눌러 확인합니다.</li>
        </ol>
        <p className="note">봇 토큰은 비밀번호와 같습니다. 다른 사람에게 알려 주지 마세요.</p>
      </details>

      <p className="card-hint">
        {info.configured
          ? `연결됨 · 봇 ${info.token_hint} · 채팅 ${info.chat_hint}${info.enabled ? "" : " · 지금은 꺼 둔 상태"}`
          : "아직 연결하지 않았습니다."}
        {info.last_status ? ` · 마지막 전송: ${info.last_status}${info.last_sent_at ? ` (${sentAt(info.last_sent_at)})` : ""}` : ""}
      </p>

      <form className="form notify-form" onSubmit={handleSave}>
        <label>
          봇 토큰 {info.configured ? "(바꿀 때만 입력)" : ""}
          <input
            type="password"
            value={token}
            onChange={(event) => setToken(event.target.value)}
            placeholder={info.configured ? "저장된 값을 그대로 쓰려면 비워 두세요" : "123456789:ABC..."}
            autoComplete="off"
            maxLength={200}
            required={!info.configured}
          />
        </label>
        <label>
          채팅 ID {info.configured ? "(바꿀 때만 입력)" : ""}
          <input
            value={chatId}
            onChange={(event) => setChatId(event.target.value)}
            placeholder={info.configured ? "저장된 값을 그대로 쓰려면 비워 두세요" : "123456789"}
            autoComplete="off"
            maxLength={100}
            required={!info.configured}
          />
        </label>
        <div className="notify-switches">
          <label className="check">
            <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
            알림 켜기
          </label>
          <label className="check">
            <input type="checkbox" checked={orders} onChange={(event) => setOrders(event.target.checked)} />
            매수·매도할 때 (직접 주문, 자동매매, 손절·익절, 체결)
          </label>
          <label className="check">
            <input type="checkbox" checked={alerts} onChange={(event) => setAlerts(event.target.checked)} />
            장 마감 전 오늘 성과 요약과 분석 리포트 (평일 15:00~15:25)
          </label>
        </div>
        <div className="actions">
          <button type="submit" className="primary" disabled={busy || !info.encryption_ready}>
            {busy ? "처리 중" : "알림 설정 저장"}
          </button>
          <button type="button" onClick={handleTest} disabled={busy || !info.configured}>
            시험 메시지 보내기
          </button>
          {info.configured ? (
            <button type="button" onClick={handleRemove} disabled={busy}>
              설정 지우기
            </button>
          ) : null}
        </div>
      </form>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}

      <div className="notify-recent">
        <div className="panel-head">
          <h3>최근 알림 기록</h3>
          <button type="button" onClick={() => run(loadRecent)} disabled={busy}>
            새로고침
          </button>
        </div>
        {recent.length === 0 ? (
          <p className="empty">아직 알림으로 남긴 기록이 없습니다. 자동매매·손절·익절·시험 메시지가 여기에 쌓입니다.</p>
        ) : (
          <ul className="notify-recent-list">
            {recent.map((item) => (
              <li key={item.id} className={item.kind === "order" ? "is-order" : item.kind === "daily" ? "is-daily" : "is-alert"}>
                <span className="notify-kind">{KIND_LABELS[item.kind] || item.kind}</span>
                <span className="notify-time">{sentAt(item.created_at)}</span>
                <p>{item.message}</p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
