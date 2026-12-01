function formatValue(value, digits = 2) {
  if (value == null || Number.isNaN(Number(value))) {
    return "—";
  }
  return new Intl.NumberFormat("ko-KR", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(value);
}

function formatPercent(value) {
  if (value == null) {
    return "—";
  }
  const percent = value * 100;
  const formatted = formatValue(percent, 1);
  return percent > 0 ? `+${formatted}%` : `${formatted}%`;
}

function rsiText(value) {
  if (value == null) {
    return "—";
  }
  let zone = "중립";
  if (value >= 70) {
    zone = "과매수";
  } else if (value <= 30) {
    zone = "과매도";
  }
  return `${formatValue(value)} · ${zone}`;
}

function Metric({ label, value }) {
  return (
    <section className="card">
      <p className="card-label">{label}</p>
      <p className="card-value">{value}</p>
    </section>
  );
}

export default function IndicatorPanel({
  data,
  loading,
  error,
  draft,
  onDraft,
  onApply,
  formatTime,
}) {
  const latest = data?.latest;

  function updateDraft(key, value) {
    onDraft({ ...draft, [key]: value });
  }

  return (
    <section className="indicators">
      <h3>기술적 지표</h3>
      <form className="indicator-form" onSubmit={onApply}>
        <label>
          단기 이평
          <input
            value={draft.maShort}
            onChange={(event) => updateDraft("maShort", event.target.value)}
            inputMode="numeric"
          />
        </label>
        <label>
          장기 이평
          <input
            value={draft.maLong}
            onChange={(event) => updateDraft("maLong", event.target.value)}
            inputMode="numeric"
          />
        </label>
        <label>
          RSI 기간
          <input
            value={draft.rsiPeriod}
            onChange={(event) => updateDraft("rsiPeriod", event.target.value)}
            inputMode="numeric"
          />
        </label>
        <button type="submit" className="primary">
          적용
        </button>
      </form>
      {error ? (
        <p className="banner" role="alert">
          {error}
        </p>
      ) : null}
      {loading ? <p className="loading">지표를 계산하는 중</p> : null}
      {data && !latest ? <p className="empty">저장된 봉이 없어 지표를 계산하지 않았습니다.</p> : null}
      {latest ? (
        <>
          <p className="note">최근 봉 {formatTime(latest.timestamp)} 기준. 앞구간이 부족하면 값은 비어 있습니다.</p>
          <h4>이동평균</h4>
          <div className="grid">
            <Metric label={`단기 ${data.params.ma_short}`} value={formatValue(latest.ma_short)} />
            <Metric label={`장기 ${data.params.ma_long}`} value={formatValue(latest.ma_long)} />
            <Metric label={`RSI ${data.params.rsi_period}`} value={rsiText(latest.rsi)} />
          </div>
          <h4>MACD</h4>
          <div className="grid">
            <Metric label={`MACD ${data.params.macd_fast}/${data.params.macd_slow}`} value={formatValue(latest.macd)} />
            <Metric label={`시그널 ${data.params.macd_signal}`} value={formatValue(latest.macd_signal)} />
            <Metric label="히스토그램" value={formatValue(latest.macd_histogram)} />
          </div>
          <h4>볼린저 밴드</h4>
          <div className="grid">
            <Metric label="상단" value={formatValue(latest.bb_upper)} />
            <Metric label="중심" value={formatValue(latest.bb_middle)} />
            <Metric label="하단" value={formatValue(latest.bb_lower)} />
          </div>
          <h4>거래량</h4>
          <div className="grid">
            <Metric label={`평균 ${data.params.volume_period} 대비`} value={latest.volume_ratio == null ? "—" : `${formatValue(latest.volume_ratio)}배`} />
            <Metric label="전봉 대비" value={formatPercent(latest.volume_change)} />
            <Metric label="거래량" value={new Intl.NumberFormat("ko-KR").format(latest.volume)} />
          </div>
        </>
      ) : null}
    </section>
  );
}
