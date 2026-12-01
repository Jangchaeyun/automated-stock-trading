import { useState } from "react";
import { login, register, toUserMessage } from "../services/api.js";

const MODES = {
  login: { title: "로그인", submit: "로그인", switchText: "계정이 없으면 회원가입", switchTo: "register" },
  register: { title: "회원가입", submit: "가입하고 시작", switchText: "이미 계정이 있으면 로그인", switchTo: "login" },
};

export default function LoginPage({ onLogin }) {
  const [mode, setMode] = useState("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current = MODES[mode];

  async function handleSubmit(event) {
    event.preventDefault();
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      const action = mode === "register" ? register : login;
      const me = await action(username.trim(), password);
      onLogin(me);
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="page login-page">
      <header className="header">
        <p className="eyebrow">모의투자 · 실전</p>
        <h1>국내 주식 자동매매</h1>
        <p className="lede">
          계정마다 계좌, 전략, 자동매매 설정, 주문 기록이 따로 있습니다. 로그인해야 화면을 쓸 수 있습니다.
        </p>
      </header>
      <section className="section">
        <div className="panel-head">
          <h2>{current.title}</h2>
        </div>
        <form className="form" onSubmit={handleSubmit}>
          <label>
            아이디
            <input
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              autoComplete="username"
              maxLength={32}
              required
            />
          </label>
          <label>
            비밀번호
            <input
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete={mode === "register" ? "new-password" : "current-password"}
              maxLength={200}
              required
            />
          </label>
          {mode === "register" ? (
            <p className="card-hint">아이디는 영문, 숫자, 밑줄(_)로 3~32자, 비밀번호는 8자 이상입니다.</p>
          ) : null}
          {error ? (
            <p className="banner" role="alert">
              {error}
            </p>
          ) : null}
          <div className="actions">
            <button type="submit" disabled={busy}>
              {busy ? "처리 중" : current.submit}
            </button>
            <button
              type="button"
              onClick={() => {
                setMode(current.switchTo);
                setError("");
              }}
            >
              {current.switchText}
            </button>
          </div>
        </form>
      </section>
    </main>
  );
}
