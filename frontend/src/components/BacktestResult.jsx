function formatWon(value) {
  return `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${formatWon(value)}`;
}

function formatPercent(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${new Intl.NumberFormat("ko-KR", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(value)}%`;
}

function pnlClass(value) {
  if (value > 0) {
    return "pnl-plus";
  }
  if (value < 0) {
    return "pnl-minus";
  }
  return "";
}

function formatBarTime(value, timeframe) {
  const options =
    timeframe === "1d"
      ? { timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit" }
      : {
          timeZone: "Asia/Seoul",
          month: "2-digit",
          day: "2-digit",
          hour: "2-digit",
          minute: "2-digit",
          hourCycle: "h23",
        };
  return new Intl.DateTimeFormat("ko-KR", options).format(new Date(value));
}

function ignoredText(result) {
  const parts = [];
  if (result.skipped_buys_holding > 0) {
    parts.push(`보유 중이라 건너뛴 매수 ${result.skipped_buys_holding}건`);
  }
  if (result.skipped_buys_cash > 0) {
    parts.push(`현금이 부족해 건너뛴 매수 ${result.skipped_buys_cash}건`);
  }
  if (result.skipped_sells_flat > 0) {
    parts.push(`보유가 없어 건너뛴 매도 ${result.skipped_sells_flat}건`);
  }
  return parts.join(". ");
}

export default function BacktestResult({ result }) {
  if (!result) {
    return null;
  }
  const ignored = ignoredText(result);
  return (
    <section className="backtest">
      <h2>손익 요약</h2>
      <div className="grid">
        <article className="card">
          <p className="card-label">시작 현금</p>
          <p className="card-value">{formatWon(result.starting_cash)}</p>
        </article>
        <article className="card">
          <p className="card-label">종료 평가금</p>
          <p className="card-value">{formatWon(result.ending_equity)}</p>
        </article>
        <article className="card">
          <p className="card-label">실현 손익</p>
          <p className={`card-value ${pnlClass(result.realized_pnl)}`}>{formatSignedWon(result.realized_pnl)}</p>
        </article>
        <article className="card">
          <p className="card-label">평가 손익</p>
          <p className={`card-value ${pnlClass(result.unrealized_pnl)}`}>{formatSignedWon(result.unrealized_pnl)}</p>
        </article>
        <article className="card">
          <p className="card-label">총손익</p>
          <p className={`card-value ${pnlClass(result.total_pnl)}`}>{formatSignedWon(result.total_pnl)}</p>
        </article>
        <article className="card">
          <p className="card-label">수익률</p>
          <p className={`card-value ${pnlClass(result.total_pnl)}`}>{formatPercent(result.return_percent)}</p>
        </article>
        <article className="card">
          <p className="card-label">예상 수수료·세금</p>
          <p className="card-value">{formatWon((result.fees || 0) + (result.taxes || 0))}</p>
        </article>
        <article className="card">
          <p className="card-label">비용을 뺀 손익</p>
          <p className={`card-value ${pnlClass(result.net_pnl || 0)}`}>
            {formatSignedWon(result.net_pnl || 0)} ({formatPercent(result.net_return_percent || 0)})
          </p>
        </article>
        <article className="card">
          <p className="card-label">청산</p>
          <p className="card-value">{result.closed_trades}회</p>
        </article>
        <article className="card">
          <p className="card-label">승 / 패</p>
          <p className="card-value">
            {result.wins} / {result.losses}
          </p>
        </article>
      </div>
      {result.open_quantity > 0 ? (
        <p className="note">
          아직 {new Intl.NumberFormat("ko-KR").format(result.open_quantity)}주를 보유 중입니다. 매수가{" "}
          {formatWon(result.open_price)}, 마지막 종가 {formatWon(result.last_price)}로 평가했습니다.
        </p>
      ) : null}
      {ignored ? <p className="note">{ignored}.</p> : null}
      <p className="note">{result.note}</p>
      {result.fills.length > 0 ? (
        <div className="table-wrap">
          <table className="table signal-table backtest-table stack-on-narrow">
            <caption>가상 체결</caption>
            <thead>
              <tr>
                <th>시각</th>
                <th>구분</th>
                <th>가격</th>
                <th>수량</th>
                <th>손익</th>
                <th className="reason">이유</th>
              </tr>
            </thead>
            <tbody>
              {result.fills.map((item) => (
                <tr key={`${item.timestamp}-${item.side}`}>
                  <td data-label="시각">{formatBarTime(item.timestamp, result.timeframe)}</td>
                  <td data-label="구분" className={item.side === "buy" ? "side-buy" : "side-sell"}>
                    {item.side === "buy" ? "매수" : "매도"}
                  </td>
                  <td data-label="가격">{new Intl.NumberFormat("ko-KR").format(item.price)}</td>
                  <td data-label="수량">{new Intl.NumberFormat("ko-KR").format(item.quantity)}</td>
                  <td data-label="손익" className={item.pnl === null ? "" : pnlClass(item.pnl)}>
                    {item.pnl === null ? "—" : formatSignedWon(item.pnl)}
                  </td>
                  <td data-label="이유" className="reason">
                    {item.reason}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="empty">조건에 맞는 체결이 없습니다.</p>
      )}
    </section>
  );
}
