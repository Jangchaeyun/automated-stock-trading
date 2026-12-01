import { useCallback, useEffect, useState } from "react";
import {
  adminResetPassword,
  adminSetUserActive,
  adminUnlockUser,
  fetchAdminUsers,
  fetchMaintenance,
  runBackup,
  toUserMessage,
} from "../services/api.js";

function megabytes(bytes) {
  return `${(bytes / (1024 * 1024)).toFixed(bytes < 1024 * 1024 ? 2 : 1)}MB`;
}

function BackupPanel() {
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setInfo(await fetchMaintenance());
  }, []);

  useEffect(() => {
    load().catch((caught) => setError(toUserMessage(caught)));
  }, [load]);

  async function handleBackup() {
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const made = await runBackup();
      setNotice(`백업을 만들었습니다: ${made.name}`);
      await load();
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="section">
      <h2>백업과 기록 정리</h2>
      {info ? (
        <p className="card-hint">
          {info.supported
            ? `${info.interval_hours}시간마다 자동으로 백업하고 최근 ${info.keep}개만 남깁니다. 실행·오류 기록은 ${info.log_retention_days}일이 지나면 지웁니다(주문·체결 기록은 지우지 않습니다). 저장 위치: ${info.backup_folder}`
            : "이 DB는 SQLite가 아니라서 자동 백업을 하지 않습니다. DB 도구(pg_dump 등)로 따로 백업해 주세요."}
        </p>
      ) : null}
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}
      {info && info.supported ? (
        <>
          <div className="actions">
            <button type="button" className="primary" onClick={handleBackup} disabled={busy}>
              {busy ? "백업 중" : "지금 백업"}
            </button>
          </div>
          {info.backups.length === 0 ? (
            <p className="empty">아직 백업이 없습니다. 서버가 켜져 있으면 곧 자동으로 만듭니다.</p>
          ) : (
            <div className="table-wrap">
              <table className="table order-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>파일</th>
                    <th>만든 시각</th>
                    <th>크기</th>
                  </tr>
                </thead>
                <tbody>
                  {info.backups.map((item) => (
                    <tr key={item.name}>
                      <td data-label="파일">{item.name}</td>
                      <td data-label="만든 시각">{day(item.created_at)}</td>
                      <td data-label="크기">{megabytes(item.size_bytes)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <details className="glossary">
            <summary>복원하는 방법</summary>
            <ol className="notify-steps">
              <li>서버를 끕니다.</li>
              <li>복원할 백업 파일을 <code>data/trading.db</code>로 복사해 덮어씁니다(덮어쓰기 전에 지금 파일을 따로 복사해 두세요).</li>
              <li>서버를 다시 켭니다.</li>
            </ol>
            <p className="note">
              백업에는 암호화된 KIS 키와 알림 토큰이 들어 있어서, 복원하려면 <code>.env</code>의 CREDENTIAL_KEY가 백업 때와 같아야 합니다. 이 값은
              백업 파일과 따로 안전한 곳에 보관해 두세요.
            </p>
          </details>
        </>
      ) : null}
    </section>
  );
}

function day(value) {
  if (!value) {
    return "—";
  }
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    year: "2-digit",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

function stateText(item) {
  if (!item.is_active) {
    return "비활성";
  }
  if (item.locked) {
    return "로그인 잠김";
  }
  return "정상";
}

export default function AdminPage() {
  const [users, setUsers] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [temporary, setTemporary] = useState(null);

  const load = useCallback(async () => {
    setUsers(await fetchAdminUsers());
  }, []);

  useEffect(() => {
    load().catch((caught) => setError(toUserMessage(caught)));
  }, [load]);

  async function run(action, message) {
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
      if (message) {
        setNotice(message);
      }
      await load();
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  function onUnlock(item) {
    return run(() => adminUnlockUser(item.id), `${item.username}의 로그인 잠금을 풀었습니다.`);
  }

  function onToggle(item) {
    const turningOff = item.is_active;
    if (
      turningOff &&
      !window.confirm(
        `${item.username} 계정을 비활성화할까요? 로그인이 모두 끊기고 자동매매가 꺼집니다. 미체결 주문은 그대로 남습니다.`,
      )
    ) {
      return undefined;
    }
    return run(
      () => adminSetUserActive(item.id, !item.is_active),
      turningOff ? `${item.username} 계정을 비활성화했습니다.` : `${item.username} 계정을 다시 활성화했습니다.`,
    );
  }

  function onReset(item) {
    if (!window.confirm(`${item.username}의 임시 비밀번호를 발급할까요? 지금 비밀번호는 못 쓰게 되고 로그인이 모두 끊깁니다.`)) {
      return undefined;
    }
    setTemporary(null);
    return run(async () => {
      const result = await adminResetPassword(item.id);
      setTemporary(result);
    });
  }

  async function copyTemporary() {
    try {
      await navigator.clipboard.writeText(temporary.temporary_password);
      setNotice("임시 비밀번호를 복사했습니다.");
    } catch {
      setNotice("복사하지 못했습니다. 직접 선택해서 복사해 주세요.");
    }
  }

  return (
    <section className="admin-page">
      <BackupPanel />
      <section className="section">
        <h2>사용자 관리 (운영자 전용)</h2>
        <p className="card-hint">
          사용자 목록을 보고, 로그인이 잠긴 사용자를 풀어 주고, 비밀번호를 잊은 사용자에게 임시 비밀번호를 발급합니다. 다른 사용자의
          주문, 키, 잔고, 설정은 볼 수 없습니다.
        </p>
        {error ? (
          <p className="banner" role="alert">
            {error}
          </p>
        ) : null}
        {notice ? <p className="notice">{notice}</p> : null}
        {temporary ? (
          <div className="order-check is-ok">
            <p className="order-check-title">{temporary.username}의 임시 비밀번호 (이 화면에서만 보입니다)</p>
            <p>
              <code className="temp-password">{temporary.temporary_password}</code>{" "}
              <button type="button" onClick={copyTemporary}>
                복사
              </button>
            </p>
            <p className="note">사용자에게 안전하게 전달하고, 로그인한 뒤 바로 「계좌 → 내 계정」에서 비밀번호를 바꾸게 안내해 주세요.</p>
          </div>
        ) : null}
        {users === null && !error ? <p className="loading">사용자 목록을 불러오는 중</p> : null}
        {users ? (
          <div className="table-wrap">
            <table className="table order-table stack-on-narrow">
              <thead>
                <tr>
                  <th>아이디</th>
                  <th>가입일</th>
                  <th>최근 로그인</th>
                  <th>상태</th>
                  <th>자동매매</th>
                  <th>관리</th>
                </tr>
              </thead>
              <tbody>
                {users.map((item) => (
                  <tr key={item.id}>
                    <td data-label="아이디">
                      {item.username}
                      {item.is_admin ? " (운영자)" : ""}
                    </td>
                    <td data-label="가입일">{day(item.created_at)}</td>
                    <td data-label="최근 로그인">{day(item.last_login_at)}</td>
                    <td data-label="상태">{stateText(item)}</td>
                    <td data-label="자동매매">{item.auto_trading ? "켜짐" : "꺼짐"}</td>
                    <td data-label="관리">
                      {item.is_admin ? (
                        "—"
                      ) : (
                        <div className="actions">
                          {item.locked ? (
                            <button type="button" onClick={() => onUnlock(item)} disabled={busy}>
                              잠금 해제
                            </button>
                          ) : null}
                          <button type="button" onClick={() => onToggle(item)} disabled={busy}>
                            {item.is_active ? "비활성화" : "활성화"}
                          </button>
                          <button type="button" onClick={() => onReset(item)} disabled={busy}>
                            임시 비밀번호
                          </button>
                        </div>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : null}
      </section>
    </section>
  );
}
