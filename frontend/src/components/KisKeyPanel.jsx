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
  const [productCode, setProductCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const saved = item.source === "account";

  function clearFields() {
    setAppKey("");
    setAppSecret("");
    setAccountNo("");
    setProductCode("");
  }

  async function handleSave(event) {
    event.preventDefault();
    if (busy) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      const savedItem = await saveKisKeys(mode, {
        app_key: appKey.trim(),
        app_secret: appSecret.trim(),
        account_no: accountNo.trim(),
        product_code: productCode.trim() || "01",
      });
      clearFields();
      onChanged(mode, savedItem);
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
      clearFields();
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
      <p className="card-hint">{sourceText(item)}</p>
      {saved ? (
        <p className="note">보안을 위해 저장한 키·계좌번호는 화면에 다시 보여 주지 않습니다. 바꿀 때만 아래에 새 값을 모두 입력하세요.</p>
      ) : null}
      <form className="form kis-key-form" onSubmit={handleSave} autoComplete="off">
        <label>
          앱 키 {saved ? "(바꿀 때만 입력)" : ""}
          <input
            type="password"
            value={appKey}
            onChange={(event) => setAppKey(event.target.value)}
            placeholder={saved ? "저장된 값은 보이지 않습니다" : ""}
            autoComplete="new-password"
            maxLength={200}
            required
          />
        </label>
        <label>
          앱 시크릿 {saved ? "(바꿀 때만 입력)" : ""}
          <input
            type="password"
            value={appSecret}
            onChange={(event) => setAppSecret(event.target.value)}
            placeholder={saved ? "저장된 값은 보이지 않습니다" : ""}
            autoComplete="new-password"
            maxLength={400}
            required
          />
        </label>
        <label>
          계좌번호 {saved ? "(바꿀 때만 입력)" : ""}
          <input
            type="password"
            value={accountNo}
            onChange={(event) => setAccountNo(event.target.value)}
            placeholder={saved ? "저장된 값은 보이지 않습니다" : "8자리 또는 8자리-상품코드"}
            autoComplete="new-password"
            maxLength={20}
            required
          />
        </label>
        <label>
          상품코드 {saved ? "(바꿀 때만 입력)" : ""}
          <input
            type="password"
            value={productCode}
            onChange={(event) => setProductCode(event.target.value)}
            placeholder={saved ? "저장된 값은 보이지 않습니다" : "비우면 01"}
            autoComplete="new-password"
            maxLength={4}
          />
        </label>
        <div className="actions">
          <button type="submit" disabled={busy || disabled}>
            {busy ? "처리 중" : `${MODE_LABELS[mode]} 키 저장`}
          </button>
          {saved ? (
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
        키와 계좌번호는 서버에서 암호화해 저장하고, 보안을 위해 화면에는 다시 보여 주지 않습니다. 다른 사용자는 내 키를 볼 수
        없습니다.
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
