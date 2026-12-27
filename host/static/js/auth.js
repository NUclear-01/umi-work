import { $, toast } from "./util.js";
import { apiGet, apiPost } from "./api.js";

let currentUser = null;
let booted = false;
let enterAppFn = null;

export function getCurrentUser() { return currentUser; }
export function isAdmin() { return !currentUser || currentUser.role === "admin"; }

export function applyRoleVisibility() {
  const admin = isAdmin();
  document.querySelectorAll(".settings-nav-item[data-tab]").forEach((btn) => {
    const tab = btn.dataset.tab;
    const restricted = tab === "llm" || tab === "multiLlm" || tab === "memory" || tab === "interpreters";
    btn.classList.toggle("admin-only", restricted);
    if (restricted) btn.classList.toggle("hidden", !admin);
  });
  document.querySelectorAll(".settings-panel[data-panel]").forEach((panel) => {
    if (["llm", "multiLlm", "memory", "interpreters"].includes(panel.dataset.panel) && !admin) {
      panel.classList.add("hidden");
    }
  });
  if (!admin) {
    const active = document.querySelector(".settings-nav-item.active");
    if (!active || active.classList.contains("hidden")) {
      document.querySelector('.settings-nav-item[data-tab="skills"]')?.click();
    }
  }
}

function paintUserBadge() {
  const badge = $("userBadge");
  if (!badge) return;
  if (!currentUser) { badge.textContent = ""; return; }
  badge.textContent = `${currentUser.username || ""}${currentUser.role === "admin" ? "（管理员）" : ""}`;
  badge.title = currentUser.role === "admin" ? "管理员账号" : "普通用户账号";
  applyRoleVisibility();
}

export async function fetchMe() {
  try {
    const data = await apiGet("/api/auth/me");
    currentUser = data.user || (data.username ? data : null) || { username: "local", role: "admin" };
  } catch {
    currentUser = { username: "local", role: "admin" };
  }
  paintUserBadge();
  return currentUser;
}

export function showAccessOverlay() {
  $("accessOverlay")?.classList.remove("hidden");
  const err = $("accessError");
  if (err) err.textContent = "";
  setTimeout(() => $("loginUsernameInput")?.focus(), 30);
}

export function hideAccessOverlay() {
  $("accessOverlay")?.classList.add("hidden");
}

export async function checkAccess() {
  try {
    const r = await fetch("/api/access/check", { credentials: "same-origin" });
    return r.ok;
  } catch {
    return false;
  }
}

async function enterAfterLogin(userData) {
  if (userData?.user) currentUser = userData.user;
  else if (userData?.username) currentUser = userData;
  hideAccessOverlay();
  await fetchMe();
  if (enterAppFn) await enterAppFn();
}

export async function submitPasswordLogin() {
  const username = String($("loginUsernameInput")?.value || "").trim();
  const password = String($("loginPasswordInput")?.value || "");
  const err = $("accessError");
  if (err) err.textContent = "";
  if (!username || !password) {
    if (err) err.textContent = "请输入用户名和密码";
    if (!username) $("loginUsernameInput")?.focus();
    else $("loginPasswordInput")?.focus();
    return;
  }
  const btn = $("loginBtn");
  if (btn) btn.disabled = true;
  try {
    const data = await apiPost("/api/auth/login", { username, password });
    if ($("loginPasswordInput")) $("loginPasswordInput").value = "";
    await enterAfterLogin(data);
  } catch (e) {
    if (err) err.textContent = e.message || "用户名或密码不正确";
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function submitAccess() {
  const input = $("accessIdInput");
  const id = String(input?.value || "").trim();
  const err = $("accessError");
  if (err) err.textContent = "";
  if (!id) { input?.focus(); return; }
  const btn = $("accessSubmitBtn");
  if (btn) btn.disabled = true;
  try {
    const data = await apiPost("/api/access", { id });
    if (input) input.value = "";
    await enterAfterLogin(data);
  } catch (e) {
    if (err) err.textContent = e.message && e.status !== 401 ? e.message : "ID 不正确，请重试";
    input?.select();
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function logout() {
  try { await apiPost("/api/auth/logout"); } catch { /* ignore */ }
  window.location.reload();
}

export function initAuth(options = {}) {
  enterAppFn = options.onAuthenticated || enterAppFn;
  if (!booted) {
    booted = true;
    $("loginBtn")?.addEventListener("click", submitPasswordLogin);
    $("loginPasswordInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); submitPasswordLogin(); }
    });
    $("loginUsernameInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); $("loginPasswordInput")?.focus(); }
    });
    $("accessSubmitBtn")?.addEventListener("click", submitAccess);
    $("accessIdInput")?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); submitAccess(); }
    });
    $("accessIdToggleBtn")?.addEventListener("click", () => {
      $("accessIdGroup")?.classList.toggle("hidden");
      $("accessIdInput")?.focus();
    });
    $("logoutBtn")?.addEventListener("click", logout);
  }
  return {
    boot: async () => {
      if (await checkAccess()) {
        hideAccessOverlay();
        await fetchMe();
        if (enterAppFn) await enterAppFn();
      } else showAccessOverlay();
    },
    fetchMe,
    getCurrentUser,
    isAdmin,
  };
}
