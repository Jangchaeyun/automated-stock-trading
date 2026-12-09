import { useEffect, useRef, useState } from "react";
import { fetchRecentNotifications } from "../services/api.js";
import {
  getWebNotifyLastId,
  isWebNotifyEnabled,
  setWebNotifyLastId,
  showBrowserNotification,
  webNotifyPermission,
  webNotifySupported,
} from "../services/webNotify.js";

const POLL_MS = 20000;
const TOAST_MS = 8000;
const KIND_LABELS = { order: "매수·매도", daily: "오늘 성과", report: "분석 리포트", alert: "알림" };

function clock(value) {
  return new Intl.DateTimeFormat("ko-KR", {
    timeZone: "Asia/Seoul",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).format(new Date(value));
}

export default function WebNotifyWatcher() {
  const [toasts, setToasts] = useState([]);
  const primed = useRef(false);
  const timers = useRef(new Map());

  function pushToast(item) {
    const id = `${item.id}-${Date.now()}`;
    setToasts((current) => [{ key: id, ...item }, ...current].slice(0, 5));
    const timer = window.setTimeout(() => {
      setToasts((current) => current.filter((row) => row.key !== id));
      timers.current.delete(id);
    }, TOAST_MS);
    timers.current.set(id, timer);
  }

  useEffect(() => {
    return () => {
      for (const timer of timers.current.values()) {
        window.clearTimeout(timer);
      }
      timers.current.clear();
    };
  }, []);

  useEffect(() => {
    let ignore = false;
    let timer = null;

    async function tick() {
      if (!isWebNotifyEnabled()) {
        return;
      }
      if (!webNotifySupported() || webNotifyPermission() !== "granted") {
        return;
      }
      try {
        const items = await fetchRecentNotifications(20);
        if (ignore || items.length === 0) {
          return;
        }
        const newest = Math.max(...items.map((item) => item.id));
        const lastId = getWebNotifyLastId();
        if (!primed.current) {
          // 처음 켤 때는 과거 알림을 한꺼번에 띄우지 않는다.
          setWebNotifyLastId(newest);
          primed.current = true;
          return;
        }
        const fresh = items.filter((item) => item.id > lastId).sort((a, b) => a.id - b.id);
        if (fresh.length === 0) {
          return;
        }
        setWebNotifyLastId(newest);
        for (const item of fresh) {
          showBrowserNotification(item);
          pushToast(item);
        }
      } catch {
        /* 폴링 실패는 화면을 막지 않는다 */
      }
    }

    function onPreference() {
      primed.current = false;
      tick();
    }

    function onDemo(event) {
      const item = event.detail;
      if (!item) {
        return;
      }
      showBrowserNotification(item);
      pushToast(item);
    }

    tick();
    timer = window.setInterval(tick, POLL_MS);
    window.addEventListener("web-notify-preference", onPreference);
    window.addEventListener("web-notify-demo", onDemo);
    return () => {
      ignore = true;
      if (timer) {
        window.clearInterval(timer);
      }
      window.removeEventListener("web-notify-preference", onPreference);
      window.removeEventListener("web-notify-demo", onDemo);
    };
  }, []);

  if (toasts.length === 0) {
    return null;
  }

  return (
    <div className="web-toast-stack" aria-live="polite">
      {toasts.map((item) => (
        <article key={item.key} className={`web-toast ${item.kind === "order" ? "is-order" : "is-alert"}`}>
          <header>
            <strong>{KIND_LABELS[item.kind] || "알림"}</strong>
            <span>{clock(item.created_at)}</span>
          </header>
          <p>{item.message}</p>
          <button
            type="button"
            className="web-toast-close"
            aria-label="닫기"
            onClick={() => setToasts((current) => current.filter((row) => row.key !== item.key))}
          >
            ×
          </button>
        </article>
      ))}
    </div>
  );
}
