export default function AccountSwitch({ value, onChange, liveOpen, disabled = false }) {
  return (
    <div className="account-switch" role="group" aria-label="계좌 선택">
      <button type="button" aria-pressed={value === "paper"} onClick={() => onChange("paper")} disabled={disabled}>
        모의투자
      </button>
      <button
        type="button"
        className="live"
        aria-pressed={value === "live"}
        onClick={() => onChange("live")}
        disabled={disabled || !liveOpen}
        title={liveOpen ? "" : ".env의 실주문 스위치가 꺼져 있습니다."}
      >
        실전
      </button>
    </div>
  );
}
