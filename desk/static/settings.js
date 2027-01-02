// @ts-check
// The Settings page: the section list, and Settings → Features, an On/Off switch for each part of the desk. What Off
// stops on the server is desk/features.py. The form fields themselves are filled and saved by app.js.

/** Where "Open" in the in-use message goes: the page, and the choice inside it. */
const PAGES = { foalgo: ["algos", '#algo-kind button[data-kind="fno"]'], stalgo: ["algos", '#algo-kind button[data-kind="stocks"]'],
  overnight: ["algos", '#algo-kind button[data-kind="overnight"]'], crypto: ["algos", '#algo-kind button[data-kind="crypto"]'],
  scalper: ["scalper"], scanner: ["scanner"], auto: ["automation"], charts: ["charts"], cur: ["charts"] };
const PRESETS = [["Everything", null], ["Options only", "options"], ["Shares only", "shares"]];

/** @type {any} */ let desk = null;       // what app.js hands over: api, h, $, $$, state, selectTab, refresh
/** @type {any} */ let view = null;       // the last /api/features
let section = "features", busy = false;
const narrow = () => window.matchMedia("(max-width: 860px)").matches;

/** @param {any} given */
export async function mount(given) {
  const first = !desk;
  desk = given;
  if (first) {
    const { $, $$ } = desk;
    $$("#set-root [data-go]").forEach((/** @type {any} */ b) => b.addEventListener("click", () => open(b.dataset.go, true)));
    $("#set-back").addEventListener("click", () => { $("#set-root").classList.remove("inside"); window.scrollTo(0, 0); $(`#set-root [data-go="${section}"]`).focus(); });
    $("#set-to-trade").addEventListener("click", () => desk.selectTab("trade"));
  }
  statuses();
  open(section, false);
  await loadFeatures();
}

/** Show one section. ``enter`` also leaves the phone's section list. @param {string} name @param {boolean} [enter] */
export function open(name, enter = true) {
  const { $, $$ } = desk, button = $(`#set-root [data-go="${name}"]`);
  section = name;
  $$("#set-root [data-go]").forEach((/** @type {any} */ b) => { if (b === button) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current"); });
  $$("#set-root .set-sec").forEach((/** @type {any} */ s) => { s.hidden = s.dataset.sec !== name; });
  $("#set-title").textContent = $("span", button).textContent;
  $("#set-sub").textContent = button.dataset.what;
  $("#settings-error").hidden = true; $("#settings-msg").textContent = "";
  if (enter) { $("#set-root").classList.add("inside"); window.scrollTo(0, 0); if (narrow()) $("#set-title").focus({ preventScroll: true }); }
}

/** One line under each section's name: how it stands now. */
export function statuses() {
  if (!desk) return;
  const { $, state } = desk, a = state.app, s = a.settings;
  const put = (/** @type {string} */ id, /** @type {string} */ text) => { $("#set-st-" + id).textContent = text; };
  const total = a.features.total, off = a.features.off.length + a.features.closing.length;
  put("features", `${total - off} of ${total} on`);
  const broker = a.brokers.find((/** @type {any} */ b) => b.name === s.broker);
  put("broker", `${broker ? broker.label.replace(/ \(.*/, "") : s.broker}: ${a.kite.connected ? "connected" : "not connected"}`);
  put("risk", s.kill_switch ? "New orders blocked" : s.live_enabled ? "Live orders allowed" : "Paper only");
  put("phone", !s.api_keys.TELEGRAM_BOT_TOKEN || !s.telegram_chat_id ? "Not linked" : s.alerts_enabled ? "Alerts on" : "Linked, alerts off");
  put("aiset", a.llm_problem ? "Not set up" : s.llm_provider);
  put("look", document.documentElement.dataset.theme === "dark" ? "Dark" : document.documentElement.dataset.theme === "light" ? "Light" : "As this device");
  put("safe", a.hosted ? `Signed in as ${a.user}` : "No sign-in on this computer");
  put("data", "Backup, restore, broker calls");
  const year = a.today.slice(0, 4), days = s.holidays.filter((/** @type {string} */ d) => d.startsWith(year)).length;
  put("hol", days ? `${days} added for ${year}` : "Read from NSE");
}

export async function loadFeatures() {
  const { $, api, h } = desk;
  try { view = await api("/features"); draw(); }
  catch (/** @type {any} */ err) { $("#features-root").replaceChildren(h("div", { class: "error", text: err.message })); }
}

/** @param {any} f */
const isOn = (f) => f.state === "on";

function draw() {
  const { h, $ } = desk, root = $("#features-root"), list = view.features;
  const focused = document.activeElement && /** @type {any} */ (document.activeElement).dataset.feature;
  const matches = (/** @type {string|null} */ kind) => list.every((/** @type {any} */ f) => isOn(f) === (kind ? f[kind] : true));
  const picks = h("div", { class: "panel set-card ft-picks" }, h("h3", { text: "What do you trade?" }),
    h("div", { class: "ft-presets", role: "group", "aria-label": "Quick picks" }, PRESETS.map(([name, kind]) => h("button", { type: "button", "aria-pressed": String(matches(kind)), text: name,
      onclick: () => change(Object.fromEntries(list.filter((/** @type {any} */ f) => isOn(f) !== (kind ? f[kind] : true)).map((/** @type {any} */ f) => [f.id, kind ? f[kind] : true]))) }))),
    h("p", { class: "hint", text: "Trade, P&L, stoplosses, the daily loss limit and the kill switch are always on. Nothing is deleted when you turn a feature off." }));
  const groups = view.groups.map((/** @type {string} */ title, /** @type {number} */ i) => {
    const mine = list.filter((/** @type {any} */ f) => f.group === i);
    return h("section", { class: "panel set-card" }, h("h3", {}, title, h("span", { class: "ft-count", text: `${mine.filter(isOn).length} of ${mine.length} on` })),
      mine.map((/** @type {any} */ f) => {
        const on = isOn(f), closing = f.state === "closing";
        return h("div", { class: "ft-row" + (on ? "" : " off") },
          h("div", { class: "ft-text" }, h("b", { id: `ft-${f.id}`, text: f.name }), h("span", { text: f.what }),
            on && f.background ? h("small", { text: f.background }) : null,
            closing ? h("small", { class: "ft-warn", text: "Closing down: takes no new trades, and turns off when what it holds is closed. Switch it on to keep using it." }) : null,
            !on && !closing && f.warning ? h("small", { class: "ft-warn", text: f.warning }) : null),
          h("input", { type: "checkbox", role: "switch", class: "sw", "data-feature": f.id, "aria-labelledby": `ft-${f.id}`, checked: on, onchange: (/** @type {any} */ e) => change({ [f.id]: e.target.checked }) }));
      }));
  });
  root.replaceChildren(picks, h("div", { class: "ft-groups" }, groups));
  if (focused) { const again = $(`[data-feature="${focused}"]`, root); if (again) again.focus(); }
}

/** @param {Record<string, boolean>} changes @param {boolean} [whenClosed] */
async function change(changes, whenClosed = false) {
  const { api, $, saved } = desk;
  if (busy || !Object.keys(changes).length) return draw();
  busy = true; $("#settings-error").hidden = true;
  try {
    view = await api("/features", { method: "PUT", body: { changes, when_closed: whenClosed } });
    await desk.refresh(); saved();
    if (view.blocked.length) inUse(view.blocked);
  } catch (/** @type {any} */ err) { $("#settings-error").textContent = err.message; $("#settings-error").hidden = false; }
  busy = false;
  statuses(); draw();
}

/** A feature that holds something is not cut off: say what it holds and let the user choose. @param {any[]} blocked */
function inUse(blocked) {
  const { h, $ } = desk, dialog = $("#feature-dialog"), one = blocked.length === 1, holds = blocked.some((b) => b.holds);
  const ids = Object.fromEntries(blocked.map((b) => [b.id, false])), page = one && PAGES[/** @type {keyof typeof PAGES} */ (blocked[0].id)];
  const close = () => dialog.close();
  dialog.replaceChildren(
    h("h2", { id: "ft-dlg-title", text: one ? `${blocked[0].name} is in use` : `${blocked.length} features are in use` }),
    ...blocked.map((b) => h("div", {}, one ? null : h("h3", { text: b.name }),
      h("ul", { class: "ft-uses" }, b.uses.slice(0, 8).map((/** @type {any} */ u) => h("li", {}, h("b", { text: u.name }), " ", h("span", { text: u.note }))),
        b.uses.length > 8 ? h("li", { text: `and ${b.uses.length - 8} more` }) : null))),
    h("p", { class: "hint", text: holds ? "It can close down instead: no new trades from now on, open positions keep their stoploss and target, and it turns off by itself when they are closed. Running algos with no position are stopped."
      : "Turning it off does what is listed above. Switching it back on later does not start anything again: you start it yourself." }),
    h("div", { class: "ft-actions" },
      h("button", { type: "button", class: "primary", text: holds ? "Turn off after these close" : "Turn off", onclick: () => { close(); change(ids, true); } }),
      page ? h("button", { type: "button", text: `Open ${blocked[0].name}`, onclick: () => { close(); desk.selectTab(page[0]); if (page[1]) $(page[1]).click(); } }) : null,
      h("button", { type: "button", text: one ? "Keep it on" : "Keep them on", onclick: close })));
  dialog.showModal();
}
