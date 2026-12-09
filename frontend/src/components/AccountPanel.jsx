import { useState } from "react";
import { changePassword, deleteAccount, toUserMessage } from "../services/api.js";

const WITHDRAW_TEXT = "탈퇴합니다";

export function PasswordForm({ forced = false, onChanged }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) {
      return;
    }
    setError("");
    setNotice("");
    if (next !== again) {
      setError("새 비밀번호 두 칸이 서로 다릅니다. 다시 확인해 주세요.");
      return;
    }
    setBusy(true);
    try {
      await changePassword(current, next);
      setCurrent("");
      setNext("");
      setAgain("");
      setNotice("비밀번호를 바꿨습니다. 다른 기기에서 로그인한 상태는 모두 끊겼습니다.");
      onChanged?.();
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="form account-form" onSubmit={handleSubmit}>
      <h3>{forced ? "임시 비밀번호 바꾸기" : "비밀번호 바꾸기"}</h3>
      {forced ? (
        <p className="notice">운영자가 발급한 임시 비밀번호로는 다른 기능을 쓸 수 없습니다. 새 비밀번호로 바꾼 뒤 계속하세요.</p>
      ) : null}
      <label>
        지금 쓰는 비밀번호
        <input type="password" value={current} onChange={(event) => setCurrent(event.target.value)} autoComplete="current-password" required />
      </label>
      <label>
        새 비밀번호 <span className="field-hint">8자 이상. 다른 곳에서 쓰지 않는 비밀번호를 권장합니다.</span>
        <input type="password" value={next} onChange={(event) => setNext(event.target.value)} autoComplete="new-password" minLength={8} required />
      </label>
      <label>
        새 비밀번호 한 번 더
        <input type="password" value={again} onChange={(event) => setAgain(event.target.value)} autoComplete="new-password" minLength={8} required />
      </label>
      <div className="actions">
        <button type="submit" disabled={busy}>
          {busy ? "처리 중" : "비밀번호 바꾸기"}
        </button>
      </div>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {notice ? <p className="notice">{notice}</p> : null}
    </form>
  );
}

function WithdrawForm() {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy || confirm.trim() !== WITHDRAW_TEXT) {
      return;
    }
    if (!window.confirm("정말 탈퇴할까요? 키, 알림, 설정, 주문 기록이 모두 지워지고 되돌릴 수 없습니다.")) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      await deleteAccount(password);
      // 로그인 화면으로 돌아간다(App이 이 이벤트를 받으면 로그아웃 상태로 바꾼다).
      window.dispatchEvent(new Event("auth-expired"));
    } catch (caught) {
      setError(toUserMessage(caught));
      setBusy(false);
    }
  }

  return (
    <details className="danger-zone">
      <summary>회원 탈퇴</summary>
      <p className="note">
        탈퇴하면 이 계정의 KIS 키, 알림 설정, 자동매매 설정, 주문·체결 기록이 모두 지워지고 되돌릴 수 없습니다. 자동매매가 켜져 있거나
        끝나지 않은 주문이 있으면 탈퇴되지 않습니다. 먼저 중지하고 정리해 주세요. 증권사 계좌의 보유 종목은 이 프로그램과 상관없이 그대로 남습니다.
      </p>
      <form className="form account-form" onSubmit={handleSubmit}>
        <label>
          비밀번호
          <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="current-password" required />
        </label>
        <label>
          확인 문구 <span className="field-hint">「{WITHDRAW_TEXT}」를 그대로 입력하세요.</span>
          <input value={confirm} onChange={(event) => setConfirm(event.target.value)} placeholder={WITHDRAW_TEXT} autoComplete="off" required />
        </label>
        <div className="actions">
          <button type="submit" className="danger" disabled={busy || confirm.trim() !== WITHDRAW_TEXT || !password}>
            {busy ? "처리 중" : "회원 탈퇴"}
          </button>
        </div>
        {error ? (
          <p className="banner" role="alert">
            {error}
          </p>
        ) : null}
      </form>
    </details>
  );
}

export default function AccountPanel({ user }) {
  return (
    <section className="section account-panel">
      <div className="panel-head">
        <h2>내 계정</h2>
      </div>
      <p className="card-hint">
        로그인 아이디: <strong>{user?.username}</strong>
        {user?.is_admin ? " · 운영자 계정" : ""}
      </p>
      <PasswordForm />
      {user?.is_admin ? (
        <p className="note">운영자 계정은 서버의 KIS 키(.env)와 묶여 있어 탈퇴할 수 없습니다.</p>
      ) : (
        <WithdrawForm />
      )}
    </section>
  );
}
