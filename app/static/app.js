/*
 * CloudMed web interface.
 *
 * One document, views chosen by the URL hash:
 *   #/              landing page (public)
 *   #/login         sign in             #/register     create an account
 *   #/chat          new consultation    #/chat/<id>    an existing consultation
 *
 * Every action is a call to the REST API under /api/v1. The JWT from /api/v1/auth/login lives in
 * sessionStorage, so it is gone when the tab closes. Untrusted text (questions, answers, titles,
 * drug labels) is inserted only as text nodes or through renderMarkdown(), which escapes it first,
 * so it can never inject HTML. Only syntax that Safari 15 understands is used.
 */
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const USERNAME_RE = /^[A-Za-z0-9_.-]{3,32}$/;
const DRUG_RE = /^[A-Za-z0-9][A-Za-z0-9 -]{1,59}$/;
const TURKISH_RE = /[çğıöşüÇĞİÖŞÜ]/;

const $ = (id) => document.getElementById(id);

/** sessionStorage can throw (private mode, blocked storage); the app must keep working without it. */
const store = {
  get(key) { try { return sessionStorage.getItem(key); } catch { return null; } },
  set(key, value) { try { sessionStorage.setItem(key, value); } catch { /* not stored */ } },
  remove(key) { try { sessionStorage.removeItem(key); } catch { /* nothing to remove */ } },
};

const state = {
  token: store.get("token"),
  me: null,               // the signed-in account (from /api/v1/auth/me)
  consultations: [],      // sidebar list, most recently active first
  current: null,          // the open consultation, null while writing a new one
  busy: false,            // a question is waiting for its answer
  ticket: 0,              // bumped on navigation, so a late answer never lands in the wrong thread
  filter: "",             // sidebar search text
  langTouched: false,     // the user picked the answer language by hand
};

// ------------------------------------------------------------------ helpers

/** Create an element. Children may be nodes or strings; strings become text, never HTML. */
function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === false || value == null) continue;
    if (key === "class") node.className = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  node.append(...[].concat(children).filter((child) => child != null && child !== false));
  return node;
}

/** An icon from the inline sprite in index.html. */
function icon(name, className = "icon") {
  const svg = document.createElementNS(SVG_NS, "svg");
  svg.setAttribute("class", className);
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(SVG_NS, "use");
  use.setAttribute("href", `#${name}`);
  svg.append(use);
  return svg;
}

function escapeHtml(text) {
  return text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

/** A safe subset of Markdown (paragraphs, lists, headings, bold, code, [KB#id] citations); escapes first. */
function renderMarkdown(text) {
  const inline = (line) => line
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/\[((?:\s*KB#\d+\s*,?)+)\]/g, (_, ids) => ids.match(/\d+/g)
      .map((id) => `<button type="button" class="cite" data-kb="${id}" aria-label="Show knowledge-base entry ${id}">KB#${id}</button>`)
      .join(" "));
  let html = "";
  let list = null;
  const closeList = () => { if (list) { html += `</${list}>`; list = null; } };
  for (const line of escapeHtml(text).split("\n")) {
    let match;
    if ((match = line.match(/^\s*[-*•]\s+(.*)$/))) {
      if (list !== "ul") { closeList(); html += "<ul>"; list = "ul"; }
      html += `<li>${inline(match[1])}</li>`;
    } else if ((match = line.match(/^\s*\d+[.)]\s+(.*)$/))) {
      if (list !== "ol") { closeList(); html += "<ol>"; list = "ol"; }
      html += `<li>${inline(match[1])}</li>`;
    } else if ((match = line.match(/^\s*#{1,6}\s+(.*)$/))) {
      closeList(); html += `<h4>${inline(match[1])}</h4>`;
    } else if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
      closeList(); html += "<hr>";
    } else if (line.trim()) {
      closeList(); html += `<p>${inline(line)}</p>`;
    } else {
      closeList();
    }
  }
  closeList();
  return html;
}

const truncate = (text, max) => (text.length > max ? `${text.slice(0, max - 1)}…` : text);
const capitalize = (text) => text.charAt(0).toUpperCase() + text.slice(1);
const guessLanguage = (text) => (TURKISH_RE.test(text) ? "tr" : "en");
const isPhoneLayout = () => window.matchMedia("(max-width: 900px)").matches;

/** "Today", "Yesterday", … like the history lists of other chat apps. */
function groupLabel(iso) {
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const then = new Date(iso);
  const days = Math.round((day(new Date()) - day(then)) / 86400000);
  if (days <= 0) return "Today";
  if (days === 1) return "Yesterday";
  if (days < 7) return "Previous 7 days";
  if (days < 30) return "Previous 30 days";
  return then.toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

function greeting() {
  const hour = new Date().getHours();
  const part = hour >= 5 && hour < 12 ? "Good morning" : hour >= 12 && hour < 18 ? "Good afternoon" : "Good evening";
  return state.me ? `${part}, ${state.me.username}.` : `${part}.`;
}

function toast(text, kind = "info") {
  const node = el("div", { class: `toast glass ${kind}` }, [icon(kind === "error" ? "i-warning" : "i-check"), text]);
  $("toasts").append(node);
  setTimeout(() => {
    node.classList.add("out");
    node.addEventListener("animationend", () => node.remove(), { once: true });
  }, 2800);
}

function skeleton() {
  return el("div", { class: "skeleton", "aria-label": "Loading" }, [el("span"), el("span"), el("span")]);
}

// ------------------------------------------------------------------ REST API

/** An HTTP error from the API, with its status code and JSON body. */
class ApiError extends Error {
  constructor(status, message, body) {
    super(message);
    this.status = status;
    this.body = body;
  }
}

/** Call the REST API; returns the JSON body or throws ApiError. */
async function api(path, { method = "GET", json, form } = {}) {
  const headers = {};
  let body;
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  if (json) { headers["Content-Type"] = "application/json"; body = JSON.stringify(json); }
  if (form) body = new URLSearchParams(form);  // OAuth2 password flow expects a form body
  let response;
  try {
    response = await fetch(path, { method, headers, body });
  } catch {
    throw new ApiError(0, "CloudMed can't be reached. Check your connection and try again.");
  }
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.status === 401 && state.token) signOut(true);  // expired token or deleted account
  if (!response.ok) {
    const detail = Array.isArray(data && data.detail) ? data.detail.map((e) => e.msg).join("; ") : data && data.detail;
    throw new ApiError(response.status, detail || response.statusText || "Something went wrong.", data);
  }
  return data;
}

// ------------------------------------------------------------------ routing

function route() {
  const hash = location.hash || "#/";
  const chat = hash.match(/^#\/chat(?:\/(\d+))?$/);
  if (hash === "#/" || hash === "#") showLanding();
  else if (hash === "#/login" || hash === "#/register") showAuth(hash.slice(2));
  else if (chat) showApp(chat[1] ? Number(chat[1]) : null);
  else location.replace("#/");
}

/** Navigate to a hash; re-render even when it is already the current one. */
function go(hash) {
  if (location.hash === hash) route();
  else location.hash = hash;
}

function showView(id, title) {
  for (const view of document.querySelectorAll(".view")) {
    const visible = view.id === id;
    if (view.hidden === !visible) continue;
    view.hidden = !visible;
    if (visible) {
      view.classList.remove("view-in");
      void view.offsetWidth;  // restart the entrance animation
      view.classList.add("view-in");
    }
  }
  document.title = title;
  document.body.dataset.view = id;  // lets the CSS calm the background inside the app
  document.body.classList.toggle("signed-in", Boolean(state.token));
}

// ------------------------------------------------------------------ landing

function showLanding() {
  const fromOtherView = $("view-landing").hidden;
  showView("view-landing", "CloudMed — evidence-grounded medical answers");
  if (fromOtherView) window.scrollTo(0, 0);
}

/** The landing composer: keep the question and continue in the app (or sign up first). */
function askFromLanding(text) {
  const question = text.trim();
  if (!question) { $("hero-question").focus(); return; }
  store.set("pendingPrompt", question);
  go(state.token ? "#/chat" : "#/register");
}

// ------------------------------------------------------------------ sign in / sign up

function showAuth(mode) {
  if (state.token) { go("#/chat"); return; }
  showView("view-auth", mode === "login" ? "Sign in · CloudMed" : "Create account · CloudMed");
  setAuthMode(mode);
  const pending = store.get("pendingPrompt");
  $("pending-note").hidden = !pending;
  if (pending) {
    $("pending-text").textContent = `“${truncate(pending, 90)}” — ${mode === "login" ? "sign in" : "create an account"} and CloudMed will answer it right away.`;
  }
  setTimeout(() => $("auth-username").focus(), 60);
}

function setAuthMode(mode) {
  const register = mode === "register";
  $(`mode-${mode}`).checked = true;
  $("auth-title").textContent = register ? "Create your account" : "Welcome back";
  $("auth-sub").textContent = register ? "Free and private. No e-mail needed." : "Sign in to continue your consultations.";
  $("auth-submit-label").textContent = register ? "Create account" : "Sign in";
  $("auth-password").setAttribute("autocomplete", register ? "new-password" : "current-password");
  $("username-hint").hidden = !register;
  $("password-hint").hidden = !register;
  $("auth-switch-text").textContent = register ? "Already have an account?" : "New to CloudMed?";
  $("auth-switch-link").textContent = register ? "Sign in" : "Create an account";
  $("auth-switch-link").setAttribute("href", register ? "#/login" : "#/register");
  setAuthError("");
  updatePasswordHint();
}

function setAuthError(message, field) {
  $("auth-error").textContent = message;
  $("username-field").classList.toggle("invalid", field === "username");
  $("password-field").classList.toggle("invalid", field === "password");
}

function updatePasswordHint() {
  $("password-hint").classList.toggle("ok", $("auth-password").value.length >= 8);
}

async function submitAuth(event) {
  event.preventDefault();
  const register = $("mode-register").checked;
  const username = $("auth-username").value.trim();
  const password = $("auth-password").value;
  if (!username) return setAuthError("Enter a username.", "username");
  if (register && !USERNAME_RE.test(username)) return setAuthError("Use 3–32 letters, numbers, dots, dashes or underscores.", "username");
  if (!password) return setAuthError("Enter your password.", "password");
  if (register && password.length < 8) return setAuthError("Use at least 8 characters for your password.", "password");

  const button = $("auth-submit");
  button.disabled = true;
  button.classList.add("is-loading");
  setAuthError("");
  try {
    if (register) await api("/api/v1/auth/register", { method: "POST", json: { username, password } });
    const session = await api("/api/v1/auth/login", { method: "POST", form: { username, password } });
    state.token = session.access_token;
    store.set("token", state.token);
    $("auth-password").value = "";
    const next = store.get("next");
    store.remove("next");
    go(next && next.startsWith("#/chat") ? next : "#/chat");
  } catch (error) {
    if (error.status === 409) setAuthError("That username is taken. Try another one.", "username");
    else if (error.status === 401) setAuthError("Wrong username or password.", "password");
    else setAuthError(error.message);
  } finally {
    button.disabled = false;
    button.classList.remove("is-loading");
  }
}

// ------------------------------------------------------------------ chat app

async function showApp(id) {
  if (!state.token) {
    store.set("next", location.hash);
    go("#/login");
    return;
  }
  const entering = $("view-app").hidden;
  showView("view-app", "CloudMed");
  closeDrawer();
  if (!state.me) {
    try {
      await loadMe();
    } catch (error) {
      if (error.status !== 401) toast(error.message, "error");
      return;
    }
  }
  if (entering) loadHistory();
  if (id == null) {
    if (entering || state.current !== null) newConsultation();
    const pending = store.get("pendingPrompt");
    if (pending) {
      store.remove("pendingPrompt");
      setLanguage(guessLanguage(pending));
      send(pending);
    }
  } else if (!state.current || state.current.id !== id) {
    await openConsultation(id);
  }
}

async function loadMe() {
  state.me = await api("/api/v1/auth/me");
  $("account-name").textContent = state.me.username;
  $("account-role").textContent = state.me.role === "admin" ? "Administrator" : "Member";
  $("avatar").textContent = state.me.username.charAt(0).toUpperCase();
  $("greeting").textContent = greeting();
}

async function loadHistory() {
  try {
    const page = await api("/api/v1/consultations?limit=100");
    state.consultations = page.items;
    renderHistory();
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

function renderHistory() {
  const query = state.filter.trim().toLowerCase();
  const items = state.consultations.filter((c) => c.title.toLowerCase().includes(query));
  if (!items.length) {
    const text = query ? "No consultations match your search." : "Your consultations will appear here.";
    $("conversations").replaceChildren(el("p", { class: "history-empty" }, [text]));
    return;
  }
  const groups = new Map();
  for (const c of items) {
    const label = groupLabel(c.updated_at);
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(c);
  }
  $("conversations").replaceChildren(...[...groups].map(([label, list]) => el("section", {}, [
    el("h3", { class: "group-label" }, [label]),
    el("ul", { class: "group-list" }, list.map(historyItem)),
  ])));
}

function historyItem(c) {
  const active = Boolean(state.current && state.current.id === c.id);
  return el("li", { class: active ? "conv active" : "conv" }, [
    el("a", { class: "conv-open", href: `#/chat/${c.id}`, title: c.title, "aria-current": active ? "page" : false }, [c.title]),
    el("span", { class: "conv-actions" }, [
      el("button", { class: "icon-btn", type: "button", "aria-label": `Rename ${c.title}`, title: "Rename", onclick: () => renameConsultation(c) }, [icon("i-pencil")]),
      el("button", { class: "icon-btn", type: "button", "aria-label": `Delete ${c.title}`, title: "Delete", onclick: () => deleteConsultation(c) }, [icon("i-trash")]),
    ]),
  ]);
}

function newConsultation() {
  state.ticket += 1;
  state.current = null;
  state.busy = false;
  state.langTouched = false;
  $("chat-title").textContent = "New consultation";
  $("chat-lang").hidden = true;
  $("lang-switch").hidden = false;
  $("messages").replaceChildren();
  $("empty").hidden = false;
  $("greeting").textContent = greeting();
  setComposer("");
  renderHistory();
  focusComposer();
}

function showConsultationHeader(c) {
  $("chat-title").textContent = c.title;
  $("chat-lang").textContent = c.language === "tr" ? "Türkçe" : "English";
  $("chat-lang").hidden = false;
  $("lang-switch").hidden = true;
}

async function openConsultation(id) {
  state.ticket += 1;
  state.busy = false;
  try {
    const c = await api(`/api/v1/consultations/${id}`);
    state.current = c;
    showConsultationHeader(c);
    $("empty").hidden = true;
    $("messages").replaceChildren(...c.messages.map(renderMessage));
    setComposer("");
    renderHistory();
    scrollToEnd(false);
    focusComposer();
  } catch (error) {
    if (error.status === 404) { toast("That consultation no longer exists.", "error"); go("#/chat"); }
    else if (error.status !== 401) toast(error.message, "error");
  }
}

/** Ask a question: a new consultation (POST /consultations) or a follow-up (POST /consultations/{id}/messages). */
async function send(text) {
  const question = text.trim();
  if (!question || state.busy) return;
  if (question.length < 3) { toast("Please ask a slightly longer question.", "error"); return; }
  const ticket = state.ticket;
  const language = state.current ? state.current.language : selectedLanguage();
  state.busy = true;
  $("empty").hidden = true;
  const userNode = renderMessage({ role: "user", content: question });
  const pending = typingIndicator();
  $("messages").append(userNode, pending);
  setComposer("");
  scrollToEnd();
  try {
    if (!state.current) {
      const c = await api("/api/v1/consultations", { method: "POST", json: { question, language } });
      if (ticket !== state.ticket) return loadHistory();
      state.current = c;
      history.replaceState(null, "", `#/chat/${c.id}`);  // no hashchange: the thread is already on screen
      showConsultationHeader(c);
      pending.replaceWith(renderMessage(c.messages[1]));
    } else {
      const exchange = await api(`/api/v1/consultations/${state.current.id}/messages`, { method: "POST", json: { question } });
      if (ticket !== state.ticket) return loadHistory();
      pending.replaceWith(renderMessage(exchange[1]));
    }
    loadHistory();
  } catch (error) {
    if (ticket === state.ticket) pending.replaceWith(problemNotice(error, question, userNode));
  } finally {
    if (ticket === state.ticket) {
      state.busy = false;
      updateSendButton();
      scrollToEnd();
      focusComposer();
    }
  }
}

function renderMessage(m) {
  if (m.role === "user") {
    return el("div", { class: "msg msg-user" }, [el("div", { class: "bubble" }, [m.content])]);
  }
  const body = el("div", { class: "md" });
  body.innerHTML = renderMarkdown(m.content);  // escaped inside renderMarkdown
  const sources = m.sources || [];
  const emergency = m.safety && m.safety.input && m.safety.input.route === "emergency_triage";
  return el("article", { class: "msg msg-ai" }, [
    icon("logo", "avatar"),
    el("div", { class: "card" }, [
      emergency ? el("p", { class: "emergency", role: "note" }, [
        icon("i-warning"),
        el("span", {}, [el("strong", {}, ["This may be an emergency. "]), "If you or someone else is in danger, call 112 now."]),
      ]) : null,
      body,
      el("div", { class: "msg-meta" }, [
        sources.length
          ? el("span", { class: "sources" }, [icon("i-book"), `Grounded in ${sources.length} knowledge-base ${sources.length === 1 ? "entry" : "entries"}`])
          : el("span", { class: "sources" }, [icon("i-globe"), "General knowledge, not from the knowledge base"]),
        ...sources.map((id) => el("button", { class: "cite", type: "button", "data-kb": String(id), "aria-label": `Show knowledge-base entry ${id}` }, [`KB#${id}`])),
        el("span", { class: "meta-spacer" }),
        copyButton(m.content),
      ]),
    ]),
  ]);
}

function typingIndicator() {
  const label = el("span", {}, ["Checking the knowledge base…"]);
  const node = el("article", { class: "msg msg-ai" }, [
    icon("logo", "avatar"),
    el("div", { class: "card typing" }, [el("span", { class: "dots", "aria-hidden": "true" }, [el("i"), el("i"), el("i")]), label]),
  ]);
  setTimeout(() => { if (node.isConnected) label.textContent = "Writing your answer…"; }, 2200);
  return node;
}

/** A failed question: guardrail rejections (422) can be edited, service errors retried. */
function problemNotice(error, question, userNode) {
  const labels = (error.body && error.body.safety && error.body.safety.input && error.body.safety.input.labels) || [];
  const rejected = error.status === 422;
  const title = !rejected ? "The answer didn't arrive"
    : labels.includes("PROMPT_INJECTION") ? "Blocked for safety"
    : labels.includes("OUT_OF_SCOPE") ? "Outside CloudMed's scope"
    : labels.includes("GREETING") ? "Ask a health question"
    : "Please check your question";
  let message = error.message;
  if (error.status === 504) message = "The language model took too long to answer. Please try again.";
  else if (error.status === 502 || error.status === 503) message = "The language model is unavailable right now. Please try again in a moment.";
  const node = el("div", { class: rejected ? "notice" : "notice error", role: "alert" }, [
    icon(rejected ? "i-shield" : "i-warning"),
    el("div", { class: "notice-body" }, [
      el("strong", {}, [title]),
      el("p", {}, [message]),
      el("div", { class: "notice-actions" }, [rejected
        ? el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => { node.remove(); userNode.remove(); setComposer(question); focusComposer(); } }, [icon("i-pencil"), "Edit question"])
        : el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => { node.remove(); userNode.remove(); send(question); } }, [icon("i-retry"), "Try again"])]),
    ]),
  ]);
  return node;
}

function copyButton(text) {
  const button = el("button", { class: "icon-btn", type: "button", "aria-label": "Copy answer", title: "Copy" }, [icon("i-copy")]);
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.replaceChildren(icon("i-check"));
      toast("Answer copied");
      setTimeout(() => button.replaceChildren(icon("i-copy")), 1600);
    } catch {
      toast("Copying isn't available in this browser.", "error");
    }
  });
  return button;
}

async function renameConsultation(c) {
  const title = await ask({ title: "Rename consultation", input: c.title, ok: "Save" });
  const clean = title == null ? "" : title.trim().slice(0, 200);
  if (!clean || clean === c.title) return;
  try {
    const updated = await api(`/api/v1/consultations/${c.id}`, { method: "PATCH", json: { title: clean } });
    c.title = updated.title;
    if (state.current && state.current.id === c.id) {
      state.current.title = updated.title;
      $("chat-title").textContent = updated.title;
    }
    renderHistory();
    toast("Consultation renamed");
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

async function deleteConsultation(c) {
  const confirmed = await ask({
    title: "Delete this consultation?",
    text: `“${truncate(c.title, 60)}” and all of its messages will be removed. This can't be undone.`,
    ok: "Delete",
    danger: true,
  });
  if (!confirmed) return;
  try {
    await api(`/api/v1/consultations/${c.id}`, { method: "DELETE" });
    state.consultations = state.consultations.filter((x) => x.id !== c.id);
    if (state.current && state.current.id === c.id) go("#/chat");
    renderHistory();
    toast("Consultation deleted");
  } catch (error) {
    if (error.status !== 401) toast(error.message, "error");
  }
}

// ------------------------------------------------------------------ composer

function selectedLanguage() { return $("lang-tr").checked ? "tr" : "en"; }
function setLanguage(language) { $(language === "tr" ? "lang-tr" : "lang-en").checked = true; }

function autosize(textarea) {
  textarea.style.height = "auto";  // CSSOM, allowed by the page's CSP (no inline style attribute)
  textarea.style.height = `${Math.min(textarea.scrollHeight, 200)}px`;
}

function updateSendButton() {
  $("send").disabled = state.busy || !$("question").value.trim();
}

function setComposer(text) {
  $("question").value = text;
  autosize($("question"));
  updateSendButton();
}

function focusComposer() {
  // a touch keyboard popping up on every view change would be annoying
  if (window.matchMedia("(pointer: fine)").matches) $("question").focus();
}

function scrollToEnd(smooth = true) {
  const thread = $("thread");
  thread.scrollTo({ top: thread.scrollHeight, behavior: smooth ? "smooth" : "auto" });
}

/** Enter sends, Shift+Enter starts a new line; IME composition is left alone. */
function submitOnEnter(textarea, submit) {
  textarea.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit(textarea.value);
    }
  });
}

// ------------------------------------------------------------------ sheets and dialogs

/** An Apple-style alert; resolves to true / the typed text on OK, null on cancel. */
function ask({ title, text = "", input = null, ok = "OK", danger = false }) {
  const dialog = $("alert-dialog");
  const field = $("alert-input");
  $("alert-title").textContent = title;
  $("alert-text").textContent = text;
  $("alert-text").hidden = !text;
  field.hidden = input == null;
  field.value = input == null ? "" : input;
  $("alert-ok").textContent = ok;
  $("alert-ok").className = danger ? "btn btn-danger" : "btn btn-gel";
  dialog.returnValue = "";
  dialog.showModal();
  if (input != null) { field.focus(); field.select(); }
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => {
      resolve(dialog.returnValue === "ok" ? (input == null ? true : field.value) : null);
    }, { once: true });
  });
}

function openDrugs() {
  toggleMenu(false);
  closeDrawer();
  $("drug-sheet").showModal();
  $("drug-name").focus();
}

async function searchDrugs(event) {
  event.preventDefault();
  const name = $("drug-name").value.trim();
  const results = $("drug-results");
  if (!DRUG_RE.test(name)) {
    results.replaceChildren(el("p", { class: "placeholder" }, ["Use 2–60 letters, numbers, spaces or hyphens."]));
    return;
  }
  results.replaceChildren(skeleton());
  try {
    const data = await api(`/api/v1/drugs?limit=3&name=${encodeURIComponent(name)}`);
    results.replaceChildren(
      ...data.results.map(drugCard),
      el("p", { class: "source-note" }, ["Source: U.S. FDA drug labels via openFDA. Labels differ between manufacturers; ask a pharmacist if unsure."]),
    );
  } catch (error) {
    results.replaceChildren(el("p", { class: "placeholder" }, [error.status === 404 ? `No FDA label found for “${name}”.` : error.message]));
  }
}

function drugCard(d) {
  // openFDA sections start with their own heading ("Warnings Allergy alert: …"); drop it
  const sections = [
    ["Purpose", d.purpose, /^purposes?\s*:?\s*/i],
    ["Uses", d.indications, /^(uses|indications and usage)\s*:?\s*/i],
    ["Warnings", d.warnings, /^warnings\s*:?\s*/i],
    ["Directions", d.dosage, /^(directions|dosage and administration)\s*:?\s*/i],
  ].filter(([, text]) => text);
  return el("article", { class: "result-card" }, [
    el("header", { class: "result-head" }, [
      el("span", { class: "app-icon mini green" }, [icon("i-pill")]),
      el("div", {}, [
        el("h3", {}, [capitalize(d.brand_name || d.generic_name || "Unnamed product")]),
        el("p", { class: "result-sub" }, [[d.generic_name, d.manufacturer].filter(Boolean).join(" · ")]),
      ]),
    ]),
    d.route && d.route.length ? el("p", { class: "result-tags" }, d.route.map((r) => el("span", { class: "pill" }, [r.toLowerCase()]))) : null,
    ...sections.map(([label, text, heading]) => el("section", { class: "result-section" }, [el("h4", {}, [label]), el("p", {}, [text.replace(heading, "")])])),
  ]);
}

async function openKnowledge(id) {
  $("kb-id").textContent = `Entry KB#${id}`;
  $("kb-body").replaceChildren(skeleton());
  $("kb-sheet").showModal();
  try {
    const entry = await api(`/api/v1/knowledge/${id}`);
    $("kb-body").replaceChildren(el("article", { class: "result-card" }, [
      el("h3", { class: "kb-question" }, [entry.question]),
      entry.label ? el("p", { class: "result-tags" }, [el("span", { class: "pill" }, [entry.label])]) : null,
      el("section", { class: "result-section" }, [el("h4", {}, ["Answer"]), el("p", {}, [entry.answer])]),
      el("p", { class: "result-sub" }, [`Source: ${entry.source}`]),
    ]));
  } catch (error) {
    $("kb-body").replaceChildren(el("p", { class: "placeholder" }, [error.status === 404 ? "This knowledge-base entry was removed." : error.message]));
  }
}

// ------------------------------------------------------------------ sidebar, menu, session

function setCollapsed(collapsed) {
  $("view-app").classList.toggle("sidebar-collapsed", collapsed);
  try { localStorage.setItem("cloudmed.sidebar", collapsed ? "collapsed" : "open"); } catch { /* not remembered */ }
}

function openDrawer() {
  $("view-app").classList.add("drawer-open");
  $("scrim").hidden = false;
}

function closeDrawer() {
  $("view-app").classList.remove("drawer-open");
  $("scrim").hidden = true;
}

function toggleMenu(open) {
  const show = open == null ? $("account-menu").hidden : open;
  $("account-menu").hidden = !show;
  $("account-btn").setAttribute("aria-expanded", String(show));
}

function signOut(expired = false) {
  state.token = null;
  state.me = null;
  state.current = null;
  state.consultations = [];
  state.ticket += 1;
  store.remove("token");
  toggleMenu(false);
  $("messages").replaceChildren();
  if (expired) toast("Your session has ended. Please sign in again.", "error");
  go(expired ? "#/login" : "#/");
}

// ------------------------------------------------------------------ wiring

function init() {
  // landing
  $("hero-form").addEventListener("submit", (event) => { event.preventDefault(); askFromLanding($("hero-question").value); });
  submitOnEnter($("hero-question"), askFromLanding);
  $("hero-question").addEventListener("input", () => autosize($("hero-question")));
  for (const chip of document.querySelectorAll("[data-hero-prompt]")) {
    chip.addEventListener("click", () => askFromLanding(chip.dataset.heroPrompt));
  }
  for (const link of document.querySelectorAll("[data-scroll]")) {
    link.addEventListener("click", () => $(link.dataset.scroll).scrollIntoView({ behavior: "smooth", block: "start" }));
  }
  window.addEventListener("scroll", () => $("nav").classList.toggle("scrolled", window.scrollY > 8), { passive: true });

  // sign in / sign up
  $("auth-form").addEventListener("submit", submitAuth);
  for (const radio of document.querySelectorAll("input[name=mode]")) {
    radio.addEventListener("change", () => go(`#/${radio.value}`));
  }
  $("auth-password").addEventListener("input", updatePasswordHint);
  $("toggle-password").addEventListener("click", () => {
    const input = $("auth-password");
    const reveal = input.type === "password";
    input.type = reveal ? "text" : "password";
    $("toggle-password").textContent = reveal ? "Hide" : "Show";
    $("toggle-password").setAttribute("aria-pressed", String(reveal));
    input.focus();
  });

  // chat
  $("composer").addEventListener("submit", (event) => { event.preventDefault(); send($("question").value); });
  submitOnEnter($("question"), send);
  $("question").addEventListener("input", () => {
    autosize($("question"));
    updateSendButton();
    const text = $("question").value;
    if (!state.current && !state.langTouched && text.trim()) setLanguage(guessLanguage(text));
  });
  for (const radio of document.querySelectorAll("input[name=language]")) {
    radio.addEventListener("change", () => { state.langTouched = true; });
  }
  for (const card of document.querySelectorAll("[data-prompt]")) {
    card.addEventListener("click", () => { setLanguage(guessLanguage(card.dataset.prompt)); send(card.dataset.prompt); });
  }
  $("thread").addEventListener("click", (event) => {
    const cite = event.target.closest("button.cite");
    if (cite) openKnowledge(Number(cite.dataset.kb));
  });
  $("search").addEventListener("input", (event) => { state.filter = event.target.value; renderHistory(); });

  // sidebar, menu, sheets
  $("sidebar-close").addEventListener("click", () => (isPhoneLayout() ? closeDrawer() : setCollapsed(true)));
  $("sidebar-open").addEventListener("click", () => (isPhoneLayout() ? openDrawer() : setCollapsed(false)));
  $("scrim").addEventListener("click", closeDrawer);
  $("account-btn").addEventListener("click", () => toggleMenu());
  $("sign-out").addEventListener("click", () => signOut());
  $("open-drugs").addEventListener("click", openDrugs);
  $("bar-drugs").addEventListener("click", openDrugs);
  $("drug-form").addEventListener("submit", searchDrugs);
  for (const dialog of document.querySelectorAll("dialog")) {
    // a click on the dimmed backdrop lands on the <dialog> itself
    dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  }
  for (const button of document.querySelectorAll("[data-close]")) {
    button.addEventListener("click", () => button.closest("dialog").close());
  }
  $("alert-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); $("alert-dialog").close("ok"); }
  });
  document.addEventListener("click", (event) => {
    if (!$("account-menu").hidden && !event.target.closest(".account")) toggleMenu(false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { toggleMenu(false); closeDrawer(); }
  });

  try {
    if (localStorage.getItem("cloudmed.sidebar") === "collapsed") $("view-app").classList.add("sidebar-collapsed");
  } catch { /* default: open */ }
  window.addEventListener("hashchange", route);
  route();
}

init();
