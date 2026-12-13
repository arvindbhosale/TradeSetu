// @ts-check
// Automation: orders from outside the desk. API keys (scripts, Amibroker, Excel), webhooks (TradingView,
// ChartInk), the approval list, and Python scripts the desk runs on a schedule. The desk does the work
// (desk/automation.py, desk/scripthost.py); every order from here passes the same checks as any other.

const TOKEN = /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

async function api(path, { method = "GET", body } = /** @type {any} */ ({})) {
  let response;
  try {
    response = await (/** @type {any} */ (window).deskFetch || fetch)("/api" + path, { method, headers: { "X-Desk-Token": TOKEN, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined });
  } catch (err) { throw /** @type {any} */ (window).deskFetch ? err : new Error("The desk is not answering."); }
  let payload = null;
  try { payload = await response.json(); } catch (err) { /* empty */ }
  if (!response.ok) {
    const list = payload && Array.isArray(payload.errors) ? payload.errors.join(" ") : "";
    throw new Error(list || (payload && (payload.error || payload.detail)) || `Request failed (${response.status})`);
  }
  return payload;
}

const S = {
  root: /** @type {HTMLElement|null} */ (null), shown: false, data: /** @type {any} */ (null),
  timer: 0, logTimer: 0, editing: /** @type {any} */ (null), logOf: "", newKey: /** @type {any} */ (null),
};

function errorBox() { return h("div", { class: "error", hidden: true }); }
function fail(box, err) { box.textContent = err ? (err.message || String(err)) : ""; box.hidden = !err; }
async function act(button, box, work) {
  const label = button.textContent; button.disabled = true;
  try { fail(box, null); await work(); } catch (err) { fail(box, err); } finally { button.disabled = false; button.textContent = label; }
}
function copyButton(text) {
  return h("button", { type: "button", onclick: async (e) => {
    try { await navigator.clipboard.writeText(text); e.target.textContent = "Copied"; } catch (err) { e.target.textContent = "Select and copy"; }
  } }, "Copy");
}
function origin() {
  const d = S.data || {};
  return (d.public_url || window.location.origin).replace(/\/$/, "");
}

// -- the page ----------------------------------------------------------------------------------------------------

function render() {
  const root = S.root, d = S.data;
  if (!root || !d) return;
  const keep = root.querySelector("#auto-editor");      // never wipe a script being typed
  root.replaceChildren(
    head(d), approvals(d), scripts(d), keep && S.editing ? keep : editor(), keys(d), hooks(d), guide());
}

function head(d) {
  const box = errorBox(), c = d.config;
  const on = h("input", { type: "checkbox", checked: c.enabled });
  const approval = h("select", {}, ...[["live", "Live orders wait for my approval"], ["all", "Every order waits for my approval"],
    ["none", "No approval: orders go at once"]].map(([v, t]) => h("option", { value: v, selected: c.approval === v }, t)));
  const minutes = h("input", { type: "number", min: 1, max: 30, value: c.approval_minutes, class: "num" });
  const rate = h("input", { type: "number", min: 1, max: 60, value: c.orders_per_minute, class: "num" });
  const save = h("button", { class: "primary", type: "button" }, "Save");
  save.onclick = () => act(save, box, async () => {
    await api("/automation/config", { method: "PUT", body: { enabled: on.checked, approval: approval.value,
      approval_minutes: Number(minutes.value), orders_per_minute: Number(rate.value) } });
    await refresh();
  });
  return h("div", { class: "panel" },
    h("h2", {}, "Orders from outside"),
    h("p", { class: "hint" }, "Lets your Python scripts, TradingView and ChartInk alerts, Amibroker or Excel place orders through TradeSetu. " +
      "Every such order passes the same checks as yours: kill switch, Live trading switch, trade window, order value, orders a day and the daily loss limit."),
    h("label", { class: "check" }, on, " Allow orders from outside"),
    h("div", { class: "row" }, h("label", {}, "Approval ", approval),
      h("label", {}, "Approve within (minutes) ", minutes),
      h("label", {}, "Most orders a minute from one source ", rate), save),
    h("p", { class: "hint" }, "An order waiting for approval shows below and, when Telegram control is on, as a message with Approve and Reject buttons. Not approved in time, it lapses and nothing is sent."),
    box);
}

function approvals(d) {
  const box = errorBox();
  const decide = (item, approve) => (e) => act(e.target, box, async () => {
    await api(`/automation/approvals/${item.id}`, { method: "POST", body: { approve } }); await refresh();
  });
  const waiting = d.waiting.length ? h("table", {}, h("thead", {}, h("tr", {}, ...["From", "Order", "Account", "Limit", "Time left", ""].map((t) => h("th", {}, t)))),
    h("tbody", {}, ...d.waiting.map((item) => h("tr", {},
      h("td", {}, item.label), h("td", {}, item.phrase), h("td", {}, item.mode === "live" ? "LIVE" : "Paper"),
      h("td", { class: "num" }, item.price ? "₹" + Number(item.price).toFixed(2) : "–"),
      h("td", { class: "num" }, `${Math.floor(item.seconds_left / 60)}:${String(item.seconds_left % 60).padStart(2, "0")}`),
      h("td", {}, h("button", { class: "primary", type: "button", onclick: decide(item, true) }, "Approve"), " ",
        h("button", { type: "button", onclick: decide(item, false) }, "Reject"))))))
    : h("p", { class: "hint" }, "No order is waiting.");
  const decided = d.decided.length ? h("details", {}, h("summary", {}, `Recent decisions (${d.decided.length})`),
    h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, ...d.decided.map((item) => h("tr", {},
      h("td", {}, item.created), h("td", {}, item.label), h("td", {}, item.phrase), h("td", {}, item.status), h("td", {}, item.result || "")))))))
    : null;
  return h("div", { class: "panel" }, h("h2", {}, "Waiting for your approval"), waiting, decided, box);
}

// -- Python scripts ----------------------------------------------------------------------------------------------

function scripts(d) {
  const box = errorBox();
  if (!d.scripts_allowed) {
    return h("div", { class: "panel" }, h("h2", {}, "Python scripts"),
      h("p", { class: "hint" }, "Python scripts are switched off on this server: a script is code that runs on the machine, next to your broker login. " +
        "Run them in the desktop app, or whoever runs this server can allow them with DESK_ALLOW_SCRIPTS=1."));
  }
  const run = (s, what) => (e) => act(e.target, box, async () => {
    if (what === "delete" && !window.confirm(`Delete the script “${s.name}” and its log?`)) return;
    await api(`/automation/scripts/${s.id}/${what}`, { method: "POST" });
    if (what === "delete" && S.logOf === s.id) S.logOf = "";
    await refresh();
  });
  const edit = (s) => (e) => act(e.target, box, async () => { S.editing = await api(`/automation/scripts/${s.id}`); renderEditor(); });
  const rows = d.scripts.map((s) => h("tr", {},
    h("td", {}, h("b", {}, s.name), s.live ? h("span", { class: "pill" }, " may trade live") : null),
    h("td", {}, s.running ? `Running since ${s.started} (${s.by})` : s.ended ? `${s.why} ${s.ended}` : "Not run yet"),
    h("td", {}, s.schedule && s.schedule.on ? `${s.schedule.start}–${s.schedule.stop} IST, ${s.schedule.days.map((i) => DAYS[i]).join(" ")}` : "By hand"),
    h("td", {}, s.running ? h("button", { type: "button", onclick: run(s, "stop") }, "Stop") : h("button", { class: "primary", type: "button", onclick: run(s, "start") }, "Start"), " ",
      h("button", { type: "button", onclick: edit(s) }, "Edit"), " ",
      h("button", { type: "button", onclick: () => { S.logOf = s.id; showLog(); } }, "Log"), " ",
      h("button", { class: "danger", type: "button", onclick: run(s, "delete") }, "Delete"))));
  const add = h("button", { class: "primary", type: "button" }, "New script");
  add.onclick = () => act(add, box, async () => {
    const example = await api("/automation/scripts/example");
    S.editing = { id: null, name: "", code: example.code, live: false, secrets: [],
      schedule: { on: false, start: "09:20", stop: "15:15", days: [0, 1, 2, 3, 4], trading_days_only: true } };
    renderEditor();
  });
  const upload = h("input", { type: "file", accept: ".py,text/x-python", hidden: true });
  upload.onchange = async () => {
    const file = upload.files && upload.files[0];
    if (!file) return;
    if (file.size > 200000) { fail(box, new Error("A script can be up to 200 KB.")); return; }
    S.editing = { id: null, name: file.name.replace(/\.py$/i, "").slice(0, 40), code: await file.text(), live: false, secrets: [],
      schedule: { on: false, start: "09:20", stop: "15:15", days: [0, 1, 2, 3, 4], trading_days_only: true } };
    upload.value = ""; renderEditor();
  };
  return h("div", { class: "panel" }, h("h2", {}, "Python scripts"),
    h("p", { class: "hint" }, "Write or upload a strategy in Python. It runs in a process of its own and trades only through TradeSetu (from desk.sdk import TradeSetu), " +
      "with every check and approval above. It gets no broker keys. It is still code running on this computer: run only code you have read."),
    rows.length ? h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, ...rows))) : h("p", { class: "hint" }, "No scripts yet."),
    h("div", { class: "row" }, add, h("button", { type: "button", onclick: () => upload.click() }, "Upload .py file"), upload),
    h("pre", { class: "log", id: "auto-log", hidden: !S.logOf }), box);
}

async function showLog() {
  const pre = /** @type {HTMLElement|null} */ (S.root && S.root.querySelector("#auto-log"));
  if (!pre || !S.logOf) return;
  try {
    const out = await api(`/automation/scripts/${S.logOf}/log`);
    pre.hidden = false;
    pre.textContent = `${out.name} · ${out.running ? "running" : "stopped"}\n` + (out.log || "(empty)");
    pre.scrollTop = pre.scrollHeight;
  } catch (err) { pre.hidden = false; pre.textContent = String(err.message || err); }
}

function editor() { return h("div", { id: "auto-editor", hidden: true }); }

function renderEditor() {
  const host = S.root && S.root.querySelector("#auto-editor");
  const s = S.editing;
  if (!host) return;
  if (!s) { host.replaceChildren(); host.setAttribute("hidden", ""); return; }
  const box = errorBox();
  const name = h("input", { value: s.name, maxlength: 40, placeholder: "EMA crossover RELIANCE" });
  const code = /** @type {HTMLTextAreaElement} */ (h("textarea", { class: "code", spellcheck: "false", rows: 22 }));
  code.value = s.code;
  code.addEventListener("keydown", (e) => {                     // Tab indents instead of leaving the box
    if (e.key !== "Tab") return;
    e.preventDefault();
    const at = code.selectionStart;
    code.setRangeText("    ", at, code.selectionEnd, "end");
  });
  const sch = s.schedule || {};
  const on = h("input", { type: "checkbox", checked: sch.on });
  const start = h("input", { type: "time", value: sch.start || "09:20" });
  const stop = h("input", { type: "time", value: sch.stop || "15:15" });
  const days = DAYS.map((d, i) => h("input", { type: "checkbox", checked: (sch.days || []).includes(i), "data-day": i }));
  const trading = h("input", { type: "checkbox", checked: sch.trading_days_only !== false });
  const live = h("input", { type: "checkbox", checked: s.live });
  const secretRows = h("div", {});
  const addSecret = (keyName = "", existing = false) => {
    const k = h("input", { value: keyName, placeholder: "NAME", maxlength: 40, readonly: existing || null });
    const v = h("input", { type: "password", placeholder: existing ? "unchanged (type to replace)" : "value", autocomplete: "off" });
    const row = h("div", { class: "row secret" }, k, v,
      h("button", { type: "button", onclick: () => { row.dataset.remove = "1"; row.hidden = true; } }, "Remove"));
    row.dataset.existing = existing ? "1" : "";
    secretRows.append(row);
  };
  (s.secrets || []).forEach((n) => addSecret(n, true));
  const save = h("button", { class: "primary", type: "button" }, "Save");
  save.onclick = () => act(save, box, async () => {
    /** @type {Record<string, string|null>} */
    const secrets = {};
    secretRows.querySelectorAll(".secret").forEach((row) => {
      const [k, v] = /** @type {HTMLInputElement[]} */ ([...row.querySelectorAll("input")]);
      const keyName = k.value.trim().toUpperCase();
      if (!keyName) return;
      if (/** @type {HTMLElement} */ (row).dataset.remove) secrets[keyName] = null;
      else if (v.value) secrets[keyName] = v.value;
    });
    const body = { id: s.id, name: name.value, code: code.value, live: live.checked, secrets,
      schedule: { on: on.checked, start: start.value, stop: stop.value, trading_days_only: trading.checked,
        days: days.filter((d) => d.checked).map((d) => Number(d.dataset.day)) } };
    S.editing = await api("/automation/scripts", { method: "POST", body });
    S.editing = null; renderEditor(); await refresh();
  });
  host.removeAttribute("hidden");
  host.replaceChildren(h("div", { class: "panel" },
    h("h2", {}, s.id ? `Edit “${s.name}”` : "New script"),
    h("label", {}, "Name ", name), code,
    h("p", { class: "hint" }, "In the script: desk = TradeSetu(); desk.quote(\"NSE:TCS\"), desk.candles(\"NSE:TCS\", \"5m\"), desk.buy(\"NSE:TCS\", 1, product=\"MIS\"), " +
      "desk.sell(...), desk.short(...), desk.cover(...), desk.positions(), desk.funds(). Orders are paper unless you write mode=\"live\". print() goes to the log. " +
      "The desktop app can import what it bundles (pandas, numpy, httpx), not packages from pip."),
    h("div", { class: "row" }, h("label", { class: "check" }, on, " Run on a schedule"), h("label", {}, "Start ", start), h("label", {}, "Stop ", stop),
      ...days.map((d, i) => h("label", { class: "check" }, d, " " + DAYS[i])), h("label", { class: "check" }, trading, " Trading days only")),
    h("label", { class: "check danger" }, live, " May place LIVE orders (live orders still wait for approval if you chose that above)"),
    h("h3", {}, "Secrets"), h("p", { class: "hint" }, "Given to the script as environment variables (os.environ[\"NAME\"]), kept encrypted, never shown again."),
    secretRows, h("button", { type: "button", onclick: () => addSecret() }, "Add secret"),
    h("div", { class: "row" }, save, h("button", { type: "button", onclick: () => { S.editing = null; renderEditor(); } }, "Cancel")), box));
  host.scrollIntoView({ behavior: "smooth", block: "start" });
}

// -- API keys and webhooks ---------------------------------------------------------------------------------------

function keys(d) {
  const box = errorBox();
  const name = h("input", { placeholder: "Amibroker", maxlength: 40 });
  const live = h("input", { type: "checkbox" });
  const make = h("button", { class: "primary", type: "button" }, "Make key");
  make.onclick = () => act(make, box, async () => {
    S.newKey = await api("/automation/keys", { method: "POST", body: { name: name.value, live: live.checked } });
    await refresh();
  });
  const revoke = (k) => (e) => act(e.target, box, async () => {
    if (!window.confirm(`Delete the key “${k.name}”? Programs using it stop working.`)) return;
    await api("/automation/keys/revoke", { method: "POST", body: { id: k.id } }); await refresh();
  });
  const shown = S.newKey ? h("div", { class: "warnbox" }, `Your new key “${S.newKey.name}”. Copy it now: it is not shown again. `,
    h("code", {}, S.newKey.key), " ", copyButton(S.newKey.key), " ", h("button", { type: "button", onclick: () => { S.newKey = null; render(); } }, "Done")) : null;
  return h("div", { class: "panel" }, h("h2", {}, "API keys"),
    h("p", { class: "hint" }, `For programs on your side: Python, Amibroker, Excel. Send the key in the X-API-Key header to ${origin()}/api/v1/… ` +
      "(ping, quote, candles, positions, funds, orders, order)."),
    shown,
    d.keys.length ? h("table", {}, h("tbody", {}, ...d.keys.map((k) => h("tr", {}, h("td", {}, k.name), h("td", {}, "…" + k.hint),
      h("td", {}, k.live ? "Paper and LIVE" : "Paper only"), h("td", {}, `made ${k.created}`), h("td", {}, k.last_used ? `used ${k.last_used}` : "not used yet"),
      h("td", {}, h("button", { class: "danger", type: "button", onclick: revoke(k) }, "Delete")))))) : h("p", { class: "hint" }, "No keys yet."),
    h("div", { class: "row" }, h("label", {}, "Name ", name), h("label", { class: "check danger" }, live, " May place LIVE orders"), make), box);
}

function hooks(d) {
  const box = errorBox();
  const f = { name: h("input", { placeholder: "My TradingView strategy", maxlength: 40 }),
    kind: h("select", {}, h("option", { value: "tradingview" }, "TradingView"), h("option", { value: "chartink" }, "ChartInk")),
    mode: h("select", {}, h("option", { value: "paper" }, "Paper"), h("option", { value: "live" }, "Live")),
    exchange: h("select", {}, ...["NSE", "BSE", "NFO", "BFO", "MCX"].map((x) => h("option", {}, x))),
    product: h("select", {}, h("option", { value: "MIS" }, "Intraday (MIS)"), h("option", { value: "CNC" }, "Delivery (CNC)"), h("option", { value: "NRML" }, "F&O carry (NRML)")),
    quantity: h("input", { type: "number", min: 0, class: "num", placeholder: "10" }),
    budget: h("input", { type: "number", min: 0, class: "num", placeholder: "₹" }),
    action: h("select", {}, ...["BUY", "SELL", "SHORT", "COVER"].map((x) => h("option", {}, x))) };
  const make = h("button", { class: "primary", type: "button" }, "Make webhook");
  make.onclick = () => act(make, box, async () => {
    await api("/automation/hooks", { method: "POST", body: { name: f.name.value, kind: f.kind.value, mode: f.mode.value,
      exchange: f.exchange.value, product: f.product.value, quantity: Number(f.quantity.value || 0), budget: Number(f.budget.value || 0),
      action: f.action.value } });
    await refresh();
  });
  const toggle = (x) => (e) => act(e.target, box, async () => { await api("/automation/hooks", { method: "POST", body: { ...x, enabled: !x.enabled } }); await refresh(); });
  const drop = (x) => (e) => act(e.target, box, async () => {
    if (!window.confirm(`Delete the webhook “${x.name}”? Alerts sent to it stop working.`)) return;
    await api("/automation/hooks/delete", { method: "POST", body: { id: x.id } }); await refresh();
  });
  const rows = d.hooks.map((x) => {
    const url = `${origin()}/hook/${x.token}`;
    return h("tr", {}, h("td", {}, h("b", {}, x.name, x.enabled ? "" : " (off)"),
        h("div", { class: "hint" }, (x.kind === "chartink" ? `ChartInk · ${x.action}` : "TradingView") + ` · ${x.mode === "live" ? "LIVE" : "Paper"} · ${x.exchange} · ${x.product} · ` +
          (x.quantity ? `${x.quantity} qty` : `₹${x.budget} each`) + ` · ${x.last_alert ? "last alert " + x.last_alert : "no alert yet"}`),
        h("div", {}, h("code", { class: "wrap" }, url), " ", copyButton(url))),
      h("td", {}, h("button", { type: "button", onclick: toggle(x) }, x.enabled ? "Switch off" : "Switch on"), " ",
        h("button", { class: "danger", type: "button", onclick: drop(x) }, "Delete")));
  });
  return h("div", { class: "panel" }, h("h2", {}, "Webhooks (TradingView, ChartInk)"),
    h("p", { class: "hint" }, d.hosted ? "Paste the URL into the alert's Webhook URL. The URL is the password: keep it private."
      : "Webhooks need TradeSetu reachable from the internet (the hosted desk). The desktop app answers only this computer, so TradingView and ChartInk cannot reach it; scripts and programs here can use API keys."),
    rows.length ? h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, ...rows))) : h("p", { class: "hint" }, "No webhooks yet."),
    h("div", { class: "row" }, h("label", {}, "Name ", f.name), h("label", {}, "From ", f.kind), h("label", {}, "Account ", f.mode),
      h("label", {}, "Exchange ", f.exchange), h("label", {}, "Product ", f.product), h("label", {}, "Quantity ", f.quantity),
      h("label", {}, "or amount per order ", f.budget), h("label", {}, "ChartInk action ", f.action), make),
    h("p", { class: "hint" }, "TradingView alert message: {\"action\": \"{{strategy.order.action}}\", \"symbol\": \"{{ticker}}\", \"exchange\": \"NSE\"}. " +
      "Add \"quantity\" or \"price\" to override. ChartInk sends its stocks; each is bought (or sold, shorted, covered) with the quantity or amount set here. The same alert repeated within 30 s is ignored."),
    box);
}

function guide() {
  return h("details", { class: "panel" }, h("summary", {}, "Use the API from your own Python, Amibroker or Excel"),
    h("pre", { class: "log" }, `# Python (copy desk/sdk.py from TradeSetu, or install TradeSetu)
from desk.sdk import TradeSetu
desk = TradeSetu("${origin()}", "tsk_your_key")
print(desk.quote("NSE:TCS"))
answer = desk.buy("NSE:TCS", 1, product="MIS")          # paper; mode="live" with a live key
print(desk.wait(answer))                                 # waits if it needs your approval

# Any language: POST ${origin()}/api/v1/order
# header X-API-Key: tsk_your_key
# body {"action": "BUY", "symbol": "NSE:TCS", "quantity": 1, "product": "MIS", "mode": "paper"}`));
}

// -- refresh -----------------------------------------------------------------------------------------------------

async function refresh() {
  try {
    S.data = await api("/automation");
    render();
    if (S.editing) renderEditor();
    if (S.logOf) showLog();
  } catch (err) {
    if (S.root) S.root.replaceChildren(h("div", { class: "error", text: String(err.message || err) }));
  }
}

export async function mount(root) {
  S.root = root; S.shown = true;
  await refresh();
  clearInterval(S.timer);
  // Waiting orders count down and scripts change state on their own: look again every few seconds, but not while
  // a script is being edited (the page would jump).
  S.timer = window.setInterval(() => { if (S.shown && !S.editing) refresh(); else if (S.logOf) showLog(); }, 4000);
}

export function hide() {
  S.shown = false;
  clearInterval(S.timer);
}
