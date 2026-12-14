"""Buy any NIFTY / SENSEX / BANKNIFTY option from the Telegram bot, step by step or in one line, and change a
Pro Scalper trade's stoploss and target from the chat.

Step by step: index → CE/PE → expiry → strike (ATM ± 4 with their ask, or type any strike) → lots → buy now or
when the premium reaches a price → stoploss → target → move the stoploss to cost at +N points → a confirmation
with the exact contract and prices. One line: ``/buy nifty 24500 ce 2 above 180 sl 20 tgt 60 cost 20`` (``at 180``
/ ``below 150`` / ``now``; a line with the strike and no entry buys now; anything else left out is asked). A
premium entry is a Pro Scalper trigger on the option's own price: it waits, buys once when the premium gets
there, and ends at the square-off time. Pro Scalper places the order, so
every Pro Scalper limit applies (armed, daily loss limit, lots), and it watches the stoploss, the target and the
move to cost while the desk runs. Only buying is offered: no option writing from a phone.

Typed answers are read only while the bot is waiting for one (a strike, lots, a level); otherwise digits are
taken as the PIN. With a PIN set and orders locked, 🟢 Buy asks for the PIN before the first step.
"""

from __future__ import annotations

import contextlib
import re
import uuid
from datetime import datetime

BUY_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")
STEPS = ("index", "kind", "expiry", "contract", "lots", "entry", "stop", "target", "to_cost")
DRAFT_SECONDS = 600
QUESTION = {"strike": "strike", "lots": "number of lots", "stop": "stoploss", "target": "target",
            "to_cost": "profit at which the stoploss moves to cost"}


def _day(expiry: str) -> str:
    with contextlib.suppress(ValueError):
        return datetime.strptime(expiry, "%Y-%m-%d").strftime("%d %b")
    return expiry


def parse_level(text: str) -> dict | None:
    """'20' or '20 pts' → premium points; '₹1500' / 'rs 1500' → rupees on the trade; None when not a level."""
    t = text.strip().lower().replace(",", "")
    rupees = t.startswith(("₹", "rs")) or t.endswith(("rs", "rupees", "₹"))
    number = re.search(r"\d+(\.\d+)?", t)
    if not number:
        return None
    value = float(number.group())
    if value <= 0:
        return None
    return {"unit": "rupees" if rupees else "premium", "value": value}


def parse_entry(text: str, direction: str | None = None) -> dict | None:
    """'180' / '₹180' → buy when the premium reaches 180 (direction from the price now unless given)."""
    number = re.fullmatch(r"(?:₹|rs\.?)?\s*(\d+(\.\d+)?)", text.strip().lower().replace(",", ""))
    if not number or float(number.group(1)) <= 0:
        return None
    return {"level": float(number.group(1)), "direction": direction}


class BuyBuilder:
    """Mixed into TelegramControl: uses its send/_button/_confirm_buttons/_quote/scalper/mode."""

    _draft: dict | None = None
    _waiting: dict | None = None     # {"step": ...} or {"edit": "stop"|"target", "id": ..., "symbol": ...}

    # -- the draft ------------------------------------------------------------------------------------------------
    def _fresh_draft(self) -> dict:
        self._draft = {"id": uuid.uuid4().hex[:8], "until": self._wall() + DRAFT_SECONDS}
        return self._draft

    def _live_draft(self, draft_id: str | None = None) -> dict | None:
        d = self._draft
        if not d or d["until"] < self._wall() or (draft_id and d["id"] != draft_id):
            return None
        return d

    def _pick(self, label: str, field: str, value) -> dict:
        return self._button(label, {"kind": "b", "field": field, "value": value, "draft": self._draft["id"]}, DRAFT_SECONDS)

    def cmd_buy(self, rest: str = "") -> None:
        if self.scalper is None:
            self.send("Pro Scalper is not available on this desk, so the bot cannot buy.")
            return
        draft = self._fresh_draft()
        if rest.strip():
            problem = self._parse_line(draft, rest)
            if problem:
                self._draft = None
                self.send(problem + "\nExample: /buy nifty 24500 ce 2 sl 20 tgt 60 cost 20")
                return
        self._next()

    def _parse_line(self, draft: dict, rest: str) -> str | None:
        words = rest.lower().replace(",", " ").split()
        strike, expiry_word, i = None, None, 0
        keys = {"sl": "stop", "stop": "stop", "stoploss": "stop", "tgt": "target", "target": "target",
                "cost": "to_cost", "lots": "lots", "lot": "lots", "exp": "expiry", "expiry": "expiry",
                "at": "entry", "above": "entry", "below": "entry", "when": "entry", "@": "entry"}
        while i < len(words):
            w = words[i]
            if w.upper() in BUY_INDICES:
                draft["index"] = w.upper()
            elif w in ("ce", "pe"):
                draft["kind"] = w
            elif w == "now":
                draft["entry"] = None
            elif w in keys and i + 1 < len(words):
                field, value = keys[w], words[i + 1]
                i += 1
                if field == "entry":
                    entry = parse_entry(value, w if w in ("above", "below") else None)
                    if not entry:
                        return f"Entry “{value}” must be a premium price, for example above 180."
                    draft["entry"] = entry
                elif field == "expiry":
                    expiry_word = value
                elif field == "lots":
                    if not value.isdigit() or not 1 <= int(value) <= 50:
                        return f"Lots “{value}” must be a whole number from 1 to 50."
                    draft["lots"] = int(value)
                elif field == "to_cost":
                    level = parse_level(value) if value not in ("off", "no") else None
                    draft["to_cost"] = level["value"] if level else None
                else:
                    if field == "target" and value in ("none", "no", "off"):
                        draft["target"] = None
                    else:
                        level = parse_level(value)
                        if not level:
                            return f"“{value}” is not a {QUESTION[field]}."
                        draft[field] = level
            elif re.fullmatch(r"\d+(\.\d+)?", w):
                if float(w) >= 1000 and strike is None:
                    strike = float(w)
                elif w.isdigit() and 1 <= int(w) <= 50 and "lots" not in draft:
                    draft["lots"] = int(w)
                else:
                    return f"I did not understand “{w}”."
            else:
                return f"I did not understand “{w}”."
            i += 1
        if strike is not None:
            if "index" not in draft or "kind" not in draft:
                return "Say the index and CE or PE with the strike."
            expiries = self._expiries(draft["index"])
            if expiry_word in (None, "nearest", "near", "this"):
                draft["expiry"] = expiries[0]
            elif expiry_word in ("next", "2"):
                if len(expiries) < 2:
                    return "There is no next expiry listed."
                draft["expiry"] = expiries[1]
            else:
                found = next((e for e in expiries if _day(e).replace(" ", "").lower() == expiry_word.replace(" ", "")), None)
                if not found:
                    return f"Expiry “{expiry_word}”: say nearest, next, or a date like 9dec."
                draft["expiry"] = found
            problem = self._set_strike(draft, strike)
            if problem:
                return problem
            draft.setdefault("entry", None)              # a full line with no entry price buys now, as before
        return None

    def _expiries(self, index: str) -> list[str]:
        return self.scalper.chain(index, around=2)["expiries"][:3]

    def _set_strike(self, draft: dict, strike: float) -> str | None:
        rows, _ = self.scalper._rows_for(draft["index"])
        want = draft["kind"].upper()
        contract = next((r for r in rows if r["type"] == want and r["expiry"] == draft["expiry"]
                         and float(r["strike"]) == float(strike)), None)
        if contract is None:
            return f"{draft['index']} has no {strike:g} {want} for {_day(draft['expiry'])}."
        self.scalper._remember(contract)
        draft["contract"] = {"key": f"{contract['exchange']}:{contract['tradingsymbol']}",
                             "tradingsymbol": contract["tradingsymbol"], "strike": float(contract["strike"]),
                             "lot_size": int(contract.get("lot_size") or 1), "tick": float(contract.get("tick_size") or 0.05)}
        return None

    # -- asking the next thing --------------------------------------------------------------------------------------
    def _next(self) -> None:
        draft = self._live_draft()
        if draft is None:
            self.send("That buy has expired. Tap 🟢 Buy to start again.")
            return
        step = next((s for s in STEPS if s not in draft), None)
        self._waiting = None
        try:
            if step is None:
                self._waiting = None
                self._buy_confirm(draft)
            else:
                getattr(self, f"_ask_{step}")(draft)
        except Exception as exc:  # noqa: BLE001 - say it, never stay silent
            self._draft = None
            self.send(f"Nothing was sent: {self._why(exc)}")

    def _head_of(self, draft: dict) -> str:
        parts = [draft.get("index"), draft.get("kind", "").upper() or None,
                 _day(draft["expiry"]) if draft.get("expiry") else None,
                 f"{draft['contract']['strike']:g}" if draft.get("contract") else None,
                 f"{draft['lots']} lot{'s' if draft['lots'] > 1 else ''}" if draft.get("lots") else None]
        return f"{self._head()} BUY " + " · ".join(p for p in parts if p)

    def _ask_index(self, draft: dict) -> None:
        self.send(f"{self._head()} BUY: which index?", [[self._pick(n, "index", n) for n in BUY_INDICES]])

    def _ask_kind(self, draft: dict) -> None:
        self.send(f"{self._head_of(draft)}\nCE or PE?", [[self._pick("CE", "kind", "ce"), self._pick("PE", "kind", "pe")]])

    def _ask_expiry(self, draft: dict) -> None:
        expiries = self._expiries(draft["index"])
        self.send(f"{self._head_of(draft)}\nWhich expiry?", [[self._pick(_day(e), "expiry", e) for e in expiries]])

    def _ask_contract(self, draft: dict) -> None:
        chain = self.scalper.chain(draft["index"], draft["expiry"], around=4)
        kind = draft["kind"]
        buttons = []
        for row in chain["rows"]:
            view = row.get(kind)
            if not view:
                continue
            price = view.get("ask") or view.get("ltp")
            mark = " ATM" if float(row["strike"]) == float(chain["atm"]) else ""
            buttons.append(self._pick(f"{row['strike']:g}{mark} · ₹{price:,.1f}" if price else f"{row['strike']:g}{mark}",
                                      "strike", row["strike"]))
        spot = f" at {chain['spot']:,.2f}" if chain.get("spot") else ""
        self._waiting = {"step": "strike"}
        self.send(f"{self._head_of(draft)}\n{draft['index']}{spot}. Pick the strike (price = ask now), or type any "
                  f"strike, for example {chain['atm'] + 3 * chain['step']:g}.",
                  [buttons[i:i + 3] for i in range(0, len(buttons), 3)])

    def _ask_lots(self, draft: dict) -> None:
        self._waiting = {"step": "lots"}
        lot = draft["contract"]["lot_size"]
        self.send(f"{self._head_of(draft)} ({draft['contract']['tradingsymbol']})\nHow many lots? (1 lot = {lot}) "
                  f"Or type a number.", [[self._pick(str(n), "lots", n) for n in (1, 2, 3, 5, 10)]])

    def _price_now(self, draft: dict) -> float | None:
        quote = self._quote(draft["contract"]["key"])
        return quote.get("ask") or quote.get("ltp")

    def _ask_entry(self, draft: dict) -> None:
        self._waiting = {"step": "entry"}
        quote = self._quote(draft["contract"]["key"])
        ask, ltp = quote.get("ask") or quote.get("ltp"), quote.get("ltp")
        now = f" Last ₹{ltp:,.2f}, ask ₹{ask:,.2f}." if ltp and ask else ""
        self.send(f"{self._head_of(draft)}\nBuy now, or wait for a premium price?{now}\nType a price like "
                  f"{round((ltp or 100) * 1.1):g} to buy when the premium reaches it, or above 180 / below 150.",
                  [[self._pick("Buy now" + (f" (₹{ask:,.1f})" if ask else ""), "entry", None)]])

    def _ask_stop(self, draft: dict) -> None:
        self._waiting = {"step": "stop"}
        ask = self._price_now(draft)
        now = f" Ask now ₹{ask:,.2f}." if ask else ""
        self.send(f"{self._head_of(draft)}\nStoploss: premium points below your buy price.{now} Or type points, or "
                  f"rupees on the trade like ₹1500.",
                  [[self._pick(f"{n} pts" + (f" (₹{ask - n:,.1f})" if ask and ask > n else ""), "stop",
                               {"unit": "premium", "value": n}) for n in (10, 15, 20, 30)][i:i + 2] for i in (0, 2)])

    def _ask_target(self, draft: dict) -> None:
        self._waiting = {"step": "target"}
        ask = self._price_now(draft)
        self.send(f"{self._head_of(draft)}\nTarget: premium points above your buy price. Or type points or ₹, or "
                  f"tap No target.",
                  [[self._pick(f"{n} pts" + (f" (₹{ask + n:,.1f})" if ask else ""), "target",
                               {"unit": "premium", "value": n}) for n in (20, 30, 40, 60)][i:i + 2] for i in (0, 2)]
                  + [[self._pick("No target", "target", None)]])

    def _ask_to_cost(self, draft: dict) -> None:
        self._waiting = {"step": "to_cost"}
        self.send(f"{self._head_of(draft)}\nMove the stoploss to cost (buy price plus charges) when the premium is up "
                  f"how many points? Or type a number.",
                  [[self._pick(f"+{n}", "to_cost", n) for n in (10, 20, 30)] + [self._pick("Off", "to_cost", None)]])

    # -- answers ----------------------------------------------------------------------------------------------------
    def _builder_tap(self, action: dict) -> None:
        draft = self._live_draft(action.get("draft"))
        if draft is None:
            self.send("That buy has expired or a newer one started. Tap 🟢 Buy to start again.")
            return
        self._apply(draft, action["field"], action["value"])

    def _apply(self, draft: dict, field: str, value) -> None:
        if field == "index":
            for later in STEPS[1:]:
                draft.pop(later, None)
            draft["index"] = value
        elif field == "kind":
            draft["kind"] = value
            draft.pop("contract", None)
        elif field == "expiry":
            draft["expiry"] = value
            draft.pop("contract", None)
        elif field == "strike":
            problem = self._set_strike(draft, float(value))
            if problem:
                self.send(problem + " Pick or type another strike.")
                self._waiting = {"step": "strike"}
                return
        else:
            draft[field] = value
        self._next()

    def _typed(self, text: str) -> None:
        waiting, self._waiting = self._waiting, None
        if "edit" in waiting:
            self._typed_edit(waiting, text)
            return
        draft = self._live_draft()
        if draft is None:
            self.send("That buy has expired. Tap 🟢 Buy to start again.")
            return
        step, t = waiting["step"], text.strip().lower()
        if step == "strike":
            number = re.fullmatch(r"\d+(\.\d+)?", t)
            if not number:
                self._waiting = waiting
                self.send("Type a strike as a number, for example 24650.")
                return
            self._apply(draft, "strike", float(t))
        elif step == "lots":
            if not t.isdigit() or not 1 <= int(t) <= 50:
                self._waiting = waiting
                self.send("Type the lots as a whole number from 1 to 50.")
                return
            self._apply(draft, "lots", int(t))
        elif step == "entry":
            if t in ("now", "buy now"):
                self._apply(draft, "entry", None)
                return
            words = t.split()
            direction = words[0] if words and words[0] in ("above", "below", "at", "when") else None
            entry = parse_entry(" ".join(words[1:]) if direction else t,
                                direction if direction in ("above", "below") else None)
            if not entry:
                self._waiting = waiting
                self.send("Type a premium price, for example 180, above 180 or below 150. Or Now.")
                return
            self._apply(draft, "entry", entry)
        elif step == "to_cost":
            if t in ("off", "no", "none", "0"):
                self._apply(draft, "to_cost", None)
                return
            level = parse_level(t)
            if not level or level["unit"] != "premium":
                self._waiting = waiting
                self.send("Type premium points, for example 20, or Off.")
                return
            self._apply(draft, "to_cost", level["value"])
        else:
            if step == "target" and t in ("none", "no", "off", "0"):
                self._apply(draft, "target", None)
                return
            level = parse_level(t)
            if not level:
                self._waiting = waiting
                self.send(f"Type the {QUESTION[step]} as premium points (20) or rupees (₹1500).")
                return
            self._apply(draft, step, level)

    # -- the confirmation -------------------------------------------------------------------------------------------
    def _buy_confirm(self, draft: dict) -> None:
        contract = draft["contract"]
        key, lots = contract["key"], draft["lots"]
        blocks = self.scalper.ticket({"mode": self.mode, "kind": draft["kind"], "key": key, "lots": lots,
                                      "action": "buy"}).get("blocks") or []
        if blocks:
            self._draft = None
            self.send("Nothing was sent: " + " ".join(blocks))
            return
        ask = self._price_now(draft)
        if not ask:
            self._draft = None
            self.send(f"No price for {contract['tradingsymbol']} right now. Nothing was sent.")
            return
        quantity = lots * contract["lot_size"]
        from .telegramcontrol import _rs, _tick_round

        entry = draft.get("entry")
        if entry:
            ltp = self._quote(key).get("ltp")
            if not ltp:
                self._draft = None
                self.send(f"No last price for {contract['tradingsymbol']} right now. Nothing was sent.")
                return
            level = entry["level"]
            direction = entry.get("direction") or ("above" if level > ltp else "below")
            if (direction == "above" and ltp >= level) or (direction == "below" and ltp <= level):
                self._draft = None
                self.send(f"The premium is already {direction} {_rs(level)} (last {_rs(ltp)}). Nothing was sent. "
                          f"Buy now, or pick a price it has not reached.")
                return
            entry = {"level": level, "direction": direction}
            ask = level                                   # levels below are shown from the entry price

        def level(spec, sign):
            if not spec:
                return "none"
            if spec["unit"] == "rupees":
                return f"{_rs(spec['value'])} on the trade"
            return f"{spec['value']:g} pts (about {_rs(ask + sign * spec['value'])})"

        cost = draft["to_cost"]
        cap = _tick_round(ask * 1.05, contract["tick"], "up")
        if entry:
            when = (f"WAIT, then buy when the premium goes {'above' if entry['direction'] == 'above' else 'down to'} "
                    f"{_rs(entry['level'])} (last {_rs(ltp)}) · about {_rs(entry['level'] * quantity)}\n"
                    f"If it is not reached, it is cancelled at the square-off time.\n")
        else:
            when = f"ask now {_rs(ask)} · about {_rs(ask * quantity)}\n"
        text = (f"{self._head()}: BUY {lots} lot{'s' if lots > 1 else ''} ({quantity}) {contract['tradingsymbol']}\n"
                f"{draft['index']} {_day(draft['expiry'])} {contract['strike']:g} {draft['kind'].upper()} · "
                f"{when}"
                f"Stoploss {level(draft['stop'], -1)}\nTarget {level(draft['target'], 1)}\n"
                f"Stoploss to cost: {f'when up {cost:g} pts (about {_rs(ask + cost)})' if cost else 'off'}\n"
                f"Pro Scalper places it and will not pay more than {_rs(cap)}.")
        do = {"kind": "preset", "key": key, "type": draft["kind"], "lots": lots, "stop": draft["stop"],
              "target": draft["target"], "cap": cap, "name": "Telegram buy", "to_cost": cost, "entry": entry,
              # kept so a Yes that meets the PIN lock can ask again after the PIN, without the steps
              "draft": {k: v for k, v in draft.items() if k not in ("id", "until")}}
        self._draft = None
        self.send(text + "\n\nTap Yes, buy within 60 s.", self._confirm_buttons(do, "Yes, buy"))

    # -- changing a trade's stoploss and target ----------------------------------------------------------------------
    def _ask_edit(self, action: dict) -> None:
        position = next((p for p in self.scalper.view(self.mode)["positions"] if p["id"] == action["id"]), None)
        if position is None or position["state"] != "open":
            self.send("That trade is not open any more.")
            return
        field = action["field"]
        spec = position.get(field) or {}
        unit_word = {"points": "index points", "rupees": "₹ on the trade", "premium": "premium points"}
        now = f"₹{position[f'{field}_level']:,.2f}" if spec.get("unit") == "premium" and position.get(f"{field}_level") \
            else f"{spec['value']:g} {unit_word.get(spec.get('unit'), '')}".strip() if spec else "none"
        word = "stoploss" if field == "stop" else "target"
        self._waiting = {"edit": field, "id": position["id"], "symbol": position["tradingsymbol"]}
        self.send(f"{position['tradingsymbol']}: bought at ₹{position['avg']:,.2f}, last ₹{position['ltp'] or 0:,.2f}, "
                  f"{word} now {now}.\n"
                  f"Type the new {word} as a premium price, for example "
                  f"{round((position['ltp'] or position['avg']) * (0.9 if field == 'stop' else 1.2), 1):g}"
                  + (", or none to remove it." if field == "target" else "."))

    def _typed_edit(self, waiting: dict, text: str) -> None:
        locked = self._locked_reason()
        if locked:
            self.send(locked)
            return
        t = text.strip().lower()
        word = "stoploss" if waiting["edit"] == "stop" else "target"
        try:
            if waiting["edit"] == "target" and t in ("none", "no", "off"):
                self.scalper.set_target_price(waiting["id"], None)
                self.send(f"✅ {waiting['symbol']}: target removed.")
                return
            number = re.fullmatch(r"₹?\s*(\d+(\.\d+)?)", t)
            if not number:
                self._waiting = waiting
                self.send(f"Type the {word} as a price, for example 112.5.")
                return
            price = float(number.group(1))
            if waiting["edit"] == "stop":
                out = self.scalper.set_stop_price(waiting["id"], price)
            else:
                out = self.scalper.set_target_price(waiting["id"], price)
            level = out["position"].get(f"{waiting['edit']}_level")
            self.send(f"✅ {waiting['symbol']}: {word} now ₹{level:,.2f}.")
        except Exception as exc:  # noqa: BLE001 - say why
            self.send(f"❌ {waiting['symbol']}: {self._why(exc)}")
