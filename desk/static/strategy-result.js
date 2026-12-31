"use strict";
// The result page of an option strategy backtest: what is left after costs, filters that work on the finished trades
// without running again, and where the profit comes from. app.js calls window.deskStrategyResult with its helpers.
window.deskStrategyResult = (tools) => {
  const { $, $$, h, inr, inr2, rupees, pct, table, tone, stepsText, addsText, drawChart } = tools;
  const NS = "http://www.w3.org/2000/svg", MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"], VIX = [["Under 13", 0, 13], ["13 to 17", 13, 17], ["17 to 22", 17, 22], ["Over 22", 22, Infinity]];
  const svg = (tag, attrs, ...inside) => { const el = document.createElementNS(NS, tag); Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v)); el.append(...inside); return el; };
  const text = (attrs, value) => svg("text", attrs, String(value));
  const rs = (v) => (v < 0 ? "−₹" : "₹") + inr.format(Math.abs(Math.round(v)));
  const signed = (v) => (v > 0 ? "+" : "") + rs(v);
  const sum = (list) => list.reduce((a, b) => a + b, 0), mean = (list) => (list.length ? sum(list) / list.length : 0);
  const day = (stamp) => new Date(stamp.slice(0, 10) + "T00:00:00Z");
  const date = (stamp) => { const d = day(stamp); return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]} ${d.getUTCFullYear()}`; };
  const ratio = (v) => (v == null ? "–" : v.toFixed(2));
  const colour = (v) => (v < 0 ? "var(--bad)" : "var(--good)");
  const shade = (v, big) => `color-mix(in srgb, ${colour(v)} ${Math.round(18 + 62 * Math.min(1, Math.abs(v) / (big || 1)))}%, var(--surface))`;

  function steps(lo, hi, count) {
    const raw = (hi - lo) / count || 1, base = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((m) => m * base >= raw) * base, out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + step / 1e6; v += step) out.push(v);
    return out;
  }
  const short = (v) => (Math.abs(v) >= 1e7 ? `${v < 0 ? "−" : ""}₹${(Math.abs(v) / 1e7).toFixed(1)}Cr` : Math.abs(v) >= 1e5 ? `${v < 0 ? "−" : ""}₹${(Math.abs(v) / 1e5).toFixed(1)}L` : rs(v));
  const tip = {
    show: (event, ...lines) => { const el = $("#tooltip"); el.replaceChildren(...lines.map((t, n) => h("div", {}, n ? t : h("strong", { text: t })))); el.hidden = false;
      const w = el.offsetWidth; el.style.left = `${event.clientX + 14 + w > window.innerWidth ? event.clientX - w - 14 : event.clientX + 14}px`; el.style.top = `${Math.max(8, event.clientY - 20)}px`; },
    hide: () => { $("#tooltip").hidden = true; } };
  const hover = (el, ...lines) => { el.addEventListener("pointermove", (event) => tip.show(event, ...lines)); el.addEventListener("pointerleave", tip.hide); return el; };

  // One line over the trades, in the order they closed.
  function line(host, trades, values, { label, height, stroke, word }) {
    const W = Math.max(300, host.clientWidth), pad = { l: 62, r: 12, t: 10, b: 24 }, n = values.length;
    if (!n) { host.replaceChildren(h("p", { class: "hint", text: "No trades to draw." })); return; }
    const ticks = steps(Math.min(0, ...values), Math.max(0, ...values, 1), 5), lo = Math.min(0, ...values, ticks[0]), hi = Math.max(0, ...values, ticks[ticks.length - 1]);
    const x = (i) => pad.l + (n < 2 ? 0 : (i / (n - 1)) * (W - pad.l - pad.r)), y = (v) => pad.t + (1 - (v - lo) / (hi - lo || 1)) * (height - pad.t - pad.b);
    const root = svg("svg", { viewBox: `0 0 ${W} ${height}`, height, role: "img", "aria-label": label });
    ticks.forEach((v) => root.append(svg("line", { class: Math.abs(v) < 1e-9 ? "zero" : "axis", x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v) }), text({ x: pad.l - 8, y: y(v) + 4, "text-anchor": "end" }, short(v))));
    let last = -Infinity;
    trades.forEach((t, i) => { const month = t.exit_date.slice(0, 7); if ((!i || trades[i - 1].exit_date.slice(0, 7) !== month) && x(i) - last > 84 && x(i) < W - 40) { last = x(i); root.append(text({ x: x(i), y: height - 6, "text-anchor": i ? "middle" : "start" }, `${MONTHS[Number(month.slice(5)) - 1]} ${month.slice(2, 4)}`)); } });
    root.append(svg("path", { d: values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(""), fill: "none", stroke, "stroke-width": 2, "stroke-linejoin": "round" }));
    const cross = svg("line", { class: "zero", y1: pad.t, y2: height - pad.b, visibility: "hidden" }), dot = svg("circle", { r: 4, fill: stroke, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" });
    root.append(cross, dot);
    root.addEventListener("pointermove", (event) => {
      const box = root.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.round((((event.clientX - box.left) / box.width) * W - pad.l) / (W - pad.l - pad.r) * (n - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); dot.setAttribute("cx", x(i)); dot.setAttribute("cy", y(values[i]));
      [cross, dot].forEach((el) => el.setAttribute("visibility", "visible"));
      tip.show(event, date(trades[i].exit_date), `${word}: ${rs(values[i])}`, `This trade: ${signed(trades[i].kept)}`);
    });
    root.addEventListener("pointerleave", () => { [cross, dot].forEach((el) => el.setAttribute("visibility", "hidden")); tip.hide(); });
    host.replaceChildren(root);
  }

  function spread(host, trades) {
    const W = Math.max(300, host.clientWidth), H = 220, values = trades.map((t) => t.kept);
    if (!values.length) { host.replaceChildren(h("p", { class: "hint", text: "No trades to draw." })); return; }
    const lo = Math.min(0, ...values), hi = Math.max(0, ...values), marks = steps(lo, hi, W < 480 ? 7 : 12), size = marks.length > 1 ? marks[1] - marks[0] : Math.max(1, hi - lo);
    const from = Math.floor(lo / size), to = Math.max(from + 1, Math.ceil((hi + 1e-9) / size)), bins = [];
    for (let b = from; b < to; b += 1) bins.push({ at: b * size, n: values.filter((v) => v >= b * size && (v < (b + 1) * size || (b === to - 1 && v <= (b + 1) * size))).length });
    const top = Math.max(...bins.map((b) => b.n)), w = (W - 8) / bins.length, root = svg("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": "Number of trades by profit or loss" });
    const every = Math.ceil(52 / w);
    bins.forEach((b, i) => { const tall = (b.n / top) * (H - 54), x = 4 + i * w;
      root.append(hover(svg("rect", { x: x + 1, width: Math.max(1, w - 2), y: H - 26 - tall, height: tall, rx: Math.min(4, tall / 2), fill: colour(b.at) }), `${rs(b.at)} to ${rs(b.at + size)}`, `${b.n} trade${b.n === 1 ? "" : "s"}`));
      if (b.n && w > 22) root.append(text({ x: x + w / 2, y: H - 32 - tall, "text-anchor": "middle" }, b.n));
      if (i % every === 0) root.append(text({ x, y: H - 8, "text-anchor": "start" }, short(b.at))); });
    root.append(svg("line", { class: "zero", x1: 4, x2: W - 4, y1: H - 26, y2: H - 26 }));
    host.replaceChildren(root);
  }

  // One year of trading days, a column a week, coloured by the day's profit or loss.
  function calendar(host, trades, year) {
    const by = new Map();
    trades.filter((t) => t.exit_date.startsWith(year)).forEach((t) => { const k = t.exit_date.slice(0, 10); by.set(k, (by.get(k) || 0) + t.kept); });
    const first = new Date(Date.UTC(Number(year), 0, 1)), start = first.getTime() - ((first.getUTCDay() + 6) % 7) * 864e5, big = Math.max(1, ...[...by.values()].map(Math.abs));
    const root = svg("svg", { viewBox: "0 0 1060 132", role: "img", "aria-label": `Each trading day of ${year}, coloured by profit or loss`, style: "min-width:760px" });
    DAYS.forEach((d, i) => root.append(text({ x: 0, y: i * 21 + 14 }, d)));
    MONTHS.forEach((m, i) => root.append(text({ x: 34 + Math.ceil((Date.UTC(Number(year), i, 1) - start) / 6048e5) * 19.2, y: 126 }, m)));
    for (let t = first.getTime(); new Date(t).getUTCFullYear() === Number(year); t += 864e5) {
      const d = new Date(t), w = (d.getUTCDay() + 6) % 7;
      if (w > 4) continue;
      const key = d.toISOString().slice(0, 10), v = by.get(key), cell = svg("rect", { x: 34 + Math.floor((t - start) / 6048e5) * 19.2, y: w * 21, width: 17, height: 18, rx: 3, fill: v == null ? "var(--surface-2)" : shade(v, big) });
      root.append(v == null ? cell : hover(cell, date(key), signed(v)));
    }
    host.replaceChildren(root);
  }

  const bar = (label, share, value, fill, title) => h("div", { class: "sr-bar", title: title || null }, h("span", { text: label }), h("span", {}, h("i", { style: `width:${Math.max(0, Math.min(100, share)).toFixed(1)}%;background:${fill}` })), h("span", { text: value }));
  const NICE = { "exit time": "Exit time", stoploss: "Stoploss", target: "Target" };
  const reason = (t) => { const s = String(t || "").trim(); return NICE[s] || s.charAt(0).toUpperCase() + s.slice(1); };

  // ``host`` is filled with the page; ``actions`` are the header's buttons: change, compare, excel, algo.
  function show(host, r, title, actions) {
    const every = r.trades.filter((t) => t.exit_date && !t.open), running = r.trades.length - every.length;
    const F = { day: "", dte: "", vix: "", span: "", slip: true, tax: true, brk: true };
    const years = [...new Set(every.map((t) => t.exit_date.slice(0, 4)))];
    let year = years[years.length - 1], shown = 25;
    const parts = (t) => ({ slip: t.slippage || 0, brk: t.brokerage || 0, tax: Math.max(0, (t.charges || 0) - (t.brokerage || 0)) });
    const left = (t) => { const c = parts(t); return t.pnl + (F.slip ? 0 : c.slip) + (F.tax ? 0 : c.tax) + (F.brk ? 0 : c.brk); };
    const choose = (key, label, list) => h("label", {}, label, h("select", { onchange: (event) => { F[key] = event.target.value; shown = 25; draw(); } }, list.map(([v, t]) => h("option", { value: v, text: t }))));
    const seen = (list, get) => list.filter(([v]) => v === "" || every.some((t) => get(t) === v));
    const weekday = (t) => String((day(t.entry_date).getUTCDay() + 6) % 7), vixOf = (t) => (t.vix == null ? "none" : String(VIX.findIndex(([, a, b]) => t.vix >= a && t.vix < b)));
    const last = every.length ? day(every[every.length - 1].exit_date).getTime() : 0;
    const inSpan = (t) => !F.span || (/^\d{4}$/.test(F.span) ? t.exit_date.startsWith(F.span) : day(t.exit_date).getTime() > last - Number(F.span.slice(1)) * 864e5);
    const filters = h("div", { class: "row" },
      choose("day", "Weekday of entry", seen([["", "All days"], ...DAYS.map((d, i) => [String(i), d])], weekday)),
      choose("dte", "Days to expiry at entry", [["", "All"], ...[...new Set(every.map((t) => t.dte).filter((d) => d != null))].sort((a, b) => a - b).map((d) => [String(d), String(d)])]),
      choose("vix", "India VIX at entry", seen([["", "Any"], ...VIX.map(([t], i) => [String(i), t])], vixOf)),
      choose("span", "Period", [["", "Whole test"], ["d182", "Last 6 months"], ["d365", "Last 12 months"], ...years.map((y) => [y, y])]));
    const cost = (key, label) => { const amount = h("span", { class: "hint" }); const box = h("label", { class: "check" }, h("input", { type: "checkbox", checked: true, onchange: (event) => { F[key] = event.target.checked; draw(); } }), label, amount); box.amount = amount; return box; };
    const boxes = { slip: cost("slip", "Slippage"), tax: cost("tax", "Taxes and charges"), brk: cost("brk", "Brokerage") };
    const warn = h("p", { class: "warnbox", role: "status", hidden: true }), keep = h("section", { class: "sb-card" });
    const equity = h("div"), stats = h("div", { class: "sr-stats" }), win = h("div"), months = h("div", { class: "scroll" }), daily = h("div", { class: "scroll" }), hist = h("div"), fall = h("div"), fallWords = h("p", { class: "hint" }), groups = h("div", { class: "sr-groups" }), rows = h("div", { class: "sr-trades" });
    const yearPick = h("div", { class: "seg", role: "group", "aria-label": "Year" }, years.map((y) => h("button", { type: "button", text: y, onclick: () => { year = y; draw(); } })));
    const section = (key, name, ...inside) => h("section", { class: "sb-card", "data-part": key }, h("h3", { text: name }), inside);
    const NAV = [["over", "Overview"], ["months", "Year and month"], ["daily", "Daily"], ["spread", "Profit spread"], ["fall", "Drawdown"], ["when", "When it works"], ["trades", "Trades"]];
    const page = h("div", { class: "sr" },
      h("div", { class: "sb-head" }, h("button", { type: "button", text: "Change setup", onclick: actions.change }), h("div", {}, h("h2", { text: title }), h("p", { class: "hint", text: `${r.symbol} · ${r.period.start} to ${r.period.end}` })),
        h("button", { type: "button", text: "Compare", onclick: actions.compare }), h("button", { type: "button", text: "Download in Excel", onclick: actions.excel }), h("button", { type: "button", class: "primary", text: "Create algo", onclick: actions.algo })),
      h("section", { class: "sb-card" }, h("div", { class: "sr-filters" }, filters, h("div", { class: "sr-costs", role: "group", "aria-label": "Costs included" }, Object.values(boxes)))),
      warn, keep,
      h("nav", { class: "sr-nav", "aria-label": "Parts of the result" }, NAV.map(([key, name]) => h("button", { type: "button", text: name, onclick: () => $(`[data-part=${key}]`, page).scrollIntoView({ behavior: "smooth", block: "start" }) }))),
      section("over", "Profit over time", equity, win, stats), section("months", "Year and month", months),
      section("daily", "Daily profit and loss", yearPick, daily, h("div", { class: "sr-key" }, [["Loss", -1], ["Smaller loss", -0.2], ["Smaller profit", 0.2], ["Profit", 1]].map(([t, v]) => h("span", {}, h("i", { style: `background:${shade(v, 1)}` }), t)))),
      h("div", { class: "sb-two" }, section("spread", "How trades are spread", hist), section("fall", "Fall from the highest profit", fall, fallWords)),
      section("when", "When it works", groups), section("trades", "Trades", rows));

    function draw() {
      const list = every.filter((t) => (!F.day || weekday(t) === F.day) && (!F.dte || String(t.dte) === F.dte) && (!F.vix || vixOf(t) === F.vix) && inSpan(t)).map((t) => ({ ...t, kept: left(t) }));
      const kept = list.map((t) => t.kept), net = sum(kept), n = kept.length, costs = { slip: 0, tax: 0, brk: 0 };
      list.forEach((t) => Object.entries(parts(t)).forEach(([k, v]) => { costs[k] += v; }));
      const real = sum(list.map((t) => t.pnl)), gross = real + costs.slip + costs.tax + costs.brk, NAME = { slip: "slippage", tax: "taxes and charges", brk: "brokerage" };
      const out = Object.keys(NAME).filter((k) => !F[k]).map((k) => NAME[k]).join(" and "), top = Math.max(1, Math.abs(gross), ...Object.values(costs), Math.abs(real));
      Object.entries(boxes).forEach(([k, el]) => { el.amount.textContent = ` ${rs(-costs[k])}`; });
      warn.hidden = !out || !n;
      warn.textContent = `This result leaves out ${rs(net - real)} of ${out}. After all costs you ${real < 0 ? "lose" : "keep"} ${rs(Math.abs(real))}.`;
      const margin = mean(list.map((t) => t.margin).filter(Boolean));
      keep.replaceChildren(h("div", { class: "sr-keep" },
        h("div", {}, h("span", { class: "hint", text: out ? `Profit without ${out}` : "Profit after all costs" }), h("div", { class: `sr-net ${tone(net)}`, text: rs(net) }),
          h("span", { class: "hint", text: `${n} trade${n === 1 ? "" : "s"}${n < every.length ? ` of ${every.length}` : ""}${margin ? `, ${pct(net / margin * 100)} of the average margin of ${rs(margin)}` : ""}${running ? `. ${running} still open at the end, not counted` : ""}` })),
        h("div", {}, h("strong", { text: gross > 0 ? `Where ${rs(gross)} of profit before costs goes` : `No profit even before costs (${rs(gross)}); the costs came on top` }), Object.entries(costs).map(([k, v]) => bar(NAME[k].charAt(0).toUpperCase() + NAME[k].slice(1), v / top * 100, rs(-v), "var(--muted)")), bar(real < 0 ? "You lose" : "You keep", Math.abs(real) / top * 100, rs(real), colour(real)))));
      let run = 0, peak = 0, deep = 0, w = 0, l = 0, wins = 0, losses = 0, since = n ? day(list[0].entry_date).getTime() : 0, longest = 0;
      const curve = [], falls = [];
      list.forEach((t) => { run += t.kept; const at = day(t.exit_date).getTime(); if (run >= peak) { peak = run; since = at; } longest = Math.max(longest, at - since); curve.push(run); falls.push(run - peak); deep = Math.min(deep, run - peak);
        if (t.kept > 0) { w += 1; l = 0; } else { l += 1; w = 0; } wins = Math.max(wins, w); losses = Math.max(losses, l); });
      line(equity, list, curve, { label: "Running total of profit", height: 300, stroke: "var(--accent)", word: "Total so far" });
      line(fall, list, falls, { label: "Fall from the highest profit so far", height: 200, stroke: "var(--bad)", word: "Below the high" });
      fallWords.textContent = n ? `The deepest fall was ${rs(-deep)}; the longest wait for a new high was ${inr.format(Math.round(longest / 864e5))} days. Below, “Can you trust this result?” shows how deep it could go with the same trades in another order.` : "";
      const good = kept.filter((v) => v > 0), bad = kept.filter((v) => v <= 0), rate = n ? good.length / n * 100 : 0;
      win.replaceChildren(...(n ? [h("div", { class: "sr-split" }, h("span", { text: `Winning trades ${rate.toFixed(0)}%` }), h("span", { text: `Losing trades ${(100 - rate).toFixed(0)}%` })), h("div", { class: "sr-win" }, h("i", { style: `flex:${good.length || 0.01};background:var(--good)` }), h("i", { style: `flex:${bad.length || 0.01};background:var(--bad)` }))] : []));
      const stat = (k, v, cls) => h("div", {}, h("div", { class: "k", text: k }), h("div", { class: `v ${cls || ""}`, text: v }));
      const lost = -sum(bad);
      stats.replaceChildren(...(n ? [stat("Average win", good.length ? signed(mean(good)) : "–", "pos"), stat("Average loss", bad.length ? signed(mean(bad)) : "–", "neg"), stat("Average per trade", signed(net / n), tone(net)),
        stat("Biggest win", signed(Math.max(...kept)), tone(Math.max(...kept))), stat("Biggest loss", signed(Math.min(...kept)), tone(Math.min(...kept))), stat("Deepest fall", rs(deep), "neg"),
        stat("Profit for each ₹1 lost", lost > 0 ? `₹${(sum(good) / lost).toFixed(2)}` : "–"), stat("Profit against deepest fall", deep < 0 && net > 0 ? `${(net / -deep).toFixed(2)} times` : "–"),
        stat("Most wins in a row", wins), stat("Most losses in a row", losses), stat("Sharpe (whole test)", ratio(r.metrics.sharpe)), stat(`Calmar (whole test${(r.metrics.checks || {}).few_trades || (r.metrics.checks || {}).short_period ? ", a guide only" : ""})`, ratio(r.metrics.calmar)), stat("Entered again", list.filter((t) => t.entry_after).length + sum(list.map((t) => t.reentries || 0)))] : [h("p", { class: "hint", text: "No trade matches these filters." })]));
      const grid = years.map((y) => ({ y, m: MONTHS.map((_, i) => { const x = list.filter((t) => t.exit_date.startsWith(`${y}-${String(i + 1).padStart(2, "0")}`)); return x.length ? sum(x.map((t) => t.kept)) : null; }) }));
      const big = Math.max(1, ...grid.flatMap((g) => g.m.map((v) => Math.abs(v || 0))));
      months.replaceChildren(h("table", { class: "sr-months" }, h("thead", {}, h("tr", {}, ["Year", ...MONTHS, "Total"].map((t) => h("th", { text: t })))),
        h("tbody", {}, grid.map((g) => h("tr", {}, h("td", { text: g.y }), g.m.map((v) => h("td", { text: v == null ? "–" : inr.format(Math.round(v)), style: v == null ? null : `background:${shade(v, big * 1.6)}` })), h("td", { class: tone(sum(g.m)) }, h("strong", { text: rs(sum(g.m)) })))))));
      [...yearPick.children].forEach((b) => b.setAttribute("aria-pressed", String(b.textContent === year)));
      if (year) calendar(daily, list, year);
      spread(hist, list);
      const group = (name, key, order) => { const map = new Map(); list.forEach((t) => { const k = key(t); if (k != null) map.set(k, [...(map.get(k) || []), t.kept]); });
        const found = [...map].sort((a, b) => (order ? order(a[0]) - order(b[0]) : b[1].length - a[1].length)), most = Math.max(1, ...found.map(([, v]) => Math.abs(mean(v))));
        return h("div", {}, h("h4", { text: name }), found.map(([k, v]) => bar(k, Math.abs(mean(v)) / most * 100, `${signed(mean(v))} (${v.length})`, colour(mean(v)), `${v.length} trades, ${signed(sum(v))} in all`))); };
      groups.replaceChildren(...(n ? [group("Average by weekday of entry", (t) => DAYS[Number(weekday(t))], (d) => DAYS.indexOf(d)), group("Average by reason it closed", (t) => reason(t.exit)),
        group("Average by India VIX at entry", (t) => (t.vix == null ? null : VIX[Number(vixOf(t))][0]), (d) => VIX.findIndex(([x]) => x === d)), group("Average by trading days to expiry", (t) => (t.dte == null ? null : `${t.dte} day${t.dte === 1 ? "" : "s"}`), (d) => parseInt(d, 10))] : []));
      drawRows(list);
    }

    function drawRows(list) {
      const more = (t) => h("tr", { class: "sr-more", hidden: true }, h("td", { colspan: 10 }, h("p", {}, [t.contract, `net ${t.entry_price >= 0 ? "received" : "paid"} ₹${inr2.format(Math.abs(t.entry_price))} a unit`, `index at exit ${inr2.format(t.exit_price)}`,
        t.worst_pct != null ? `lowest ${pct(t.worst_pct, false)}, highest ${pct(t.best_pct)}` : "", t.partials ? `booked in steps: ${stepsText(t.partials)}` : "", t.adds ? `added: ${addsText(t.adds)}` : ""].filter(Boolean).join(" · ")),
        table([{ label: "Buy or Sell", get: (g) => (g.side === "BUY" ? "Buy" : "Sell"), tone: (g) => (g.side === "BUY" ? "pos" : "neg") }, { label: "Contract", get: (g) => (g.type === "FUT" ? "Futures" : `${inr.format(g.strike)} ${g.type}`) }, { label: "Expiry", get: (g) => g.expiry },
          { label: "Quantity", num: true, get: (g) => g.quantity }, { label: "Entered", get: (g) => g.entry_time }, { label: "Entry ₹", num: true, get: (g) => inr2.format(g.entry) }, { label: "Exit ₹", num: true, get: (g) => (g.exit == null ? "–" : inr2.format(g.exit)) },
          { label: "Before costs", num: true, get: (g) => (g.exit == null ? "–" : signed((g.exit - g.entry) * (g.side === "BUY" ? 1 : -1) * g.quantity)), tone: (g) => (g.exit == null ? "" : tone((g.exit - g.entry) * (g.side === "BUY" ? 1 : -1))) }], t.legs || [], "")));
      const HEAD = ["Entry", "Exit", "Profit or loss", "Before costs", "Costs", "Days to expiry", "India VIX", "Margin", "Closed by", ""], right = (i) => i > 1 && i < 8;
      rows.replaceChildren(list.length ? h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, HEAD.map((t, i) => h("th", { class: right(i) ? "num" : null, text: t })))),
        h("tbody", {}, list.slice().reverse().slice(0, shown).flatMap((t) => { const c = parts(t), all = c.slip + c.tax + c.brk, extra = more(t);
          const notes = [t.entry_after ? `entered again after ${t.entry_after === "stop" ? "stoploss" : "target"}` : "", t.legs_stopped ? `${t.legs_stopped} leg${t.legs_stopped === 1 ? "" : "s"} stopped out` : "", t.reentries ? `${t.reentries} leg re-entr${t.reentries === 1 ? "y" : "ies"}` : ""].filter(Boolean).join(", ");
          return [h("tr", {}, [t.entry_date, t.exit_date, rs(t.kept), rs(t.pnl + all), rs(-all), t.dte == null ? "–" : t.dte, t.vix == null ? "–" : t.vix.toFixed(1), rs(t.margin), reason(t.exit) + (notes ? ` (${notes})` : "")].map((v, i) => h("td", { class: right(i) ? `num ${i === 2 ? tone(t.kept) : ""}` : i === 8 ? "sr-why" : null, text: v })),
            h("td", {}, h("button", { type: "button", text: "Legs", "aria-expanded": "false", onclick: (event) => { extra.hidden = !extra.hidden; event.target.setAttribute("aria-expanded", String(!extra.hidden)); } }))), extra]; })))) : h("p", { class: "hint", text: "No trade matches these filters." }),
      ...(list.length > shown ? [h("div", { class: "row" }, h("button", { type: "button", text: `Show ${Math.min(100, list.length - shown)} more of ${list.length}`, onclick: () => { shown += 100; draw(); } }))] : []));
    }

    host.replaceChildren(page);
    const head = $(".top");
    page.style.setProperty("--sr-top", `${head ? head.getBoundingClientRect().bottom > 0 ? head.offsetHeight + (parseFloat(getComputedStyle(head).top) || 0) : 0 : 0}px`);
    draw();
    host.redraw = draw;
  }

  let width = 0, timer = null;
  window.addEventListener("resize", () => { clearTimeout(timer); timer = setTimeout(() => { const host = $("#bt-structure-result"); if (host && host.redraw && host.clientWidth && Math.abs(host.clientWidth - width) > 20) { width = host.clientWidth; host.redraw(); } }, 200); });

  // -- compare --------------------------------------------------------------------------------------------------------

  // Finished runs of this visit, and saved setups run over the same period, side by side.
  function comparer({ runs, saved, run }) {
    const COLOURS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"], picked = new Set();
    const list = h("div", { class: "sb-saved-list" }), out = h("div"), error = h("div", { class: "error", hidden: true });
    const dialog = h("dialog", { class: "sb-dialog", style: "width:min(1000px,96vw)", "aria-label": "Compare strategies" }, h("div", { class: "dialog-head" }, h("h2", { text: "Compare strategies" }), h("button", { type: "button", text: "Close", onclick: () => dialog.close() })),
      h("div", { class: "dialog-body" }, h("p", { class: "hint", text: "Tick up to 4. A saved setup runs over the period and costs on the setup page first." }), error, list, out));
    const say = (err) => { error.hidden = !err; error.textContent = err ? err.message : ""; };
    function draw() {
      const chosen = runs.filter((x) => picked.has(x.id));
      if (chosen.length < 2) { out.replaceChildren(h("p", { class: "hint", text: "Tick at least 2 results to compare them." })); return; }
      const chart = h("div", { class: "chart" }), legend = h("div", { class: "legend" }), closed = (x) => x.result.trades.filter((t) => !t.open);
      const FACTS = [["Profit after all costs", (x) => sum(closed(x).map((t) => t.pnl)), rs], ["Trades", (x) => closed(x).length, (v) => v], ["Winning trades", (x) => x.result.metrics.win_rate_pct, (v) => (v == null ? "–" : `${v}%`)],
        ["Average per trade", (x) => mean(closed(x).map((t) => t.pnl)), signed], ["Return on capital", (x) => x.result.metrics.total_return_pct, (v) => pct(v)], ["Max drawdown", (x) => x.result.metrics.max_drawdown_pct, (v) => pct(v, false)],
        ["Sharpe", (x) => x.result.metrics.sharpe, ratio], ["Calmar", (x) => x.result.metrics.calmar, ratio],
        ["Average margin", (x) => mean(closed(x).map((t) => t.margin || 0)), rs], ["Costs", (x) => -sum(closed(x).map((t) => (t.charges || 0) + (t.slippage || 0))), rs], ["Period", (x) => `${x.result.period.start} to ${x.result.period.end}`, (v) => v]];
      const spans = new Set(chosen.map((x) => `${x.result.period.start} ${x.result.period.end}`));
      out.replaceChildren(...(spans.size > 1 ? [h("p", { class: "warnbox", text: "These ran over different periods, so their totals do not compare fairly." })] : []),
        h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th"), chosen.map((x) => h("th", { class: "num", text: x.name })))), h("tbody", {}, FACTS.map(([name, get, fmt]) => h("tr", {}, h("td", { text: name }), chosen.map((x) => h("td", { class: "num", text: fmt(get(x)) }))))))), h("h3", { text: "Account value" }), legend, chart);
      const days = [...new Set(chosen.flatMap((x) => x.result.equity.map((p) => p[0])))].sort();
      drawChart(chart, legend, chosen.map((x, n) => { const at = new Map(x.result.equity); let v = null; return { name: x.name, color: COLOURS[n], points: days.map((d) => { if (at.has(d)) v = at.get(d); return [d, v]; }).filter((p) => p[1] != null || n) }; }));
    }
    const line_ = (name, note, box, button) => h("div", { class: "sb-saved-row" }, box, h("div", {}, h("strong", { text: name }), h("span", { class: "hint", text: note })), button);
    async function load() {
      say(null);
      let setups = [];
      try { setups = (await saved()).filter((s) => s.setup.underlying); } catch (err) { say(err); }
      const rows = runs.map((x) => line_(x.name, `${x.result.trades.length} trades · ${x.result.period.start} to ${x.result.period.end}`, h("input", { type: "checkbox", "aria-label": x.name, checked: picked.has(x.id), onchange: (event) => {
        if (event.target.checked && picked.size >= 4) { event.target.checked = false; say(new Error("Untick one first: at most 4 at a time.")); return; }
        if (event.target.checked) picked.add(x.id); else picked.delete(x.id);
        say(null); draw(); } })));
      const more = setups.map((s) => line_(s.name, "Saved setup", null, h("button", { type: "button", text: "Run", onclick: async (event) => {
        const b = event.target; b.disabled = true; b.textContent = "Running…"; say(null);
        try { const made = await run(s); if (picked.size < 4) picked.add(made.id); await load(); } catch (err) { say(err); b.disabled = false; b.textContent = "Run"; } } })));
      list.replaceChildren(...rows, ...more, ...(rows.length + more.length ? [] : [h("p", { class: "hint", text: "Run a backtest or save a setup first." })]));
      draw();
    }
    return { open: async () => { if (!dialog.isConnected) document.body.append(dialog); runs.slice(0, 2).forEach((x) => { if (picked.size < 2) picked.add(x.id); }); if (!dialog.open) dialog.showModal(); await load(); } };
  }

  return { show, comparer };
};
