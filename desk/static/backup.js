// @ts-check
// Settings → Your data: everything the desk has stored as one file, the way back in on another server, and the
// hold that keeps a restored desk from trading until the old one is off. The server side is desk/backup.py.

const TOKEN = typeof document === "undefined" ? "" : /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const PIECE = 8 * 1024 * 1024;

/** @param {number} n */
export const size = (n) => (n >= 1e9 ? `${(n / 1e9).toFixed(2)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);

/** @param {string} tag @param {Record<string, any>} [attrs] @param {...any} kids */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

/** @param {string} path @param {string} [method] @param {any} [body] */
async function api(path, method = "GET", body) {
  const raw = body instanceof Blob;
  let response;
  try {
    response = await fetch("/api" + path, { method, headers: { "X-Desk-Token": TOKEN, ...(body && !raw ? { "Content-Type": "application/json" } : {}) },
      body: body ? (raw ? body : JSON.stringify(body)) : undefined });
  } catch (err) { throw Object.assign(new Error("The desk is not answering. Check your internet connection."), { offline: true }); }
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401 && payload.signed_out) window.location.replace("/login");
  if (!response.ok) throw Object.assign(new Error(payload.error || `Request failed (${response.status})`), { offline: response.status >= 502 && response.status <= 504 });
  return payload;
}

const pause = (/** @type {number} */ ms) => new Promise((done) => setTimeout(done, ms));
/** @type {any} */ let S = null;                 // the last status
/** @type {any} */ let stored = null;            // how much is stored, measured when the page opens
/** @type {any} */ let found = null;             // what the uploaded file holds
/** @type {HTMLElement} */ let root;
let wanted = false, polling = false, sending = "", stopSending = false, problem = "";

const names = { "desk/option_history.db": "Option prices", "desk/sim_history.db": "Option Simulator prices", "desk/prices/": "Stock and index candles",
  "desk/indexflow/": "Index stocks flow", "desk/scan_cache/": "AI scan prices", "desk/financials/": "Company results", "desk/orderflow/": "Order flow",
  "desk/instruments/": "Broker contract lists", "desk/scans/": "AI scan reports", "results/": "AI analysis reports", "cache/": "AI analysis data", "memory/": "AI analysis memory" };

/** Save the finished file. A link lets the browser write to disk as it arrives and carry on after a break. */
function save() {
  if (!S.file) return;
  const link = h("a", { href: S.file.url, hidden: true });       // the server names the file
  document.body.append(link); link.click(); link.remove();
}

/** @param {() => Promise<any>} work */
async function act(work) {
  problem = "";
  try { const r = await work(); if (r && r.job) S = r; } catch (err) { problem = /** @type {Error} */ (err).message; }
  draw(); poll();
}

async function poll() {
  if (polling) return;
  polling = true;
  try {
    while (S && S.job.running) {
      await pause(1000);
      try { S = await api("/backup"); }
      catch (err) {
        if (S.job.kind === "restore" && /** @type {any} */ (err).offline) { await comeBack(); return; }
        if (!(/** @type {any} */ (err).offline)) throw err;
      }
      progress();
    }
    if (S.job.kind === "restore" && S.job.step === "Done") { await comeBack(); return; }
    if (wanted && S.file && !S.job.error) save();
    wanted = false;
  } catch (err) { problem = /** @type {Error} */ (err).message; } finally { polling = false; }
  draw();
}

/** After a restore the desk restarts with the old data: wait for it, then load the page again. */
async function comeBack() {
  root.replaceChildren(h("h2", {}, "Your data"), h("p", {}, "Restored. The desk is restarting; this page opens again by itself, and you may have to sign in."));
  await pause(8000);
  for (;;) {
    try { if ((await fetch("/healthz", { cache: "no-store" })).ok) { window.location.reload(); return; } } catch (err) { /* still starting */ }
    await pause(2000);
  }
}

/** @param {File} file */
async function send(file) {
  problem = ""; found = null; stopSending = false; sending = "0%"; draw();
  try {
    let at = (await api("/restore/upload", "POST", { name: file.name, size: file.size })).received;
    while (at < file.size && !stopSending) {
      sending = `${((at / file.size) * 100).toFixed(1)}% of ${size(file.size)}`; progress();
      try { at = (await api(`/restore/chunk?offset=${at}`, "POST", file.slice(at, at + PIECE))).received; }
      catch (err) {
        if (!(/** @type {any} */ (err).offline)) throw err;
        sending += " · connection lost, trying again"; progress();
        await pause(3000);
      }
    }
    if (!stopSending) found = await api("/restore");
    S = await api("/backup");
  } catch (err) { problem = /** @type {Error} */ (err).message; }
  sending = ""; draw();
}

function progress() {
  const line = root.querySelector("[data-progress]"), bar = root.querySelector("progress"), job = S.job;
  if (sending && line) { line.textContent = `Sending ${sending}`; if (bar) bar.value = parseFloat(sending) || 0; return; }
  const pct = job.total ? Math.min(100, (job.done / job.total) * 100) : 0;
  if (line) line.textContent = `${job.step} · ${pct.toFixed(0)}%`;
  if (bar) bar.value = pct;
}

function draw() {
  const kids = [h("h2", {}, "Your data")], job = S.job;
  if (S.hold) kids.push(holdBox());
  kids.push(h("p", { class: "hint" }, "Everything this desk has stored, as one zip file on your computer: option prices, stock candles, index flow, trades, algos, strategies, journals and settings. Keep it as a copy, or use it to move the desk to another server."));
  if (job.running || sending) {
    kids.push(h("p", { "data-progress": true, role: "status" }), h("progress", { max: 100, value: 0, class: "data-bar" }),
      h("div", { class: "row" }, h("button", { type: "button", onclick: () => { if (sending) stopSending = true; else { wanted = false; act(() => api("/backup/cancel", "POST")); } } }, sending ? "Pause" : "Cancel")),
      h("p", { class: "hint" }, sending ? "Keep this page open. If it stops, choose the same file again and it carries on." : "The desk keeps working meanwhile. You can leave this page and come back."));
    root.replaceChildren(...kids); progress(); return;
  }
  if (S.file) kids.push(ready());
  const withKeys = h("input", { type: "checkbox", id: "data-keys" }), pass = h("input", { type: "password", autocomplete: "off", "aria-label": "Password for the keys",
    placeholder: S.hosted ? "Your desk sign-in password" : "Choose a password (10 characters or more)" });
  const passRow = h("div", { hidden: true }, pass, h("p", { class: "hint" }, S.hosted ? "The keys are locked with this password. You need the same one to restore them, even if you change it later." : "You need the same password to restore the keys. It cannot be recovered."));
  withKeys.addEventListener("change", () => { passRow.hidden = !(/** @type {HTMLInputElement} */ (withKeys).checked); });
  kids.push(
    h("div", { class: "row" }, h("button", { type: "button", class: S.file ? null : "primary", id: "data-download", onclick: () => {
      const keys = /** @type {HTMLInputElement} */ (withKeys).checked, word = /** @type {HTMLInputElement} */ (pass).value;
      if (keys && !word) { problem = "Enter the password for the keys."; draw(); return; }
      wanted = true; act(() => api("/backup", "POST", { password: keys ? word : "" }));
    } }, S.file ? "Make a new file" : `Download all data${stored ? ` (${size(stored.bytes)} stored)` : ""}`)),
    h("label", { class: "check" }, withKeys, " Also include my broker and AI keys, locked with a password"), passRow);
  if (problem || job.error) kids.push(h("div", { class: "error", role: "alert" }, problem || job.error));
  if (stored) kids.push(h("details", {}, h("summary", {}, `What is stored: ${stored.files.toLocaleString("en-IN")} files, ${size(stored.bytes)}. Free space on the disk: ${size(stored.free)}`),
    h("div", { class: "scroll" }, h("table", {}, h("tbody", {}, stored.parts.map((/** @type {any} */ p) => h("tr", {}, h("td", {}, (/** @type {any} */ (names))[p.name] || p.name.replace(/^desk\//, "")), h("td", { class: "num" }, size(p.bytes))))))),
    stored.more_parts ? h("p", { class: "hint" }, `and ${stored.more_parts} smaller ones`) : null));
  kids.push(restoreBox());
  root.replaceChildren(...kids);
}

function ready() {
  const f = S.file, hours = Math.max(1, Math.round((f.expires - Date.now() / 1000) / 3600));
  return h("div", { class: "data-ready" }, h("p", {}, h("b", {}, f.name), ` · ${size(f.bytes)} · ${f.files.toLocaleString("en-IN")} files (${size(f.stored)} unpacked) · made ${f.made} IST${f.keys ? " · with keys" : ""}`),
    f.warnings.length ? h("div", { class: "warnbox" }, f.warnings.map((/** @type {string} */ w) => h("div", {}, w))) : null,
    h("div", { class: "row" }, h("button", { type: "button", class: "primary", onclick: save }, "Download"),
      h("button", { type: "button", onclick: () => act(() => api("/backup", "DELETE")) }, "Remove from the server")),
    h("p", { class: "hint" }, `If the download breaks, press Resume in the browser's downloads list. The file stays on the server for ${hours} more hour${hours > 1 ? "s" : ""}.`));
}

function restoreBox() {
  const picker = /** @type {HTMLInputElement} */ (h("input", { type: "file", accept: ".zip,application/zip", "aria-label": "Backup file" }));
  picker.addEventListener("change", () => { if (picker.files && picker.files[0]) send(picker.files[0]); });
  const box = h("details", { open: Boolean(found || S.upload) }, h("summary", {}, "Restore from a backup file (on a new server)"),
    h("p", { class: "hint" }, "Replaces everything on this desk with the file. The restored desk stays on hold and does not trade until you start it."));
  if (!found) {
    if (S.upload) box.append(h("p", {}, `${S.upload.name}: ${size(S.upload.received)} of ${size(S.upload.size)} received. Choose the same file again to carry on.`));
    box.append(picker);
    return box;
  }
  const sure = /** @type {HTMLInputElement} */ (h("input", { type: "checkbox" })), pass = /** @type {HTMLInputElement} */ (h("input", { type: "password", autocomplete: "off", placeholder: "Password for the keys", "aria-label": "Password for the keys" }));
  const go = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "primary", disabled: true, onclick: () => act(() => api("/restore", "POST", { confirm: true, password: pass.value })) }, "Restore"));
  sure.addEventListener("change", () => { go.disabled = !sure.checked; });
  box.append(h("p", {}, h("b", {}, `${found.app} backup made ${found.made} IST`), ` · ${found.files.toLocaleString("en-IN")} files, ${size(found.bytes)}`),
    found.warnings.length ? h("div", { class: "warnbox" }, found.warnings.map((/** @type {string} */ w) => h("div", {}, w))) : "",
    found.keys ? h("div", {}, pass, h("p", { class: "hint" }, "The password given when the file was made. Leave it empty to restore without the keys.")) : h("p", { class: "hint" }, "This file has no broker or AI keys. Enter them in Settings after the restore."),
    h("label", { class: "check" }, sure, " Replace everything on this desk"),
    h("div", { class: "row" }, go, h("button", { type: "button", onclick: () => { found = null; act(() => api("/restore", "DELETE")); } }, "Remove this file")));
  return box;
}

function holdBox() {
  const off = /** @type {HTMLInputElement} */ (h("input", { type: "checkbox" }));
  const go = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "primary", disabled: true, onclick: async () => {
    try { await api("/restore/start", "POST", { old_desk_off: true }); window.location.reload(); } catch (err) { problem = /** @type {Error} */ (err).message; draw(); }
  } }, "Start this desk"));
  off.addEventListener("change", () => { go.disabled = !off.checked; });
  return h("div", { class: "warnbox" }, h("b", {}, `On hold: restored from the backup made ${S.hold.made} IST.`),
    h("p", {}, "Nothing trades and no broker connects yet. If the old desk were still running, every live algo would send its orders twice."),
    S.live.length ? h("p", {}, `Starts trading live again: ${S.live.join(", ")}.`) : null,
    S.hold.keys ? null : h("p", {}, "The file had no keys: enter your broker, Telegram and AI keys in Settings."),
    S.hold.warnings.length ? h("p", {}, `Damaged in the backup: ${S.hold.warnings.join("; ")}`) : null,
    h("label", { class: "check" }, off, " The old desk is switched off"), h("div", { class: "row" }, go));
}

/** @param {HTMLElement} el */
export async function mount(el) {
  root = el;
  try { S = await api("/backup?sizes=true"); stored = S.stored; } catch (err) { root.replaceChildren(h("h2", {}, "Your data"), h("div", { class: "error" }, /** @type {Error} */ (err).message)); return; }
  if (S.upload && S.upload.received === S.upload.size) { try { found = await api("/restore"); } catch (err) { problem = /** @type {Error} */ (err).message; } }
  draw(); poll();
}
