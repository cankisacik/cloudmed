/*
 * CloudMed web interface.
 *
 * One document, views chosen by the URL hash:
 *   #/              landing page (public)
 *   #/login         sign in             #/register     create an account
 *   #/verify        enter the 6-digit code from the confirmation e-mail
 *   #/chat          new consultation    #/chat/<id>    an existing consultation
 *   #/oauth?token=  return from "Continue with Google": the token is taken and the URL cleaned
 *
 * Every action is a call to the REST API under /api/v1. The JWT from /api/v1/auth/login lives in
 * sessionStorage, so it is gone when the tab closes. Untrusted text (questions, answers, titles,
 * drug labels, the LLM's referral, doctor CVs) is inserted only as text nodes or through
 * renderMarkdown(), which escapes it first, so it can never inject HTML. Only syntax that
 * Safari 15 understands is used.
 */
"use strict";

const SVG_NS = "http://www.w3.org/2000/svg";
const USERNAME_RE = /^[A-Za-z0-9_.-]{3,32}$/;
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const DRUG_RE = /^[A-Za-z0-9][A-Za-z0-9 -]{1,59}$/;
const TITLES = [["", "All"], ["professor", "Professor"], ["specialist", "Specialist"], ["surgeon", "Surgeon"], ["general_practitioner", "General practitioner"]];
const URGENCY = { emergency: "Emergency", urgent: "See a doctor within days", routine: "Routine visit" };
const IMAGE_TYPES = /^image\/(jpeg|png|webp)$/;
const IMAGE_MAX_SIDE = 1568;  // longest side sent to the model: enough detail for an X-ray, yet a small upload
const IMAGE_QUESTION = "What does this image show?";  // asked when an image is sent without text
const IMAGE_LABELS = { xray: "X-ray image", skin: "Skin photo" };
// Landing headline, typed out on load: [plain part, highlighted part]. A different one after every reload.
const SLOGANS = [
  ["Health questions, ", "answered with evidence."],
  ["Understand your health, ", "one clear answer at a time."],
  ["Your symptoms, ", "explained in plain words."],
  ["Medical answers ", "you can trace to a source."],
  ["From question to doctor, ", "in one conversation."],
  ["An X-ray or a rash? ", "Ask with a photo."],
];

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
  attachment: null,       // the image waiting in the composer, as a JPEG data URL
  providers: null,        // sign-in options of this server (from /api/v1/auth/providers)
  pending: null,          // {username, password, email} of an account that still has to enter its e-mail code
  referral: null,         // the doctor sheet: {key, data, doctors, title, steps}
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
  else if (hash === "#/verify") showVerify();
  else if (hash.startsWith("#/oauth?")) finishOAuth(hash);
  else if (hash === "#/login?error=google") {
    history.replaceState(null, "", "#/login");
    showAuth("login");
    setAuthError("Google sign-in didn't complete. Please try again.");
  }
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
  typeSlogan();
}

/** Type the landing headline once per page load, as if on a keyboard; every reload shows another slogan. */
function typeSlogan() {
  if (typeSlogan.done) return;
  typeSlogan.done = true;
  let last = -1;
  try { last = Number(localStorage.getItem("cloudmed.slogan") ?? -1); } catch { /* no storage: a random one */ }
  if (!Number.isInteger(last) || last >= SLOGANS.length) last = -1;  // a stale or damaged value
  // any slogan except the previous one
  const index = (last + 1 + Math.floor(Math.random() * (SLOGANS.length - 1)) + SLOGANS.length) % SLOGANS.length;
  try { localStorage.setItem("cloudmed.slogan", String(index)); } catch { /* not stored */ }
  const title = $("hero-title");
  const parts = [[$("hero-plain"), SLOGANS[index][0]], [$("hero-accent"), SLOGANS[index][1]]];
  const show = (count) => {
    let left = count;
    for (const [node, text] of parts) {
      node.textContent = text.slice(0, left);
      node.classList.toggle("caret", left > 0 && left <= text.length);  // the caret sits in the part being typed
      left = Math.max(0, left - text.length);
    }
  };
  const total = parts[0][1].length + parts[1][1].length;
  title.setAttribute("aria-label", SLOGANS[index].join(""));  // screen readers get the sentence, not single letters
  for (const [node] of parts) node.setAttribute("aria-hidden", "true");
  show(total);
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    for (const [node] of parts) node.classList.remove("caret");
    return;
  }
  title.style.minHeight = `${title.offsetHeight}px`;  // reserve the final height so the page below does not jump
  let typed = 0;
  show(0);
  parts[0][0].classList.add("caret");
  const tick = () => {
    typed += 1;
    show(typed);
    if (typed < total) setTimeout(tick, 34 + Math.random() * 60);  // uneven, like real typing
    else title.style.minHeight = "";
  };
  setTimeout(tick, 500);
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
  $("auth-form").hidden = false;
  $("verify-form").hidden = true;
  setAuthMode(mode);
  if (!state.providers) api("/api/v1/auth/providers").then((providers) => { state.providers = providers; }).catch(() => {});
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
  $("auth-sub").textContent = register ? "Free and private. We confirm your e-mail with a short code." : "Sign in to continue your consultations.";
  $("divider-text").textContent = register ? "or sign up with your e-mail" : "or sign in with your password";
  $("username-label").textContent = register ? "Username" : "Username or e-mail";
  $("email-group").hidden = !register;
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
  $("email-field").classList.toggle("invalid", field === "email");
  $("password-field").classList.toggle("invalid", field === "password");
}

/** Keep the access token and continue to the chat (or to the page the visitor wanted). */
function startSession(token) {
  state.token = token;
  state.pending = null;
  store.set("token", token);
  const next = store.get("next");
  store.remove("next");
  go(next && next.startsWith("#/chat") ? next : "#/chat");
}

/** Back from Google: the API put the token in the URL fragment, which no server ever sees. */
function finishOAuth(hash) {
  const token = new URLSearchParams(hash.slice(hash.indexOf("?") + 1)).get("token");
  history.replaceState(null, "", "#/login");  // the token must not stay in the address bar or the history
  if (token) startSession(token);
  else route();
}

/** Google is a real sign-in when the server has an OAuth client; the other options are placeholders. */
function continueWith(provider) {
  if (provider === "google") {
    if (state.providers && state.providers.google) location.assign("/api/v1/auth/google/start");
    else toast("Google sign-in isn't set up on this server yet.", "error");
    return;
  }
  const names = { apple: "Apple ID", phone: "phone number", edevlet: "e-Devlet" };
  toast(`Sign-in with ${names[provider]} is coming soon. Use Google or your e-mail for now.`);
}

function updatePasswordHint() {
  $("password-hint").classList.toggle("ok", $("auth-password").value.length >= 8);
}

async function submitAuth(event) {
  event.preventDefault();
  const register = $("mode-register").checked;
  const username = $("auth-username").value.trim();
  const password = $("auth-password").value;
  const email = $("auth-email").value.trim();
  if (!username) return setAuthError(register ? "Enter a username." : "Enter your username or e-mail.", "username");
  if (register && !USERNAME_RE.test(username)) return setAuthError("Use 3–32 letters, numbers, dots, dashes or underscores.", "username");
  if (register && !EMAIL_RE.test(email)) return setAuthError("Enter a valid e-mail address.", "email");
  if (!password) return setAuthError("Enter your password.", "password");
  if (register && password.length < 8) return setAuthError("Use at least 8 characters for your password.", "password");

  const button = $("auth-submit");
  button.disabled = true;
  button.classList.add("is-loading");
  setAuthError("");
  try {
    if (register) {
      const account = await api("/api/v1/auth/register", { method: "POST", json: { username, password, email } });
      if (!account.email_verified) {  // the server e-mailed a code: second step
        state.pending = { username, password, email: account.email };
        $("auth-password").value = "";
        go("#/verify");
        return;
      }
    }
    const session = await api("/api/v1/auth/login", { method: "POST", form: { username, password } });
    $("auth-password").value = "";
    startSession(session.access_token);
  } catch (error) {
    if (error.status === 409) setAuthError("That username or e-mail is already registered. Sign in instead, or try another.", "username");
    else if (error.status === 401) setAuthError("Wrong username or password.", "password");
    else if (error.status === 403) {  // right password, but the e-mail code was never entered
      state.pending = { username, password, email: null };
      $("auth-password").value = "";
      go("#/verify");
      resendCode(true);
    }
    else if (error.status === 502 && register) setAuthError("We couldn't send the confirmation e-mail. Check the address and try again.", "email");
    else setAuthError(error.message);
  } finally {
    button.disabled = false;
    button.classList.remove("is-loading");
  }
}

// ------------------------------------------------------------------ e-mail confirmation code

function showVerify() {
  if (state.token) { go("#/chat"); return; }
  if (!state.pending) { go("#/login"); return; }  // e.g. the page was reloaded: sign in again to continue
  showView("view-auth", "Confirm your e-mail · CloudMed");
  $("auth-form").hidden = true;
  $("verify-form").hidden = false;
  const where = state.pending.email ? state.pending.email : "the e-mail address of your account";
  $("verify-sub").replaceChildren("We sent a 6-digit code to ", el("strong", {}, [where]), ". It is valid for 15 minutes.");
  $("verify-code").value = "";
  setVerifyError("");
  setTimeout(() => $("verify-code").focus(), 60);
}

function setVerifyError(message) {
  $("verify-error").textContent = message;
  $("code-field").classList.toggle("invalid", Boolean(message));
}

async function submitVerify(event) {
  event.preventDefault();
  const pending = state.pending;
  const code = $("verify-code").value.trim();
  if (!pending) { go("#/login"); return; }
  if (!/^\d{6}$/.test(code)) return setVerifyError("Enter the 6 digits from the e-mail.");
  const button = $("verify-submit");
  button.disabled = true;
  button.classList.add("is-loading");
  setVerifyError("");
  try {
    await api("/api/v1/auth/verify-email", { method: "POST", json: { username: pending.username, code } });
    // the API issues tokens only for a password, so the page signs in with the one just typed
    const session = await api("/api/v1/auth/login", { method: "POST", form: { username: pending.username, password: pending.password } });
    toast("E-mail confirmed");
    startSession(session.access_token);
  } catch (error) {
    if (error.status === 429) setVerifyError("Too many wrong codes. Send a new code and try again.");
    else if (error.status === 400) setVerifyError("That code is wrong or has expired.");
    else setVerifyError(error.message);
  } finally {
    button.disabled = false;
    button.classList.remove("is-loading");
  }
}

/** Ask for a new code; `quiet` is the automatic request after a sign-in attempt with an unconfirmed account. */
async function resendCode(quiet = false) {
  if (!state.pending) return;
  const button = $("verify-resend");
  button.disabled = true;
  try {
    await api("/api/v1/auth/resend-code", { method: "POST", json: { username: state.pending.username } });
    if (!quiet) toast("A new code is on its way");
  } catch (error) {
    if (quiet) { /* the first code may still be valid */ }
    else if (error.status === 429) toast("A code was sent less than a minute ago. Check your inbox and spam folder.", "error");
    else toast(error.message, "error");
  } finally {
    setTimeout(() => { button.disabled = false; }, 5000);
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
  $("chat-title").textContent = "New consultation";
  $("bar-doctor").hidden = true;
  $("messages").replaceChildren();
  $("empty").hidden = false;
  $("greeting").textContent = greeting();
  setComposer("");
  renderHistory();
  focusComposer();
}

function showConsultationHeader(c) {
  $("chat-title").textContent = c.title;
  $("bar-doctor").hidden = false;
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

/** Ask a question, optionally about an attached image: a new consultation (POST /consultations) or a follow-up (POST /consultations/{id}/messages). */
async function send(text, image = state.attachment) {
  const question = text.trim() || (image ? IMAGE_QUESTION : "");
  if (!question || state.busy) return;
  if (question.length < 3) { toast("Please ask a slightly longer question.", "error"); return; }
  const ticket = state.ticket;
  state.busy = true;
  $("empty").hidden = true;
  const userNode = renderMessage({ role: "user", content: question, image });
  const pending = typingIndicator(Boolean(image));
  $("messages").append(userNode, pending);
  setComposer("");
  scrollToEnd();
  try {
    if (!state.current) {
      const c = await api("/api/v1/consultations", { method: "POST", json: { question, image: image || undefined } });
      if (ticket !== state.ticket) return loadHistory();
      state.current = c;
      history.replaceState(null, "", `#/chat/${c.id}`);  // no hashchange: the thread is already on screen
      showConsultationHeader(c);
      pending.replaceWith(renderMessage(c.messages[1]));
    } else {
      const exchange = await api(`/api/v1/consultations/${state.current.id}/messages`, { method: "POST", json: { question, image: image || undefined } });
      if (ticket !== state.ticket) return loadHistory();
      pending.replaceWith(renderMessage(exchange[1]));
    }
    loadHistory();
  } catch (error) {
    if (ticket === state.ticket) pending.replaceWith(problemNotice(error, question, userNode, image));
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
    // the picture itself exists only while it is being sent; afterwards the stored verdict gives a label
    const kind = m.safety && m.safety.image && m.safety.image.kind;
    return el("div", { class: "msg msg-user" }, [
      m.image ? el("img", { class: "bubble-image", src: m.image, alt: "Attached image" })
        : kind ? el("span", { class: "pill image-pill" }, [icon("i-image"), IMAGE_LABELS[kind] || "Image"]) : null,
      el("div", { class: "bubble" }, [m.content]),
    ]);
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
        el("button", { class: "btn btn-ghost meta-action", type: "button", "data-find-doctor": true }, [icon("i-stethoscope"), "Find a doctor"]),
        copyButton(m.content),
      ]),
    ]),
  ]);
}

function typingIndicator(withImage = false) {
  const label = el("span", {}, [withImage ? "Looking at your image…" : "Checking the knowledge base…"]);
  const node = el("article", { class: "msg msg-ai" }, [
    icon("logo", "avatar"),
    el("div", { class: "card typing" }, [el("span", { class: "dots", "aria-hidden": "true" }, [el("i"), el("i"), el("i")]), label]),
  ]);
  setTimeout(() => { if (node.isConnected) label.textContent = "Writing your answer…"; }, 2200);
  return node;
}

/** A failed question: guardrail rejections (422) can be edited, service errors retried. */
function problemNotice(error, question, userNode, image = null) {
  const labels = (error.body && error.body.safety && error.body.safety.input && error.body.safety.input.labels) || [];
  const rejected = error.status === 422;
  const title = !rejected ? "The answer didn't arrive"
    : error.body && error.body.safety && error.body.safety.image ? "Image not accepted"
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
        ? el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => { node.remove(); userNode.remove(); setComposer(question === IMAGE_QUESTION ? "" : question); focusComposer(); } }, [icon("i-pencil"), "Edit question"])
        : el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => { node.remove(); userNode.remove(); send(question, image); } }, [icon("i-retry"), "Try again"])]),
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

/** Read a picked file, scale it down and keep it as a JPEG data URL; re-encoding also drops EXIF data such as GPS. */
function attachImage(file) {
  if (!file) return;
  if (!IMAGE_TYPES.test(file.type)) { toast("Please choose a JPEG, PNG or WebP image.", "error"); return; }
  const unreadable = () => toast("That image could not be read.", "error");
  const reader = new FileReader();
  reader.onerror = unreadable;
  reader.onload = () => {
    const picture = new Image();
    picture.onerror = unreadable;
    picture.onload = () => {
      const scale = Math.min(1, IMAGE_MAX_SIDE / Math.max(picture.naturalWidth, picture.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(picture.naturalWidth * scale);
      canvas.height = Math.round(picture.naturalHeight * scale);
      const context = canvas.getContext("2d");
      context.fillStyle = "#fff";  // transparent areas of a PNG would turn black in a JPEG
      context.fillRect(0, 0, canvas.width, canvas.height);
      context.drawImage(picture, 0, 0, canvas.width, canvas.height);
      setAttachment(canvas.toDataURL("image/jpeg", 0.85));
      focusComposer();
    };
    picture.src = reader.result;  // a data: URL, allowed by the page's CSP (img-src 'self' data:)
  };
  reader.readAsDataURL(file);
}

function setAttachment(image) {
  state.attachment = image || null;
  $("attachment").hidden = !image;
  if (image) $("attachment-preview").src = image;
  else $("attachment-preview").removeAttribute("src");
  $("image-input").value = "";  // so picking the same file again fires "change"
  updateSendButton();
}

function autosize(textarea) {
  textarea.style.height = "auto";  // CSSOM, allowed by the page's CSP (no inline style attribute)
  textarea.style.height = `${Math.min(textarea.scrollHeight, 200)}px`;
}

function updateSendButton() {
  $("send").disabled = state.busy || (!$("question").value.trim() && !state.attachment);
}

/** Fill the composer; the attached image is dropped (it was sent, or the view changed). */
function setComposer(text) {
  $("question").value = text;
  autosize($("question"));
  setAttachment(null);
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

// ------------------------------------------------------------------ doctor referral and appointments

/** Swap the content of the doctor sheet; `back` (a function) shows the header's back button. */
function doctorStep(title, subtitle, nodes, back = null) {
  $("doctor-title").textContent = title;
  $("doctor-sub").textContent = subtitle;
  $("doctor-back").hidden = !back;
  $("doctor-back").onclick = back;
  $("doctor-body").replaceChildren(...nodes.filter(Boolean));  // callers pass null for optional parts
  $("doctor-body").scrollTop = 0;
}

function doctorProblem(error, retry) {
  const text = error.status === 502 || error.status === 503 || error.status === 504
    ? "The language model is unavailable right now. Please try again in a moment."
    : error.message;
  return [
    el("p", { class: "placeholder" }, [text]),
    el("div", { class: "done-actions" }, [el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: retry }, [icon("i-retry"), "Try again"])]),
  ];
}

/** "Find a doctor": the LLM reads the consultation and recommends a specialty (POST .../referral). */
async function openReferral() {
  const consultation = state.current;
  if (!consultation || state.busy) return;
  const sheet = $("doctor-sheet");
  if (!sheet.open) sheet.showModal();
  // one referral per state of the conversation: asking again after a follow-up refreshes it
  const key = `${consultation.id}:${$("messages").childElementCount}`;
  if (state.referral && state.referral.key === key) return showRecommendation();
  doctorStep("Find a doctor", "Reading your consultation…", [skeleton()]);
  try {
    const data = await api(`/api/v1/consultations/${consultation.id}/referral`, { method: "POST" });
    const query = data.specialties.map((code) => `specialty=${encodeURIComponent(code)}`).join("&");
    const doctors = await api(`/api/v1/doctors?${query}`);
    if (!state.current || state.current.id !== consultation.id) return;
    state.referral = { key, consultationId: consultation.id, data, doctors, title: "" };
    showRecommendation();
  } catch (error) {
    if (error.status !== 401) doctorStep("Find a doctor", "Something went wrong.", doctorProblem(error, openReferral));
  }
}

function showRecommendation() {
  const { data, doctors } = state.referral;
  const hospital = data.hospital;
  const list = el("div", { class: "doctor-list" });
  const filters = el("div", { class: "filters", role: "group", "aria-label": "Filter by title" }, TITLES.map(([value, label]) => el("button", {
    class: "filter", type: "button", "aria-pressed": String(state.referral.title === value),
    onclick: (event) => {
      state.referral.title = value;
      for (const other of filters.children) other.setAttribute("aria-pressed", String(other === event.currentTarget));
      renderDoctorList(list);
    },
  }, [label])));
  renderDoctorList(list);
  doctorStep("Find a doctor", "Recommended by CloudMed from this consultation.", [
    data.urgency === "emergency" ? el("p", { class: "emergency", role: "note" }, [
      icon("i-warning"),
      el("span", {}, [el("strong", {}, ["This may be an emergency. "]), "Don't wait for an appointment: call 112 or go to an emergency department now."]),
    ]) : null,
    el("section", { class: "result-card ref-hero" }, [
      el("div", { class: "ref-kicker" }, ["CloudMed recommends", el("span", { class: `pill urgency ${data.urgency}` }, [URGENCY[data.urgency]])]),
      el("h3", {}, [data.specialty_name]),
      el("p", {}, [data.reason]),
      hospital ? el("div", { class: "place" }, [
        el("span", { class: "app-icon mini blue" }, [icon("i-pin")]),
        el("div", {}, [
          el("h4", {}, [`You can go to ${hospital.name}`]),
          el("p", {}, [hospital.address]),
          el("a", { href: hospital.maps_url, target: "_blank", rel: "noopener" }, ["Open in Maps"]),
        ]),
      ]) : null,
      el("details", { class: "fold" }, [
        el("summary", {}, [icon("i-book"), "Triage summary and questions for the doctor"]),
        el("div", { class: "fold-body" }, [
          el("p", {}, [data.summary]),
          el("h4", {}, ["Questions you can ask"]),
          el("ol", {}, data.questions.map((question) => el("li", {}, [question]))),
          el("p", { class: "result-sub" }, ["You get this by e-mail when you book an appointment."]),
        ]),
      ]),
    ]),
    el("h4", { class: "section-label" }, ["Choose a doctor"]),
    filters,
    list,
    el("p", { class: "source-note" }, ["Demo directory: the hospitals are real, the doctors are fictional, and no real appointment is made."]),
  ]);
}

/** Doctors grouped by hospital, the recommended hospital first, filtered by the chosen title. */
function renderDoctorList(list) {
  const { data, doctors, title } = state.referral;
  const groups = new Map();
  for (const doctor of doctors) {
    if (title && doctor.title !== title) continue;
    if (!groups.has(doctor.hospital.id)) groups.set(doctor.hospital.id, { hospital: doctor.hospital, doctors: [] });
    groups.get(doctor.hospital.id).doctors.push(doctor);
  }
  const recommended = data.hospital ? data.hospital.id : null;
  const ordered = [...groups.values()].sort((a, b) => (b.hospital.id === recommended) - (a.hospital.id === recommended));
  if (!ordered.length) {
    list.replaceChildren(el("p", { class: "placeholder" }, ["No doctor with this title for the recommended clinics. Try another title."]));
    return;
  }
  list.replaceChildren(...ordered.map((group) => el("section", { class: "hospital-group" }, [
    el("h4", {}, [icon("i-pin"), `${group.hospital.name} · ${group.hospital.city}`]),
    ...group.doctors.map(doctorCard),
  ])));
}

/** The doctor's portrait, a stock photo served from /static/doctors/ (decorative: the name is next to it). */
const portrait = (doctor, size = "") => el("img", { class: `doctor-avatar ${size}`.trim(), src: doctor.photo_url, alt: "", loading: "lazy" });

function doctorCard(doctor) {
  return el("article", { class: "result-card doctor" }, [
    portrait(doctor),
    el("div", { class: "doctor-text" }, [
      el("h4", {}, [doctor.display_name]),
      el("p", {}, [`${doctor.specialty_name} · ${doctor.languages.join(", ")}`]),
    ]),
    el("div", { class: "doctor-actions" }, [
      el("button", { class: "btn btn-ghost btn-sm", type: "button", onclick: () => showCv(doctor) }, ["View CV"]),
      el("button", { class: "btn btn-gel btn-sm", type: "button", onclick: () => showSlots(doctor, showRecommendation) }, ["Book"]),
    ]),
  ]);
}

/** The doctor's CV: biography, education and experience (GET /doctors/{id}). */
async function showCv(doctor) {
  doctorStep(doctor.display_name, doctor.specialty_name, [skeleton()], showRecommendation);
  try {
    const cv = await api(`/api/v1/doctors/${doctor.id}`);
    const timeline = (items, when, title, place) => el("ul", { class: "cv-list" }, items.map((item) => el("li", {}, [
      el("span", { class: "when" }, [String(when(item))]),
      el("div", {}, [el("strong", {}, [title(item)]), el("span", {}, [`${place(item)} · ${item.country}`])]),
    ])));
    doctorStep(cv.display_name, `${cv.specialty_name} · ${cv.hospital.name}`, [
      el("section", { class: "result-card" }, [
        el("div", { class: "result-head" }, [
          portrait(cv, "lg"),
          el("div", {}, [el("h3", {}, [cv.display_name]), el("p", { class: "result-sub" }, [`${cv.specialty_name} · speaks ${cv.languages.join(", ")}`])]),
        ]),
        el("p", { class: "cv-bio" }, [cv.bio]),
        el("section", { class: "result-section" }, [el("h4", {}, ["Education"]), timeline(cv.education, (e) => e.year, (e) => e.degree, (e) => e.school)]),
        el("section", { class: "result-section" }, [el("h4", {}, ["Experience"]), timeline(cv.experience, (e) => e.years.split(" - ")[0], (e) => e.role, (e) => `${e.place} · ${e.years}`)]),
        el("div", { class: "place" }, [
          el("span", { class: "app-icon mini blue" }, [icon("i-pin")]),
          el("div", {}, [el("h4", {}, [cv.hospital.name]), el("p", {}, [cv.hospital.address]), el("a", { href: cv.hospital.maps_url, target: "_blank", rel: "noopener" }, ["Open in Maps"])]),
        ]),
      ]),
      el("div", { class: "sheet-foot" }, [
        el("p", {}, ["Fictional demo profile."]),
        el("button", { class: "btn btn-gel", type: "button", onclick: () => showSlots(doctor, () => showCv(doctor)) }, [icon("i-calendar"), "Choose a time"]),
      ]),
    ], showRecommendation);
  } catch (error) {
    if (error.status !== 401) doctorStep(doctor.display_name, "Something went wrong.", doctorProblem(error, () => showCv(doctor)), showRecommendation);
  }
}

/** "2026-12-08T09:30:00+03:00" -> ["Tue 8 Dec", "09:30"]: the clinic's own time, whatever the visitor's time zone. */
function slotParts(iso) {
  const [year, month, day] = iso.slice(0, 10).split("-").map(Number);
  const date = new Date(year, month - 1, day).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
  return [date, iso.slice(11, 16)];
}

/** Free 30-minute times of a doctor (GET /doctors/{id}/slots); picking one enables the confirm button. */
async function showSlots(doctor, back) {
  doctorStep("Choose a time", `${doctor.display_name} · ${doctor.hospital.name}`, [skeleton()], back);
  try {
    const { slots } = await api(`/api/v1/doctors/${doctor.id}/slots`);
    if (!slots.length) {
      doctorStep("Choose a time", doctor.display_name, [el("p", { class: "placeholder" }, ["No free time in the next two weeks. Please choose another doctor."])], back);
      return;
    }
    const days = new Map();
    for (const slot of slots) {
      const [day] = slotParts(slot);
      if (!days.has(day)) days.set(day, []);
      days.get(day).push(slot);
    }
    let chosen = null;
    const summary = el("p", {}, ["Times are in Türkiye time. Each visit takes 30 minutes."]);
    const confirm = el("button", { class: "btn btn-gel", type: "button", disabled: true }, [el("span", { class: "label" }, ["Confirm appointment"]), el("span", { class: "spinner", "aria-hidden": "true" })]);
    const grid = el("div", { class: "slot-days" }, [...days].map(([day, times]) => el("section", { class: "slot-day" }, [
      el("h4", {}, [day]),
      el("div", { class: "slot-grid" }, times.map((slot) => el("button", { class: "slot", type: "button", "aria-pressed": "false", "data-slot": slot }, [slotParts(slot)[1]]))),
    ])));
    grid.addEventListener("click", (event) => {
      const button = event.target.closest(".slot");
      if (!button) return;
      for (const other of grid.querySelectorAll('.slot[aria-pressed="true"]')) other.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-pressed", "true");
      chosen = button.dataset.slot;
      const [day, time] = slotParts(chosen);
      summary.replaceChildren(el("strong", {}, [`${day}, ${time}`]), ` with ${doctor.display_name}`);
      confirm.disabled = false;
    });
    confirm.addEventListener("click", () => bookAppointment(doctor, chosen, confirm, back));
    doctorStep("Choose a time", `${doctor.display_name} · ${doctor.hospital.name}`, [grid, el("div", { class: "sheet-foot" }, [summary, confirm])], back);
  } catch (error) {
    if (error.status !== 401) doctorStep("Choose a time", "Something went wrong.", doctorProblem(error, () => showSlots(doctor, back)), back);
  }
}

/** Book the slot (POST /appointments); the API e-mails the triage summary and the calendar invitation. */
async function bookAppointment(doctor, slot, button, back) {
  button.disabled = true;
  button.classList.add("is-loading");
  try {
    const appointment = await api("/api/v1/appointments", {
      method: "POST",
      json: { doctor_id: doctor.id, starts_at: slot, consultation_id: state.referral.consultationId },
    });
    showBooked(appointment, slot);
  } catch (error) {
    if (error.status === 409) {
      toast("That time was just taken. Please pick another one.", "error");
      showSlots(doctor, back);
    } else if (error.status !== 401) {
      toast(error.message, "error");
      button.disabled = false;
      button.classList.remove("is-loading");
    }
  }
}

function showBooked(appointment, slot) {
  const [day, time] = slotParts(slot);
  const { doctor } = appointment;
  const mailed = appointment.email_sent
    ? ["We e-mailed the triage summary, questions for the doctor, the hospital's location and a calendar invitation to ", el("strong", {}, [state.me.email]), "."]
    : [state.me.email ? "The confirmation e-mail could not be sent from this server." : "Your account has no e-mail address, so nothing was sent.", " Add the appointment to your calendar with the button below."];
  doctorStep("Appointment confirmed", "See you there.", [el("div", { class: "done" }, [
    el("span", { class: "app-icon green" }, [icon("i-check")]),
    el("h3", {}, [`${day}, ${time}`]),
    el("p", {}, mailed),
    el("section", { class: "result-card" }, [
      el("div", { class: "result-head" }, [
        portrait(doctor),
        el("div", {}, [el("h3", {}, [doctor.display_name]), el("p", { class: "result-sub" }, [doctor.specialty_name])]),
      ]),
      el("div", { class: "place" }, [
        el("span", { class: "app-icon mini blue" }, [icon("i-pin")]),
        el("div", {}, [el("h4", {}, [doctor.hospital.name]), el("p", {}, [doctor.hospital.address]), el("a", { href: doctor.hospital.maps_url, target: "_blank", rel: "noopener" }, ["Open in Maps"])]),
      ]),
    ]),
    el("div", { class: "done-actions" }, [
      el("button", { class: "btn btn-ghost", type: "button", onclick: () => downloadInvite(appointment.id) }, [icon("i-calendar"), "Add to calendar"]),
      el("button", { class: "btn btn-gel", type: "button", onclick: () => $("doctor-sheet").close() }, ["Done"]),
    ]),
    el("p", { class: "source-note" }, ["Demo: the hospital is real, the doctor is fictional, and no real appointment exists."]),
  ])]);
}

/** Save the appointment's .ics file. It needs the Authorization header, so it is fetched and offered as a blob. */
async function downloadInvite(id) {
  try {
    const response = await fetch(`/api/v1/appointments/${id}/invite`, { headers: { Authorization: `Bearer ${state.token}` } });
    if (!response.ok) throw new Error("The calendar file isn't available right now.");
    const url = URL.createObjectURL(await response.blob());
    const link = el("a", { href: url, download: "cloudmed-appointment.ics" });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (error) {
    toast(error.message || "The calendar file isn't available right now.", "error");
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
  state.referral = null;
  state.ticket += 1;
  store.remove("token");
  if ($("doctor-sheet").open) $("doctor-sheet").close();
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
  for (const button of document.querySelectorAll("[data-provider]")) {
    button.addEventListener("click", () => continueWith(button.dataset.provider));
  }
  $("verify-form").addEventListener("submit", submitVerify);
  $("verify-resend").addEventListener("click", () => resendCode());
  $("verify-code").addEventListener("input", () => {
    $("verify-code").value = $("verify-code").value.replace(/\D/g, "").slice(0, 6);
  });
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
  });
  $("attach").addEventListener("click", () => $("image-input").click());
  $("image-input").addEventListener("change", () => attachImage($("image-input").files[0]));
  $("attachment-remove").addEventListener("click", () => { setAttachment(null); focusComposer(); });
  for (const card of document.querySelectorAll("[data-attach]")) {
    card.addEventListener("click", () => $("image-input").click());
  }
  for (const card of document.querySelectorAll("[data-prompt]")) {
    card.addEventListener("click", () => send(card.dataset.prompt));
  }
  $("thread").addEventListener("click", (event) => {
    const cite = event.target.closest("button.cite");
    if (cite) openKnowledge(Number(cite.dataset.kb));
    else if (event.target.closest("[data-find-doctor]")) openReferral();
  });
  $("bar-doctor").addEventListener("click", openReferral);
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
