/**
 * 백엔드 REST 클라이언트.
 * - JSON fetch 공통 처리
 * - 세션 만료(401) 시 App이 로그인 화면으로 돌아가도록 이벤트 발행
 * - 화면/컴포넌트는 이 모듈의 함수만 호출한다
 */

async function apiRequest(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  if (!response.ok) {
    // 로그인 뒤 세션이 끝나면 App이 로그인 화면으로 돌아가도록 알린다. 로그인 시도 자체의 401은 제외한다.
    if (response.status === 401 && !path.startsWith("/api/auth/")) {
      window.dispatchEvent(new Event("auth-expired"));
    }
    let message = "요청에 실패했습니다.";
    try {
      const body = await response.json();
      if (typeof body.detail === "string") {
        message = body.detail;
      }
    } catch {
      message = "요청에 실패했습니다.";
    }
    throw new Error(message);
  }
  if (response.status === 204) {
    return null;
  }
  return response.json();
}

export function toUserMessage(error) {
  if (error instanceof TypeError) {
    return "백엔드에 연결하지 못했습니다. FastAPI 서버가 실행 중인지 확인해 주세요.";
  }
  return error.message || "요청에 실패했습니다.";
}

export function fetchStatus() {
  return apiRequest("/api/status");
}

export function fetchMe() {
  return apiRequest("/api/auth/me");
}

export function login(username, password) {
  return apiRequest("/api/auth/login", { method: "POST", body: JSON.stringify({ username, password }) });
}

export function register(username, password) {
  return apiRequest("/api/auth/register", { method: "POST", body: JSON.stringify({ username, password }) });
}

export function logout() {
  return apiRequest("/api/auth/logout", { method: "POST" });
}

export function changePassword(currentPassword, newPassword) {
  return apiRequest("/api/auth/change-password", {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}

export function deleteAccount(password) {
  return apiRequest("/api/auth/delete-account", { method: "POST", body: JSON.stringify({ password }) });
}

export function fetchAdminUsers() {
  return apiRequest("/api/admin/users");
}

export function adminUnlockUser(id) {
  return apiRequest(`/api/admin/users/${id}/unlock`, { method: "POST" });
}

export function adminSetUserActive(id, active) {
  return apiRequest(`/api/admin/users/${id}/active`, { method: "POST", body: JSON.stringify({ active }) });
}

export function fetchMaintenance() {
  return apiRequest("/api/admin/maintenance");
}

export function runBackup() {
  return apiRequest("/api/admin/backups", { method: "POST" });
}

export function adminResetPassword(id) {
  return apiRequest(`/api/admin/users/${id}/reset-password`, { method: "POST" });
}

export function fetchKisKeys() {
  return apiRequest("/api/kis/credentials");
}

export function saveKisKeys(mode, payload) {
  return apiRequest(`/api/kis/credentials/${mode}`, { method: "PUT", body: JSON.stringify(payload) });
}

export function deleteKisKeys(mode) {
  return apiRequest(`/api/kis/credentials/${mode}`, { method: "DELETE" });
}

export function fetchNotifications() {
  return apiRequest("/api/notifications");
}

export function saveNotifications(payload) {
  return apiRequest("/api/notifications", { method: "PUT", body: JSON.stringify(payload) });
}

export function deleteNotifications() {
  return apiRequest("/api/notifications", { method: "DELETE" });
}

export function testNotifications() {
  return apiRequest("/api/notifications/test", { method: "POST" });
}

export function fetchRecentNotifications(limit = 20) {
  return apiRequest(`/api/notifications/recent?limit=${limit}`);
}

export function fetchSymbols() {
  return apiRequest("/api/symbols");
}

export function createSymbol(payload) {
  return apiRequest("/api/symbols", { method: "POST", body: JSON.stringify(payload) });
}

export function hideSymbol(code) {
  return apiRequest(`/api/symbols/${code}`, { method: "DELETE" });
}

export function fetchIndicators(code, timeframe, params) {
  const query = new URLSearchParams({
    timeframe,
    limit: "30",
    ma_short: String(params.ma_short),
    ma_long: String(params.ma_long),
    rsi_period: String(params.rsi_period),
  });
  return apiRequest(`/api/symbols/${code}/indicators?${query.toString()}`);
}

export function fetchCandles(code, timeframe, limit = 30) {
  const params = new URLSearchParams({ timeframe, limit: String(limit) });
  return apiRequest(`/api/symbols/${code}/candles?${params.toString()}`);
}

export function createSampleCandles(code) {
  return apiRequest(`/api/symbols/${code}/sample-candles`, {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function createSampleSymbols() {
  return apiRequest("/api/sample-symbols", {
    method: "POST",
    body: JSON.stringify({}),
  });
}

export function fetchStrategy() {
  return apiRequest("/api/strategy");
}

export function updateStrategy(payload) {
  return apiRequest("/api/strategy", { method: "PUT", body: JSON.stringify(payload) });
}

export function fetchSignals(code) {
  return apiRequest(`/api/symbols/${code}/signals`);
}

export function createSignals(code) {
  return apiRequest(`/api/symbols/${code}/signals`, { method: "POST" });
}

export function createBacktest(code) {
  return apiRequest(`/api/symbols/${code}/backtest`, { method: "POST" });
}

export function compareBacktests(code, options = {}) {
  const body = {};
  if (options.mode) body.mode = options.mode;
  if (options.candidates) body.candidates = options.candidates;
  return apiRequest(`/api/symbols/${code}/backtest/compare`, {
    method: "POST",
    body: JSON.stringify(body),
  });
}

export function compareBuyRules(target = "paper") {
  return apiRequest(withTarget("/api/trading/rule-compare", target), { method: "POST" });
}

export function compareExits(code, target = "paper") {
  return apiRequest(`/api/trading/exit-compare?code=${encodeURIComponent(code)}&target=${encodeURIComponent(target)}`, {
    method: "POST",
  });
}

function withTarget(path, target) {
  return target ? `${path}?target=${encodeURIComponent(target)}` : path;
}

export function fetchRisk(target = "paper") {
  return apiRequest(withTarget("/api/risk", target));
}

export function updateRisk(payload, target = "paper") {
  return apiRequest(withTarget("/api/risk", target), { method: "PUT", body: JSON.stringify(payload) });
}

export function fetchOrders(target) {
  return apiRequest(withTarget("/api/orders", target));
}

export function fetchPositions() {
  return apiRequest("/api/positions");
}

export function createOrder(code, payload) {
  return apiRequest(`/api/symbols/${code}/orders`, { method: "POST", body: JSON.stringify(payload) });
}

export function checkOrder(payload) {
  return apiRequest("/api/orders/check", { method: "POST", body: JSON.stringify(payload) });
}

export function runExits(target = "paper") {
  return apiRequest(withTarget("/api/orders/exits", target), { method: "POST" });
}

export function resumeOrders() {
  return apiRequest("/api/orders/resume", { method: "POST" });
}

export function startTrading(target = "paper", confirm = null, side = null) {
  return apiRequest(withTarget("/api/trading/start", target), {
    method: "POST",
    body: JSON.stringify({ confirm, side }),
  });
}

export function emergencyStop() {
  return apiRequest("/api/trading/emergency-stop", { method: "POST" });
}

export function stopTrading(target = "paper", pending = null, side = null) {
  const params = new URLSearchParams({ target });
  if (pending) {
    params.set("pending", pending);
  }
  return apiRequest(`/api/trading/stop?${params.toString()}`, {
    method: "POST",
    body: JSON.stringify({ side }),
  });
}

export function fetchTradingStatus(target = "paper") {
  return apiRequest(withTarget("/api/trading/status", target));
}

export function fetchTradingSettings(target = "paper") {
  return apiRequest(withTarget("/api/trading/settings", target));
}

export function updateTradingSettings(payload, target = "paper") {
  return apiRequest(withTarget("/api/trading/settings", target), { method: "PUT", body: JSON.stringify(payload) });
}

export function fetchRecommendations(target = "paper", refresh = false) {
  const path = withTarget("/api/trading/recommendations", target);
  return apiRequest(refresh ? `${path}${path.includes("?") ? "&" : "?"}refresh=true` : path);
}

export function fetchExitWatch(target = "paper") {
  return apiRequest(withTarget("/api/trading/exits", target));
}

export function fetchTradingLogs(limit = 50) {
  return apiRequest(`/api/trading/logs?limit=${limit}`);
}

export function fetchPerformance(target = "paper") {
  return apiRequest(withTarget("/api/performance", target));
}

export function fetchReports(target = "paper") {
  return apiRequest(withTarget("/api/reports", target));
}

export function createReport(target = "paper", period = "daily") {
  return apiRequest("/api/reports", {
    method: "POST",
    body: JSON.stringify({ target, period }),
  });
}

// 거래 내역 CSV는 로그인 쿠키로 받아야 해서, 링크 대신 요청해서 파일로 저장한다.
export async function downloadTradesCsv(target = "paper") {
  const response = await fetch(withTarget("/api/performance/export.csv", target));
  if (!response.ok) {
    if (response.status === 401) {
      window.dispatchEvent(new Event("auth-expired"));
    }
    let message = "내려받지 못했습니다.";
    try {
      const body = await response.json();
      if (typeof body.detail === "string") {
        message = body.detail;
      }
    } catch {
      message = "내려받지 못했습니다.";
    }
    throw new Error(message);
  }
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  const stamp = new Date().toISOString().slice(0, 10);
  link.href = url;
  link.download = `거래내역_${target === "live" ? "실전" : "모의"}_${stamp}.csv`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

export function fetchKisQuote(code) {
  return apiRequest(`/api/symbols/${code}/kis-quote`);
}

export function importKisDaily(code) {
  return apiRequest(`/api/symbols/${code}/kis-daily`, { method: "POST" });
}

export function approveLive(confirm, side = null) {
  return apiRequest("/api/live/approve", { method: "POST", body: JSON.stringify({ confirm, side }) });
}

export function revokeLive(side = null) {
  return apiRequest("/api/live/revoke", { method: "POST", body: JSON.stringify({ side }) });
}

export function enableHandsFree(confirm) {
  return apiRequest("/api/live/hands-free", { method: "POST", body: JSON.stringify({ confirm }) });
}

export function disableHandsFree() {
  return apiRequest("/api/live/hands-free/off", { method: "POST" });
}

export function fetchKisBalance(target = "paper") {
  return apiRequest(withTarget("/api/kis/balance", target));
}

export function syncKisOrders(target = "paper") {
  return apiRequest(withTarget("/api/kis/sync", target), { method: "POST" });
}

export function fetchAccountStatus(target = "paper", check = false) {
  const params = new URLSearchParams({ target, check: String(check) });
  return apiRequest(`/api/account/status?${params.toString()}`);
}

export function fetchAccountBalance(target = "paper", realizedDays = 30) {
  const params = new URLSearchParams({ target, realized_days: String(realizedDays) });
  return apiRequest(`/api/account/balance?${params.toString()}`);
}

export function fetchAccountHoldings(target = "paper") {
  return apiRequest(`/api/account/holdings?${new URLSearchParams({ target }).toString()}`);
}

export function fetchTransactions(target = "paper", start, end) {
  const params = new URLSearchParams({ target });
  if (start) {
    params.set("start", start);
  }
  if (end) {
    params.set("end", end);
  }
  return apiRequest(`/api/account/transactions?${params.toString()}`);
}

export function cancelOrder(orderId) {
  return apiRequest(`/api/orders/${orderId}/cancel`, { method: "POST" });
}

export function modifyOrder(orderId, price) {
  return apiRequest(`/api/orders/${orderId}/modify`, { method: "POST", body: JSON.stringify({ price }) });
}

export function searchStocks(q, market) {
  const params = new URLSearchParams({ q, limit: "30" });
  if (market) {
    params.set("market", market);
  }
  return apiRequest(`/api/stocks/search?${params.toString()}`);
}

export function refreshStockMaster() {
  return apiRequest("/api/stocks/master/refresh", { method: "POST" });
}

export function fetchStockQuote(code) {
  return apiRequest(`/api/stocks/${code}/quote`);
}

export function fetchStockCandles(code) {
  return apiRequest(`/api/stocks/${code}/candles`);
}

export function fetchStockChart(code) {
  return apiRequest(`/api/stocks/${code}/chart`);
}

export function fetchRealtimeStatus() {
  return apiRequest("/api/realtime/status");
}

export function fetchWatchlist() {
  return apiRequest("/api/stocks/watchlist");
}

export function addWatch(code) {
  return apiRequest("/api/stocks/watchlist", { method: "POST", body: JSON.stringify({ code }) });
}

export function removeWatch(code) {
  return apiRequest(`/api/stocks/watchlist/${code}`, { method: "DELETE" });
}

export function holdingsFromBalance(balance) {
  return balance.holdings.map((item) => ({
    symbol_code: item.code,
    name: item.name,
    quantity: item.quantity,
    orderable: item.orderable,
    avg_price: item.avg_price,
    last_price: item.last_price,
    unrealized_pnl: item.pnl,
  }));
}
