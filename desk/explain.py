"""Explain this: the option chain or the option OI map in plain English or Hindi.

The page posts the numbers it is showing. Only numbers (and an index or stock name that must look like one) are
taken from them, turned into a short list of facts, and either written up by fixed sentences or, when an AI
service is set up, handed to it with strict rules: describe what the numbers show, never say Buy or Sell, never
forecast. An AI reply that gives advice anyway is thrown away and the fixed sentences are shown instead, because a
public app that tells people what to trade would need a SEBI research analyst licence.
"""

from __future__ import annotations

import math
import re

LANGUAGES = {"en": "English", "hi": "Hindi"}
KINDS = ("chain", "oimap")
_NAME = re.compile(r"^[A-Z0-9&\-]{1,20}$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Advice or forecasts the AI must not give (English and Hindi). A match throws the AI reply away.
_ADVICE = re.compile(
    r"\b(you should|you can (buy|sell)|i (would )?(recommend|suggest)|recommend(ed)?|consider (buying|selling)|"
    r"go long|go short|(buy|sell|short) (the|a|this|these|now|at)|enter (a|the) trade|good (time|entry) to|"
    r"stop ?loss (at|of)|target (of|at)|will (rise|fall|go up|go down|reach|hit|break))\b"
    r"|खरीद(ें|िए|ना चाहिए)|बेच(ें|िए|ना चाहिए)|ज़रूर जाएगा|जरूर जाएगा",
    re.IGNORECASE)


def _num(value) -> float | None:
    """A finite number, or None. Strings and anything else the page might send are ignored."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _name(value) -> str:
    text = str(value or "").strip().upper()
    if not _NAME.match(text):
        raise ValueError("Unknown index or stock name.")
    return text


def _date(value) -> str | None:
    text = str(value or "")[:10]
    return text if _DATE.match(text) else None


def _lakh(value: float | None) -> str:
    if value is None:
        return "–"
    sign, v = ("-" if value < 0 else ""), abs(value)
    if v >= 1e7:
        return f"{sign}{v / 1e7:.2f} crore"
    if v >= 1e5:
        return f"{sign}{v / 1e5:.2f} lakh"
    return f"{sign}{v:,.0f}"


def _strike(value: float | None) -> str:
    return "–" if value is None else f"{value:,.0f}" if float(value).is_integer() else f"{value:,.2f}"


def chain_facts(chain: dict) -> dict:
    """The facts of an option chain as /api/options/chain gives it."""
    if not isinstance(chain, dict) or not isinstance(chain.get("rows"), list):
        raise ValueError("Load the option chain first.")
    rows = []
    for row in chain["rows"][:61]:
        if not isinstance(row, dict) or (strike := _num(row.get("strike"))) is None:
            continue
        sides = {}
        for kind in ("CE", "PE"):
            x = row.get(kind) if isinstance(row.get(kind), dict) else {}
            sides[kind] = {k: _num(x.get(k)) for k in ("oi", "oi_change", "ltp", "iv", "volume")}
        rows.append((strike, sides))
    if not rows:
        raise ValueError("The option chain has no strikes.")

    def top(kind, key, n=2, low=False):
        have = [(s[kind][key], k) for k, s in rows if s[kind][key] is not None and (s[kind][key] < 0 if low else s[kind][key] > 0)]
        have.sort(reverse=not low)
        return [{"strike": k, key: v} for v, k in have[:n]]

    total = chain.get("total_oi") if isinstance(chain.get("total_oi"), dict) else {}
    added = {kind: sum(s[kind]["oi_change"] or 0 for _, s in rows) for kind in ("CE", "PE")}
    return {
        "kind": "chain", "name": _name(chain.get("underlying")), "expiry": _date(chain.get("expiry")),
        "spot": _num(chain.get("spot")), "atm": _num(chain.get("atm")), "days_left": _num(chain.get("days_left")),
        "pcr": _num(chain.get("pcr")), "max_pain": _num(chain.get("max_pain")), "straddle": _num(chain.get("straddle")),
        "expected_move": _num(chain.get("expected_move")), "atm_iv": _num(chain.get("atm_iv")),
        "calls_open": _num(total.get("CE")), "puts_open": _num(total.get("PE")),
        "calls_added_today": added["CE"], "puts_added_today": added["PE"],
        "most_calls": top("CE", "oi"), "most_puts": top("PE", "oi"),
        "calls_added_most": top("CE", "oi_change"), "puts_added_most": top("PE", "oi_change"),
        "calls_cut_most": top("CE", "oi_change", 1, low=True), "puts_cut_most": top("PE", "oi_change", 1, low=True),
    }


def oimap_facts(data: dict) -> dict:
    """The facts of an option OI map as /api/tools/oimap gives it."""
    if not isinstance(data, dict) or not isinstance(data.get("summary"), dict) or not data["summary"]:
        raise ValueError("Load the OI map first; it has no open interest to explain yet.")
    s = data["summary"]
    times = data.get("times") if isinstance(data.get("times"), list) else []
    spots = [v for v in (_num(x) for x in (data.get("spot_line") or [])[:500]) if v is not None]
    keys = ("resistance", "support", "resistance_first", "support_first", "resistance_oi", "support_oi",
            "resistance_change", "support_change", "calls", "puts", "calls_change", "puts_change", "puts_per_call")
    return {"kind": "oimap", "name": _name(data.get("name")), "expiry": _date(data.get("expiry")),
            "spot": _num(data.get("spot")), "spot_first": spots[0] if spots else None,
            **{k: _num(s.get(k)) for k in keys},
            "from_time": re.sub(r"[^0-9: -]", "", str(times[0])[:16]) if times else None,
            "to_time": re.sub(r"[^0-9: -]", "", str(times[-1])[:16]) if times else None}


def facts_for(kind: str, data: dict) -> dict:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    return chain_facts(data) if kind == "chain" else oimap_facts(data)


# -- fixed sentences ------------------------------------------------------------------------------------------

def _pcr_read(pcr: float | None, hi: bool) -> str:
    if pcr is None:
        return ""
    if hi:
        side = ("पुट ज़्यादा खुले हैं" if pcr > 1.2 else "कॉल ज़्यादा खुले हैं" if pcr < 0.8 else "कॉल और पुट लगभग बराबर हैं")
        return f"PCR {pcr:.2f} है: {side}।"
    side = ("more puts are open than calls" if pcr > 1.2 else "more calls are open than puts" if pcr < 0.8
            else "calls and puts are about even")
    return f"The put-call ratio is {pcr:.2f}: {side}."


def plain_text(f: dict, language: str = "en") -> str:
    """The explanation in fixed sentences (no AI)."""
    hi = language == "hi"
    out = []
    if f["kind"] == "chain":
        name, spot = f["name"], _strike(f["spot"])
        call = f["most_calls"][0]["strike"] if f["most_calls"] else None
        put = f["most_puts"][0]["strike"] if f["most_puts"] else None
        if hi:
            out.append(f"{name} अभी {spot} पर है, एक्सपायरी {f['expiry']} ({_strike(f['days_left'])} दिन बाकी)।")
            if call is not None:
                out.append(f"सबसे ज़्यादा कॉल {_strike(call)} पर खुले हैं: कॉल बेचने वाले मानते हैं कि भाव यहाँ से ऊपर नहीं जाएगा, इसलिए यह ऊपर की रुकावट (resistance) जैसा काम कर सकता है।")
            if put is not None:
                out.append(f"सबसे ज़्यादा पुट {_strike(put)} पर खुले हैं: यह नीचे का सहारा (support) जैसा काम कर सकता है।")
            out.append(_pcr_read(f["pcr"], True))
            if f["straddle"]:
                out.append(f"ATM स्ट्रैडल {_strike(f['straddle'])} रुपये का है, यानी बाज़ार एक्सपायरी तक लगभग ±{_strike(f['expected_move'])} अंक की चाल का भाव लगा रहा है।")
            out.append(f"आज कॉल में {_lakh(f['calls_added_today'])} और पुट में {_lakh(f['puts_added_today'])} नया OI जुड़ा।")
            out.append("यह सिर्फ़ आंकड़ों का विवरण है, खरीदने या बेचने की सलाह नहीं। OI बदलता रहता है और भाव इन स्तरों को तोड़ सकता है।")
        else:
            out.append(f"{name} is at {spot}; this expiry is {f['expiry']}, {_strike(f['days_left'])} days away.")
            if call is not None:
                out.append(f"Most calls are open at {_strike(call)}. Call sellers there are betting the price stays below it, so it can act as a ceiling (resistance).")
            if put is not None:
                out.append(f"Most puts are open at {_strike(put)}, which can act as a floor (support).")
            out.append(_pcr_read(f["pcr"], False))
            if f["straddle"]:
                out.append(f"The ATM straddle costs {_strike(f['straddle'])}, so option prices allow for a move of about ±{_strike(f['expected_move'])} points by expiry.")
            out.append(f"Today {_lakh(f['calls_added_today'])} calls and {_lakh(f['puts_added_today'])} puts were added in the strikes shown.")
            out.append("This describes the numbers only; it is not a reason to buy or sell. Open interest changes through the day and the price can break these levels.")
    else:
        name = f["name"]
        r, s, r0, s0 = f["resistance"], f["support"], f["resistance_first"], f["support_first"]
        if hi:
            out.append(f"{name} ({f['expiry']} एक्सपायरी), {f['from_time']} से {f['to_time']} तक।")
            if r is not None:
                moved = "" if r == r0 or r0 is None else f" (पहले {_strike(r0)} पर था)"
                out.append(f"सबसे ज़्यादा कॉल {_strike(r)} पर हैं{moved}: यह ऊपर की रुकावट जैसा है।")
            if s is not None:
                moved = "" if s == s0 or s0 is None else f" (पहले {_strike(s0)} पर था)"
                out.append(f"सबसे ज़्यादा पुट {_strike(s)} पर हैं{moved}: यह नीचे का सहारा जैसा है।")
            out.append(f"इस दौरान कॉल OI {_lakh(f['calls_change'])} और पुट OI {_lakh(f['puts_change'])} बदला।")
            if f["puts_per_call"] is not None:
                out.append(_pcr_read(f["puts_per_call"], True))
            out.append("यह सिर्फ़ आंकड़ों का विवरण है, खरीदने या बेचने की सलाह नहीं।")
        else:
            out.append(f"{name}, {f['expiry']} expiry, from {f['from_time']} to {f['to_time']}.")
            if r is not None:
                moved = "" if r == r0 or r0 is None else f" (it was {_strike(r0)} at the start)"
                out.append(f"Most calls are open at {_strike(r)}{moved}, which can act as a ceiling.")
            if s is not None:
                moved = "" if s == s0 or s0 is None else f" (it was {_strike(s0)} at the start)"
                out.append(f"Most puts are open at {_strike(s)}{moved}, which can act as a floor.")
            out.append(f"Over this time call open interest changed by {_lakh(f['calls_change'])} and put open interest by {_lakh(f['puts_change'])}.")
            if f["puts_per_call"] is not None:
                out.append(_pcr_read(f["puts_per_call"], False))
            out.append("This describes the numbers only; it is not a reason to buy or sell.")
    return " ".join(x for x in out if x)


# -- AI ---------------------------------------------------------------------------------------------------------

def prompt(f: dict, language: str = "en") -> str:
    what = "an option chain" if f["kind"] == "chain" else "an option open interest map through the day"
    facts = "\n".join(f"- {k}: {v}" for k, v in f.items() if k != "kind" and v not in (None, [], ""))
    return (
        f"You explain {what} for an Indian retail trader who is new to options. Write in {LANGUAGES[language]}"
        f"{' (Devanagari script, common trading words like OI, PCR, strike may stay in English)' if language == 'hi' else ''}.\n"
        "Rules:\n"
        "- Only describe what these numbers show: where calls and puts are concentrated, what was added or cut, "
        "what the put-call ratio and the straddle mean. Use simple words and short sentences.\n"
        "- Never tell the reader to buy, sell, short or enter anything. Never give a stoploss or target. Never "
        "predict where the price will go. Use 'can act as', not 'will'.\n"
        "- Use only the numbers below. Do not invent any.\n"
        "- At most 130 words, plain text, no headings, no bullet points.\n"
        "- End with one sentence saying this is a description, not advice.\n"
        "Numbers (oi = contracts open, oi_change = change today, strikes in index points):\n"
        f"{facts}\n")


def clean_reply(text: str) -> str | None:
    """The AI's reply when it is usable, else None (empty, too long or giving advice)."""
    text = re.sub(r"[*#`_]+", "", str(text or "")).strip()
    if not text or len(text) > 2000 or _ADVICE.search(text):
        return None
    return text


def explain(kind: str, data: dict, language: str = "en", ask=None, llm_problem=None) -> dict:
    """``ask(prompt) -> str`` sends one prompt to the AI service; ``llm_problem() -> str | None`` says why it
    cannot be used. Without a usable AI reply the fixed sentences are returned (``source`` says which)."""
    if language not in LANGUAGES:
        raise ValueError("language must be en or hi")
    f = facts_for(kind, data)
    fallback = plain_text(f, language)
    note = None
    problem = llm_problem() if llm_problem else ("No AI service." if ask is None else None)
    if ask is not None and not problem:
        try:
            reply = clean_reply(ask(prompt(f, language)))
        except Exception as exc:  # noqa: BLE001 - any AI failure falls back to the fixed sentences
            reply, note = None, f"The AI service failed ({type(exc).__name__}); showing the standard explanation."
        else:
            if reply is None:
                note = "The AI reply was unusable or gave advice; showing the standard explanation."
        if reply:
            return {"text": reply, "source": "ai", "language": language, "facts": f}
    elif problem:
        note = "AI is not set up (Settings → AI service); showing the standard explanation."
    return {"text": fallback, "source": "standard", "language": language, "facts": f, "note": note}
