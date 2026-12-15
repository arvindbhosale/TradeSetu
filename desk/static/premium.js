// @ts-check
// Likely option premium if the index (or future) moves to a price: Pro Scalper shows it at the chart cursor and
// for a waiting index level. It is an estimate, not a quote.
//
// How: each strike's implied volatility is read back from its live price in the chain (Black-76 on the
// forward, which put-call parity at the ATM strike gives, so no interest rate or dividend guess is needed).
// Time to expiry runs on a trading-day clock: every session left counts 1, today's remaining minutes count
// 0.8 x minutes/375 (about a fifth of a day's movement happens overnight), all over 252. Calendar days price
// a same-day expiry about 2.4x too cheap. The IV used at the new price sits between "the strike keeps its IV"
// and "the IV moves with the price along today's smile", with at least ±8% around it, and that spread is the
// range shown. Pure functions, no DOM: tests in tests/js/premium.test.mjs.

const SESSION_OPEN = 9 * 60 + 15, SESSION_CLOSE = 15 * 60 + 30, SESSION_MIN = 375;
const INTRADAY_SHARE = 0.8, DAYS_A_YEAR = 252, MIN_BAND = 0.08;
const MIN_YEARS = (INTRADAY_SHARE * 1) / SESSION_MIN / DAYS_A_YEAR;   // one trading minute

/** Standard normal CDF (Abramowitz-Stegun 7.1.26 erf, error under 1.5e-7). */
export function cdf(x) {
  const z = Math.abs(x) / Math.SQRT2, t = 1 / (1 + 0.3275911 * z);
  const erf = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-z * z);
  return x >= 0 ? 0.5 * (1 + erf) : 0.5 * (1 - erf);
}

/** Black-76 price of a CE or PE on forward ``f`` (interest left out: weeks to expiry, a few paise). */
export function price(kind, f, k, years, iv) {
  const intrinsic = kind === "ce" ? Math.max(0, f - k) : Math.max(0, k - f);
  if (!(years > 0) || !(iv > 0) || !(f > 0) || !(k > 0)) return intrinsic;
  const sd = iv * Math.sqrt(years), d1 = (Math.log(f / k) + sd * sd / 2) / sd, d2 = d1 - sd;
  return kind === "ce" ? f * cdf(d1) - k * cdf(d2) : k * cdf(-d2) - f * cdf(-d1);
}

/** The IV that gives ``premium``; null when the premium is at or under its intrinsic value (no time value to read). */
export function impliedVol(kind, premium, f, k, years) {
  const intrinsic = kind === "ce" ? Math.max(0, f - k) : Math.max(0, k - f);
  if (!(premium > intrinsic + 0.025) || !(years > 0)) return null;
  let lo = 0.005, hi = 5;
  if (price(kind, f, k, years, hi) < premium) return null;
  for (let i = 0; i < 80; i++) {
    const mid = (lo + hi) / 2;
    if (price(kind, f, k, years, mid) < premium) lo = mid; else hi = mid;
  }
  return (lo + hi) / 2;
}

/** Minutes past midnight in India for a Date. */
export function istMinutes(when) {
  const m = (when.getUTCHours() * 60 + when.getUTCMinutes() + 330) % 1440;
  return m + when.getUTCSeconds() / 60;
}

/**
 * Years to expiry on the trading-day clock. ``sessionsLeft`` = trading sessions after today up to and including
 * the expiry day (0 on expiry day); ``todayTrading`` = whether today has a session; ``minutes`` = minutes past
 * midnight IST. The expiry is taken at 15:30.
 */
export function yearsLeft(sessionsLeft, todayTrading, minutes) {
  let today = 0;
  if (todayTrading) {
    if (minutes < SESSION_OPEN) today = 1;                   // tonight's gap is still to come, then the full session
    else today = INTRADAY_SHARE * Math.max(0, SESSION_CLOSE - minutes) / SESSION_MIN;
  }
  return Math.max(MIN_YEARS, (today + Math.max(0, sessionsLeft || 0)) / DAYS_A_YEAR);
}

/** Minutes of trading left today (0 when closed). */
export function minutesLeftToday(todayTrading, minutes) {
  if (!todayTrading || minutes >= SESSION_CLOSE) return 0;
  return SESSION_CLOSE - Math.max(SESSION_OPEN, minutes);
}

/** Middle of bid and ask when both are there and sane, else the last price. */
export function mark(q) {
  if (!q) return null;
  if (q.bid > 0 && q.ask > 0 && q.ask >= q.bid && (q.ask - q.bid) <= Math.max(1, 0.1 * q.ask)) return (q.bid + q.ask) / 2;
  return q.ltp > 0 ? q.ltp : null;
}

/**
 * The forward for this expiry from put-call parity: K + CE - PE at the strike where CE and PE are closest.
 * ``rows`` = [{strike, ce: number|null, pe: number|null}] premiums. Null when no strike has both.
 */
export function forwardOf(rows) {
  let best = null;
  for (const r of rows) {
    if (!(r.ce > 0) || !(r.pe > 0)) continue;
    const gap = Math.abs(r.ce - r.pe);
    if (!best || gap < best.gap) best = { gap, f: r.strike + r.ce - r.pe };
  }
  return best ? best.f : null;
}

/**
 * Today's smile: IV against log-moneyness ln(K/F), read from the out-of-the-money side of each strike (CE at or
 * above the forward, PE below; the in-the-money side is mostly intrinsic and reads badly). Sorted by moneyness.
 */
export function smileOf(rows, f, years) {
  const pts = [];
  for (const r of rows) {
    const kind = r.strike >= f ? "ce" : "pe", other = kind === "ce" ? "pe" : "ce";
    let iv = impliedVol(kind, r[kind], f, r.strike, years);
    if (iv == null) iv = impliedVol(other, r[other], f, r.strike, years);
    if (iv != null) pts.push({ m: Math.log(r.strike / f), iv });
  }
  return pts.sort((a, b) => a.m - b.m);
}

/** IV at a log-moneyness: straight lines between the read points, flat beyond the ends. */
export function ivAt(smile, m) {
  if (!smile.length) return null;
  if (m <= smile[0].m) return smile[0].iv;
  const last = smile[smile.length - 1];
  if (m >= last.m) return last.iv;
  for (let i = 1; i < smile.length; i++) {
    const a = smile[i - 1], b = smile[i];
    if (m <= b.m) return a.iv + (b.iv - a.iv) * (m - a.m) / ((b.m - a.m) || 1);
  }
  return last.iv;
}

const tick = (v) => Math.max(0.05, Math.round(v * 20) / 20);

/**
 * Build the estimator from a chain snapshot.
 *   rows:   [{strike, ce: premium|null, pe: premium|null}]
 *   chartNow: the chart instrument's price now (spot or future), so a cursor price maps onto the forward
 *   sessionsLeft, todayTrading, minutes: as in yearsLeft
 * Returns null when the chain has no prices to read IV from; else { forward, years, at(kind, strike, level, laterMin) }.
 */
export function estimator({ rows, chartNow, sessionsLeft, todayTrading, minutes }) {
  const years = yearsLeft(sessionsLeft, todayTrading, minutes);
  const f = forwardOf(rows);
  if (f == null || !(chartNow > 0)) return null;
  const smile = smileOf(rows, f, years);
  if (smile.length < 2) return null;
  const forward = f, basis = forward - chartNow;
  const leftToday = minutesLeftToday(todayTrading, minutes);
  /**
   * Likely premium of ``kind`` ``strike`` if the chart reaches ``level``: now, and ``laterMin`` minutes later when
   * that is still within today's session. { mid, low, high, iv, later }.
   */
  function at(kind, strike, level, laterMin = 60) {
    const f2 = level + basis;
    if (!(f2 > 0) || !(strike > 0)) return null;
    const stay = ivAt(smile, Math.log(strike / forward)), move = ivAt(smile, Math.log(strike / f2));
    if (stay == null || move == null) return null;
    const iv = (stay + move) / 2, band = Math.max(Math.abs(stay - move) / 2, MIN_BAND * iv);
    const out = {
      mid: tick(price(kind, f2, strike, years, iv)),
      low: tick(price(kind, f2, strike, years, Math.max(0.01, iv - band))),
      high: tick(price(kind, f2, strike, years, iv + band)),
      iv, later: /** @type {number|null} */ (null),
    };
    if (laterMin > 0 && leftToday > laterMin) {
      const t2 = yearsLeft(sessionsLeft, todayTrading, Math.max(minutes, SESSION_OPEN) + laterMin);
      out.later = tick(price(kind, f2, strike, t2, iv));
    }
    return out;
  }
  return { forward, years, at };
}

/** The strike a leg would trade with the chart at ``level``: its fixed strike, or ATM at that level ± its offset. */
export function strikeAt(level, step, follow, otm, fixed, kind) {
  if (!follow && fixed != null) return fixed;
  if (!(step > 0)) return null;
  const atm = Math.round(level / step) * step;
  return atm + (kind === "ce" ? otm : -otm) * step;
}
