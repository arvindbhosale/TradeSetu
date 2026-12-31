"use strict";
// The P&L line of an algo's trade, from its entry to now or its close. app.js calls window.deskAlgoPnl with its helpers.
window.deskAlgoPnl = (tools) => {
  const { h, inr, inr2, tone, table } = tools;
  const NS = "http://www.w3.org/2000/svg", MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  const svg = (tag, attrs, ...inside) => { const el = document.createElementNS(NS, tag); Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v)); el.append(...inside.map(String)); return el; };
  const money = (v) => (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + inr.format(Math.abs(Math.round(v)));
  const short = (v) => { const a = Math.abs(v), sign = v < 0 ? "−" : ""; return sign + "₹" + (a >= 1e7 ? `${+(a / 1e7).toFixed(2)}Cr` : a >= 1e5 ? `${+(a / 1e5).toFixed(2)}L` : inr.format(a)); };
  const day = (at) => `${Number(at.slice(8, 10))} ${MONTHS[Number(at.slice(5, 7)) - 1]}`;
  const when = (at) => `${day(at)}, ${at.slice(11, 16)}`;

  function steps(lo, hi, count) {
    const raw = (hi - lo) / count || 1, base = 10 ** Math.floor(Math.log10(raw)), step = [1, 2, 2.5, 5, 10].find((m) => m * base >= raw) * base, out = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + step / 1e6; v += step) out.push(Math.abs(v) < step / 1e6 ? 0 : v);
    return out;
  }

  // x is trading minutes, so nights and holidays take no room.
  function draw(host, line, { height, priceName, legend }) {
    const pts = line.points, W = Math.max(280, Math.round(host.clientWidth)), H = height;
    const priced = priceName ? pts.filter((p) => p.price != null) : [], withPrice = priced.length > 1 && W >= 520;     // no room for a second scale on a phone
    if (legend) legend.hidden = !withPrice;
    const pad = { l: 62, r: withPrice ? 58 : 14, t: 12, b: 24 }, end = Math.max(1, line.count - 1);
    const values = pts.map((p) => p.pnl), span = Math.max(...values, 0) - Math.min(...values, 0) || 1;
    const lo = Math.min(...values, 0) - span * 0.06, hi = Math.max(...values, 0) + span * 0.06;
    const x = (i) => pad.l + (i / end) * (W - pad.l - pad.r), y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Profit and loss from ${when(pts[0].at)} to ${when(line.last.at)}, now ${money(line.last.pnl)}` });
    steps(lo, hi, H < 200 ? 3 : 5).forEach((v) => root.append(svg("line", { class: "grid", x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v) }),
      svg("text", { x: pad.l - 8, y: y(v) + 4, "text-anchor": "end" }, short(v))));

    // One day: clock times. Several: a line where each day starts, with its date where there is room.
    const label = (at, text, first) => root.append(svg("text", { x: at, y: H - 6, "text-anchor": first ? "start" : "middle" }, text));
    if (line.days.length > 1) {
      let free = -Infinity;
      line.days.forEach((d, n) => {
        const at = x(d.start);
        if (n && (W - pad.l - pad.r) / line.days.length > 8) root.append(svg("line", { class: "grid", x1: at, x2: at, y1: pad.t, y2: H - pad.b }));
        if (at >= free && at < W - pad.r - 18) { label(at, day(d.day), !n); free = at + 58; }
      });
    } else {
      const count = Math.min(W < 520 ? 3 : 6, pts.length);
      for (let k = 0; k < count; k += 1) { const p = pts[Math.round((k / Math.max(1, count - 1)) * (pts.length - 1))]; root.append(svg("text", { x: x(p.i), y: H - 6, "text-anchor": !k ? "start" : k === count - 1 ? "end" : "middle" }, p.at.slice(11, 16))); }
    }

    // Each unbroken stretch: profit shaded green, loss red, the line on top.
    const runs = []; pts.forEach((p) => { if (!runs.length || p.gap) runs.push([]); runs[runs.length - 1].push(p); });
    const path = (list, at, value) => list.map((p, k) => `${k ? "L" : "M"}${x(p.i).toFixed(1)},${at(value(p)).toFixed(1)}`).join("");
    runs.forEach((run) => {
      [[(v) => Math.max(v, 0), "var(--good)"], [(v) => Math.min(v, 0), "var(--bad)"]].forEach(([keep, fill]) => root.append(svg("path", {
        d: `${path(run, y, (p) => keep(p.pnl))}L${x(run[run.length - 1].i).toFixed(1)},${y(0).toFixed(1)}L${x(run[0].i).toFixed(1)},${y(0).toFixed(1)}Z`, fill, opacity: 0.15 })));
    });
    root.append(svg("line", { x1: pad.l, x2: W - pad.r, y1: y(0), y2: y(0), stroke: "var(--muted)", "stroke-width": 1 }));
    if (withPrice) {
      const all = priced.map((p) => p.price), room = (Math.max(...all) - Math.min(...all)) * 0.08 || 1, p0 = Math.min(...all) - room, p1 = Math.max(...all) + room;
      const y2 = (v) => pad.t + (1 - (v - p0) / (p1 - p0)) * (H - pad.t - pad.b);
      steps(p0, p1, H < 200 ? 3 : 5).forEach((v) => root.append(svg("text", { x: W - pad.r + 8, y: y2(v) + 4 }, (p1 >= 1000 ? inr : inr2).format(v))));
      root.append(svg("path", { d: path(priced, y2, (p) => p.price), fill: "none", stroke: "var(--muted)", "stroke-width": 1.2, "stroke-dasharray": "2 3" }));
    }
    runs.forEach((run) => root.append(svg("path", { d: path(run, y, (p) => p.pnl), fill: "none", stroke: "var(--accent)", "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" })));
    const final = pts[pts.length - 1];
    root.append(svg("circle", { cx: x(final.i), cy: y(final.pnl), r: 3.5, fill: "var(--accent)", stroke: "var(--surface)", "stroke-width": 1.5 }));

    // The figures under the pointer are drawn inside the chart: a page tooltip would sit behind the Details window.
    const cross = svg("line", { class: "cross", y1: pad.t, y2: H - pad.b, visibility: "hidden" }), dot = svg("circle", { r: 4, fill: "var(--accent)", stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" });
    const tip = svg("g", { class: "pnl-tip", visibility: "hidden" });
    root.append(cross, dot, tip);
    root.addEventListener("pointermove", (event) => {
      const box = root.getBoundingClientRect(), i = (((event.clientX - box.left) / box.width) * W - pad.l) / (W - pad.l - pad.r) * end;
      const p = pts.reduce((a, b) => (Math.abs(b.i - i) < Math.abs(a.i - i) ? b : a)), px = x(p.i);
      const words = [when(p.at), `P&L ${money(p.pnl)}`, ...(priceName && p.price != null ? [`${priceName} ${inr2.format(p.price)}`] : [])];
      const w = Math.max(...words.map((t) => t.length)) * 6.6 + 18, left = px + w + 12 > W ? Math.max(0, px - w - 10) : px + 10;
      tip.replaceChildren(svg("rect", { x: left, y: pad.t, width: w, height: words.length * 16 + 10, rx: 7 }), ...words.map((t, k) => svg("text", { x: left + 9, y: pad.t + 17 + k * 16 }, t)));
      cross.setAttribute("x1", px); cross.setAttribute("x2", px); dot.setAttribute("cx", px); dot.setAttribute("cy", y(p.pnl));
      [cross, dot, tip].forEach((el) => el.setAttribute("visibility", "visible"));
    });
    root.addEventListener("pointerleave", () => [cross, dot, tip].forEach((el) => el.setAttribute("visibility", "hidden")));
    host.replaceChildren(root);
  }

  // The chart fits its box and is drawn again when the box changes width (a hidden tab opens, a phone turns).
  function chart(line, options) {
    const host = h("div", { class: "chart pnl-line" });
    let width = 0;
    new ResizeObserver(() => { if (host.clientWidth && host.clientWidth !== width) { width = host.clientWidth; draw(host, line, options); } }).observe(host);
    host.style.minHeight = `${options.height}px`;
    return host;
  }

  function summary(line) {
    const shut = line.trade && line.trade.closed, at = (p) => h("small", { text: ` ${when(p.at)}` });
    return h("p", { class: "pnl-sum" },
      h("span", {}, shut ? "Closed at " : "Now ", h("b", { class: tone(line.last.pnl), text: money(line.last.pnl) }), at(line.last)),
      h("span", {}, "Highest ", h("b", { class: tone(line.high.pnl), text: money(line.high.pnl) }), at(line.high)),
      h("span", {}, "Lowest ", h("b", { class: tone(line.low.pnl), text: money(line.low.pnl) }), at(line.low)));
  }

  // On an algo's card in the list.
  function card(line) {
    if (!line) return null;
    return h("div", { class: "pnl-card" }, h("h4", { text: "Overall P&L since entry" }), summary(line), line.count > 1 ? chart(line, { height: 150 }) : h("p", { class: "hint", text: "The chart starts with the next minute." }));
  }

  // In Details: any trade of the algo, the price beside it, and each day's end.
  function detail(line, { priceName, open, pick }) {
    const trades = line.trades, title = h("h3", { text: "Overall P&L from entry to exit" });
    if (!line.count) {
      return h("section", {}, title, h("p", { class: "hint", text: open ? "The first point is recorded within a minute while the market is open and the desk is running." : "Nothing recorded yet. It starts when the algo opens its next position." }));
    }
    const late = Math.round((new Date(`${line.points[0].at.replace(" ", "T")}:00Z`) - new Date(`${line.trade.opened.replace(" ", "T")}:00Z`)) / 60000) > 10;
    const legend = h("div", { class: "legend", hidden: true }, h("span", {}, h("i", { class: "pnl-key" }), "P&L"), h("span", {}, h("i", { class: "price-key" }), `${priceName} (right scale)`));
    return h("section", {}, title,
      trades.length > 1 ? h("label", { class: "pnl-pick" }, "Trade ", h("select", { onchange: (e) => pick(e.target.value) }, trades.map((t) => h("option", { value: t.key, selected: t.key === line.trade.key,
        text: `${when(t.opened)} ${t.closed ? `to ${when(t.closed)}` : "(open)"}` })))) : null,
      summary(line),
      legend,
      line.count > 1 ? chart(line, { height: 280, priceName, legend }) : null,
      h("p", { class: "hint", text: "The whole trade, once a minute in market hours: open positions at their price then, plus what is already booked, less charges paid so far. Nights and holidays are left out. "
        + (line.points.some((p) => p.gap) ? "A break in the line means the desk was not running or had no prices. " : "")
        + (late ? `Recording started ${when(line.points[0].at)}; the trade was opened ${when(line.trade.opened)}.` : "") }),
      line.days.length > 1 ? h("div", { class: "scroll" }, table([
        { label: "Date", get: (d) => day(d.day) }, { label: "P&L at day end", num: true, get: (d) => money(d.end), tone: (d) => tone(d.end) },
        { label: "Change in the day", num: true, get: (d) => money(d.change), tone: (d) => tone(d.change) },
        { label: "Highest", num: true, get: (d) => money(d.high), tone: (d) => tone(d.high) }, { label: "Lowest", num: true, get: (d) => money(d.low), tone: (d) => tone(d.low) }],
        line.days.slice().reverse(), "")) : null);
  }

  // Sharpe and Calmar of the algo's own daily results (desk/algoratios.py), beside its backtest's.
  const ratio = (v) => (v == null ? "–" : v.toFixed(2)), share = (v) => (v == null ? "–" : `${v.toFixed(1)}%`);
  const count = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const deeper = (r) => r.deeper_fall ? `Its worst fall (${share(r.max_drawdown_pct)}) is already deeper than any in its backtest (${share(r.backtest.max_drawdown_pct)}).` : null;

  function ratioLine(r) {
    if (!r) return "–";
    const bt = r.backtest, test = bt ? ` (backtest ${ratio(bt.sharpe)} · ${ratio(bt.calmar)}${r.rules_changed ? ", settings changed since" : ""})` : "";
    const own = r.ready ? `${ratio(r.sharpe)} · ${ratio(r.calmar)}` : `after ${r.min_days} trading days, ${r.days} so far`;
    return h("span", {}, own + test, r.deeper_fall ? h("span", { class: "neg", text: " Worst fall deeper than the backtest's." }) : null);
  }

  function ratios(r) {
    if (!r) return null;
    const bt = r.backtest, soon = `after ${r.min_days} days`, said = (v, show) => (r.ready ? show(v) : soon);
    const rows = [
      ["Sharpe", said(r.sharpe, ratio), bt && ratio(bt.sharpe)], ["Calmar", said(r.calmar, ratio), bt && ratio(bt.calmar)],
      ["Yearly return", said(r.cagr_pct, share), bt && share(bt.cagr_pct)], ["Worst fall from a high", share(r.max_drawdown_pct), bt && share(bt.max_drawdown_pct)],
      ["Trades closed", String(r.trades), bt && String(bt.trades)], ["From", r.first || "not started", bt && bt.start], ["To", r.last || "–", bt && bt.end]];
    const notes = [], note = (cls, text) => notes.push(h("li", { class: cls, text }));
    if (!r.ready) note("", `Sharpe, Calmar and yearly return are shown after ${r.min_days} finished trading days (${r.days} so far). Fewer say nothing about the strategy.`);
    if (!r.capital) note("warn", "No capital to measure against yet: it is taken from the margin of the first trade that closes after this update.");
    if (deeper(r)) note("warn", `${deeper(r)} Stop and look at why before it trades on.`);
    if (r.ready && r.sharpe_range) {
      note(r.against === "worse" ? "warn" : "", `${r.days} finished days are few for a Sharpe: the strategy's real one is somewhere between ${r.sharpe_range[0]} and ${r.sharpe_range[1]} (19 times in 20).`
        + ({ worse: ` The backtest's ${ratio(bt && bt.sharpe)} is above that range: it is doing worse than the backtest, by more than chance explains.`, same: ` The backtest's ${ratio(bt && bt.sharpe)} is inside that range, so the difference can be chance.`,
          better: ` The backtest's ${ratio(bt && bt.sharpe)} is below that range: it is doing better than the backtest so far.` }[r.against] || ""));
    }
    if (r.ready && r.trades < r.min_trades) note("warn", `Only ${count(r.trades, "closed trade")}: under ${r.min_trades}, a few of them decide these figures.`);
    if (bt && r.rules_changed) note("warn", `The settings were changed on ${r.rules_changed}, so the backtest is of other settings, and the algo's own figures mix both.`);
    else if (r.rules_changed) note("warn", `The settings were changed on ${r.rules_changed}: these figures mix the results before and after.`);
    if (bt && bt.short) note("warn", "The backtest had under 30 trades or covered under a year: its Sharpe and Calmar are a guide only.");
    if (!bt) note("", "No backtest to compare with: algos made with Create algo on a backtest result keep its figures.");
    if (r.unpriced) note("warn", `${count(r.unpriced, "day")} with a position held had no recorded price (the desk was off). Falls on ${r.unpriced === 1 ? "that day" : "those days"} are not seen.`);
    if (r.from_later) note("", "Earlier days are left out: a position was held then without its price being recorded each day.");
    return h("section", { class: "algo-ratios" }, h("h3", { text: bt ? "Results against the backtest" : "Sharpe and Calmar" }),
      h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, h("th"), h("th", { class: "num", text: "This algo" }), bt ? h("th", { class: "num", text: "Backtest" }) : null)),
        h("tbody", {}, rows.map(([name, own, test]) => h("tr", {}, h("td", { text: name }), h("td", { class: "num", text: own }), bt ? h("td", { class: "num", text: test }) : null))))),
      h("ul", { class: "checklist" }, notes),
      h("p", { class: "hint", text: (r.capital ? `Measured on ₹${inr.format(Math.round(r.capital))} (${r.basis}). ` : "") + `Finished days only, after charges, with open positions at the day's last price. Sharpe is the return above ${r.safe_rate_pct}% a year for the ups and downs taken; Calmar is the yearly return ÷ the worst fall.` }));
  }

  return { card, detail, ratios, ratioLine };
};
