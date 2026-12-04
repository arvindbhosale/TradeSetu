// @ts-check
// Paper trading under the chart, one book per market: crypto (a virtual USDT balance) and currencies (a virtual
// rupee balance). Positions bought or sold short, waiting orders, stoploss and target sets, and history. Orders
// are placed from the chart's trade ticket (trade.js). Practice only: nothing here reaches an exchange or a broker.

const POLL_MS = 5000;

/** @param {string} tag @param {Record<string, any>} [attrs] @param {...any} kids */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v; else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}

/** @param {number|null|undefined} v @param {number} [dp] */
const usd = (v, dp = 2) => (v == null ? "–" : v.toLocaleString("en-US", { minimumFractionDigits: Math.min(dp, 2), maximumFractionDigits: dp }));
/** @param {number} v */
const qty = (v) => v.toLocaleString("en-US", { maximumFractionDigits: 8 });
/** @param {number} t */
const when = (t) => new Date(t * 1000).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });

const ACTION = { buy: "Bought", sell: "Sold", short: "Sold short", cover: "Bought back" };

/** A paper book's market: its API path, its account currency and what it trades. @param {string} market */
export function paperMarket(market) {
  if (market === "delta") return { path: "/dpaper", account: "INR", title: "Delta paper trading", what: "Contract", start: 100000, step: 1000, name: (/** @type {string} */ s) => s };
  return market === "forex"
    ? { path: "/fxpaper", account: "INR", title: "Currency paper trading", what: "Currency", start: 1000000, step: 10000, name: (/** @type {string} */ s) => s }
    : { path: "/cpaper", account: "USDT", title: "Crypto paper trading", what: "Coin", start: 10000, step: 100, name: (/** @type {string} */ s) => s.replace(/USDT$/, "") };
}

/**
 * @param {HTMLElement} root
 * @param {{ api: (path: string, opts?: any) => Promise<any>, onBook: (book: any) => void, market?: () => string }} deps
 */
export function mountPaper(root, { api, onBook, market = () => "crypto" }) {
  const st = { tab: "positions", book: /** @type {any} */ (null), timer: /** @type {any} */ (null), armed: false, market: "" };
  const m = () => paperMarket(market());
  const balanceIn = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "100", step: "100", value: "10000", "aria-label": "Starting balance" }));
  const titleEl = h("strong", { text: "Paper trading" });
  const balanceLabel = h("span", { text: "Starting balance (USDT)" });
  const msg = h("div", { class: "cd-paper-msg", role: "status", hidden: true });
  const summary = h("div", { class: "cd-paper-summary" });
  const tabs = h("div", { class: "seg", role: "group", "aria-label": "Paper book" });
  const body = h("div", { class: "cd-paper-body" });
  const resetBtn = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "cd-reset", onclick: () => reset() }));

  root.replaceChildren(
    h("div", { class: "cd-paper-headline" }, titleEl,
      h("span", { class: "pill", text: "Practice money · no real orders" })),
    summary, msg, tabs, body,
    h("details", { class: "cd-adv" }, h("summary", { text: "Advanced: fees, reset" }),
      h("p", { class: "hint", id: "cd-paper-rules" }),
      h("div", { class: "cd-reset-row" }, h("label", {}, balanceLabel, balanceIn), resetBtn)));

  function seg(host, options, current, pick) {
    host.replaceChildren(...Object.entries(options).map(([k, label]) => h("button", { type: "button", "aria-pressed": String(k === current), text: label, onclick: () => pick(k) })));
  }

  function renderTicket() {
    resetBtn.textContent = st.armed ? `Press again to delete all ${m().what.toLowerCase()} paper data` : "Reset paper account";
    resetBtn.classList.toggle("danger", st.armed);
  }

  function show(text, bad) { msg.textContent = text; msg.className = "cd-paper-msg " + (bad ? "error" : "ok"); msg.hidden = !text; }

  async function removeGuard(id) {
    try { update(await api(`${m().path}/bracket/${id}`, { method: "DELETE" })); show("Stoploss and target removed.", false); }
    catch (err) { show(err.message, true); }
  }

  async function cancel(id) {
    try { update(await api(`${m().path}/order/${id}`, { method: "DELETE" })); show("Order cancelled.", false); }
    catch (err) { show(err.message, true); }
  }

  async function reset() {
    if (!st.armed) { st.armed = true; renderTicket(); setTimeout(() => { st.armed = false; renderTicket(); }, 5000); return; }
    st.armed = false;
    try { update(await api(`${m().path}/reset`, { method: "POST", body: { balance: Number(balanceIn.value) } })); show(`${m().title.replace(" trading", "")} account reset. All its orders, positions and history were deleted.`, false); }
    catch (err) { show(err.message, true); }
    renderTicket();
  }

  function update(book) {
    st.book = book; onBook(book); render();
  }

  function render() {
    const b = st.book, mk = m();
    if (!b) return;
    const cur = b.account || mk.account, inr = cur === "INR";
    const money = (/** @type {number|null|undefined} */ v, dp = 2) => (v == null ? "–" : inr ? `₹${v.toLocaleString("en-IN", { minimumFractionDigits: Math.min(dp, 2), maximumFractionDigits: dp })}` : `${usd(v, dp)} ${cur}`);
    const signedMoney = (/** @type {number|null|undefined} */ v) => (v == null ? "–" : `${v >= 0 ? "+" : "−"}${money(Math.abs(v))}`);
    const px = (/** @type {number} */ v) => v.toLocaleString("en-US", { maximumFractionDigits: v >= 100 ? 3 : v >= 1 ? 5 : 8 });
    const missing = b.missing_prices.length ? `No live price for ${b.missing_prices.join(", ")}, so totals are not shown.` : "";
    titleEl.textContent = mk.title;
    balanceLabel.textContent = `Starting balance (${cur})`;
    summary.replaceChildren(h("div", { class: "cd-tiles" },
      tile("Account value", money(b.equity)),
      tile("Profit / loss", b.pnl == null ? "–" : `${signedMoney(b.pnl)} (${b.pnl_pct >= 0 ? "+" : ""}${b.pnl_pct.toFixed(2)}%)`, b.pnl == null ? "" : b.pnl >= 0 ? "up" : "down"),
      tile("Cash free", money(b.free_cash)),
      b.margin_pct < 100 ? tile("Margin held", money(b.margin_used)) : null,
      tile("Fees paid", money(b.fees)),
      missing || b.check_error ? h("p", { class: "error cd-paper-warn", text: [missing, b.check_error && `Waiting orders could not be checked: ${b.check_error}`].filter(Boolean).join(" ") }) : null));
    const guards = b.brackets || [];
    seg(tabs, { positions: `Positions (${b.positions.length})`, orders: `Waiting orders (${b.orders.length + guards.length})`, history: `History (${b.trade_count})` }, st.tab, (k) => { st.tab = k; render(); });
    const rules = root.querySelector("#cd-paper-rules");
    if (rules) rules.textContent = `Each fill pays a ${b.fee_pct}% fee. The smallest order is ${money(b.min_order, 0)}. `
      + (b.margin_pct >= 100 ? "A buy costs its full value. A short sale sets aside as much as it is worth and is bought back if the price doubles (a margin call). "
        : `A position holds ${b.margin_pct}% of its value as margin, so it can be worth up to ${Math.round(100 / b.margin_pct)} times the margin. If a position's loss reaches its margin it is closed (a margin call). Profit and loss in another currency are turned into rupees at the live rate. `)
      + `Waiting limit orders, stoploss and target are checked against the last price every ${b.check_seconds} seconds on the server, so they work even with this page closed. History keeps the last ${b.max_trades.toLocaleString("en-US")} fills. Reset deletes all orders, positions and history of this paper account.`;
    if (st.tab === "positions") {
      body.replaceChildren(b.positions.length ? table([mk.what, "Side", "Quantity", "Average price", "Last", "Value", "Profit / loss"],
        b.positions.map((p) => [mk.name(p.symbol), h("span", { class: p.side === "short" ? "down" : "up", text: p.side === "short" ? "Short" : "Bought" }), qty(p.quantity), px(p.avg),
          p.last == null ? h("span", { class: "cd-watch-err", title: p.error || "", text: "No price" }) : px(p.last),
          p.value == null ? "–" : money(p.value), p.unrealized == null ? "–" : h("span", { class: p.unrealized >= 0 ? "up" : "down", text: `${signedMoney(p.unrealized)} (${p.unrealized_pct.toFixed(2)}%)` })]))
        : h("p", { class: "hint", text: `No positions. Buy or short sell ${market() === "forex" ? "a currency pair" : "a coin"} with the trade ticket above to start.` }));
    } else if (st.tab === "orders") {
      const level = (v) => (v == null ? "–" : px(v));
      body.replaceChildren(b.orders.length || guards.length ? table(["Placed", "Order", "Limit price", "Stoploss", "Target", ""], [
        ...b.orders.map((o) => [when(o.created), `${o.side === "BUY" ? "Buy" : o.short ? "Short sell" : "Sell"} ${qty(o.quantity)} ${mk.name(o.symbol)}`, px(o.price),
          level(o.stop), level(o.target), h("button", { type: "button", class: "cd-cancel", text: "Cancel", onclick: () => cancel(o.id) })]),
        ...guards.map((g) => [when(g.created), `${g.side === "short" ? "Buy back" : "Sell"} ${qty(g.quantity)} ${mk.name(g.symbol)} at the stoploss or target`, "–",
          level(g.stop), level(g.target), h("button", { type: "button", class: "cd-cancel", text: "Remove", onclick: () => removeGuard(g.id) })])])
        : h("p", { class: "hint", text: "No waiting orders." }));
    } else {
      body.replaceChildren(b.trades.length ? table(["Time", "Trade", "Price", "Fee", "Realised profit"],
        b.trades.map((t) => [when(t.time), `${ACTION[t.action] || (t.side === "BUY" ? "Bought" : "Sold")} ${qty(t.quantity)} ${mk.name(t.symbol)} (${t.kind})`, px(t.price), money(t.fee, 4),
          t.realized == null ? "–" : h("span", { class: t.realized >= 0 ? "up" : "down", text: signedMoney(t.realized) })]))
        : h("p", { class: "hint", text: "No trades yet." }));
    }
  }

  function tile(label, value, cls = "") { return h("div", { class: "cd-tile" }, h("span", { class: "hint", text: label }), h("strong", { class: cls, text: value })); }
  function table(head, rows) {
    return h("div", { class: "cd-table-wrap" }, h("table", { class: "cd-table" },
      h("thead", {}, h("tr", {}, head.map((x) => h("th", { text: x })))),
      h("tbody", {}, rows.map((r) => h("tr", {}, r.map((c) => h("td", {}, c)))))));
  }

  async function refresh() {
    const want = market();
    try { const book = await api(m().path); if (market() === want) update(book); }
    catch (err) { summary.replaceChildren(h("p", { class: "error", text: `Paper account not loaded: ${err.message}` })); }
  }

  renderTicket();
  return {
    show() {
      root.hidden = false;
      if (st.market !== market()) {        // the other market's book: show this one's
        st.market = market(); st.book = null; st.tab = "positions"; show("", false);
        summary.replaceChildren(); body.replaceChildren(); tabs.replaceChildren();
        balanceIn.value = String(m().start); balanceIn.step = String(m().step); balanceIn.min = String(m().step);
        if (st.timer) refresh();
      }
      renderTicket(); if (!st.timer) { refresh(); st.timer = setInterval(refresh, POLL_MS); }
    },
    hide() { root.hidden = true; if (st.timer) { clearInterval(st.timer); st.timer = null; } },
    symbolChanged() { show("", false); },
    /** A book the trade ticket got back from an order: shown now rather than at the next poll. */
    setBook(book) { st.book = book; onBook(book); render(); },
  };
}
