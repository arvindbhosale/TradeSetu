"""Ready-made option strategies for the Option Simulator, and the picker that chooses their strikes for a risk : reward.

A strategy is a list of legs whose strikes are counted from the at-the-money strike by one to three distances. The
picker prices every strike of one expiry once, works out profit and loss at expiry for every combination of distances,
and keeps the ones closest to the risk : reward asked for. ``Simulator.build_strategy`` feeds it prices; nothing here
reads a price or places an order.

Risk : reward is written 1 : reward, as on the page. Where the loss (or the profit) has no fixed limit there is no true
ratio, so it is counted one of two ways, always said on the page:

* ``move``: at expiry, with the index anywhere within N times its expected move (one standard deviation);
* ``stop``: the loss is the stoploss in rupees the person will use.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from .options import RATE, bs_price

MAX_STRIKES = 40              # strikes each side of the money in the price table
MAX_DISTANCE = 25             # largest single distance, in table strikes
CLOSE_ENOUGH = 0.05           # a ratio within 5% of the one asked for counts as met
MIN_SOLD = 1.0                # an option worth less than this is not sold: the premium would not cover its charges
ALTERNATIVES = 4
MOVES = (1.0, 1.5, 2.0, 3.0)  # how many expected moves an open-ended loss may be counted at
RR_MIN, RR_MAX = 0.05, 20.0
# Where a loss or profit is counted only up to a move, the main strikes stay within this share of that move. A strike
# at its very edge would show almost no loss there (a flattering ratio) while the real loss starts just beyond it.
INSIDE = 0.75
CHANCE_STEP = 3.0             # chances of profit within 3 points count as the same; then the more usual distances win
QUANTILES = 400


@dataclass(frozen=True)
class Strategy:
    key: str
    name: str
    group: str                                   # neutral / bullish / bearish
    legs: Callable[..., list[tuple]]             # distances -> [(side, kind, distance from ATM, lots)]
    params: dict = field(default_factory=dict)   # distance -> (smallest, usual size in expected moves)
    open_risk: bool = False
    open_reward: bool = False
    credit: bool = False                         # only worth opening when money comes in (ratio spreads, Batman)
    about: str = ""


def _mirror(fn):
    """The same strategy the other way up: calls become puts and strikes above the money go below it."""
    return lambda **p: [(side, "PE" if kind == "CE" else "CE", -n, lots) for side, kind, n, lots in fn(**p)]


def _both(fn):
    """A call side and its mirror image in puts."""
    return lambda **p: fn(**p) + _mirror(fn)(**p)


def _call_spread(first):
    second = "S" if first == "B" else "B"
    return lambda k, w: [(first, "CE", k, 1), (second, "CE", k + w, 1)]


def _jade(a, k, w):
    return [("S", "PE", -a, 1), ("S", "CE", k, 1), ("B", "CE", k + w, 1)]


def _ratio(k, w):
    return [("B", "CE", k, 1), ("S", "CE", k + w, 2)]


def _back_ratio(k, w):
    return [("S", "CE", k, 1), ("B", "CE", k + w, 2)]


def _butterfly(k, w):
    return [("B", "CE", k, 1), ("S", "CE", k + w, 2), ("B", "CE", k + 2 * w, 1)]


def _risk_reversal(a, k):
    return [("S", "PE", -a, 1), ("B", "CE", k, 1)]


def _one(side):
    return lambda k: [(side, "CE", k, 1)]


_K, _W = (1, 1.0), (1, 0.6)
_ANY = (-6, 0.0)              # a directional leg may start a little in the money

STRATEGIES: dict[str, Strategy] = {s.key: s for s in (
    # ---- neutral
    Strategy("short_straddle", "Short Straddle", "neutral", _both(lambda: [("S", "CE", 0, 1)]), open_risk=True,
             about="Sell the at-the-money call and put. Earns if the index stays near the strike."),
    Strategy("long_straddle", "Long Straddle", "neutral", _both(lambda: [("B", "CE", 0, 1)]), open_reward=True,
             about="Buy the at-the-money call and put. Earns on a big move either way."),
    Strategy("short_strangle", "Short Strangle", "neutral", _both(_one("S")), {"k": _K}, open_risk=True,
             about="Sell a call above and a put below the index. Earns if it stays between them."),
    Strategy("long_strangle", "Long Strangle", "neutral", _both(_one("B")), {"k": _K}, open_reward=True,
             about="Buy a call above and a put below the index. Cheaper than a straddle, needs a bigger move."),
    Strategy("long_iron_condor", "Long Iron Condor", "neutral", _both(_call_spread("B")), {"k": (1, 0.5), "w": _W},
             about="Buy a strangle and sell a wider one. Earns on a big move either way, loss and profit both fixed."),
    Strategy("short_iron_condor", "Short Iron Condor", "neutral", _both(_call_spread("S")), {"k": _K, "w": _W},
             about="Sell a strangle and buy a wider one as cover. Earns if the index stays in a range, loss fixed."),
    Strategy("short_iron_butterfly", "Short Iron Butterfly", "neutral",
             _both(lambda w: [("S", "CE", 0, 1), ("B", "CE", w, 1)]), {"w": (1, 1.0)},
             about="Sell the at-the-money straddle and buy cover on both sides. Earns near the strike, loss fixed."),
    Strategy("long_iron_butterfly", "Long Iron Butterfly", "neutral",
             _both(lambda w: [("B", "CE", 0, 1), ("S", "CE", w, 1)]), {"w": (1, 1.0)},
             about="Buy the at-the-money straddle and sell a strangle. Earns on a move either way, both sides fixed."),
    Strategy("double_plateau", "Double Plateau", "neutral",
             _both(lambda k, w, p: [("B", "CE", k, 1), ("S", "CE", k + w, 1), ("S", "CE", k + w + p, 1), ("B", "CE", k + 2 * w + p, 1)]),
             {"k": (1, 0.4), "w": (1, 0.4), "p": (1, 0.3)},
             about="A call condor above and a put condor below. Earns if the index settles in one of two zones, loss fixed."),
    Strategy("jade_lizard", "Jade Lizard", "neutral", _jade, {"a": _K, "k": _K, "w": (1, 0.3)}, open_risk=True,
             about="Sell a put and a call spread above. Little or no loss on a rise; a big fall loses heavily."),
    Strategy("reverse_jade_lizard", "Reverse Jade Lizard", "neutral", _mirror(_jade), {"a": _K, "k": _K, "w": (1, 0.3)},
             open_risk=True, about="Sell a call and a put spread below. Little or no loss on a fall; a big rise loses heavily."),
    Strategy("call_ratio_spread", "Call Ratio Spread", "neutral", _ratio, {"k": (0, 0.6), "w": (1, 0.35)}, open_risk=True,
             credit=True, about="Buy one call, sell two higher ones. Best at the sold strike; a big rise loses without limit."),
    Strategy("put_ratio_spread", "Put Ratio Spread", "neutral", _mirror(_ratio), {"k": (0, 0.6), "w": (1, 0.35)}, open_risk=True,
             credit=True, about="Buy one put, sell two lower ones. Best at the sold strike; a big fall loses heavily."),
    Strategy("batman", "Batman", "neutral", _both(_ratio), {"k": (0, 0.6), "w": (1, 0.35)}, open_risk=True, credit=True,
             about="A call ratio spread and a put ratio spread together. Best at either sold strike; big moves lose heavily."),
    # ---- bullish
    Strategy("buy_call", "Buy Call", "bullish", _one("B"), {"k": _ANY}, open_reward=True,
             about="Earns on a rise; the most you lose is the premium."),
    Strategy("sell_put", "Sell Put", "bullish", _mirror(_one("S")), {"k": (-6, 0.8)}, open_risk=True,
             about="Earns the premium if the index holds above the strike; a big fall loses heavily."),
    Strategy("bull_call_spread", "Bull Call Spread", "bullish", _call_spread("B"), {"k": _ANY, "w": (1, 0.8)},
             about="Buy a call, sell a higher one. A cheaper way to trade a rise, loss and profit both fixed."),
    Strategy("bull_put_spread", "Bull Put Spread", "bullish", _mirror(_call_spread("S")), {"k": (-6, 0.5), "w": _W},
             about="Sell a put, buy a lower one. Earns if the index holds up, loss fixed."),
    Strategy("call_back_ratio", "Call Ratio Back Spread", "bullish", _back_ratio, {"k": _ANY, "w": (1, 0.5)}, open_reward=True,
             about="Sell one call, buy two higher ones. Earns on a big rise, loss fixed."),
    Strategy("bullish_butterfly", "Bullish Butterfly", "bullish", _butterfly, {"k": (0, 0.2), "w": (1, 0.6)},
             about="A call butterfly above the index. Small cost, earns if the index settles near the middle strike."),
    Strategy("bullish_risk_reversal", "Risk Reversal (bullish)", "bullish", _risk_reversal, {"a": _K, "k": _K}, open_risk=True,
             open_reward=True, about="Sell a put to pay for a call. Earns on a rise; a big fall loses heavily."),
    # ---- bearish
    Strategy("buy_put", "Buy Put", "bearish", _mirror(_one("B")), {"k": _ANY}, open_reward=True,
             about="Earns on a fall; the most you lose is the premium."),
    Strategy("sell_call", "Sell Call", "bearish", _one("S"), {"k": (-6, 0.8)}, open_risk=True,
             about="Earns the premium if the index stays below the strike; a big rise loses without limit."),
    Strategy("bear_put_spread", "Bear Put Spread", "bearish", _mirror(_call_spread("B")), {"k": _ANY, "w": (1, 0.8)},
             about="Buy a put, sell a lower one. A cheaper way to trade a fall, loss and profit both fixed."),
    Strategy("bear_call_spread", "Bear Call Spread", "bearish", _call_spread("S"), {"k": (-6, 0.5), "w": _W},
             about="Sell a call, buy a higher one. Earns if the index stays down, loss fixed."),
    Strategy("put_back_ratio", "Put Ratio Back Spread", "bearish", _mirror(_back_ratio), {"k": _ANY, "w": (1, 0.5)},
             open_reward=True, about="Sell one put, buy two lower ones. Earns on a big fall, loss fixed."),
    Strategy("bearish_butterfly", "Bearish Butterfly", "bearish", _mirror(_butterfly), {"k": (0, 0.2), "w": (1, 0.6)},
             about="A put butterfly below the index. Small cost, earns if the index settles near the middle strike."),
    Strategy("bearish_risk_reversal", "Risk Reversal (bearish)", "bearish", _mirror(_risk_reversal), {"a": _K, "k": _K},
             open_risk=True, open_reward=True, about="Sell a call to pay for a put. Earns on a fall; a big rise loses without limit."),
)}


def clean_basis(raw) -> dict | None:
    """How an open-ended loss or profit is counted, as sent by the page; None when nothing was sent."""
    if not raw:
        return None
    if not isinstance(raw, dict) or raw.get("kind") not in ("move", "stop"):
        raise ValueError("Count the loss at a move of the index, or at your stoploss.")
    try:
        move, amount = float(raw.get("move") or 2), float(raw.get("amount") or 0)
    except (TypeError, ValueError):
        raise ValueError("The move and the stoploss must be numbers.") from None
    if not 0.5 <= move <= 4:
        raise ValueError("The move must be 0.5 to 4 times the expected move.")
    if raw["kind"] == "stop" and not (math.isfinite(amount) and amount > 0):
        raise ValueError("Type your stoploss in rupees.")
    return {"kind": raw["kind"], "move": move, "amount": amount, "open_risk": raw.get("open_risk", True) is not False}


@dataclass
class Table:
    """Prices of one expiry at one minute: ``price[kind][i]`` is the option ``i - size`` table strikes from the money."""

    atm: float
    gap: float                   # points between two strikes of the table
    spot: float
    years: float
    price: dict                  # {"CE": array, "PE": array}; nan = no usable price
    iv: dict

    @property
    def size(self) -> int:
        return (len(self.price["CE"]) - 1) // 2

    def strike(self, n):
        return self.atm + n * self.gap

    def clean(self) -> Table:
        """Drop prices that cannot be right beside their neighbours: a call must not cost more than one at a lower
        strike, nor a put more than one at a higher strike. A stale trade would otherwise look like a free profit."""
        for kind, way in (("CE", 1), ("PE", -1)):
            p, mid = self.price[kind], self.size
            for direction in (1, -1):
                last, i = p[mid], mid + direction
                while 0 <= i < len(p):
                    cheaper = direction == way          # further out of the money
                    gone = p[i] > last if cheaper else p[i] < last
                    if gone:
                        p[i] = math.nan
                    elif not math.isnan(p[i]):
                        last = p[i]
                    i += direction
        return self


def _payoff(strikes, prices, sides, kinds, x):
    """P&L per unit at expiry. ``strikes``/``prices``: (combinations, legs); ``x``: (combinations, points)."""
    out = np.zeros(x.shape)
    for j, (q, kind) in enumerate(zip(sides, kinds, strict=True)):
        k = strikes[:, j:j + 1]
        value = np.maximum(x - k, 0) if kind == "CE" else np.maximum(k - x, 0)
        out += q * (value - prices[:, j:j + 1])
    return out


def pick(strategy: Strategy, table: Table, rr: float | None, basis: dict | None, unit: int, params: dict | None = None) -> dict | None:
    """The distances whose risk : reward is closest to 1 : ``rr`` (with no ``rr``, the usual ones). Among those close
    enough the best chance of profit wins, then the most usual distances. ``params`` fixes the distances. None when no combination has both a possible
    profit and a possible loss at these prices."""
    size, names = table.size, list(strategy.params)
    if params is not None:
        axes = [np.array([params[n]]) for n in names]
    else:
        expected = table.spot * _atm_vol(table) * math.sqrt(table.years) / table.gap
        reach = int(min(MAX_DISTANCE, max(6, math.ceil(2.2 * expected))))
        axes = [np.arange(strategy.params[n][0], reach + 1) for n in names]
    mesh = {n: g.ravel() for n, g in zip(names, np.meshgrid(*axes, indexing="ij"), strict=True)} if names else {}
    count = len(next(iter(mesh.values()))) if mesh else 1
    legs = strategy.legs(**mesh)
    offsets = np.stack([np.broadcast_to(np.asarray(n), (count,)) for _, _, n, _ in legs], axis=1)
    sides = [lots if side == "B" else -lots for side, _, _, lots in legs]
    kinds = [kind for _, kind, _, _ in legs]
    ok = (np.abs(offsets) <= size).all(axis=1)
    index = np.clip(offsets, -size, size) + size
    prices = np.stack([table.price[kind][index[:, j]] for j, kind in enumerate(kinds)], axis=1)
    ivs = np.stack([table.iv[kind][index[:, j]] for j, kind in enumerate(kinds)], axis=1)
    ok &= ~np.isnan(prices).any(axis=1)
    if params is None:
        for j, q in enumerate(sides):
            if q < 0:
                ok &= ~(prices[:, j] < MIN_SOLD)
    if not ok.any():
        return None
    offsets, prices, ivs = offsets[ok], prices[ok], ivs[ok]
    mesh = {n: v[ok] for n, v in mesh.items()}
    strikes = table.strike(offsets)
    # The page reads the expected move from the leg nearest the index; do the same so both show one ratio.
    near = np.argmin(np.abs(strikes - table.spot), axis=1)
    vol = ivs[np.arange(len(ivs)), near]
    sd = vol * math.sqrt(table.years)
    best, worst = _extremes(strategy, table.spot, strikes, prices, sides, kinds, sd, basis)
    stopped = strategy.open_risk and basis is not None and basis["kind"] == "stop"
    risk = np.full(len(best), basis["amount"] / unit) if stopped else -worst
    good = (best > 0) & (risk > 0) & (worst < 0)
    if strategy.credit and params is None:
        net = -(prices * np.array(sides)).sum(axis=1)
        if (good & (net >= 0)).any():
            good &= net >= 0
    if basis is not None and params is None and (strategy.open_risk or strategy.open_reward) and not stopped:
        edge = max(INSIDE * basis["move"] * table.spot * _atm_vol(table) * math.sqrt(table.years) / table.gap, 1.0)
        # Cover bought beyond a sold strike (a lizard's wing) may lie further out.
        main = [j for j, q in enumerate(sides) if q < 0 or strategy.open_reward]
        good &= (np.abs(offsets[:, main]) <= edge).all(axis=1)
    if not good.any():
        return None
    keep = np.flatnonzero(good)
    ratio = best[keep] / risk[keep]
    expected = table.spot * _atm_vol(table) * math.sqrt(table.years) / table.gap
    unusual = np.zeros(len(keep))
    if params is None:
        for n in names:
            low, usual = strategy.params[n]
            unusual += np.abs(mesh[n][keep] - max(round(usual * expected), low))
    off = np.abs(np.log(ratio / rr)) if rr else unusual
    limit = math.log(1 + CLOSE_ENOUGH) if rr else 0.0
    fits = off <= max(limit, off.min() + 1e-9)
    keep, ratio, off, unusual = keep[fits], ratio[fits], off[fits], unusual[fits]
    chance = _chance(table.spot, strikes[keep], prices[keep], sides, kinds, sd[keep], RATE * table.years)
    order = np.lexsort((off, unusual, np.floor((chance.max() - chance) / CHANCE_STEP)))
    out, seen = [], set()
    for i in order:
        j = keep[i]
        first = int(mesh[names[0]][j]) if names else 0
        if first in seen:
            continue
        seen.add(first)
        out.append({"params": {n: int(mesh[n][j]) for n in names}, "rr": round(float(ratio[i]), 2), "pop": round(float(chance[i]), 1),
                    "legs": [{"side": s, "kind": kind, "strike": float(strikes[j, m]), "offset": int(offsets[j, m]), "lots": lots,
                              "price": float(prices[j, m])} for m, (s, kind, _, lots) in enumerate(legs)]})
    if len(out) > ALTERNATIVES:                   # the best one, then an even spread of the rest
        rest = out[1:]
        out = out[:1] + [rest[round(i * (len(rest) - 1) / (ALTERNATIVES - 2))] for i in range(ALTERNATIVES - 1)]
    return {"best": out[0], "others": out[1:]}


def _atm_vol(table: Table) -> float:
    mid = [v for v in (table.iv["CE"][table.size], table.iv["PE"][table.size]) if v and not math.isnan(v)]
    return sum(mid) / len(mid) if mid else 0.14


def _extremes(strategy, spot, strikes, prices, sides, kinds, sd, basis):
    """Best and worst P&L per unit. P&L at expiry is straight between strikes, so the strikes and the ends are enough."""
    n = len(strikes)
    open_ended = strategy.open_risk or strategy.open_reward
    # A fixed-limit profit is counted within 3 expected moves (at least 3%), like Risk : reward on the page.
    band = (basis["move"] if basis else 2.0) * sd if open_ended else np.maximum(3 * sd, 0.03)
    low, high = (spot * np.exp(-band))[:, None], (spot * np.exp(band))[:, None]
    inside = _payoff(strikes, prices, sides, kinds, np.concatenate([np.clip(strikes, low, high), low, high], axis=1))
    best = inside.max(axis=1)
    if strategy.open_risk:
        return best, inside.min(axis=1)
    ends = np.concatenate([strikes, np.full((n, 1), 0.01), np.full((n, 1), spot * 10)], axis=1)
    return best, _payoff(strikes, prices, sides, kinds, ends).min(axis=1)


def _chance(spot, strikes, prices, sides, kinds, sd, drift: float) -> np.ndarray:
    """Chance (%) of any profit at expiry, on evenly likely index levels of the same distribution the page uses."""
    out = np.zeros(len(strikes))
    z = _normal_levels()
    for at in range(0, len(strikes), 500):
        part = slice(at, at + 500)
        s = sd[part][:, None]
        x = spot * np.exp(drift - s * s / 2 + s * z[None, :])
        out[part] = (_payoff(strikes[part], prices[part], sides, kinds, x) > 0).mean(axis=1) * 100
    return out


_LEVELS: list = []


def _normal_levels() -> np.ndarray:
    if not _LEVELS:
        x = np.linspace(-6, 6, 24001)
        cdf = np.array([0.5 * (1 + math.erf(v / math.sqrt(2))) for v in x])
        _LEVELS.append(np.interp((np.arange(QUANTILES) + 0.5) / QUANTILES, cdf, x))
    return _LEVELS[0]


def shape(strategy: Strategy) -> list[list[float]]:
    """The payoff at expiry as a small picture: [across 0..1, height -1..1] points, 0 = no profit or loss. Drawn with
    the usual distances at even volatility."""
    spot, vol, years, gap = 100.0, 0.16, 0.08, 0.5
    size = MAX_STRIKES
    price = {k: np.array([bs_price(spot, spot + i * gap, years, vol, k) for i in range(-size, size + 1)]) for k in ("CE", "PE")}
    flat = np.full(2 * size + 1, vol)
    table = Table(spot, gap, spot, years, price, {"CE": flat, "PE": flat})
    expected = spot * vol * math.sqrt(years) / gap
    params = {n: max(round(usual * expected), low) for n, (low, usual) in strategy.params.items()}
    legs = strategy.legs(**params)
    strikes = np.array([[table.strike(n) for _, _, n, _ in legs]])
    prices = np.array([[price[kind][n + size] for _, kind, n, _ in legs]])
    sides, kinds = [q if s == "B" else -q for s, _, _, q in legs], [k for _, k, _, _ in legs]
    reach = max(2.0 * expected * gap, float(np.abs(strikes - spot).max()) + 0.6 * expected * gap)
    xs = np.unique(np.concatenate([[spot - reach, spot + reach], strikes[0]]))
    ys = _payoff(strikes, prices, sides, kinds, xs[None, :])[0]
    points = []
    for i, (x, y) in enumerate(zip(xs, ys, strict=True)):
        if i and ys[i - 1] * y < 0:               # the breakeven, so the green and red areas meet on the line
            points.append((xs[i - 1] + (x - xs[i - 1]) * -ys[i - 1] / (y - ys[i - 1]), 0.0))
        points.append((x, y))
    top = float(np.abs(ys).max()) or 1.0
    return [[round(float((x - spot + reach) / (2 * reach)), 4), round(float(y) / top, 4)] for x, y in points]


def catalogue() -> list[dict]:
    return [{"key": s.key, "name": s.name, "group": s.group, "about": s.about, "open_risk": s.open_risk, "open_reward": s.open_reward,
             "fixed_strikes": not s.params, "shape": shape(s)} for s in STRATEGIES.values()]
