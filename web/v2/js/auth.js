/**
 * Loreport V2 — Auth View (Login / Register / Password Reset)
 */

import { api } from "./api.js";
import { applyTheme, getStoredTheme, switchToClassicUI } from "./contract.js";
import { clear, el, toast } from "./dom.js";

export function mountAuthView(root, { settings, onAuthenticated }) {
  clear(root);

  let mode = "login";
  let theme = getStoredTheme();
  let busy = false;

  const siteName = settings?.siteName || "幕间 BYOH";
  const canRegister = settings?.registrationsOpen !== false;

  const themeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "theme-toggle",
    onClick: () => {
      theme = applyTheme(theme === "dark" ? "light" : "dark");
      themeBtn.textContent = theme === "dark" ? "☀ 日间羊皮" : "☾ 夜幕工坊";
    },
  }, theme === "dark" ? "☀ 日间羊皮" : "☾ 夜幕工坊");

  const switchClassicBtn = el("button", {
    type: "button",
    class: "ui-switch-btn",
    "data-testid": "ui-switch-classic",
    onClick: () => switchToClassicUI(null),
  }, "⇄ 切回经典界面");

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar-left" },
      el(
        "div",
        { class: "brand-mark" },
        el("span", { class: "brand-glyph", "aria-hidden": "true" }, "✦"),
        el("span", null, siteName),
        el("span", { class: "brand-tag" }, "Studio V2")
      )
    ),
    el("div", { class: "topbar-right" }, themeBtn, switchClassicBtn)
  );

  const errorBox = el("div", { class: "banner-alert error", hidden: true });
  const formBody = el("form", { class: "field", style: { gap: "14px" } });

  const nameInput = el("input", {
    type: "text",
    name: "name",
    autocomplete: "username",
    placeholder: "输入账户名（1–48 字符）",
    "data-testid": "auth-name",
    maxlength: "48",
  });

  const passwordInput = el("input", {
    type: "password",
    name: "password",
    autocomplete: "current-password",
    placeholder: "输入密码（至少 8 位）",
    "data-testid": "auth-password",
    maxlength: "256",
  });

  const tokenInput = el("input", {
    type: "text",
    name: "token",
    placeholder: "粘贴管理员签发的一次性重置凭证",
    "data-testid": "auth-reset-token",
  });

  const submitBtn = el("button", {
    type: "submit",
    class: "btn-primary",
    style: { width: "100%", padding: "10px 14px", marginTop: "4px" },
    "data-testid": "auth-submit",
  }, "进入跑团工坊");

  const tabLogin = el("button", { type: "button", class: "auth-tab active", "data-testid": "auth-tab-login" }, "登录");
  const tabRegister = el("button", { type: "button", class: "auth-tab", "data-testid": "auth-tab-register" }, "注册");
  const tabReset = el("button", { type: "button", class: "auth-tab", "data-testid": "auth-tab-reset" }, "重置密码");

  function setError(msg) {
    if (!msg) {
      errorBox.hidden = true;
      errorBox.textContent = "";
    } else {
      errorBox.hidden = false;
      errorBox.textContent = msg;
    }
  }

  function renderFormFields() {
    clear(formBody);
    setError("");
    tabLogin.classList.toggle("active", mode === "login");
    tabRegister.classList.toggle("active", mode === "register");
    tabReset.classList.toggle("active", mode === "reset");

    if (mode === "reset") {
      passwordInput.autocomplete = "new-password";
      passwordInput.placeholder = "设置新密码（8–256 位）";
      submitBtn.textContent = "确认重置密码";
      formBody.append(
        el("label", { class: "field" }, el("span", { class: "field-label" }, "一次性重置凭证"), tokenInput),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "新密码"), passwordInput),
        submitBtn
      );
    } else if (mode === "register") {
      passwordInput.autocomplete = "new-password";
      passwordInput.placeholder = "设置密码（8–256 位）";
      submitBtn.textContent = "创建账号并进入";
      formBody.append(
        el("label", { class: "field" }, el("span", { class: "field-label" }, "账户名"), nameInput),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "密码"), passwordInput),
        submitBtn
      );
    } else {
      passwordInput.autocomplete = "current-password";
      passwordInput.placeholder = "输入密码";
      submitBtn.textContent = "登录工坊";
      formBody.append(
        el("label", { class: "field" }, el("span", { class: "field-label" }, "账户名"), nameInput),
        el("label", { class: "field" }, el("span", { class: "field-label" }, "密码"), passwordInput),
        submitBtn
      );
    }
  }

  tabLogin.addEventListener("click", () => { mode = "login"; renderFormFields(); });
  tabRegister.addEventListener("click", () => { mode = "register"; renderFormFields(); });
  tabReset.addEventListener("click", () => { mode = "reset"; renderFormFields(); });

  formBody.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    setError("");

    const name = nameInput.value.trim();
    const password = passwordInput.value;
    const token = tokenInput.value.trim();

    if (mode !== "reset" && !name) {
      setError("请输入账户名");
      nameInput.focus();
      return;
    }
    if (mode === "reset" && !token) {
      setError("请粘贴一次性重置凭证");
      tokenInput.focus();
      return;
    }
    if (!password || (mode !== "login" && password.length < 8)) {
      setError(mode === "login" ? "请输入密码" : "密码长度至少需要 8 位");
      passwordInput.focus();
      return;
    }

    busy = true;
    submitBtn.disabled = true;
    try {
      if (mode === "login") {
        await api.login(name, password);
        toast(`欢迎回来，${name}`, "ok");
        await onAuthenticated();
      } else if (mode === "register") {
        await api.register(name, password);
        toast(`账号 ${name} 创建成功`, "ok");
        await onAuthenticated();
      } else {
        await api.resetPassword(token, password);
        toast("密码已重置，请使用新密码登录", "ok");
        tokenInput.value = "";
        passwordInput.value = "";
        mode = "login";
        renderFormFields();
      }
    } catch (err) {
      setError(err.message || "认证失败");
    } finally {
      busy = false;
      submitBtn.disabled = false;
    }
  });

  const tabsRow = el("div", { class: "auth-tabs" }, tabLogin, canRegister ? tabRegister : null, tabReset);
  const authCard = el("section", { class: "auth-card" }, tabsRow, errorBox, formBody,
    el("a", {href:"/v3/" + window.location.hash}, "打开幕间跑团桌 ↗"));
  renderFormFields();

  const editorial = el(
    "section",
    { class: "auth-editorial" },
    el("div", { class: "auth-kicker" }, "✦ LOREPORT TABLETOP STUDIO"),
    el("h1", { class: "auth-headline" }, "落座帷幕之后，与人类和 AI 同桌共写故事。"),
    el(
      "p",
      { class: "auth-lead" },
      "全新设计的幕间 V2 跑团工坊：开团即定规则（CoC / D&D / 自定义），右侧工具栏清爽聚焦；丝滑长文时间线配一键回底；左侧闲聊与多 Agent 推理互不打扰。"
    ),
    el(
      "div",
      { class: "auth-feature-pills" },
      el(
        "div",
        { class: "auth-feature-card" },
        el("strong", null, "◈ 规则专属工坊"),
        el("span", null, "CoC 聚焦理智与奖惩骰，D&D 聚焦先攻与法术，告别杂乱工具堆砌。")
      ),
      el(
        "div",
        { class: "auth-feature-card" },
        el("strong", null, "⇣ 丝滑叙事卷轴"),
        el("span", null, "独立滚轮视口、翻阅历史不跳底，悬浮「跳到最新」实时计数。")
      ),
      el(
        "div",
        { class: "auth-feature-card" },
        el("strong", null, "✦ 多 Agent 协作"),
        el("span", null, "主舞台推理状态一目了然，左侧闲聊随时畅谈且不打断 AI 思考。")
      )
    )
  );

  const shell = el(
    "div",
    { class: "auth-shell" },
    topbar,
    el("main", { class: "auth-stage" }, editorial, authCard)
  );

  root.appendChild(shell);
  nameInput.focus();

  return { destroy() {} };
}
