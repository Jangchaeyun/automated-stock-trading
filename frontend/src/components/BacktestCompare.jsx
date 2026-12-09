function formatWon(value) {
  return `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function formatSignedWon(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${formatWon(value)}`;
}

function formatPercent(value) {
  const sign = value > 0 ? "+" : "";
  return `${sign}${Number(value).toFixed(2)}%`;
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

export default function BacktestCompare({ result, onApply, applyingLabel }) {
  if (!result) {
    return null;
  }
  const hold = result.rows.find((item) => item.baseline);
  const best = result.rows.find((item) => item.label === result.best_label);
  let verdict = "";
  if (!best) {
    verdict = "이 기간에는 매수 후 매도까지 마친 설정이 없어 순위를 매기지 않았습니다.";
  } else if (hold && best.net_return_percent <= hold.net_return_percent) {
    verdict = `가장 나은 설정은 「${best.label}」(${formatPercent(best.net_return_percent)})이지만, 그냥 사서 들고 있던 경우(${formatPercent(hold.net_return_percent)})보다 낫지 않았습니다.`;
  } else {
    verdict = `비용을 뺀 수익률이 가장 높은 설정은 「${best.label}」(${formatPercent(best.net_return_percent)})입니다.`;
  }
  return (
    <section className="backtest compare">
      <h2>설정 비교 ({result.symbol_code})</h2>
      <p className="notice">{verdict}</p>
      <div className="table-wrap">
        <table className="table compare-table stack-on-narrow">
          <thead>
            <tr>
              <th>설정</th>
              <th>청산</th>
              <th>승 / 패</th>
              <th>예상 비용</th>
              <th>비용 뺀 손익</th>
              <th>비용 뺀 수익률</th>
              {onApply ? <th>적용</th> : null}
            </tr>
          </thead>
          <tbody>
            {result.rows.map((item) => (
              <tr key={item.label} className={item.label === result.best_label ? "is-best" : item.baseline ? "is-baseline" : ""}>
                <td data-label="설정">
                  <strong>{item.label}</strong>
                  {item.label === result.best_label ? <span className="badge-best">최고</span> : null}
                  <span className="compare-desc">{item.description}</span>
                </td>
                <td data-label="청산">{item.baseline ? "—" : `${item.closed_trades}회`}</td>
                <td data-label="승 / 패">{item.baseline ? "—" : `${item.wins} / ${item.losses}`}</td>
                <td data-label="예상 비용">{formatWon(item.fees + item.taxes)}</td>
                <td data-label="비용 뺀 손익" className={pnlClass(item.net_pnl)}>
                  {formatSignedWon(item.net_pnl)}
                </td>
                <td data-label="비용 뺀 수익률" className={pnlClass(item.net_return_percent)}>
                  {formatPercent(item.net_return_percent)}
                </td>
                {onApply ? (
                  <td data-label="적용">
                    {item.baseline || !item.buy_rule ? (
                      "—"
                    ) : (
                      <button type="button" disabled={Boolean(applyingLabel)} onClick={() => onApply(item)}>
                        {applyingLabel === item.label ? "적용 중…" : "자동매매에 넣기"}
                      </button>
                    )}
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="note">
        시작 현금 {formatWon(result.starting_cash)} · 봉 {result.bars}개 기준. {result.note}
      </p>
    </section>
  );
}
