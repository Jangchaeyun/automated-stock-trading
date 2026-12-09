import { useEffect, useState } from "react";
import { fetchRecommendations, toUserMessage } from "../services/api.js";

function won(value) {
  return value == null ? "—" : `${new Intl.NumberFormat("ko-KR").format(value)}원`;
}

function emptyTone(reason) {
  if (reason === "partial_empty" || reason === "not_scanned") return "note is-warning";
  if (reason === "no_slots" || reason === "no_candidates" || reason === "unaffordable") return "note is-warning";
  return "empty recommend-empty";
}

export default function Recommendations({ target }) {
  const [report, setReport] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    setReport(null);
    setError("");
  }, [target]);

  async function load(refresh) {
    setLoading(true);
    setError("");
    try {
      setReport(await fetchRecommendations(target, refresh));
    } catch (loadError) {
      setError(toUserMessage(loadError));
    } finally {
      setLoading(false);
    }
  }

  const remaining =
    report && report.candidates > report.scanned ? report.candidates - report.scanned : 0;

  return (
    <section className="section recommend-section">
      <h2>내 잔고로 종목 추천</h2>
      <p className="note">
        종목당 쓸 금액으로 1주 이상 살 수 있는 시가총액 상위 종목만 후보로 두고, 최근 매수 신호가 있는 종목을 보여 줍니다. 금액은
        증권사 예수금(예비금 5% 제외)을 기준으로 합니다. 이 화면은 주문을 내지 않습니다. 매수 추천이 아니라 설정한 전략의 신호일
        뿐이며, 투자 판단과 손실은 본인 책임입니다.
      </p>
      <div className="actions">
        <button type="button" onClick={() => load(false)} disabled={loading}>
          {loading ? "확인하는 중..." : "추천 보기"}
        </button>
        <button type="button" onClick={() => load(true)} disabled={loading}>
          다시 조회
        </button>
      </div>
      {loading ? <p className="note">살 수 있는 후보 종목을 확인하는 중입니다. 최대 1분 반 정도 걸릴 수 있습니다.</p> : null}
      {error ? <p className="error">{error}</p> : null}
      {report ? (
        <>
          <p className={report.partial || report.errors ? "note is-warning" : "note"}>
            후보 {report.candidates}개 중 {report.scanned}개를 확인했습니다
            {report.partial && remaining > 0 ? ` · 남은 ${remaining}개` : ""}.
            {report.cached ? " (캐시된 결과)" : ""}
            {report.partial
              ? " 시간 제한이나 증권사 오류로 일부만 확인했습니다. 「다시 조회」를 누르면 남은 종목부터 이어서 확인합니다."
              : ""}
          </p>
          <div className="grid recommend-budget">
            <article className="card">
              <p className="card-label">예수금</p>
              <p className="card-value">{won(report.cash)}</p>
              <p className="card-hint">잔고·추천·알아서 모드 공통 기준</p>
            </article>
            <article className="card">
              <p className="card-label">쓸 수 있는 돈</p>
              <p className="card-value">{won(report.usable)}</p>
              <p className="card-hint">예비금 {report.reserve_percent}% 제외</p>
            </article>
            <article className="card">
              <p className="card-label">새로 살 수 있는 종목</p>
              <p className="card-value">{report.free_slots}개</p>
            </article>
            <article className="card">
              <p className="card-label">종목당 쓸 금액</p>
              <p className="card-value">{won(report.per_order)}</p>
              <p className="card-hint">쓸 수 있는 돈을 남은 자리에 나눔</p>
            </article>
          </div>
          {report.items.length === 0 ? (
            <p className={emptyTone(report.empty_reason)} role="status">
              {report.empty_message || "지금 잔고로 살 수 있는 매수 신호 종목이 없습니다."}
            </p>
          ) : (
            <div className="table-wrap">
              <table className="table order-table stack-on-narrow">
                <thead>
                  <tr>
                    <th>종목</th>
                    <th>현재가</th>
                    <th>살 수 있는 수량</th>
                    <th>예상 금액</th>
                    <th>신호</th>
                    <th>비고</th>
                  </tr>
                </thead>
                <tbody>
                  {report.items.map((item) => (
                    <tr key={item.code}>
                      <td data-label="종목">
                        {item.name} ({item.code}) <span className="note">{item.market}</span>
                      </td>
                      <td data-label="현재가">{won(item.price)}</td>
                      <td data-label="살 수 있는 수량">{item.affordable ? `${item.quantity}주` : "—"}</td>
                      <td data-label="예상 금액">{item.affordable ? won(item.cost) : "—"}</td>
                      <td data-label="신호">{item.reason}</td>
                      <td data-label="비고">{item.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {report.notes.length > 0 ? (
            <ul className="notes">
              {report.notes.map((note) => (
                <li key={note}>{note}</li>
              ))}
            </ul>
          ) : null}
        </>
      ) : null}
    </section>
  );
}
