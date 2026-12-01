import { useEffect, useState } from "react";
import {
  deleteNotifications,
  fetchNotifications,
  saveNotifications,
  testNotifications,
  toUserMessage,
} from "../services/api.js";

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
  const [token, setToken] = useState("");
  const [chatId, setChatId] = useState("");
  const [orders, setOrders] = useState(true);
  const [alerts, setAlerts] = useState(true);
  const [enabled, setEnabled] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  function apply(next) {
    setInfo(next);
    setOrders(next.notify_orders);
    setAlerts(next.notify_alerts);
    setEnabled(next.configured ? next.enabled : true);
  }

  useEffect(() => {
    let ignore = false;
    fetchNotifications()
      .then((data) => {
        if (!ignore) apply(data);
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
    });
  }

  function handleTest() {
    return run(async () => {
      const result = await testNotifications();
      setNotice(result.message);
    }).then(async () => {
      // 시험이 실패해도 마지막 전송 결과는 화면에 갱신해 보여 준다.
      try {
        apply(await fetchNotifications());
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
        <h2>휴대폰 알림 (텔레그램)</h2>
      </div>
      <p className="card-hint">
        자동매매가 주문을 내거나 오류로 멈추면 텔레그램으로 알려 줍니다. 화면을 계속 열어 두지 않아도 됩니다. 봇 토큰은 서버에서
        암호화해 저장하고, 화면에는 끝 몇 자리만 보입니다.
      </p>
      {info.encryption_ready ? null : (
        <p className="banner" role="alert">
          서버 .env에 CREDENTIAL_KEY가 없어 알림 정보를 저장할 수 없습니다. 키를 넣고 서버를 다시 켜 주세요.
        </p>
      )}

      <details className="glossary">
        <summary>처음 설정하는 방법 (3분)</summary>
        <ol className="notify-steps">
          <li>텔레그램 앱에서 <strong>@BotFather</strong>를 검색해 대화를 시작하고 <code>/newbot</code>을 보냅니다. 안내대로 봇 이름을 정하면 <strong>봇 토큰</strong>(123456789:ABC… 모양)을 줍니다.</li>
          <li>방금 만든 <strong>내 봇을 검색해 들어가서 아무 말이나 한 번 보냅니다</strong>. 이걸 안 하면 봇이 나에게 메시지를 보낼 수 없습니다.</li>
          <li><strong>@userinfobot</strong>에게 말을 걸면 내 <strong>채팅 ID</strong>(숫자)를 알려 줍니다.</li>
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
            주문이 나갔을 때 (자동 매수·매도, 손절·익절)
          </label>
          <label className="check">
            <input type="checkbox" checked={alerts} onChange={(event) => setAlerts(event.target.checked)} />
            문제가 생겼을 때 (오류, 예상 밖 중지, 서버 재시작)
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
    </section>
  );
}
