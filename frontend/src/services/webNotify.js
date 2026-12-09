const ENABLED_KEY = "web_notify_enabled";
const LAST_ID_KEY = "web_notify_last_id";

const KIND_TITLES = { order: "매수·매도", daily: "오늘 성과", report: "분석 리포트", alert: "알림" };

export function webNotifySupported() {
  return typeof window !== "undefined" && "Notification" in window;
}

export function webNotifyPermission() {
  if (!webNotifySupported()) {
    return "unsupported";
  }
  return Notification.permission;
}

export function isWebNotifyEnabled() {
  try {
    return localStorage.getItem(ENABLED_KEY) === "1";
  } catch {
    return false;
  }
}

export function setWebNotifyEnabled(on) {
  try {
    localStorage.setItem(ENABLED_KEY, on ? "1" : "0");
  } catch {
    /* 무시 */
  }
}

export function getWebNotifyLastId() {
  try {
    const raw = localStorage.getItem(LAST_ID_KEY);
    const value = Number(raw);
    return Number.isFinite(value) ? value : 0;
  } catch {
    return 0;
  }
}

export function setWebNotifyLastId(id) {
  try {
    localStorage.setItem(LAST_ID_KEY, String(id));
  } catch {
    /* 무시 */
  }
}

export async function requestWebNotifyPermission() {
  if (!webNotifySupported()) {
    return "unsupported";
  }
  if (Notification.permission === "granted") {
    return "granted";
  }
  if (Notification.permission === "denied") {
    return "denied";
  }
  return Notification.requestPermission();
}

export function showBrowserNotification(item) {
  if (!webNotifySupported() || Notification.permission !== "granted") {
    return false;
  }
  const title = `자동매매 · ${KIND_TITLES[item.kind] || "알림"}`;
  try {
    const note = new Notification(title, {
      body: item.message,
      tag: `trading-notify-${item.id}`,
      renotify: true,
    });
    note.onclick = () => {
      window.focus();
      note.close();
    };
    return true;
  } catch {
    return false;
  }
}
