import { useEffect, useState } from "react";

export function useRealtime(codes) {
  const key = [...new Set(codes.filter(Boolean))].sort().join(",");
  const [ticks, setTicks] = useState({});
  const [status, setStatus] = useState(null);
  const [notices, setNotices] = useState({});
  const [error, setError] = useState("");

  useEffect(() => {
    setTicks({});
    setNotices({});
    setStatus(null);
    setError("");
    if (!key) {
      return undefined;
    }
    const source = new EventSource(`/api/realtime/stream?codes=${encodeURIComponent(key)}`);
    source.addEventListener("tick", (event) => {
      const tick = JSON.parse(event.data);
      setTicks((current) => ({ ...current, [tick.code]: tick }));
    });
    source.addEventListener("status", (event) => {
      setStatus(JSON.parse(event.data));
      setError("");
    });
    source.addEventListener("notice", (event) => {
      const notice = JSON.parse(event.data);
      setNotices((current) => ({ ...current, [notice.code]: notice }));
    });
    source.onerror = () => {
      setError("실시간 연결이 끊겼습니다. 브라우저가 자동으로 다시 연결합니다.");
    };
    return () => source.close();
  }, [key]);

  return { ticks, status, notices, error };
}
