import { useEffect, useState } from "react";
import { fetchRecommendations, toUserMessage } from "../services/api.js";

function won(value) {
  return value == null ? "—" : `${new Intl.NumberFormat("ko-KR").format(value)}원`;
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

  return (
    <section className="section">
      <h2>내 잔고로 종목 추천</h2>
      <p className="note">
        시가총액 상위 종목 중 지금 매수 신호가 막 뜬 종목을, 내 주문 가능 현금과 투자 한도 안에서 몇 주 살 수 있는지 보여 줍니다.
        이 화면은 주문을 내지 않습니다. 매수 추천이 아니라 설정한 전략의 신호일 뿐이며, 투자 판단과 손실은 본인 책임입니다.
      </p>
      <div className="actions">
        <button type="button" onClick={() => load(false)} disabled={loading}>
          {loading ? "확인하는 중..." : "추천 보기"}
        </button>
        <button type="button" onClick={() => load(true)} disabled={loading}>
          다시 조회
        </button>
      </div>
      {loading ? <p className="note">시가총액 상위 종목을 하나씩 확인하는 중입니다. 최대 1분 정도 걸립니다.</p> : null}
      {error ? <p className="error">{error}</p> : null}
      {report ? (
        <>
          <p className={report.partial || report.errors ? "note is-warning" : "note"}>
            후보 {report.candidates}개 중 {report.scanned}개를 확인했습니다.
            {report.partial ? " 시간 제한이나 증권사 오류로 일부만 확인한 결과입니다. 잠시 뒤 「다시 조회」를 눌러 보세요." : ""}
          </p>
          <div className="cards">
            <div className="card">
              <span>주문 가능 현금</span>
              <strong>{won(report.cash)}</strong>
            </div>
            <div className="card">
              <span>쓸 수 있는 돈 (예비금 {report.reserve_percent}% 제외)</span>
              <strong>{won(report.usable)}</strong>
            </div>
            <div className="card">
              <span>새로 살 수 있는 종목</span>
              <strong>{report.free_slots}개</strong>
            </div>
            <div className="card">
              <span>종목당 쓸 금액</span>
              <strong>{won(report.per_order)}</strong>
            </div>
          </div>
          {report.items.length === 0 ? (
            <p className="empty">지금 매수 신호가 뜬 후보가 없습니다.</p>
          ) : (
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
          )}
          {report.notes.map((note) => (
            <p className="note" key={note}>
              {note}
            </p>
          ))}
        </>
      ) : null}
    </section>
  );
}
