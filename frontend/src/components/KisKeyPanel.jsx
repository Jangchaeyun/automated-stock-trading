import { useEffect, useState } from "react";
import { deleteKisKeys, fetchKisKeys, saveKisKeys, toUserMessage } from "../services/api.js";

const MODE_LABELS = { paper: "모의투자", live: "실전" };

function sourceText(item) {
  if (item.source === "account") {
    return "내 키로 연결됨";
  }
  if (item.source === "env") {
    return "서버 기본 키(.env)로 연결됨";
  }
  return "키가 없어 이 구분은 쓸 수 없습니다";
}

function KeyForm({ mode, item, disabled, onChanged }) {
  const [appKey, setAppKey] = useState("");
  const [appSecret, setAppSecret] = useState("");
  const [accountNo, setAccountNo] = useState("");
  const [productCode, setProductCode] = useState("01");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function handleSave(event) {
    event.preventDefault();
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      const saved = await saveKisKeys(mode, {
        app_key: appKey.trim(),
        app_secret: appSecret.trim(),
        account_no: accountNo.trim(),
        product_code: productCode.trim() || "01",
      });
      setAppKey("");
      setAppSecret("");
      setAccountNo("");
      onChanged(mode, saved);
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  async function handleRemove() {
    if (!window.confirm(`${MODE_LABELS[mode]} KIS 키를 지울까요? 이 계정은 ${MODE_LABELS[mode]} 주문과 시세를 쓸 수 없게 됩니다.`)) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      onChanged(mode, await deleteKisKeys(mode));
    } catch (caught) {
      setError(toUserMessage(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="kis-key-block">
      <h3>{MODE_LABELS[mode]}</h3>
      <p className="card-hint">
        {sourceText(item)}
        {item.key_hint ? ` · 앱 키 ${item.key_hint}` : ""}
        {item.account_hint ? ` · 계좌 ${item.account_hint}` : ""}
      </p>
      <form className="form kis-key-form" onSubmit={handleSave}>
        <label>
          앱 키
          <input value={appKey} onChange={(event) => setAppKey(event.target.value)} autoComplete="off" maxLength={200} required />
        </label>
        <label>
          앱 시크릿
          <input
            type="password"
            value={appSecret}
            onChange={(event) => setAppSecret(event.target.value)}
            autoComplete="off"
            maxLength={400}
            required
          />
        </label>
        <label>
          계좌번호
          <input
            value={accountNo}
            onChange={(event) => setAccountNo(event.target.value)}
            placeholder="12345678-01"
            autoComplete="off"
            maxLength={20}
            required
          />
        </label>
        <label>
          상품코드
          <input value={productCode} onChange={(event) => setProductCode(event.target.value)} maxLength={4} />
        </label>
        <div className="actions">
          <button type="submit" disabled={busy || disabled}>
            {busy ? "처리 중" : `${MODE_LABELS[mode]} 키 저장`}
          </button>
          {item.source === "account" ? (
            <button type="button" onClick={handleRemove} disabled={busy}>
              저장한 키 지우기
            </button>
          ) : null}
        </div>
      </form>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export default function KisKeyPanel() {
  const [keys, setKeys] = useState(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let ignore = false;
    fetchKisKeys()
      .then((data) => {
        if (!ignore) setKeys(data);
      })
      .catch((caught) => {
        if (!ignore) setError(toUserMessage(caught));
      });
    return () => {
      ignore = true;
    };
  }, []);

  function handleChanged(mode, item) {
    setKeys((previous) => (previous ? { ...previous, [mode]: item } : previous));
  }

  if (error) {
    return (
      <section className="section">
        <p className="banner" role="alert">
          {error}
        </p>
      </section>
    );
  }
  if (!keys) {
    return (
      <section className="section">
        <p className="loading">KIS 키 상태를 불러오는 중</p>
      </section>
    );
  }
  return (
    <section className="section kis-keys">
      <div className="panel-head">
        <h2>내 KIS 키</h2>
      </div>
      <p className="card-hint">
        키는 서버에서 암호화해 저장하고, 화면에는 끝 몇 자리만 보입니다. 다른 사용자는 내 키를 볼 수 없습니다.
      </p>
      {keys.encryption_ready ? null : (
        <p className="banner" role="alert">
          서버 .env에 CREDENTIAL_KEY가 없어 키를 저장할 수 없습니다. 키를 넣고 서버를 다시 켜 주세요.
        </p>
      )}
      <p className="card-hint">실전 키를 저장해도 실주문은 실주문 스위치와 오늘 승인이 있어야 나갑니다.</p>
      <KeyForm mode="paper" item={keys.paper} disabled={!keys.encryption_ready} onChanged={handleChanged} />
      <KeyForm mode="live" item={keys.live} disabled={!keys.encryption_ready} onChanged={handleChanged} />
    </section>
  );
}
