"use strict";
// Strategy optimizer (Backtest > Strategy optimizer): the setup page, the running page and the result page.
// desk/stratopt.py does the testing. app.js calls window.deskOptimizer with its helpers.
window.deskOptimizer = (tools) => {
  const { $, $$, h, api, state, inr, rupees, busy, download, strategyGroups, reloadStrategies, refreshAlgos, refreshFnoAlgos, openAlgos, algoName } = tools;
  const root = $("#bt-optimizer"), SAVED = "desk-optimizer-job";
  const DAY = 86400000, RUNNING = ["queued", "running"];
  let options = null, setup = null, job = null, timer = null, asked = 0, editing = false, made = false;
  const ranges = {};                                       // what the user typed, kept by setting while the strategy stays
  let rows = [];                                           // the setting rows on screen: {key, on(), values()}

  const num = (value, fallback = 0) => (value === "" || value == null || !Number.isFinite(Number(value)) ? fallback : Number(value));
  const signed = (v, dp = 1) => (v == null ? "–" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(dp)}%`);
  const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
  const count = (n, one, many = one + "s") => `${inr.format(n)} ${n === 1 ? one : many}`;
  const date = (iso) => new Date(iso + "T00:00:00Z").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  const minutesOf = (interval) => ({ "1h": 60, "1d": 375 }[interval] || parseInt(interval, 10));
  const label = (interval) => (state.app.intervals[interval] || interval).toLowerCase();

  /** From, To and Step as the values they give. @returns {number[]} */
  function spread([from, to, step], whole) {
    if (!(to >= from) || (to > from && !(step > 0))) return [];
    const n = to === from ? 1 : Math.floor((to - from) / step + 1e-9) + 1;
    if (n > 1000) return new Array(n).fill(0);
    return [...new Set(Array.from({ length: n }, (_, i) => (whole ? Math.round(from + i * step) : +(from + i * step).toFixed(4))))];
  }
  const shown = (list, unit = (v) => v) => (list.length <= 6 ? list.map(unit).join(", ") : `${list.slice(0, 3).map(unit).join(", ")} … ${unit(list[list.length - 1])}`);

  // -- setup ------------------------------------------------------------------------------------------------------

  const field = (text, input, attrs = {}) => h("label", attrs, text, input);
  const select = (name, items, value) => { const el = h("select", { name }, items.map(([v, t]) => h("option", { value: v, text: t }))); if (value != null) el.value = value; return el; };

  function buildSetup() {
    const s = state.app.settings, from = new Date(state.app.today); from.setFullYear(from.getFullYear() - 3);
    const strategy = h("select", { name: "strategy", required: true });
    const form = h("form", { id: "form-optimizer", class: "opz-layout", autocomplete: "off" },
      h("div", { class: "opz-main" },
        h("section", { class: "panel opz-card" }, h("h2", {}, h("span", { class: "opz-step", text: "1" }), "Strategy to improve"),
          h("div", { class: "row" }, field("Strategy", strategy, { class: "opz-wide" }),
            field("Test on", select("kind", [["stock", "A stock"], ["futures", "An index future"]])),
            field("Stock", h("input", { name: "symbol", placeholder: "RELIANCE", autocomplete: "off" }), { "data-for": "stock" }),
            field("Index", select("underlying", options.underlyings.map((u) => [u, u])), { "data-for": "futures" }),
            field("Trades", select("direction", [["long", "Buy only"], ["both", "Buy and Sell short"]]), { "data-for": "futures" })),
          h("div", { class: "row" },
            field("Candle size now", select("interval", Object.entries(state.app.intervals).reverse(), "5m")),
            field("Trade type", select("trade_type", [["intraday", "Intraday: buy and sell the same day"], ["positional", "Positional: hold for days"]])),
            field("From", h("input", { name: "start", type: "date", required: true, value: from.toISOString().slice(0, 10) })),
            field("To", h("input", { name: "end", type: "date", required: true, value: state.app.today })),
            field("Capital (₹)", h("input", { name: "capital", type: "number", min: 10000, step: 1000, required: true, value: s.paper_capital })),
            field("Lots", h("input", { name: "lots", type: "number", min: 1, max: 50, step: 1, value: 1 }), { "data-for": "futures" })),
          h("div", { class: "row", id: "opz-own-exits" },
            field("Stoploss now, %", h("input", { name: "stop", type: "number", min: 0, max: 50, step: 0.05, value: 0.5 })),
            field("Target now", select("target_kind", [["none", "None"], ["rr", "Risk:reward"], ["pct", "% from the buy price"]], "rr")),
            field("", h("input", { name: "target", type: "number", min: 0, max: 50, step: 0.05, value: 2 }), { id: "opz-target-now" })),
          h("p", { class: "opz-words", id: "opz-words" }),
          h("p", { class: "hint", text: "The strategy's rules always stay. The optimizer only changes their numbers and adds filters." }),
          h("p", { class: "hint warn", id: "opz-note", hidden: true })),
        h("section", { class: "panel opz-card" }, h("div", { class: "opz-head" }, h("h2", {}, h("span", { class: "opz-step", text: "2" }), "Settings to change"),
          h("button", { type: "button", id: "opz-edit", text: "Edit the ranges", onclick: () => { editing = !editing; drawEditing(); } })),
          h("div", { id: "opz-settings", class: "opz-settings" })),
        h("section", { class: "panel opz-card" }, h("h2", {}, h("span", { class: "opz-step", text: "3" }), "Filters to try adding"),
          h("p", { class: "hint", text: "A filter is one more condition before a trade is taken. Each is tried with and without." }),
          h("div", { id: "opz-filters", class: "opz-chips" }),
          field("Add at most", select("max_filters", [[0, "None"], [1, "1 filter"], [2, "2 filters"]], 2), { class: "opz-narrow" }))),
      h("aside", { class: "opz-side" }, h("section", { class: "panel opz-card" }, h("h2", { text: "What will run" }),
        h("div", { class: "opz-big", id: "opz-count", text: "–" }), h("p", { class: "hint", id: "opz-possible" }),
        h("div", { class: "seg opz-tests", role: "group", "aria-label": "How many variations to test" }, options.tests.map((n) => h("button", { type: "button", "data-n": n,
          "aria-pressed": String(n === 1000), text: inr.format(n), onclick: (e) => { $$(".opz-tests button", root).forEach((b) => b.setAttribute("aria-pressed", String(b === e.currentTarget))); estimate(); } }))),
        h("div", { class: "opz-split", "aria-hidden": "true" }, h("i", { style: `flex:${100 - options.locked_pct}`, text: "Choosing" }), h("b", { style: `flex:${options.locked_pct}`, text: "Locked" })),
        h("p", { class: "hint", id: "opz-split" }),
        h("label", { class: "check" }, h("input", { type: "checkbox", name: "others", checked: true }), h("span", { id: "opz-others" })),
        h("p", { class: "hint warn", id: "opz-opened", hidden: true }), h("p", { class: "hint warn", id: "opz-busy", hidden: true }),
        h("button", { type: "submit", class: "primary opz-go", text: "Start testing" }),
        h("div", { id: "opz-error", class: "error", hidden: true }),
        h("p", { class: "hint", text: "You can leave this page while it runs. It does not run in market hours while a live algo is on." }))));
    root.replaceChildren(h("div", { class: "opz-title" }, h("h2", { text: "Strategy optimizer" }), h("p", { class: "hint", text: "Tests up to 3,000 variations of one strategy and shows the few that still worked on months they had never seen." })),
      form, h("div", { id: "opz-running", hidden: true }), h("div", { id: "opz-result", hidden: true }));
    fillStrategies();
    strategy.value = options.examples[0].key;
    const fields = form.elements;
    const typeFits = () => { const day = fields.interval.value === "1d"; fields.trade_type.options[0].disabled = day; if (day) fields.trade_type.value = "positional"; };
    form.addEventListener("change", (event) => {
      if (event.target.closest("#opz-settings, #opz-filters, .opz-side") || event.target.name === "max_filters") return estimate();
      if (event.target === fields.interval) { typeFits(); delete ranges.intervals; }
      if (["interval", "trade_type"].includes(event.target.name)) { delete ranges.stops; delete ranges.targets; }
      if (event.target === strategy) Object.keys(ranges).forEach((k) => { if (k.startsWith("set:")) delete ranges[k]; });
      return load();
    });
    form.addEventListener("input", estimate);
    form.addEventListener("submit", start);
    load();
  }

  function fillStrategies() {
    const box = $("select[name=strategy]", root), now = box.value;
    box.replaceChildren(h("optgroup", { label: "Example" }, options.examples.map((x) => h("option", { value: x.key, text: x.name }))),
      ...strategyGroups((x) => (x.custom || !x.own_levels) && !x.overnight && !x.futures_only && x.key !== "buy_hold" && (x.custom || x.params.length)));
    if (now && [...box.options].some((o) => o.value === now)) box.value = now;
  }

  const form = () => $("#form-optimizer");
  function readBase() {
    const f = form().elements, futures = f.kind.value === "futures", kind = f.target_kind.value, target = num(f.target.value);
    return { strategy: f.strategy.value, kind: f.kind.value, symbol: f.symbol.value.trim(), underlying: f.underlying.value,
      direction: futures ? f.direction.value : "long", interval: f.interval.value, trade_type: f.trade_type.value, start: f.start.value, end: f.end.value,
      capital: num(f.capital.value), lots: num(f.lots.value, 1), now: { stop: num(f.stop.value), target: kind === "pct" ? target : 0, rr: kind === "rr" ? target : 0 } };
  }

  async function load() {
    const f = form().elements, futures = f.kind.value === "futures", mine = ++asked;
    $$("[data-for]", root).forEach((el) => { el.hidden = el.dataset.for !== f.kind.value; });
    $("#opz-target-now").hidden = f.target_kind.value === "none";
    $("#opz-target-now").firstChild.textContent = f.target_kind.value === "rr" ? "Reward for each 1 of risk" : "Target now, %";
    $("#opz-others").textContent = futures ? "Also check the 5 best on the other indices" : "Also check the 5 best on 5 other stocks";
    const body = readBase();
    try {
      const found = await api("/optimizer/setup", { method: "POST", body: { ...body, direction: "long" } });
      if (mine !== asked) return;
      const both = [...f.direction.options].find((o) => o.value === "both");
      both.disabled = !found.can_sell_short; if (both.disabled) f.direction.value = "long";
      setup = futures && f.direction.value === "both" ? await api("/optimizer/setup", { method: "POST", body: { ...body, direction: "both" } }) : found;
      if (mine !== asked) return;
      problem(null); draw();
    } catch (err) { if (mine === asked) { setup = null; problem(err); draw(); } }
  }

  function problem(err) { const box = $("#opz-error"); box.textContent = err ? err.message : ""; box.hidden = !err; }

  function draw() {
    const box = $("#opz-settings");
    rows = [];
    $("#opz-words").textContent = setup ? setup.words : "";
    $("#opz-own-exits").hidden = Boolean(setup && setup.plan);
    form().querySelector("button[type=submit]").disabled = !setup;
    if (!setup) { box.replaceChildren(h("p", { class: "hint", text: "Choose a strategy this can change." })); $("#opz-filters").replaceChildren(); estimate(); return; }
    const notes = [];
    if (setup.plan) notes.push("This strategy has its own stoploss and target in its plan. Tick Stoploss or Risk:reward to try others in their place.");
    if (setup.needs_volume && form().elements.kind.value === "futures") notes.push("This strategy uses VWAP or volume. An index has no volume, so it can be tested only while the candles of the future itself are available: on day candles, or for the current contract.");
    $("#opz-note").textContent = notes.join(" "); $("#opz-note").hidden = !notes.length;
    const day = form().elements.interval.value === "1d", hold = form().elements.trade_type.value === "positional";
    setup.settings.forEach((x, i) => rows.push(rangeRow(`set:${x.key}`, x.label, x.range, { on: i < 4, now: x.now, whole: x.whole, min: x.min, max: x.max })));
    rows.push(chipRow("intervals", "Candle size", Object.entries(state.app.intervals).reverse().filter(([k]) => (k === "1d") === day), nearby(form().elements.interval.value), !day));
    rows.push(rangeRow("stops", "Stoploss", hold ? [2, 8, 2] : [0.4, 1, 0.2], { on: true, unit: (v) => `${v}%`, min: 0.05, max: 50 }));
    rows.push(rangeRow("rr", "Risk:reward", [1, 3, 0.5], { on: true, unit: (v) => `1:${v}`, min: 0.25, max: 20,
      about: "Target as a multiple of the stoploss. 1:2 with a 0.5% stoploss sells at +1%." }));
    rows.push(rangeRow("targets", "Target, fixed %", hold ? [4, 16, 4] : [0.8, 1.6, 0.4], { on: false, unit: (v) => `${v}%`, min: 0.05, max: 50 }));
    rows.push(tickRow("no_target", "No target", "Also try selling only on the strategy's own sell signal or the stoploss", true));
    if (setup.until) rows.push(timesRow("until", "No new trade from", ["11:00", "13:00", "15:00"].filter((t) => t <= setup.until), setup.until));
    box.replaceChildren(...rows.map((r) => r.el));
    $("#opz-filters").replaceChildren(...setup.filters.map((x) => h("label", { class: "opz-chip" + (x.why_not ? " off" : ""), title: x.why_not || x.about },
      h("input", { type: "checkbox", value: x.key, disabled: Boolean(x.why_not), checked: !x.why_not && !(ranges.filters_off || []).includes(x.key),
        onchange: () => { ranges.filters_off = $$("#opz-filters input:not(:checked):not(:disabled)", root).map((b) => b.value); } }), h("span", { text: x.name }))));
    const why = setup.filters.every((x) => x.why_not) ? setup.filters[0].why_not : "";
    if (why) $("#opz-filters").prepend(h("p", { class: "hint", text: why }));
    form().elements.max_filters.disabled = Boolean(why);
    const opened = setup.opened_before, warn = $("#opz-opened");
    warn.hidden = !opened.length;
    warn.textContent = opened.length ? `You have already opened about the same locked months ${opened.length === 1 ? "once" : `${opened.length} times`} on this ${form().elements.kind.value === "futures" ? "index" : "stock"} (last with ${opened[opened.length - 1].strategy}, ${date(opened[opened.length - 1].at.slice(0, 10))}). Each time makes a pass mean less. Use other dates, or trust only what also works on paper.` : "";
    $("#opz-busy").hidden = !setup.busy; $("#opz-busy").textContent = setup.busy;
    drawEditing(); estimate();
  }

  const nearby = (interval) => { const sizes = ["1m", "2m", "3m", "5m", "15m", "30m", "1h"], i = sizes.indexOf(interval); return i < 0 ? [interval] : interval === "5m" ? ["3m", "5m", "15m"] : sizes.slice(Math.max(0, i - 1), i + 2); };

  function row(key, name, on, about, body, values) {
    const kept = ranges[key] || {}, box = h("input", { type: "checkbox", checked: kept.on == null ? on : kept.on, "aria-label": `Change ${name}` });
    const text = h("span", { class: "opz-values" }), n = h("span", { class: "opz-n" });
    const el = h("div", { class: "opz-row" }, h("label", { class: "check" }, box, h("span", { text: name })), h("div", { class: "opz-mid" }, text, h("div", { class: "opz-edit" }, body), about ? h("small", { text: about }) : null), n);
    const r = { key, el, on: () => box.checked, values, sync() {
      const list = values(), bad = box.checked && !list.length;
      ranges[key] = { ...(ranges[key] || {}), on: box.checked };
      text.textContent = bad ? "Check From, To and Step" : r.words(list); n.textContent = box.checked ? count(list.length, "value") : "Not changed";
      el.classList.toggle("off", !box.checked); el.classList.toggle("bad", bad); } };
    return r;
  }
  function rangeRow(key, name, range, { on, unit = (v) => v, now = null, whole = false, min, max, about = "" }) {
    const kept = (ranges[key] && ranges[key].range) || range;
    const inputs = ["From", "To", "Step"].map((t, i) => h("input", { type: "number", "aria-label": `${name}, ${t}`, value: kept[i], step: whole ? 1 : "any", min: i < 2 ? min : 0, max: i < 2 ? max : null }));
    const read = () => inputs.map((x) => num(x.value, NaN));
    const r = row(key, now == null ? name : `${name} (now ${now})`.replace(/ \(now [\d.]+\) \(now/, " (now"), on, about, inputs.map((x, i) => h("label", {}, ["From", "To", "Step"][i], x)), () => spread(read(), whole));
    r.range = read; r.words = (list) => shown(list, unit);
    r.el.addEventListener("input", () => { ranges[key] = { ...(ranges[key] || {}), range: read() }; });
    return r;
  }
  function chipRow(key, name, items, chosen, on) {
    const kept = (ranges[key] && ranges[key].list) || chosen;
    const chips = items.map(([v, t]) => h("label", { class: "opz-chip" }, h("input", { type: "checkbox", value: v, checked: kept.includes(v) }), h("span", { text: t })));
    const read = () => chips.map((c) => c.firstChild).filter((b) => b.checked).map((b) => b.value);
    const r = row(key, name, on, "", h("div", { class: "opz-chips" }, chips), read);
    r.words = (list) => list.map((v) => (state.app.intervals[v] || v).replace(/ minutes?/, " min")).join(", ");
    r.el.addEventListener("change", () => { ranges[key] = { ...(ranges[key] || {}), list: read() }; });
    return r;
  }
  function timesRow(key, name, times, last) {
    const kept = (ranges[key] && ranges[key].text) || times.join(", ");
    const input = h("input", { type: "text", value: kept, "aria-label": `${name}, times`, placeholder: "11:00, 13:00" });
    const read = () => [...new Set(input.value.split(/[\s,]+/).filter((t) => /^\d{1,2}:\d{2}$/.test(t)).map((t) => t.padStart(5, "0")))].sort();
    const r = row(key, name, true, "", h("label", {}, `Times, up to ${last}`, input), read);
    r.words = (list) => list.join(", ");
    input.addEventListener("input", () => { ranges[key] = { ...(ranges[key] || {}), text: input.value }; });
    return r;
  }
  function tickRow(key, name, about, on) {
    const r = row(key, name, on, about, null, () => [1]);
    r.words = () => ""; r.el.classList.add("opz-tick");
    return r;
  }
  function drawEditing() { $("#opz-settings").classList.toggle("editing", editing); $("#opz-edit").textContent = editing ? "Done" : "Edit the ranges"; $("#opz-edit").setAttribute("aria-pressed", String(editing)); }

  const tests = () => num(($(".opz-tests button[aria-pressed=true]", root) || {}).dataset.n, 1000);
  const filtersOn = () => $$("#opz-filters input:checked", root).map((b) => b.value);

  function estimate() {
    rows.forEach((r) => r.sync());
    const on = (key) => { const r = rows.find((x) => x.key === key); return r && r.on() ? r.values().length : 0; };
    const exits = on("rr") + on("targets") + (on("no_target") ? 1 : 0);
    let possible = Math.max(1, exits);
    rows.forEach((r) => { if (!["rr", "targets", "no_target"].includes(r.key) && r.on()) possible *= Math.max(1, r.values().length); });
    const most = Math.min(num(form().elements.max_filters.value), setup ? Math.max(0, setup.room - (on("until") ? 1 : 0)) : 0), n = filtersOn().length;
    possible *= 1 + (most > 0 ? n : 0) + (most > 1 ? (n * (n - 1)) / 2 : 0);
    const run = Math.min(possible, tests()), f = form().elements;
    $("#opz-count").textContent = setup ? count(run, "variation") : "–";
    const sizes = (rows.find((r) => r.key === "intervals" && r.on()) || { values: () => [f.interval.value] }).values();
    const days = Math.max(0, (new Date(f.end.value) - new Date(f.start.value)) / DAY) * 0.68;
    const candles = days * (sizes.reduce((a, k) => a + 375 / minutesOf(k), 0) / Math.max(1, sizes.length)) * (1 - options.locked_pct / 100);
    const seconds = run * candles * options.speed / options.workers + 15;
    $("#opz-possible").textContent = !setup ? "" : `${possible > run ? `out of ${inr.format(possible)} possible` : "every possible one"}. About ${seconds < 90 ? "1 minute" : count(Math.round(seconds / 60), "minute")} on this computer, and the time it takes to load the candles.`;
    const from = new Date(f.start.value), to = new Date(f.end.value);
    if (from < to) {
      const cut = new Date(from.getTime() + (to - from) * (1 - options.locked_pct / 100)).toISOString().slice(0, 10);
      $("#opz-split").textContent = `Variations are chosen on ${date(f.start.value)} to about ${date(cut)}. The months after that stay locked until only the 5 best are left.`;
    }
  }

  async function start(event) {
    event.preventDefault();
    const button = $(".opz-go", root), body = { ...readBase(), tests: tests(), others: form().elements.others.checked, filters: filtersOn(), max_filters: num(form().elements.max_filters.value), settings: {} };
    for (const r of rows) {
      if (!r.on()) continue;
      if (!r.values().length) { editing = true; drawEditing(); return problem(new Error(`${$("label span", r.el).textContent}: check the values.`)); }
      if (r.key.startsWith("set:")) body.settings[r.key.slice(4)] = r.range();
      else if (r.range) body[r.key] = r.range();
      else body[r.key] = r.key === "no_target" ? true : r.values();
    }
    problem(null); busy(button, true, "Starting…");
    try {
      const found = await api("/optimizer", { method: "POST", body });
      follow(found.job.id);
    } catch (err) { problem(err); }
    busy(button, false);
    return undefined;
  }

  // -- running ----------------------------------------------------------------------------------------------------

  function page(name) { form().hidden = name !== "setup"; $("#opz-running").hidden = name !== "running"; $("#opz-result").hidden = name !== "result"; $(".opz-title", root).hidden = name === "result"; }

  function follow(id) {
    job = id; clearTimeout(timer);
    try { localStorage.setItem(SAVED, id); } catch (err) { /* private window: it is only not picked up after a reload */ }
    const parts = { big: h("div", { class: "opz-big" }), bar: h("progress", { max: 1, value: 0, "aria-label": "Variations tested" }), left: h("span", { class: "hint" }), now: h("p", { class: "opz-now" }),
      funnel: h("div", { class: "opz-funnel" }), log: h("pre", { class: "log" }), error: h("div", { class: "error", hidden: true }),
      stop: h("button", { type: "button", text: "Stop and show results so far", onclick: async (e) => { e.target.disabled = true; try { await api(`/jobs/${id}/stop`, { method: "POST" }); } catch (err) { parts.error.textContent = err.message; parts.error.hidden = false; e.target.disabled = false; } } }) };
    const title = h("h2", { text: "Testing" });
    $("#opz-running").replaceChildren(h("section", { class: "panel opz-card" }, h("div", { class: "opz-head" }, title, parts.stop), parts.big, parts.bar, parts.left, parts.now, parts.error),
      h("section", { class: "panel opz-card" }, h("h3", { text: "So far" }), parts.funnel, h("p", { class: "hint", text: "No winner is shown yet on purpose. The best one halfway is mostly the luckiest one." }),
        h("details", {}, h("summary", { text: "What it is doing" }), parts.log)));
    page("running");
    let lost = 0;
    const tick = async () => {
      if (job !== id) return;
      let found;
      try { found = await api("/jobs/" + id); lost = 0; } catch (err) {
        if (/no such job/.test(err.message)) { forget(); page("setup"); problem(new Error("The last run ended when the app restarted. Start it again.")); return; }
        lost += 1; if (lost > 3) { parts.error.textContent = `${err.message} Trying again.`; parts.error.hidden = false; }
        timer = setTimeout(tick, 4000); return;
      }
      if (lost === 0 && RUNNING.includes(found.status)) parts.error.hidden = true;
      const p = found.progress || { done: 0, total: 0 };
      title.textContent = found.title;
      parts.big.textContent = found.status === "queued" ? "Waiting for another scan to finish" : p.total ? `${inr.format(p.done)} of ${inr.format(p.total)}` : "Starting";
      parts.bar.max = p.total || 1; parts.bar.value = p.done;
      parts.left.textContent = found.stopping ? "Stopping. Checking the best ones first." : p.paused ? "Paused: the market is open and a live algo is running." : p.seconds_left == null ? "" : p.seconds_left < 60 ? "Less than a minute left" : `About ${count(Math.round(p.seconds_left / 60), "minute")} left`;
      parts.now.textContent = p.now ? `Now: ${p.now}` : "";
      if (p.enough != null) parts.funnel.replaceChildren(...bars([["Tested", p.done], [`${options.min_trades} or more trades`, p.enough], ["Made money after charges", p.profitable]]));
      parts.log.textContent = found.events.map((e) => e.message).join("\n");
      if (RUNNING.includes(found.status)) { timer = setTimeout(tick, 1500); return; }
      if (found.status === "done") { parts.bar.value = parts.bar.max; renderResult(found.result); return; }
      parts.stop.hidden = true; parts.error.textContent = found.error || "The run failed."; parts.error.hidden = false; parts.big.textContent = "Nothing was tested"; parts.now.textContent = "";
      parts.error.after(h("button", { type: "button", text: "Change setup", onclick: () => { forget(); page("setup"); load(); } }));
    };
    tick();
  }
  function forget() { job = null; clearTimeout(timer); try { localStorage.removeItem(SAVED); } catch (err) { /* nothing was kept */ } }

  const bars = (list) => list.map(([text, n]) => h("div", { class: "opz-bar" }, h("span", { text }), h("b", { text: inr.format(n) }), h("i", { style: `width:${Math.max(n ? 1.5 : 0, (n / Math.max(1, list[0][1])) * 100)}%` })));

  // -- result -----------------------------------------------------------------------------------------------------

  const card = (title, ...children) => h("section", { class: "panel opz-card" }, title ? h("h3", { text: title }) : null, ...children);
  const pill = (good, text) => h("span", { class: "pill " + (good ? "good" : "bad"), text });

  function renderResult(r) {
    const box = $("#opz-result"), won = r.passed > 0, f = r.funnel;
    const where = r.instrument.replace(/\.(NS|BO)$/, "") + (r.kind === "futures" ? " future" : "");
    const get = h("button", { type: "button", text: "Download in Excel", onclick: async () => { busy(get, true, "Preparing…"); try { await download(r.workbook.replace(/^\/api/, ""), "strategy-optimizer.xlsx"); } catch (err) { oops.textContent = err.message; oops.hidden = false; } busy(get, false); } });
    const oops = h("div", { class: "error", hidden: true });
    const head = h("div", { class: "opz-head" }, h("div", {}, h("h2", { text: won ? `${r.passed} of ${count(f.tested, "variation")} held up` : "Nothing held up" }),
      h("p", { class: "hint", text: `${r.strategy} on ${where}, ${r.trade_type}, ${date(r.period.from)} to ${date(r.period.to)}${r.stopped_early ? ". Stopped early" : ""}` })),
      h("div", { class: "opz-actions" }, h("button", { type: "button", text: "Change setup", onclick: () => { forget(); page("setup"); load(); } }), get));
    const parts = [head, oops];
    const before = r.opened_before.length;
    if (before) parts.push(h("p", { class: "hint warn", text: `About the same locked months were already opened ${before === 1 ? "once" : `${before} times`} on this ${r.kind === "futures" ? "index" : "stock"}, so they are no longer fully unseen. Trust a pass less than the first time.` }));
    if (won && r.luck && r.luck.score_pct >= 50) parts.push(h("p", { class: "hint warn", text: `Be careful: ${Math.round(r.luck.score_pct)}% chance that the best pick is luck. Picking the top variation of this strategy has not worked well on months it had not seen.` }));
    if (!won) {
      parts.push(card(null, h("p", { class: "opz-lead", text: f.opened ? `The best ${f.opened} looked good on the months they were chosen on, and failed on the locked ones. Using one of them would have lost money, taken a much deeper fall, or proved nothing.` : "No variation was good enough to open the locked months, so they are still unseen for your next idea. This saves you from trading a strategy that only looked good." }),
        h("h3", { text: "Why" }), h("ul", {}, r.nothing.reasons.map((t) => h("li", { text: t }))), r.nothing.ideas.length ? h("h3", { text: "What you could try" }) : null, h("ul", {}, r.nothing.ideas.map((t) => h("li", { text: t })))));
    }
    if (r.finals.length) parts.push(finalsCard(r));
    const two = h("div", { class: "opz-two" });
    two.append(card(won ? `How ${inr.format(f.tested)} became ${inr.format(f.passed)}` : "Where they stopped", h("div", { class: "opz-funnel" }, bars([["Tested", f.tested], [`${r.min_trades} or more trades`, f.enough], ["Made money after charges", f.profitable],
      ["Similar settings also made money", f.steady], ["Opened the locked months", f.opened], ["Passed", f.passed]])), h("p", { class: "hint", text: `Similar settings are checked for the best ones only.${r.map ? " The count includes a few extra tests for the map of neighbours." : ""}` })));
    if (r.histogram) two.append(histogramCard(r));
    if (r.effects.length) two.append(effectsCard(r));
    if (r.map) two.append(mapCard(r));
    parts.push(two, h("p", { class: "hint", text: `After brokerage, taxes, exchange charges and slippage of ${r.slippage} on every trade. Capital ${rupees(r.capital)}${r.lots ? `, ${count(r.lots, "lot")}` : ""}. A variation that passed here can still lose: run it on paper first.` }));
    box.replaceChildren(...parts);
    page("result");
    box.scrollIntoView({ block: "start" });
  }

  function finalsCard(r) {
    const other = r.finals.some((f) => f.others.length), o = r.original;
    const cells = (x) => [h("td", { class: "num " + tone(x.chosen.ret), "data-label": "Choosing part", text: signed(x.chosen.ret) }),
      h("td", { class: "num " + (x.locked ? tone(x.locked.ret) : ""), "data-label": "Locked part" }, h("b", { text: x.locked ? signed(x.locked.ret) : "–" })),
      h("td", { class: "num", "data-label": "Trades (locked)", text: x.locked ? inr.format(x.locked.trades) : "–" }),
      h("td", { class: "num", "data-label": "Deepest fall (locked)", text: x.locked ? signed(x.locked.fall) : "–" })];
    const line = (f) => h("tr", {}, h("td", { class: "opz-name" }, h("b", { text: f.name }), h("small", { text: f.text.join(" · ") })), ...cells(f),
      other ? h("td", { class: "num", "data-label": r.kind === "futures" ? "Other indices" : "Other stocks", title: f.others.map((x) => `${x.name} ${signed(x.ret)}`).join(", "), text: f.others.length ? `${f.others.filter((x) => x.ret > 0).length} of ${f.others.length}` : "–" }) : null,
      h("td", { "data-label": "Result" }, pill(f.passed, f.passed ? "Passed" : "Failed"), h("small", { text: f.why }), f.passed ? h("button", { type: "button", class: "primary", text: canRun(r, f) ? "Create paper algo" : "Save as strategy", onclick: (e) => openMaker(r, f, e.currentTarget) }) : null));
    return card("The best variations", h("div", { class: "scroll opz-whole" }, h("table", { class: "opz-table" },
      h("thead", {}, h("tr", {}, ["Variation", "Choosing part", "Locked part", "Trades (locked)", "Deepest fall (locked)", ...(other ? [r.kind === "futures" ? "Other indices" : "Other stocks"] : []), "Result"].map((t, i) => h("th", { class: i && i < (other ? 6 : 5) ? "num" : null, text: t })))),
      h("tbody", {}, r.finals.map(line), o ? h("tr", { class: "opz-original" }, h("td", { class: "opz-name" }, h("b", { text: "Your strategy as it is" }), h("small", { text: o.text.join(" · ") })), ...cells(o), other ? h("td") : null, h("td")) : null))),
    h("p", { class: "hint", text: `Choosing part: ${date(r.period.from)} to before ${date(r.period.cut)}, where all variations were compared. Locked part: ${date(r.period.cut)} to ${date(r.period.to)}, opened once by these ${r.finals.length}. Judge them by the locked part${other ? `. ${r.kind === "futures" ? "Other indices" : "Other stocks"}: how many the same variation also made money on, over the whole period` : ""}.` }),
    h("div", { id: "opz-maker" }));
  }

  function histogramCard(r) {
    const g = r.histogram, top = Math.max(...g.counts), losing = Math.round((1 - r.funnel.profitable / Math.max(1, r.funnel.enough)) * 100);
    const at = (i) => g.from + i * g.step, n = (v) => `${v < 0 ? "−" : ""}${+Math.abs(v).toFixed(2)}%`;
    return card(losing > 50 ? "Most variations lose money" : losing ? `${losing}% of the variations lose money` : "Every variation made money",
      h("div", { class: "opz-hist", role: "img", "aria-label": `${losing}% of the variations with enough trades lost money on the choosing part` }, g.counts.map((c, i) => h("i", { class: at(i) >= -1e-9 ? "up" : "down", style: `height:${c ? Math.max(2, (c / top) * 100) : 0}%`, title: `${n(at(i))} to ${n(at(i + 1))}: ${count(c, "variation")}` }))),
      h("div", { class: "opz-axis" }, h("span", { text: n(g.from) }), h("span", { text: "Return on the choosing part" }), h("span", { text: n(at(g.counts.length)) })),
      r.luck ? h("p", { class: "opz-luck" }, h("b", { text: `${Math.round(r.luck.score_pct)}%` }), ` chance that the best pick is luck. ${r.luck.text.replace(/setting/g, "variation")}`) : h("p", { class: "hint", text: "Too few variations traded enough to work out the chance of luck." }));
  }

  function effectsCard(r) {
    const big = Math.max(...r.effects.map((e) => Math.abs(e.points)), 0.1);
    return card("What helped and what hurt", h("div", { class: "opz-effects" }, r.effects.map((e) => h("div", { class: "opz-effect" }, h("span", { text: e.label }),
      h("div", {}, h("i", { class: e.points >= 0 ? "up" : "down", style: `width:${(Math.abs(e.points) / big) * 50}%` })), h("b", { class: tone(e.points), text: `${e.points > 0 ? "+" : e.points < 0 ? "−" : ""}${Math.abs(e.points).toFixed(1)}` })))),
    h("p", { class: "hint", text: "Average change in return, in points of %, against the variations without it. From the evenly spread tests only." }));
  }

  function mapCard(r) {
    const m = r.map, big = Math.max(...m.cells.flat().filter((v) => v != null).map(Math.abs), 1);
    const shade = (v) => (v == null ? "var(--surface-2)" : `color-mix(in srgb, var(--${v >= 0 ? "good" : "bad"}) ${Math.round(12 + 50 * Math.min(1, Math.abs(v) / big))}%, var(--surface))`);
    return card("The best variation and its neighbours", h("div", { class: "scroll opz-whole" }, h("table", { class: "opz-map" }, h("thead", {}, h("tr", {}, h("th", {}, `${m.y.label} ↓`, h("br"), `${m.x.label} →`), m.x.values.map((v) => h("th", { text: v })))),
      h("tbody", {}, m.cells.map((line, y) => h("tr", {}, h("th", { text: m.y.values[y] }), line.map((v, x) => h("td", { class: y === m.at[0] && x === m.at[1] ? "here" : null, style: `background:${shade(v)}`, text: v == null ? "–" : signed(v) })))))),
    ), h("p", { class: "hint", text: "Return on the choosing part. The outlined square is the best variation. A good one sits among other green squares; a lone green one is usually luck." }));
  }

  // -- from a variation to an algo --------------------------------------------------------------------------------

  const canRun = (r, f) => r.kind === "stock" || f.build.interval === "1d";        // futures algos read day candles

  function openMaker(r, f, opener) {
    const b = f.build, stock = r.kind === "stock", run = canRun(r, f), plan = Boolean(b.spec && b.spec.plan), rules = Boolean(b.spec);
    const base = algoName(`${r.instrument.replace(/\.(NS|BO)$/, "")} ${r.strategy} ${f.name.slice(-1)}`);
    const name = h("input", { type: "text", maxlength: 40, required: true, value: base }), amount = h("input", { type: "number", min: 1000, step: 1000, value: Math.min(r.capital, 100000) }), loss = h("input", { type: "number", min: 0, step: 500, value: 0 });
    const say = h("p", { class: "hint" }), error = h("div", { class: "error", hidden: true }), go = h("button", { type: "submit", class: "primary", text: run ? "Create paper algo" : "Save as strategy" });
    const settings = state.app.settings;
    const box = h("form", { class: "opz-maker", onsubmit: async (event) => {
      event.preventDefault(); error.hidden = true; busy(go, true, "Creating…"); made = false;
      let saved = null;
      try {
        let strategy = b.key, params = b.params;
        if (rules) {
          saved = await api("/strategies", { method: "POST", body: { ...b.spec, name: name.value } }).catch((err) => { throw /already exists/.test(err.message) ? new Error("A strategy with this name already exists. Change the name.") : err; });
          strategy = saved.key; params = {}; await reloadStrategies();
        }
        const test = { sharpe: f.chosen.sharpe, calmar: null, cagr_pct: null, max_drawdown_pct: f.chosen.fall, trades: f.chosen.trades, capital: r.capital, size: stock ? r.capital : r.lots, start: r.period.from, end: r.period.cut, short: false };
        if (run && stock) {
          await api("/algos", { method: "POST", body: { name: name.value, symbol: r.instrument, strategy, strategy_params: params, interval: b.interval, trade_type: r.trade_type, max_hold_days: 0, budget: num(amount.value), mode: "paper", backtest: test,
            exits: plan ? null : { unit: "pct", stop_loss: b.stop, target: b.target } } });
          await refreshAlgos();
        } else if (run) {
          await api("/fno-algos", { method: "POST", body: { name: name.value, kind: "futures", underlying: r.instrument, expiry_kind: "monthly", schedule: "signal", direction: r.direction, strategy, strategy_params: params, lots: r.lots, max_loss: num(loss.value), target: 0,
            stop_pct: b.stop, target_pct: b.rr ? 0 : b.target, rr: b.rr, margin_pct: 12, mode: "paper", backtest: test } });
          await refreshFnoAlgos();
        }
        made = true;
        box.replaceChildren(h("p", {}, run ? `Created “${name.value}” on paper, stopped. Start it from the Algos page. ` : `Saved “${name.value}” as a strategy. `, run ? h("button", { type: "button", text: "Open Algos", onclick: () => openAlgos(stock ? "stocks" : "fno") }) : null));
      } catch (err) {
        if (saved && !made) { await api(`/strategies/${saved.id}`, { method: "DELETE" }).then(reloadStrategies).catch(() => {}); }      // no half-made algo is left behind
        error.textContent = err.message; error.hidden = false; busy(go, false);
      }
    } }, h("h3", { text: `${run ? "Create a paper algo from" : "Save"} ${f.name}` }),
    h("p", { class: "hint", text: f.text.join(" · ") }),
    h("div", { class: "row" }, field("Name", name, { class: "opz-wide" }), run && stock ? field("Budget (₹)", amount) : null, run && !stock ? field("Maximum loss (₹), 0 for none", loss) : null, go, h("button", { type: "button", text: "Cancel", onclick: () => { box.remove(); opener.focus(); } })),
    say, error);
    say.textContent = run ? (stock ? `It uses this variation's rules, candle size, stoploss and target. ${r.trade_type === "intraday" ? `It trades inside the trade window in Settings (${settings.trade_start} to ${settings.trade_end}, sells everything at ${settings.square_off}).` : "It is positional: delivery, held overnight."} It is created on paper and stopped.` : "It holds the near-month future while this variation says so, on day candles. It is created on paper and stopped.")
      : `Futures algos read day candles, so a ${label(b.interval)} variation cannot run as an algo yet. Saved, it appears in Backtest and on the Strategies page. Its stoploss (${b.stop || "none"}${b.stop ? "%" : ""}) and target (${b.target || "none"}${b.target ? "%" : ""}) are not part of it: enter them where you use it.`;
    $("#opz-maker").replaceChildren(box); name.focus(); box.scrollIntoView({ block: "nearest" });
  }

  // -- opened from app.js -----------------------------------------------------------------------------------------

  async function show() {
    if (options) { fillStrategies(); return; }
    root.replaceChildren(h("p", { class: "hint", text: "Loading…" }));
    try { options = await api("/optimizer/options"); } catch (err) { options = null; root.replaceChildren(h("div", { class: "error", text: err.message })); return; }
    buildSetup();
    let last = null;
    try { last = localStorage.getItem(SAVED); } catch (err) { /* nothing was kept */ }
    if (last) follow(last);
  }
  return { show };
};
