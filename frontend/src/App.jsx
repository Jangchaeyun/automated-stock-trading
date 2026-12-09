/**
 * 앱 셸: 로그인 가드 · 해시 라우팅(#dashboard 등) · 화면별 안내 문구.
 * 매매·승인 최종 판단은 서버(live_gate)가 한다. 이 파일은 네비게이션만 담당한다.
 */
import { useEffect, useState } from "react";
import { PasswordForm } from "./components/AccountPanel.jsx";
import AdminPage from "./pages/AdminPage.jsx";
import AutoTradingPage from "./pages/AutoTradingPage.jsx";
import DashboardPage from "./pages/DashboardPage.jsx";
import LoginPage from "./pages/LoginPage.jsx";
import MarketPage from "./pages/MarketPage.jsx";
import OrderPage from "./pages/OrderPage.jsx";
import PerformancePage from "./pages/PerformancePage.jsx";
import SignalPage from "./pages/SignalPage.jsx";
import StatusPage from "./pages/StatusPage.jsx";
import StockPage from "./pages/StockPage.jsx";
import WebNotifyWatcher from "./components/WebNotifyWatcher.jsx";
import { fetchMe, logout } from "./services/api.js";

const DESCRIPTIONS = {
  dashboard: "모의투자 계좌의 잔고, 보유, 오늘 체결, 일봉, 신호를 한 화면에서 보고 자동매매를 실행하거나 중지합니다.",
  status: "모의투자와 실전 계좌 상태, 실주문 스위치·매도→매수 승인·무인 자동매매, 웹·텔레그램 알림을 설정합니다. 실전 주문은 스위치와 당일 방향별 승인이 있어야 나갑니다.",
  stocks: "코스피·코스닥 종목을 이름이나 코드로 찾고, KIS 현재가와 거래정지·관리종목 같은 주문 가능 여부, 일봉을 봅니다. 관심종목에 넣으면 주문 화면에서 쓸 수 있습니다.",
  market: "종목을 등록하고 일봉과 분봉을 저장합니다. KIS 키가 있으면 한국투자증권 일봉과 현재가를 받을 수 있습니다.",
  signals: "주가가 오를 때 살 시점과 내릴 때 팔 시점을 찾아 보여 줍니다. 주문은 나가지 않습니다.",
  orders: "모의투자와 실전 계좌를 골라 주문합니다. 계좌마다 한도와 하루 매수 횟수를 따로 확인하고, 같은 주문은 한 번만 처리합니다.",
  auto: "자동매매를 시작·중지하고 전략, 투자 금액, 손절·익절, 매매 시간, 종목별 금액과 비중을 정합니다. 실전은 매도 자동→매수 자동 순으로 켜며, 무인 모드가 켜져 있으면 게이트를 서버가 유지합니다.",
  performance: "계좌별로 체결된 주문의 실현 손익, 평가 손익, 일·월 통계, 전략별 성과와 분석 리포트를 보여 줍니다. 리포트는 평일 장 마감 전에 자동으로 만들어지고, 이 화면에서 주문은 나가지 않습니다.",
  admin: "운영자 전용 화면입니다. 사용자 목록을 보고 로그인 잠금을 풀거나, 계정을 끄고 켜거나, 임시 비밀번호를 발급합니다.",
};

const NAV = [
  { key: "dashboard", label: "홈", hint: "한눈에 보기", icon: "home" },
  { key: "status", label: "계좌", hint: "연결·승인·알림", icon: "wallet" },
  { key: "stocks", label: "종목 찾기", hint: "검색·관심종목", icon: "search" },
  { key: "market", label: "시세", hint: "차트 데이터", icon: "chart" },
  { key: "signals", label: "신호", hint: "매수·매도 시점", icon: "pulse" },
  { key: "orders", label: "주문", hint: "직접 사고팔기", icon: "swap" },
  { key: "auto", label: "자동매매", hint: "알아서 사고팔기", icon: "bot" },
  { key: "performance", label: "성과", hint: "손익 기록", icon: "trophy" },
];
const ADMIN_NAV = { key: "admin", label: "관리", hint: "사용자 관리", icon: "shield" };
const TAB_KEYS = new Set([...NAV.map((item) => item.key), ADMIN_NAV.key]);

const ICONS = {
  home: "M3 11.5 12 4l9 7.5M5.5 10v9.5h13V10",
  wallet: "M4 7.5h14.5a1.5 1.5 0 0 1 1.5 1.5v9a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 4 18V7.5Zm0 0V6a1.5 1.5 0 0 1 1.5-1.5H17M16 13.5h.01",
  search: "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Zm9 3-4.2-4.2",
  chart: "M4 20V4m0 16h16M8 15l3.5-4 3 2.5L19 8",
  pulse: "M3 12h4l2.5-6 4 12 2.5-6H21",
  swap: "M7 7h13m0 0-3.5-3.5M20 7l-3.5 3.5M17 17H4m0 0 3.5-3.5M4 17l3.5 3.5",
  bot: "M12 4v3m-6 3.5h12a1.5 1.5 0 0 1 1.5 1.5v6A1.5 1.5 0 0 1 18 20.5H6A1.5 1.5 0 0 1 4.5 19v-6A1.5 1.5 0 0 1 6 10.5Zm3.5 4h.01m5 0h.01",
  trophy: "M8 4h8v5a4 4 0 0 1-8 0V4Zm0 2H4.5v1.5A3 3 0 0 0 8 10.5M16 6h3.5v1.5a3 3 0 0 1-3.5 3M12 13v4m-3.5 3.5h7",
  shield: "M12 3.5 5 6v5.5c0 4.3 2.9 7.4 7 9 4.1-1.6 7-4.7 7-9V6l-7-2.5Zm-2.5 8.5 2 2 3.5-4",
};

function Icon({ name }) {
  return (
    <svg className="nav-icon" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={ICONS[name]} />
    </svg>
  );
}

function tabFromHash() {
  const raw = window.location.hash.replace(/^#\/?/, "").split("?")[0].trim();
  return TAB_KEYS.has(raw) ? raw : "dashboard";
}

export default function App() {
  const [tab, setTabState] = useState(() => tabFromHash());
  const [orderCode, setOrderCode] = useState("");
  const [user, setUser] = useState(undefined);

  function setTab(next) {
    const key = TAB_KEYS.has(next) ? next : "dashboard";
    setTabState(key);
    const hash = `#${key}`;
    if (window.location.hash !== hash) {
      window.history.replaceState(null, "", hash);
    }
  }

  useEffect(() => {
    let active = true;
    fetchMe()
      .then((me) => {
        if (active) setUser(me);
      })
      .catch(() => {
        if (active) setUser(null);
      });
    const expired = () => {
      setUser(null);
      setTab("dashboard");
    };
    const onHash = () => {
      const next = tabFromHash();
      setTabState(next);
    };
    window.addEventListener("auth-expired", expired);
    window.addEventListener("hashchange", onHash);
    if (!window.location.hash) {
      window.history.replaceState(null, "", `#${tab}`);
    }
    return () => {
      active = false;
      window.removeEventListener("auth-expired", expired);
      window.removeEventListener("hashchange", onHash);
    };
  }, []);

  function openOrder(code) {
    setOrderCode(code);
    setTab("orders");
  }

  async function handleLogout() {
    try {
      await logout();
    } catch {
      // 서버 응답이 없어도 화면에서는 로그아웃한다.
    }
    setUser(null);
    setTab("dashboard");
    setOrderCode("");
  }

  async function refreshUser() {
    try {
      setUser(await fetchMe());
    } catch {
      setUser(null);
    }
  }

  if (user === undefined) {
    return (
      <main className="page">
        <p className="loading">로그인 상태를 확인하는 중</p>
      </main>
    );
  }
  if (user === null) {
    return <LoginPage onLogin={setUser} />;
  }

  if (user.must_change_password) {
    return (
      <main className="page">
        <header className="page-head">
          <h1>비밀번호 변경 필요</h1>
          <p className="lede">임시 비밀번호를 새 비밀번호로 바꾼 뒤에 앱을 이용할 수 있습니다.</p>
        </header>
        <PasswordForm forced onChanged={refreshUser} />
        <p className="actions">
          <button type="button" onClick={handleLogout}>
            로그아웃
          </button>
        </p>
      </main>
    );
  }

  const items = user.is_admin ? [...NAV, ADMIN_NAV] : NAV;
  const safeTab = tab === "admin" && !user.is_admin ? "dashboard" : tab;
  const current = items.find((item) => item.key === safeTab) || NAV[0];

  return (
    <div className="app-shell">
      <WebNotifyWatcher />
      <aside className="sidebar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M4 16.5 9.5 11l3.5 3.5L20 7.5M15 7.5h5v5" />
            </svg>
          </span>
          <span className="brand-text">
            <strong>자동매매</strong>
            <span>국내 주식 · 모의/실전</span>
          </span>
        </div>
        <nav className="side-nav" aria-label="화면">
          {items.map((item) => (
            <button key={item.key} type="button" aria-pressed={safeTab === item.key} onClick={() => setTab(item.key)}>
              <Icon name={item.icon} />
              <span className="nav-text">
                <span className="nav-label">{item.label}</span>
                <span className="nav-hint">{item.hint}</span>
              </span>
            </button>
          ))}
        </nav>
        <div className="side-user">
          <span className="avatar" aria-hidden="true">
            {user.username.slice(0, 1).toUpperCase()}
          </span>
          <span className="side-user-name">{user.username}</span>
          <button type="button" onClick={handleLogout}>
            로그아웃
          </button>
        </div>
      </aside>
      <main className="page">
        <header className="page-head">
          <h1>{current.label}</h1>
          <p className="lede">{DESCRIPTIONS[safeTab]}</p>
        </header>
        {safeTab === "dashboard" ? <DashboardPage onNavigate={setTab} /> : null}
        {safeTab === "status" ? <StatusPage user={user} /> : null}
        {safeTab === "stocks" ? <StockPage onOrder={openOrder} /> : null}
        {safeTab === "market" ? <MarketPage /> : null}
        {safeTab === "signals" ? <SignalPage onNavigate={setTab} /> : null}
        {safeTab === "orders" ? <OrderPage initialCode={orderCode} /> : null}
        {safeTab === "auto" ? <AutoTradingPage /> : null}
        {safeTab === "performance" ? <PerformancePage /> : null}
        {safeTab === "admin" && user.is_admin ? <AdminPage /> : null}
      </main>
    </div>
  );
}
