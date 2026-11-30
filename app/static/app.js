// CloudMed web interface. Every action is a call to the REST API under /api/v1;
// the JWT from /api/v1/auth/login is kept in sessionStorage (cleared when the tab closes).
const $ = (id) => document.getElementById(id);
let token = sessionStorage.getItem("token");
let current = null; // id of the open consultation, null for a new one

// Call the API and return the JSON body; throws "status: detail" on errors.
async function api(path, { json, ...options } = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  if (json) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(json);
  }
  const res = await fetch(path, { ...options, headers });
  const data = res.status === 204 ? null : await res.json().catch(() => null);
  if (res.status === 401 && token) logout(); // expired or deleted account
  if (!res.ok) {
    const detail = Array.isArray(data?.detail) ? data.detail.map((e) => e.msg).join("; ") : data?.detail;
    throw new Error(`${res.status}: ${detail || res.statusText}`);
  }
  return data;
}

// Escape first, then add a few safe tags, so model output can never inject HTML.
function render(text) {
  const escaped = text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  return escaped
    .replace(/^#{1,6} (.*)$/gm, "<strong>$1</strong>")
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/^\s*[-*] /gm, "• ")
    .replace(/\n/g, "<br>");
}

function addMessage(role, html) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.innerHTML = html;
  $("messages").append(div);
  div.scrollIntoView({ block: "end" });
  return div;
}

function showMessage(m) {
  const sources = m.sources?.length
    ? `<div class="sources">Sources: ${m.sources.map((id) => `<a href="/api/v1/knowledge/${id}" target="_blank">KB#${id}</a>`).join(" ")}</div>`
    : "";
  addMessage(m.role, render(m.content) + sources);
}

async function loadList() {
  const page = await api("/api/v1/consultations?limit=100");
  $("list").replaceChildren(...page.items.map((c) => {
    const li = document.createElement("li");
    const button = document.createElement("button");
    button.textContent = c.title; // textContent: titles are user input
    button.className = c.id === current ? "active" : "";
    button.onclick = () => openConsultation(c.id);
    li.append(button);
    return li;
  }));
}

async function openConsultation(id) {
  const c = await api(`/api/v1/consultations/${id}`);
  current = c.id;
  $("title").textContent = c.title;
  $("delete").hidden = false;
  $("ask-form").language.value = c.language;
  $("messages").replaceChildren();
  c.messages.forEach(showMessage);
  loadList();
}

function newConsultation() {
  current = null;
  $("title").textContent = "New consultation";
  $("delete").hidden = true;
  $("messages").replaceChildren();
  loadList();
}

async function ask(event) {
  event.preventDefault();
  const form = event.target;
  const question = form.question.value.trim();
  addMessage("user", render(question));
  const waiting = addMessage("assistant", "<em>CloudMed is thinking…</em>");
  $("ask").disabled = true;
  try {
    if (current === null) {
      const c = await api("/api/v1/consultations", { method: "POST", json: { question, language: form.language.value } });
      current = c.id;
      $("title").textContent = c.title;
      $("delete").hidden = false;
      waiting.remove();
      showMessage(c.messages[1]);
      loadList();
    } else {
      const exchange = await api(`/api/v1/consultations/${current}/messages`, { method: "POST", json: { question } });
      waiting.remove();
      showMessage(exchange[1]);
    }
    form.question.value = "";
  } catch (err) {
    waiting.className = "msg error";
    waiting.textContent = err.message; // e.g. "422: CloudMed only answers medical questions."
  } finally {
    $("ask").disabled = false;
  }
}

async function deleteConsultation() {
  if (current === null || !confirm("Delete this consultation?")) return;
  await api(`/api/v1/consultations/${current}`, { method: "DELETE" });
  newConsultation();
}

async function lookUpDrug(event) {
  event.preventDefault();
  const out = $("drug-result");
  out.textContent = "Searching…";
  try {
    const data = await api(`/api/v1/drugs?limit=1&name=${encodeURIComponent(event.target.drug.value.trim())}`);
    const d = data.results[0];
    out.innerHTML = render([
      `**${d.brand_name || "?"}** (${d.generic_name || "?"})`,
      d.purpose, d.indications, d.warnings && `Warnings: ${d.warnings}`, d.dosage,
    ].filter(Boolean).join("\n\n"));
  } catch (err) {
    out.textContent = err.message;
  }
}

async function authenticate(event) {
  event.preventDefault();
  const form = event.target;
  const username = form.username.value.trim();
  const password = form.password.value;
  $("auth-error").textContent = "";
  try {
    if (event.submitter?.value === "register") {
      await api("/api/v1/auth/register", { method: "POST", json: { username, password } });
    }
    // OAuth2 password flow: form-encoded body
    const res = await api("/api/v1/auth/login", { method: "POST", body: new URLSearchParams({ username, password }) });
    token = res.access_token;
    sessionStorage.setItem("token", token);
    form.password.value = "";
    await start();
  } catch (err) {
    $("auth-error").textContent = err.message;
  }
}

function logout() {
  token = null;
  sessionStorage.removeItem("token");
  $("app").hidden = true;
  $("logout").hidden = true;
  $("auth").hidden = false;
  $("who").textContent = "";
}

async function start() {
  const me = await api("/api/v1/auth/me");
  $("who").textContent = `${me.username} (${me.role})`;
  $("auth").hidden = true;
  $("app").hidden = false;
  $("logout").hidden = false;
  newConsultation();
}

$("auth-form").addEventListener("submit", authenticate);
$("ask-form").addEventListener("submit", ask);
$("drug-form").addEventListener("submit", lookUpDrug);
$("new").addEventListener("click", newConsultation);
$("delete").addEventListener("click", deleteConsultation);
$("logout").addEventListener("click", logout);
if (token) start().catch(logout);
