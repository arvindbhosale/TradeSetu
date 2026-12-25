"use strict";
// Option strategy builder: one setup page used by Backtest → Option strategy and by the F&O algo form, so both have
// the same settings. app.js calls window.deskStrategy with its helpers and keeps what is sent to the server; this file
// draws the leg cards, the rule cards and the page around the forms' own fields, and keeps saved setups.
window.deskStrategy = (tools) => {
  const { $, $$, h, inr, inr2, api, busy, showError, SERIES_CHOICES, seriesWord, strikeWords } = tools;

  const tell = (el, ...types) => types.forEach((t) => el.dispatchEvent(new Event(t, { bubbles: true })));
  const off = (el) => { const v = String(el.value).trim(); return v === "" || Number(v) === 0; };
  const options = (list, value) => list.map(([v, t]) => h("option", { value: v, text: t, selected: String(v) === String(value), hidden: t === "" }));
  const pick = (attrs, list, value) => h("select", attrs, options(list, value));
  const words = (parts) => parts.filter(Boolean).join(", ");
  const TIMES = [[0, ""], [1, "1 time"], [2, "2 times"], [3, "3 times"], [4, "4 times"], [5, "5 times"]];
  const times = (n) => `${n} time${Number(n) === 1 ? "" : "s"}`;

  // -- small parts ----------------------------------------------------------------------------------------------------

  // A row of buttons in place of a drop-down. The drop-down stays in the page (hidden) and keeps the value, so
  // everything that reads or sets it works as before.
  function seg(select, label, short = {}) {
    const bar = h("div", { class: "seg", role: "group", "aria-label": label });
    const wrap = h("div", { class: "sb-field" }, h("span", { class: "lbl", text: label }), bar, select);
    select.hidden = true;
    wrap.refresh = () => {
      const list = [...select.options].filter((o) => !o.hidden);
      if (bar.children.length !== list.length) {
        bar.replaceChildren(...list.map((o) => h("button", { type: "button", onclick: () => {
          if (select.value === o.value) return;
          select.value = o.value; tell(select, "change");
        } })));
      }
      list.forEach((o, n) => {
        const b = bar.children[n];
        b.textContent = short[o.value] || o.textContent;
        b.title = short[o.value] ? o.textContent : "";
        b.dataset.value = o.value;
        b.disabled = select.disabled || o.disabled;
        b.setAttribute("aria-pressed", String(o.value === select.value));
      });
    };
    wrap.refresh();
    return wrap;
  }

  // A rule with a switch. ``main`` lists the fields that make it on, as [field, the value it starts with]; switched off
  // they go back to 0 or empty, which is how "off" is sent and saved.
  function rule(title, main, body, { key = "", note = "", cls = "" } = {}) {
    const sw = h("input", { type: "checkbox", role: "switch", "data-key": key || null, "aria-label": title });
    const inside = h("div", { class: "sb-rule-body" }, body);
    const card = h("div", { class: `sb-rule ${cls}` }, h("label", { class: "sb-switch" }, sw, h("span", { text: title })), inside,
      note ? h("p", { class: "hint", text: note }) : null);
    let kept = null;
    const show = () => { inside.hidden = !sw.checked; card.classList.toggle("on", sw.checked); $$(":scope > .hint", card).forEach((el) => { el.hidden = !sw.checked; }); };
    // load: take the switch from the fields (a saved setup was opened); otherwise a field filled elsewhere turns it on.
    card.refresh = (load) => { const on = main.some(([el]) => !off(el)); sw.checked = load ? on : sw.checked || on; show(); };
    card.set = (on) => { if (sw.checked !== on) { sw.checked = on; flip(); } };
    const flip = () => {
      if (sw.checked) main.forEach(([el, start], n) => { if (off(el)) el.value = kept ? kept[n] : start; });
      else { kept = main.map(([el, start]) => (off(el) ? start : el.value)); main.forEach(([el]) => { el.value = el.dataset.off || (el.tagName === "SELECT" ? el.options[0].value : ""); }); }
      show();
      main.forEach(([el]) => tell(el, "input", "change"));
    };
    sw.addEventListener("change", (event) => { event.stopPropagation(); flip(); });
    card.isOn = () => sw.checked;
    card.refresh(true);
    return card;
  }

  // Which refreshes a page has: every seg and rule inside ``root``.
  const refreshAll = (root, load) => $$(".sb-field, .sb-rule", root).forEach((el) => { if (el.refresh) el.refresh(load); });

  const PRICE = [["pct", "% of the premium"], ["points", "₹ on the premium"]];
  const REENTER = [["back_to_entry", "when the premium comes back to the entry premium"], ["at_once", "straight away, at a new strike"], ["same_strike", "straight away, at the same strike"]];

  // -- legs -----------------------------------------------------------------------------------------------------------

  // The leg editor: every ready-made strategy's legs, editable, plus Add leg; "Your own strategy" starts from whatever
  // legs are on screen. Strikes count from the money. Each leg's own settings open under it.
  function legCards({ form, list, body, add, reset, expand, spot, changed }) {
    let edited = false, spotNow = null;
    body.classList.add("sb-legs");
    const isCustom = () => form.structure.value === "custom";
    const current = () => list.find((y) => y.key === form.structure.value);
    const offsetOf = (text) => { const k = Number(form.k.value || 0), w = Number(form.w.value || 1);
      return (text.startsWith("-") ? -1 : 1) * ((text.includes("k") ? k : 0) + (text.includes("w") ? w : 0)); };
    const presetLegs = (x) => x.legs.map(([action, type, at, ratio, series]) => ({ side: action > 0 ? "BUY" : "SELL", type, strikes: type === "FUT" ? 0 : offsetOf(at), lots: ratio || 1, expiry: series || "near" }));
    const strikeText = (n) => strikeWords(n) + (spotNow && spotNow.atm ? ` (${inr.format(spotNow.atm + n * spotNow.step)})` : "");

    function legCard(leg) {
      const x = leg.exits || {}, e = leg.enter || {}, range = e.kind === "range" ? e : {}, move = e.kind === "move" ? e : {};
      const num = (name, value, label, attrs = {}) => h("input", { name, type: "number", min: 0, step: "any", value: value || "", "aria-label": label, class: "sb-num", ...attrs });
      const time = (name, value, label) => h("input", { name, value: value || "", "aria-label": label, placeholder: "HH:MM", pattern: "\\d{1,2}:\\d{2}", class: "sb-time" });
      const lo = Math.min(-40, leg.strikes || 0), hi = Math.max(40, leg.strikes || 0), strikes = [];
      for (let n = hi; n >= lo; n -= 1) strikes.push([n, strikeText(n)]);
      const side = pick({ name: "leg_side" }, [["BUY", "Buy"], ["SELL", "Sell"]], leg.side);
      const type = pick({ name: "leg_type" }, [["CE", "Call"], ["PE", "Put"], ["FUT", "Futures"]], leg.type);
      const lots = h("input", { name: "leg_lots", type: "number", min: 1, max: 10, step: 1, value: leg.lots, class: "sb-num", "aria-label": "Lots of this leg" });
      const expiry = pick({ name: "leg_expiry" }, SERIES_CHOICES, leg.expiry);
      const by = pick({ name: "leg_by" }, [["atm", "Distance from ATM"], ["near", "Premium nearest to"], ["min", "Premium at least"], ["max", "Premium at most"]], leg.premium ? leg.premium_rule || "near" : "atm");
      const strike = pick({ name: "leg_strikes" }, strikes, leg.strikes);
      const premium = num("leg_premium", leg.premium || 50, "Premium to pick the strike by, in ₹");
      const unit = pick({ name: "leg_unit" }, PRICE, x.unit || "pct");
      const f = {
        sl: num("leg_sl", x.stop_loss, "Stoploss"), tg: num("leg_tg", x.target, "Target"),
        every: num("leg_tr_every", x.trail_every, "Each move of"), step: num("leg_tr_by", x.trail_by, "Moves the stoploss by"),
        re: pick({ name: "leg_re", "aria-label": "Times" }, TIMES, x.reentry || 0), reMode: pick({ name: "leg_re_mode", "aria-label": "How" }, REENTER, x.reentry_mode || "back_to_entry"),
        reWait: num("leg_re_wait", x.reentry_wait, "Minutes to wait", { placeholder: "0", step: 1 }),
        rt: pick({ name: "leg_rt", "aria-label": "Times" }, TIMES, x.target_reentry || 0), rtMode: pick({ name: "leg_rt_mode", "aria-label": "How" }, REENTER, x.target_mode || "at_once"),
        rtWait: num("leg_rt_wait", x.target_wait, "Minutes to wait", { placeholder: "0", step: 1 }),
        until: time("leg_range", range.until, "The range ends at"), high: pick({ name: "leg_range_side", "aria-label": "Side" }, [["high", "above its high"], ["low", "below its low"]], range.side || "high"),
        of: pick({ name: "leg_range_of", "aria-label": "Range of" }, [["premium", "option price"], ["index", "index"]], range.of || "premium"),
        moveBy: num("leg_move", move.by, "Move"), way: pick({ name: "leg_move_way", "aria-label": "Direction" }, [["up", "rises"], ["down", "falls"]], move.way || "up"),
        moveUnit: pick({ name: "leg_move_unit", "aria-label": "Unit" }, [["pct", "%"], ["rs", "₹"]], move.unit || "pct"),
        at: time("leg_at", leg.entry_time, "Entry time"), out: time("leg_until", leg.exit_time, "Exit time"),
        from: num("leg_pmin", leg.price_min, "From, in ₹"), to: num("leg_pmax", leg.price_max, "To, in ₹"),
      };
      const range_ = rule("Enter on a range breakout", [[f.until, "09:45"]], ["Range of the", f.of, "until", f.until, "then enter", f.high], { note: "The leg waits after its entry time until the price leaves its range. Intraday only." });
      const move_ = rule("Enter only after a price move", [[f.moveBy, 10]], ["When its premium", f.way, "by", f.moveBy, f.moveUnit], { note: "Counted from the premium at the entry time. Intraday only." });
      const rules = [
        rule("Stoploss", [[f.sl, 30]], [f.sl, h("span", { class: "sb-unit" })]), rule("Target", [[f.tg, 50]], [f.tg, h("span", { class: "sb-unit" })]),
        rule("Trailing stoploss", [[f.every, 10], [f.step, 5]], ["Each move of", f.every, "moves the stoploss by", f.step, h("span", { class: "sb-unit" })]),
        rule("Re-enter after stoploss", [[f.re, 1]], [f.re, f.reMode, h("span", { class: "sb-pair" }, "after", f.reWait, "min")]),
        rule("Re-enter after target", [[f.rt, 1]], [f.rt, f.rtMode, h("span", { class: "sb-pair" }, "after", f.rtWait, "min")]),
        range_, move_,
        rule("Own entry and exit time", [[f.at, form.entry_time.value], [f.out, form.exit_time.value]], [f.at, "to", f.out], { note: "Replaces the strategy's times for this leg; leave one empty to keep the strategy's. Intraday only, 09:15 to 15:29." }),
        rule("Enter only if premium is between", [[f.from, 20], [f.to, 120]], ["₹", f.from, "and ₹", f.to], { note: "Until then the entry waits, as long as the entry window is open." }),
      ];
      // A leg waits for one thing at a time.
      range_.addEventListener("change", () => { if (range_.isOn()) move_.set(false); });
      move_.addEventListener("change", () => { if (move_.isOn()) range_.set(false); });
      const about = h("p", { class: "sb-leg-words" });
      const settings = h("div", { class: "sb-leg-more", hidden: true },
        h("label", { class: "sb-measure" }, "Measure stoploss, target and trailing stoploss in", unit), h("div", { class: "sb-rules" }, rules));
      const badge = h("span", { class: "sb-badge" });
      const open = h("button", { type: "button", class: "sb-open", "aria-expanded": "false", onclick: () => card.open(settings.hidden) });
      const strikeLabel = h("label", {}, "Strike", strike), byLabel = h("label", {}, "Choose strike by", by), premiumLabel = h("label", {}, "Premium (₹)", premium), expiryLabel = h("label", {}, "Expiry", expiry);
      const card = h("section", { class: "sb-leg" },
        h("div", { class: "sb-leg-main" }, badge, seg(side, "Buy or Sell"), seg(type, "Call, Put or Futures"), h("label", {}, "Lots", lots), expiryLabel, byLabel, strikeLabel, premiumLabel, about,
          h("div", { class: "sb-leg-buttons" }, open,
            h("button", { type: "button", text: "Copy", title: "Add another leg like this one", onclick: () => { card.after(legCard(card.read())); legsChanged(); } }),
            h("button", { type: "button", text: "Remove", onclick: () => { card.remove(); legsChanged(); } }))),
        settings);
      card.open = (on) => { settings.hidden = !on; card.refresh(); };
      card.strikes = () => [...strike.options].forEach((o) => { o.textContent = strikeText(Number(o.value)); });
      card.read = () => {
        const val = (el) => String(el.value || "").trim(), n = (el) => Number(val(el) || 0);
        const out = { side: side.value, type: type.value, strikes: type.value === "FUT" ? 0 : Number(strike.value), lots: Number(lots.value || 1), expiry: type.value === "FUT" ? "near" : expiry.value };
        if (type.value === "FUT") return out;                       // a futures leg follows the strategy
        if (val(f.at)) out.entry_time = val(f.at);
        if (val(f.out)) out.exit_time = val(f.out);
        if (by.value !== "atm" && n(premium)) { out.premium = n(premium); if (by.value !== "near") out.premium_rule = by.value; }
        if (n(f.from)) out.price_min = n(f.from);
        if (n(f.to)) out.price_max = n(f.to);
        if (val(f.until)) out.enter = { kind: "range", until: val(f.until), side: f.high.value, of: f.of.value };
        else if (n(f.moveBy)) out.enter = { kind: "move", way: f.way.value, by: n(f.moveBy), unit: f.moveUnit.value };
        if (n(f.sl) || n(f.tg) || n(f.every) || n(f.step) || n(f.re) || n(f.rt)) {
          out.exits = { unit: unit.value, stop_loss: n(f.sl), target: n(f.tg), trail_every: n(f.every), trail_by: n(f.step) };
          if (n(f.re)) Object.assign(out.exits, { reentry: n(f.re), reentry_mode: f.reMode.value, reentry_wait: n(f.reWait) });
          if (n(f.rt)) Object.assign(out.exits, { target_reentry: n(f.rt), target_mode: f.rtMode.value, target_wait: n(f.rtWait) });
        }
        return out;
      };
      card.refresh = (load) => {
        const fut = type.value === "FUT", own = legSettings(card.read()), at = [...body.children].indexOf(card) + 1;
        [expiryLabel, byLabel].forEach((el) => { el.hidden = fut; });
        strikeLabel.hidden = fut || by.value !== "atm"; premiumLabel.hidden = fut || by.value === "atm";
        open.hidden = fut;
        if (fut) settings.hidden = true;
        card.classList.toggle("buy", side.value === "BUY"); card.setAttribute("aria-label", `Leg ${at}`);
        badge.textContent = at;
        open.textContent = settings.hidden ? `Leg settings${own.length ? ` (${own.length})` : ""}` : "Hide settings";
        open.setAttribute("aria-expanded", String(!settings.hidden));
        about.hidden = !settings.hidden;
        about.textContent = fut ? "Follows the strategy's times and the whole position's rules." : own.length ? own.join(" · ") : "No settings of its own: it follows the strategy and the rules shared by legs.";
        $$(".sb-unit", card).forEach((el) => { el.textContent = unit.value === "pct" ? "%" : "₹"; });
        refreshAll(card, load);
      };
      card.addEventListener("change", () => { card.refresh(); legsChanged(); });
      card.refresh(true);
      return card;
    }

    const cards = () => $$(".sb-leg", body);
    const readLegs = () => cards().map((c) => c.read());
    const number = () => cards().forEach((c) => c.refresh());
    const fillLegs = (legs) => { body.replaceChildren(...legs.map(legCard)); number(); };
    function legsChanged() { edited = true; number(); changed(); }
    const resetLegs = () => { const x = current(); edited = false; if (!x.custom) fillLegs(presetLegs(x)); changed(); };
    // Locked while an algo holds the legs: nothing in them can change, and Add leg / Reset are off.
    function lock(on) {
      $$("select, input, button:not(.sb-open)", body).forEach((el) => { el.disabled = on; });
      add.disabled = reset.disabled = on;
      number();
    }
    const loadSpot = async () => {
      const wanted = form.underlying.value;
      spotNow = null;
      let found = null;
      try { found = await api(`/options/spot?underlying=${encodeURIComponent(wanted)}`); } catch { /* labels stay relative */ }
      if (wanted !== form.underlying.value) return;                 // another index was chosen meanwhile
      spotNow = found;
      cards().forEach((c) => c.strikes());
      spot.textContent = spotNow && spotNow.spot ? `${wanted} ${inr2.format(spotNow.spot)} now, ATM ${inr.format(spotNow.atm)} (${spotNow.source}).` : "Log in to your broker to see today's strike prices.";
    };
    add.addEventListener("click", () => { body.append(legCard({ side: "SELL", type: "CE", strikes: 0, lots: 1, expiry: "near" })); legsChanged(); });
    reset.addEventListener("click", resetLegs);
    expand.addEventListener("click", () => { const open = cards().some((c) => $(".sb-leg-more", c).hidden && !$(".sb-open", c).hidden); cards().forEach((c) => c.open(open)); expand.textContent = open ? "Hide all leg settings" : "Open all leg settings"; });
    form.k.addEventListener("input", () => { if (!edited) resetLegs(); });
    form.w.addEventListener("input", () => { if (!edited) resetLegs(); });
    const structureChanged = () => {
      const x = current();
      if (x.custom) { if (!body.children.length) fillLegs([{ side: "SELL", type: "CE", strikes: 2, lots: 1, expiry: "near" }, { side: "SELL", type: "PE", strikes: -2, lots: 1, expiry: "near" }]); changed(); return; }
      form.w.value = x.w; resetLegs();
    };
    return { read: readLegs, edited: () => edited, own: () => (edited || isCustom() ? readLegs() : undefined), reset: resetLegs, loadSpot, structureChanged, lock,
      // An algo's saved legs (its own strikes), or the strategy's own legs when it has none.
      load: (legs) => { if (legs && legs.length) { fillLegs(legs); edited = true; changed(); } else resetLegs(); } };
  }

  // -- wording --------------------------------------------------------------------------------------------------------

  const size = (v, unit) => (unit === "points" || unit === "rs" ? `₹${inr2.format(v).replace(/\.00$/, "")}` : `${v}%`);
  const HOW = { back_to_entry: "when the premium is back at the entry", at_once: "at a new strike", same_strike: "at the same strike" };
  function exitWords(x) {
    if (!x) return [];
    return [x.stop_loss ? `Stoploss ${size(x.stop_loss, x.unit)}` : "", x.target ? `Target ${size(x.target, x.unit)}` : "",
      x.trail_every ? `Trailing stoploss: ${size(x.trail_by, x.unit)} for each ${size(x.trail_every, x.unit)}` : "",
      x.cost_after ? `Stoploss to the entry price at ${size(x.cost_after, x.unit)} profit` : "",
      x.reentry ? `Re-enter ${times(x.reentry)} after stoploss, ${HOW[x.reentry_mode]}${x.reentry_wait ? `, after ${x.reentry_wait} min` : ""}` : "",
      x.target_reentry ? `Re-enter ${times(x.target_reentry)} after target, ${HOW[x.target_mode]}${x.target_wait ? `, after ${x.target_wait} min` : ""}` : ""].filter(Boolean);
  }
  function legSettings(g) {
    const e = g.enter;
    return [...exitWords(g.exits),
      !e ? "" : e.kind === "range" ? `Enters ${e.side === "high" ? "above the high" : "below the low"} of the ${e.of === "index" ? "index" : "option price"} until ${e.until}`
        : `Enters after its premium ${e.way === "up" ? "rises" : "falls"} ${size(e.by, e.unit)}`,
      g.entry_time || g.exit_time ? `Own times ${g.entry_time || "strategy's entry"} to ${g.exit_time || "strategy's exit"}` : "",
      g.price_min || g.price_max ? `Only if its premium is ${g.price_min ? `at least ₹${g.price_min}` : ""}${g.price_min && g.price_max ? " and " : ""}${g.price_max ? `at most ₹${g.price_max}` : ""}` : ""].filter(Boolean);
  }
  const PREMIUM_RULE = { near: "nearest to", min: "at least", max: "at most" };
  const legName = (g) => `${g.side === "BUY" ? "Buy" : "Sell"} ${g.lots} lot${g.lots === 1 ? "" : "s"} ${g.type === "FUT" ? "Futures" : `${{ CE: "Call", PE: "Put" }[g.type]} ${g.premium ? `with premium ${PREMIUM_RULE[g.premium_rule || "near"]} ₹${g.premium}` : `at ${strikeWords(g.strikes)}`}`}`
    + (g.expiry && g.expiry !== "near" && g.type !== "FUT" ? ` (${seriesWord(g.expiry).toLowerCase()})` : "");
  const DAY = ["Mon", "Tue", "Wed", "Thu", "Fri"];
  const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"];
  const EXPIRY_DAY = { w1: "this week's", w2: "the second weekly", w3: "the third weekly", m1: "this month's", m2: "next month's" };
  const AGAIN = { fresh: "at new strikes", same: "at the same strikes", opposite: "as the opposite position" };

  // The whole setup in plain sentences. ``s`` is a setup as toSetup makes it, with the legs on screen.
  function inWords(s, strategyName) {
    const out = [], play = s.play || {}, p = s.pct_of === "capital" ? "of the capital used" : "of the premium";
    const days = (s.weekdays || []).length === 5 || !(s.weekdays || []).length ? "every trading day" : `on ${s.weekdays.map((d) => DAY[d]).join(", ")}`;
    const dte = (s.dte || []).length ? `, only with ${s.dte.map((d) => (d === 7 ? "7 or more" : d)).join(", ")} trading days to expiry` : "";
    const which = s.algo && s.algo.expiry ? `the ${s.algo.expiry} expiry` : `the ${["nearest", "second", "third", "fourth"][s.expiry_ahead || 0]} ${s.expiry_kind} expiry`;
    const start = s.schedule === "signal" ? `When ${strategyName(s.strategy)} says so` : s.backtest && s.schedule === "positional" ? `At the open ${days}${dte}` : `At ${s.entry_time} ${days}${dte}`;
    out.push(`${start}, on ${s.underlying} with ${which}: ${s.legs.map(legName).join(", ")}${s.lots > 1 ? `, ${s.lots} times over` : ""}.`);
    if (play.atm_from === "futures") out.push("The ATM strike comes from the future, not the index.");
    if (play.move) out.push(`It enters only after the combined premium ${play.move.way === "up" ? "rises" : "falls"} ${size(play.move.by, play.move.unit)}.`);
    const before = s.exit_days_before ? `${s.exit_days_before} trading day${s.exit_days_before === 1 ? "" : "s"} before ` : "on ";
    out.push(s.schedule === "intraday" ? `Everything closes at ${s.exit_time} the same day.` : s.schedule === "overnight" ? `Everything closes at ${s.exit_time} the next trading day.`
      : s.schedule === "signal" ? "It closes when that strategy says so, or on expiry."
        : s.exit_weekday != null ? `It is held until ${DAYS[s.exit_weekday]}, or the legs' expiry if that comes first.`
          : `It is held and closes ${before}${s.exit_expiry ? `${EXPIRY_DAY[s.exit_expiry]} expiry day` : "the legs' expiry day"}.`);
    s.legs.forEach((g, n) => { const own = legSettings(g); if (own.length) out.push(`Leg ${n + 1}: ${own.join("; ")}.`); });
    const shared = exitWords(s.leg_exits);
    if (shared.length) out.push(`${{ sold: "Sold legs", bought: "Bought legs", all: "Every leg" }[s.leg_scope]} without their own: ${shared.join("; ")}.`);
    if (play.on_leg_close === "all") out.push("When one leg's stoploss or target is hit, every leg closes.");
    else if (play.others_cost) out.push(`When one leg closes, the stoploss of ${play.others_cost === "all" ? "the other legs" : "the other legs that have one"} moves to their entry price.`);
    const stop = words([s.max_loss ? `a loss of ₹${inr.format(s.max_loss)}` : "", s.stop_pct ? `a loss of ${s.stop_pct}% ${p}` : ""]);
    const target = words([s.target ? `a profit of ₹${inr.format(s.target)}` : "", s.target_pct ? `a profit of ${s.target_pct}% ${p}` : "", s.rr ? `${s.rr} times the stoploss in profit` : ""]);
    out.push(stop || target ? `The whole position closes at ${[stop, target].filter(Boolean).join(", or at ")}.` : "There is no stoploss or target on the whole position.");
    if (s.lock) out.push(`Once the profit reaches ₹${inr.format(s.lock.at)}, at least ₹${inr.format(s.lock.keep)} is kept${s.lock.every ? `, and ₹${inr.format(s.lock.by)} more for every ₹${inr.format(s.lock.every)} after that` : ""}.`);
    if (s.steps && s.steps.steps.length) out.push(`It books profit in ${s.steps.steps.length} step${s.steps.steps.length === 1 ? "" : "s"}.`);
    if (s.adds && s.adds.adds.length) out.push(`It ${s.adds.direction === "down" ? "averages down" : "adds to a winner"} at ${s.adds.adds.length} level${s.adds.adds.length === 1 ? "" : "s"}.`);
    [["after_stop", "stoploss"], ["after_target", "target"]].forEach(([k, w]) => { const a = play[k];
      if (a) out.push(`After the whole position's ${w} it enters again up to ${times(a.times)}, ${AGAIN[a.mode]}${a.wait ? `, ${a.wait} minutes later` : ""}.`); });
    if (play.no_reentry_after) out.push(`Nothing is entered again after ${play.no_reentry_after}.`);
    const c = s.entry_filter;
    if (c) {
      if (c.vix_min || c.vix_max) out.push(`It enters only with India VIX ${words([c.vix_min ? `from ${c.vix_min}` : "", c.vix_max ? `up to ${c.vix_max}` : ""])}.`);
      if (c.vix_exit_below || c.vix_exit_above) out.push(`Everything closes when India VIX goes ${[c.vix_exit_below ? `below ${c.vix_exit_below}` : "", c.vix_exit_above ? `above ${c.vix_exit_above}` : ""].filter(Boolean).join(" or ")}.`);
      if (c.premium_min || c.premium_max) out.push(`It enters only when the ATM Call + Put premium (${seriesWord(c.premium_series).toLowerCase()}) is ${words([c.premium_min ? `from ₹${c.premium_min}` : "", c.premium_max ? `up to ₹${c.premium_max}` : ""])}.`);
    }
    return out.join(" ");
  }

  // -- rules shared by legs, and how the legs work together --------------------------------------------------------------

  // Exit rules for every leg without its own: read() and load() as the server keeps them (risk.ExitRules).
  function sharedRules() {
    const num = (key, label) => h("input", { "data-x": key, type: "number", min: 0, step: "any", value: 0, "data-off": "0", class: "sb-num", "aria-label": label });
    const sel = (key, list, value, label) => pick({ "data-x": key, "aria-label": label }, list, value);
    const f = { unit: sel("unit", PRICE, "pct", "Measure in"), sl: num("stop_loss", "Stoploss"), tg: num("target", "Target"), every: num("trail_every", "Each move of"), by: num("trail_by", "Moves the stoploss by"),
      cost: num("cost_after", "Profit"), re: sel("reentry", TIMES, 0, "Times"), reMode: sel("reentry_mode", REENTER, "back_to_entry", "How"), reWait: num("reentry_wait", "Minutes to wait"),
      rt: sel("target_reentry", TIMES, 0, "Times"), rtMode: sel("target_mode", REENTER, "at_once", "How"), rtWait: num("target_wait", "Minutes to wait") };
    const u = () => h("span", { class: "sb-unit" }), o = { key: "exits" };
    const box = h("div", {}, h("label", { class: "sb-measure" }, "Measure in", f.unit), h("div", { class: "sb-rules" },
      rule("Stoploss", [[f.sl, 30]], [f.sl, u()], o), rule("Target", [[f.tg, 50]], [f.tg, u()], o),
      rule("Trailing stoploss", [[f.every, 10], [f.by, 5]], ["Each move of", f.every, "moves the stoploss by", f.by, u()], { ...o, note: "Counted in your favour, and it never moves back. For a sold leg the stoploss is above the premium you sold at." }),
      rule("Move stoploss to entry price", [[f.cost, 20]], ["once the profit is", f.cost, u()], o),
      rule("Re-enter after stoploss", [[f.re, 1]], [f.re, f.reMode, h("span", { class: "sb-pair" }, "after", f.reWait, "min")], { ...o, note: "Only after a plain stoploss, not a trailing one or one moved to the entry price." }),
      rule("Re-enter after target", [[f.rt, 1]], [f.rt, f.rtMode, h("span", { class: "sb-pair" }, "after", f.rtWait, "min")], o)));
    const units = () => $$(".sb-unit", box).forEach((el) => { el.textContent = f.unit.value === "pct" ? "%" : "₹"; });
    box.addEventListener("change", units); units();
    box.read = () => {
      const n = (el) => Number(el.value || 0);
      const out = { unit: f.unit.value, stop_loss: n(f.sl), target: n(f.tg), trail_every: n(f.every), trail_by: n(f.by), cost_after: n(f.cost) };
      if (n(f.re)) Object.assign(out, { reentry: n(f.re), reentry_mode: f.reMode.value, reentry_wait: n(f.reWait) });
      if (n(f.rt)) Object.assign(out, { target_reentry: n(f.rt), target_mode: f.rtMode.value, target_wait: n(f.rtWait) });
      return out;
    };
    box.load = (x) => {
      const v = { unit: "pct", reentry_mode: "back_to_entry", target_mode: "at_once", ...(x || {}) };
      $$("[data-x]", box).forEach((el) => { el.value = v[el.dataset.x] == null ? "0" : v[el.dataset.x]; });
      units(); refreshAll(box, true);
    };
    return box;
  }

  // Entry conditions: an India VIX range to enter in, a VIX band that closes every leg, and a range for the at-the-money
  // call + put premium of one expiry. The page places the fields; empty is off.
  function conditions() {
    const fields = Object.fromEntries(["vix_min", "vix_max", "vix_exit_below", "vix_exit_above", "premium_min", "premium_max"].map((key) => [key, h("input", { name: "cond_" + key, type: "number", min: 0, step: "any", value: "" })]));
    const numbers = Object.keys(fields);
    fields.premium_series = pick({ name: "cond_premium_series" }, SERIES_CHOICES.filter(([v]) => v !== "far"), "m2");
    return { fields,
      read: () => (numbers.some((key) => Number(fields[key].value || 0)) ? { premium_series: fields.premium_series.value, ...Object.fromEntries(numbers.map((key) => [key, Number(fields[key].value || 0)])) } : null),
      load: (x) => { numbers.forEach((key) => { fields[key].value = (x && x[key]) || ""; }); fields.premium_series.value = (x && x.premium_series) || "m2"; } };
  }

  // How the legs work together (desk/legplay.py): parts for different cards of the page, read and loaded as one.
  function playRules() {
    const k = { "data-key": "play" };
    const num = (label, attrs = {}) => h("input", { ...k, type: "number", min: 0, step: "any", value: "", class: "sb-num", "aria-label": label, ...attrs });
    const HOW_AGAIN = [["fresh", "at new strikes"], ["same", "at the same strikes"], ["opposite", "as the opposite position"]];
    const atm = pick(k, [["index", "Index"], ["futures", "Futures"]], "index"), close = pick(k, [["leg", "Only that leg"], ["all", "Every leg"]], "leg");
    const others = pick({ ...k, "aria-label": "Which legs" }, [["", ""], ["all", "All other legs"], ["stoploss", "Other legs that have a stoploss"]], "");
    const last = h("input", { ...k, class: "sb-time", placeholder: "HH:MM", pattern: "\\d{1,2}:\\d{2}", "aria-label": "No re-entry after" });
    const way = pick({ ...k, "aria-label": "Direction" }, [["up", "rises"], ["down", "falls"]], "up"), by = num("Move"), unit = pick({ ...k, "aria-label": "Unit" }, [["pct", "%"], ["rs", "₹"]], "pct");
    const again = () => ({ times: pick({ ...k, "aria-label": "Times" }, TIMES, 0), mode: pick({ ...k, "aria-label": "How" }, HOW_AGAIN, "fresh"), wait: num("Minutes to wait", { value: 0, step: 1, max: 240 }) });
    const stop = again(), target = again(), o = { key: "play" };
    const body = (a) => [a.times, a.mode, h("span", { class: "sb-pair" }, "after", a.wait, "min")];
    const parts = {
      atm: seg(atm, "ATM strike taken from"), close: seg(close, "Close"),
      cost: rule("Move the other legs' stoploss to their entry price", [[others, "all"]], [others], o),
      last: rule("No re-entry after", [[last, "14:30"]], [last], o),
      move: rule("Enter only after the combined premium moves", [[by, 10]], ["When it", way, "by", by, unit], { ...o, note: "Counted from the legs' combined premium at the entry time." }),
      stop: rule("After stoploss", [[stop.times, 1]], body(stop), { ...o, note: "Needs a stoploss on the whole position." }),
      target: rule("After target", [[target.times, 1]], body(target), { ...o, note: "Needs a target on the whole position." }),
    };
    const DAY_ONLY = ["last", "move", "stop", "target"];
    let intraday = true;
    const againOf = (a) => (Number(a.times.value) ? { times: Number(a.times.value), mode: a.mode.value, wait: Number(a.wait.value || 0) } : null);
    return { parts,
      // The rules of one trading day only show, and are only sent, for an intraday strategy.
      schedule: (value) => { intraday = value === "intraday"; DAY_ONLY.forEach((key) => { parts[key].hidden = !intraday; }); parts.cost.hidden = close.value === "all"; },
      read: () => {
        const out = {};
        if (atm.value !== "index") out.atm_from = atm.value;
        if (close.value !== "leg") out.on_leg_close = close.value; else if (others.value) out.others_cost = others.value;
        if (intraday) {
          if (last.value.trim()) out.no_reentry_after = last.value.trim();
          if (Number(by.value)) out.move = { way: way.value, by: Number(by.value), unit: unit.value };
          if (againOf(stop)) out.after_stop = againOf(stop);
          if (againOf(target)) out.after_target = againOf(target);
        }
        return Object.keys(out).length ? out : null;
      },
      load: (raw) => {
        const x = raw || {}, m = x.move || {};
        atm.value = x.atm_from || "index"; close.value = x.on_leg_close || "leg"; others.value = x.others_cost || ""; last.value = x.no_reentry_after || "";
        way.value = m.way || "up"; by.value = m.by || ""; unit.value = m.unit || "pct";
        [[stop, x.after_stop], [target, x.after_target]].forEach(([a, v]) => { a.times.value = v ? v.times : 0; a.mode.value = v ? v.mode : "fresh"; a.wait.value = v ? v.wait : 0; });
        Object.values(parts).forEach((el) => el.refresh(true));
      } };
  }

  // -- the page -------------------------------------------------------------------------------------------------------

  // Lays out a form's own fields (kept by name, so reading, editing and sending them is unchanged) as the setup page.
  // ``algo``: the F&O algo form; otherwise the backtest form. Returns { refresh, setup }.
  function setupPage(form, { algo, legs, play, exits, conds, steps, adds, readBody, actions, lists, strategyName }) {
    const id = algo ? "fno" : "sbt";
    // Taken once: while they are moved into the cards the fields are out of the form for a moment.
    const own = Object.fromEntries([...form.elements].filter((x) => x.name).map((x) => [x.name, x])), el = (name) => own[name];
    const cond = (name) => conds.fields[name];
    // A field with its label, reworded; ``bare`` takes the field alone, for a sentence.
    const field = (name, text, cls = "") => {
      const label = el(name).closest("label");
      if (text) { [...label.childNodes].forEach((n) => { if (n !== el(name)) n.remove(); }); label.prepend(text); }
      if (cls) label.classList.add(...cls.split(" "));
      return label;
    };
    const bare = (x, label) => { x.setAttribute("aria-label", label); x.classList.add(x.tagName === "SELECT" ? "sb-sel" : "sb-num"); return x; };
    const n = (name, label) => bare(el(name), label), c = (name, label) => bare(cond(name), label);
    const row = (...x) => h("div", { class: "row" }, x), h3 = (t) => h("h3", { text: t }), hint = (t) => h("p", { class: "hint", text: t });
    const card = (title, ...x) => h("section", { class: "sb-card" }, title ? h3(title) : null, ...x);
    // A drop-down turned into buttons keeps the classes that hide and show its old label.
    const buttons = (name, label, short) => { const old = el(name).closest("label"), out = seg(el(name), label, short); if (old) { out.classList.add(...old.classList); out.hidden = old.hidden; old.remove(); } return out; };
    const p = play.parts, byId = (x) => $(`#${id}-${x}`), structure = algo ? "fno-structure" : "";
    const stop = algo ? "max_loss" : "stop_rs", target = algo ? "target" : "target_rs", schedule = algo ? "schedule" : "mode";
    const HOLD = { intraday: "Intraday", overnight: "BTST / STBT", positional: "Positional", signal: "On a signal" };

    // Markets: the algo form trades them all; past option prices exist for indices only.
    const groupOf = () => { const o = el("underlying").selectedOptions[0], g = o && o.parentElement; return !g || !g.label ? "index" : g.id === "fno-stock-group" ? "stock" : g.label.startsWith("MCX") ? "mcx" : "index"; };
    const MARKETS = [["index", "Index options", "NIFTY, SENSEX, BANKNIFTY and more"], ["stock", "F&O stocks", algo ? "All stocks with options" : "Algos only: no past option prices"],
      ["mcx", "Gold and silver", algo ? "MCX contracts in ₹" : "Algos only: no past option prices"], ["crypto", "Crypto", "Delta Exchange, on its own page"]];
    const market = h("div", { class: "sb-markets", role: "group", "aria-label": "Market" }, MARKETS.map(([key, title, sub]) => h("button", { type: "button", "data-market": key,
      disabled: !algo && ["stock", "mcx"].includes(key), onclick: () => {
        if (key === "crypto") { actions.crypto(); return; }
        const first = [...el("underlying").options].find((o) => ({ stock: (g) => g.id === "fno-stock-group", mcx: (g) => (g.label || "").startsWith("MCX"), index: (g) => !g.label || g.label.startsWith("Indices") })[key](o.parentElement));
        if (!first) { showError(actions.error, new Error("No F&O stocks are loaded yet. Refresh the contract list on the F&O tab first.")); return; }
        if (groupOf() !== key) { el("underlying").value = first.value; tell(el("underlying"), "change"); }
      } }, h("strong", { text: title }), h("span", { text: sub }))));

    const about = h("p", { class: "sb-words" });
    const vix = rule("India VIX range", [[cond("vix_min"), 11], [cond("vix_max"), 19]], ["Enter from", c("vix_min", "India VIX from"), "to", c("vix_max", "India VIX to")], { key: "cond_vix_min", note: algo ? "The algo keeps checking until its last entry time." : "" });
    const vixOut = rule("Close when India VIX leaves a band", [[cond("vix_exit_below"), 10], [cond("vix_exit_above"), 20]], ["Close below", c("vix_exit_below", "Close below"), "or above", c("vix_exit_above", "Close above")], { key: "cond_vix_exit_below", note: "Nothing opens again that day." });
    const premium = rule("ATM Call + Put premium", [[cond("premium_min"), 800], [cond("premium_max"), 1200]], [bare(cond("premium_series"), "Expiry"), "from ₹", c("premium_min", "From"), "to ₹", c("premium_max", "To")], { key: "cond_premium_min", note: "Per unit, as the option chain shows it: the ATM call plus the ATM put." });
    const be = algo ? rule("First breakeven alert early", [[el("be_near"), 25]], [n("be_near", "Points before a breakeven"), "points before a breakeven"], { key: "be_near", note: "Off: 25 points on NIFTY, 0.1% on other indices, 0.25% on stocks." }) : null;

    const money = [
      algo ? field(stop, "Maximum loss in ₹ (a live algo needs one)", "sb-must") : rule("Stoploss in ₹", [[el(stop), 5000]], ["At a loss of ₹", n(stop, "Stoploss in ₹")]),
      rule("Target in ₹", [[el(target), 5000]], ["At a profit of ₹", n(target, "Target in ₹")], { key: target }),
      rule("Stoploss in %", [[el("stop_pct"), 30]], [n("stop_pct", "Stoploss in %"), h("span", { "data-pct-of": "", text: "% of premium" })], { key: "stop_pct" }),
      rule("Target in %", [[el("target_pct"), 50]], [n("target_pct", "Target in %"), h("span", { "data-pct-of": "", text: "% of premium" })], { key: "target_pct" }),
      rule("Target from risk : reward", [[el("rr"), 2]], ["1 :", n("rr", "Risk to reward")], { key: "rr" }),
    ];
    ["stop_pct", "target_pct", "rr", target, "lock_at", "lock_every", ...(algo ? [] : [stop])].forEach((name) => { el(name).dataset.off = "0"; });
    if (!algo) ["start", "end", "capital"].forEach((name) => { el(name).closest("label").hidden = false; });
    ["lock_keep", "lock_by"].forEach((name) => { el(name).dataset.off = "0"; });
    const lock = rule("Lock profit", [[el("lock_at"), 2000], [el("lock_keep"), 750]], ["When the profit reaches ₹", n("lock_at", "Profit reaches"), "keep at least ₹", n("lock_keep", "Keep at least"), bare(el("lock_per"), "Counts")],
      { key: "lock_at", note: "The position closes if its profit falls back to that amount. Each leg time slot: legs with the same own times count and close on their own; hedges stay open." });
    const more = rule("Lock more as profit grows", [[el("lock_every"), 500], [el("lock_by"), 250]], ["For every ₹", n("lock_every", "For every"), "more, keep ₹", n("lock_by", "Keep more"), "more"], { key: "lock_every", note: "Needs Lock profit." });
    const dayHint = hint("Entering again, the last re-entry time and waiting for the combined premium are for intraday strategies."), wholeAgain = card("Enter the whole position again", p.stop, p.target);
    const spans = h("div", { class: "seg sb-spans", role: "group", "aria-label": "Backtest period" }, algo ? [] : [["6 months", 6], ["1 year", 12], ["2 years", 24], ["3 years", 36], ["5 years", 60]].map(([t, m]) => h("button", { type: "button", "data-months": m, text: t, onclick: () => {
      const from = new Date(el("end").value || new Date()); from.setMonth(from.getMonth() - m); el("start").value = from.toISOString().slice(0, 10); tell(el("start"), "input"); refresh(); } })));
    const advanced = $$("details.advanced", form).filter((d) => !d.classList.contains("steps-box") && !d.closest(".steps-box"));

    const history = algo ? null : $("#sbt-history");                  // downloads and saving of real option prices
    if (history) history.addEventListener("keydown", (event) => { if (event.key === "Enter" && event.target.tagName === "INPUT") event.preventDefault(); });
    const name = h("input", { class: "sb-name", maxlength: 80, value: "New option strategy", "aria-label": "Name of this setup", "data-setup-name": "" });
    const head = h("div", { class: "sb-head" }, algo ? $("#fno-form-title") : name, h("span", { class: "hint sb-saved" }), h("button", { type: "button", text: "Open saved setup", onclick: () => openSaved() }),
      h("button", { type: "button", text: "Export setup", onclick: () => exportSetup() }), algo ? h("button", { type: "button", text: "Backtest this setup", "data-backtest": "", onclick: () => actions.backtest(setup()) }) : null);

    const layout = [
      algo ? $("#fno-editing") : null,
      algo ? card("", row(field("name", "Algo name"), buttons("mode", "Mode", { paper: "Paper", live: "Live, real money" }), buttons("kind", "Trade", { structure: "Option strategy" }), buttons("direction", "Direction")),
        h("p", { class: "warnbox", "data-live": "", text: "Live sends real orders with real money." })) : null,
      h("div", { class: "sb-two" },
        h("div", { class: "sb-stack" },
          card("Instrument", row(field("underlying", algo ? "Index, contract or stock" : "Index"), field("expiry_kind"), field(algo ? "expiry_pick" : "expiry_ahead", "Which expiry")),
            row(field("structure", "Start from"), field("k", "Sold strikes from ATM"), field("w", "Hedge strikes further out"), field("lots", "Lots"), algo ? $(".fno-own", form) : null), byId("desc"),
            h("div", { class: structure }, p.atm)),
          h("section", { class: `sb-card ${structure}` }, h3("When one leg closes"), p.close, p.cost)),
        card("Entry and exit", buttons(schedule, "Holding period", HOLD),
          row(field("entry_time"), el("exit_time").closest("label"), el("interval").closest("label"), algo ? field("trade_type") : null, field("min_days", "Enter only if expiry is at least (days)")),
          row(field("exit_on"), el("exit_days_before").closest("label")), row(field("strategy", "Enter when this strategy says buy")), algo ? $("#fno-params") : null, algo ? $("#fno-candle-note") : null, algo ? $("#fno-overnight-note") : null,
          $$("fieldset.days", form), h("div", { class: `sb-rules ${structure}` }, p.last, p.move))),
      h("div", { class: `sb-stack ${structure}` },
        h("div", { class: "sb-bar" }, h("h2", { text: "Legs" }), h("span", { class: "hint", text: "Strikes are picked again at every entry." }), byId("legs-spot"), legs.reset, legs.expand, legs.add), legs.body),
      h("section", { class: `sb-card ${structure}` }, h("div", { class: "sb-bar" }, h3("Rules shared by legs"), buttons("leg_scope", "Apply to"), h("span", { class: "hint", text: "A leg with its own stoploss, target or trailing stoploss uses its own instead." })), exits, field("hedge_exit")),
      h("h2", { class: "sb-title", text: "Whole position" }),
      h("div", { class: "sb-three" }, card("Stoploss and target", field("pct_of", "Percent of"), h("div", { class: "sb-list" }, money), $("[data-rr-hint]", form)),
        card("Protect profit", h("div", { class: "sb-list" }, lock, more), steps, adds), h("div", { class: `sb-stack ${structure}` }, wholeAgain, dayHint)),
      h("section", { class: `sb-card ${structure}` }, h3(algo ? "Market conditions and alerts" : "Market conditions"), h("div", { class: "sb-rules" }, vix, vixOut, premium, be),
        algo ? h("label", { class: "check" }, el("be_alert"), "Breakeven alerts on Telegram: one near a breakeven, one when it is reached") : null),
      algo ? null : card("", h("div", { class: "sb-bar" }, h3("Backtest period"), spans), row(field("start"), field("end"), field("capital")), hint("Slippage, taxes and brokerage are always included. The result page can leave them out to show what they cost."), history),
      h("section", { class: "sb-card" }, advanced),
      h("section", { class: `sb-card sb-say ${structure}` }, h3("Your strategy in words"), about),
      h("div", { class: "sb-foot" }, h("div", { class: "sb-foot-error" }), actions.foot(() => setup(), { save: () => save(false), saveAs: () => save(true) })),
    ];
    // The old headings and notes go; a field nobody placed would be lost, so it stays, in the open.
    const kept = new Set(layout.flat().filter(Boolean));
    const box = h("div", { class: "sb" }, [...kept]);
    const lost = $$("input, select", form).filter((x) => !box.contains(x));
    if (lost.length) box.append(card("Other settings", lost.map((x) => x.closest("label") || x)));
    form.replaceChildren(box);
    form.before(head, market);
    const slot = $(".sb-foot-error", form), error = $(actions.error);
    if (error) slot.append(error);

    let opened = null, open = null;                                  // the saved setup on screen, and the setups dialog
    const setup = () => toSetup(readBody(), legs.api.read(), algo);
    let waiting = 0;
    function refresh(load) {
      refreshAll(form, load);
      play.schedule(algo && el("kind").value === "futures" ? "" : el(schedule).value);
      const day = el(schedule).value === "intraday";
      wholeAgain.hidden = !day; dayHint.hidden = day;
      $$("[data-market]", market).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.market === groupOf())));
      $("[data-market=crypto]", market).hidden = !actions.cryptoOn();
      if (algo) { $("[data-live]", form).hidden = el("mode").value !== "live"; $("[data-backtest]", head).hidden = el("kind").value === "futures"; }
      const months = algo ? 0 : (new Date(el("end").value) - new Date(el("start").value)) / 2629800000;
      $$("[data-months]", spans).forEach((b) => b.setAttribute("aria-pressed", String(Math.abs(Number(b.dataset.months) - months) < 0.2)));
      about.textContent = inWords(setup(), strategyName);
      $(".sb-saved", head).textContent = opened ? `Saved as “${opened.name}”` : "";
    }
    // Every change redraws once, after the form's own handlers have run.
    const later = () => { clearTimeout(waiting); waiting = setTimeout(() => refresh(), 0); };
    ["change", "input"].forEach((t) => form.addEventListener(t, later, true));

    async function save(asNew) {
      showError(actions.error, null);
      let title = algo ? el("name").value.trim() : name.value.trim();
      if (asNew || !title) title = window.prompt("Name for this setup", opened && title === opened.name ? `${title} (2)` : title || "My setup");
      if (title == null || !title.trim()) return;
      try {
        opened = await api("/option-setups", { method: "POST", body: { id: asNew || !opened || (algo && title !== opened.name) ? null : opened.id, name: title.trim(), setup: setup() } });
        if (!algo) name.value = opened.name;
        refresh();
      } catch (err) { showError(actions.error, err); }
    }
    const show = (item) => {
      try { actions.fill(item.setup, item.name); } catch (err) { showError(actions.error, err); return; }
      opened = item.id ? item : null;
      if (!algo) name.value = item.name;
      showError(actions.error, null); refresh(true);
    };
    async function openSaved() {
      if (!open) { open = savedDialog(show, (item) => { if (opened && opened.id === item.id) { opened = null; refresh(); } }); document.body.append(open); }
      await open.start();
    }
    function exportSetup() {
      const title = (algo ? el("name").value : name.value).trim() || "option strategy";
      const text = JSON.stringify({ kind: "option-strategy-setup", version: 1, name: title, setup: setup() }, null, 1);
      window.deskSaveBlob(new Blob([text], { type: "application/json" }), `${title.replace(/[^\w-]+/g, "-").toLowerCase()}.json`).catch((err) => showError(actions.error, err));
    }
    refresh(true);
    return { refresh, setup, show, title: () => (algo ? el("name").value : name.value).trim(), head, market };
  }

  // The body a form sends, as one setup both forms can open. The algo form's names are used; what only one of them has
  // goes under its own key.
  function toSetup(body, legs, algo) {
    const same = ["structure", "underlying", "expiry_kind", "expiry_ahead", "entry_time", "exit_time", "exit_days_before", "exit_weekday", "exit_expiry", "min_days", "strategy", "weekdays", "dte", "k", "w", "lots",
      "leg_exits", "leg_scope", "hedge_exit", "play", "stop_pct", "target_pct", "pct_of", "rr", "lock", "entry_filter", "steps", "adds", "margin_pct"];
    const own = algo ? ["kind", "direction", "bias", "expiry", "interval", "trade_type", "strategy_params", "limit_buffer_pct", "max_spread_pct", "spread_cost_pct", "be_alert", "be_near"]
      : ["interval", "iv_scale", "skew", "slippage_pct", "slippage_pts", "premiums"];
    const take = (keys) => Object.fromEntries(keys.filter((key) => body[key] !== undefined).map((key) => [key, body[key]]));
    return { ...take(same), schedule: algo ? body.schedule : body.mode, max_loss: algo ? body.max_loss : body.stop_rs, target: algo ? body.target : body.target_rs,
      own_legs: Boolean(body.legs), legs, [algo ? "algo" : "backtest"]: take(own) };
  }
  // A setup as the backtest wants it, on top of ``base`` (the period, capital and costs on screen).
  function toBacktest(s, base) {
    const { max_loss, target, schedule, own_legs, legs, algo, backtest, ...same } = s;
    return { ...base, ...same, ...(backtest || {}), mode: schedule, stop_rs: max_loss || 0, target_rs: target || 0, legs: own_legs ? legs : undefined };
  }

  function savedDialog(show, removed) {
    const list = h("div", { class: "sb-saved-list" }), error = h("div", { class: "error", hidden: true, id: "sb-saved-error" });
    const file = h("input", { type: "file", accept: ".json,application/json", hidden: true });
    const dialog = h("dialog", { class: "sb-dialog", "aria-label": "Saved setups" },
      h("div", { class: "dialog-head" }, h("h2", { text: "Saved setups" }), h("button", { type: "button", text: "Close", onclick: () => dialog.close() })),
      h("div", { class: "dialog-body" }, error, list, h("div", { class: "row" }, h("button", { type: "button", text: "Open a setup from a file", onclick: () => file.click() }), file)));
    const say = (err) => { error.hidden = !err; error.textContent = err ? err.message : ""; };
    file.addEventListener("change", async () => {
      const chosen = file.files && file.files[0];
      if (!chosen) return;
      try {
        let x = null;
        try { x = JSON.parse(await chosen.text()); } catch { /* said below */ }
        if (!x || x.kind !== "option-strategy-setup" || !x.setup || !Array.isArray(x.setup.legs)) throw new Error("That file is not a saved option strategy setup.");
        dialog.close(); show({ name: String(x.name || "Imported setup").slice(0, 80), setup: x.setup });
      } catch (err) { say(err); }
      file.value = "";
    });
    const draw = (items) => list.replaceChildren(...(items.length ? items.map((item) => h("div", { class: "sb-saved-row" },
      h("div", {}, h("strong", { text: item.name }), h("span", { class: "hint", text: `${item.setup.underlying} · ${item.setup.legs.length} legs · saved ${item.saved.slice(0, 10)}` })),
      h("button", { type: "button", class: "primary", text: "Open", onclick: () => { dialog.close(); show(item); } }),
      h("button", { type: "button", text: "Delete", onclick: async (event) => {
        if (!window.confirm(`Delete the saved setup “${item.name}”?`)) return;
        busy(event.target, true, "Deleting…");
        try { await api(`/option-setups/${item.id}`, { method: "DELETE" }); removed(item); await dialog.load(); } catch (err) { say(err); busy(event.target, false); }
      } }))) : [h("p", { class: "hint", text: "Nothing is saved yet. Press Save on the setup page to keep a setup here; the backtest and the algo page share them." })]));
    dialog.load = async () => { say(null); try { draw((await api("/option-setups")).items); } catch (err) { say(err); } };
    dialog.start = async () => { list.replaceChildren(h("p", { class: "hint", text: "Loading…" })); if (!dialog.open) dialog.showModal(); await dialog.load(); };
    return dialog;
  }

  return { legCards, sharedRules, playRules, conditions, setupPage, toBacktest };
};
