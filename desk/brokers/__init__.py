"""The brokers TradeSetu can trade through, and the switch that puts one of them behind the desk.

Zerodha Kite (through its MCP server, :mod:`desk.kite`) is the default and the tested path. The others talk
to each broker's own REST API and answer in Kite's shape (see :mod:`desk.brokers.base`), so the rest of the
desk is unchanged whichever broker is chosen.
"""

from __future__ import annotations

from ..kite import KiteError, KiteMCP
from ..kiteconnect import KiteLink
from .angelone import AngelOne
from .base import RestBroker
from .dhan import Dhan
from .fyers import Fyers
from .groww import Groww
from .kotak import KotakNeo
from .lemonn import Lemonn
from .noren import Shoonya
from .sahi import Sahi
from .upstox import Upstox

# "supported": every desk feature works with it (live prices, algos, GTT stoplosses, Telegram). "experimental":
# written against the broker's published API and SDK and covered by offline tests, with gaps or no live run yet.
BROKERS: dict[str, dict] = {
    "kite": {"label": "Zerodha Kite", "status": "supported", "cls": None,
             "notes": "With your own Kite Connect API key and secret (below) TradeSetu talks to Kite directly: orders, "
                      "margin and one login a day. Without them it uses the Kite MCP server set further down."},
    "upstox": {"label": "Upstox", "status": "experimental", "cls": Upstox,
               "notes": "Upstox API app (free, account.upstox.com/developer/apps). Signs in through Upstox's login "
                        "page; one login lasts until 3:30 AM. Orders work only from the static IP registered on "
                        "the app. Live prices stream from Upstox."},
    "dhan": {"label": "Dhan", "status": "experimental", "cls": Dhan,
             "notes": "DhanHQ API (free; market data and candles need Dhan's Data API plan). With an API key and "
                      "secret you sign in on Dhan's page once a day (lasts 24 hours); or paste an access token. "
                      "Orders work only from the static IP saved on web.dhan.co."},
    "angelone": {"label": "Angel One", "status": "experimental", "cls": AngelOne,
                 "notes": "SmartAPI (free). Signs in by itself with client code, PIN and TOTP. Orders work only "
                          "from the static IP registered on the SmartAPI app."},
    "fyers": {"label": "Fyers", "status": "experimental", "cls": Fyers,
              "notes": "Fyers API v3 app (free; since 1 Apr 2026 the app must carry your static IP). Signs in "
                       "through Fyers' login page; one login lasts until 6:30 AM."},
    "groww": {"label": "Groww", "status": "experimental", "cls": Groww,
              "notes": "Groww Trade API (live data needs Groww's paid plan). An access token, or an API key with "
                       "its TOTP secret or secret (approve the key in the Groww app each day); lasts until 6 AM."},
    "kotak": {"label": "Kotak Neo", "status": "supported", "cls": KotakNeo,
              "notes": "Neo Trade API (free). Signs in by itself with consumer key, mobile number, client code, "
                       "TOTP and MPIN, and again by itself when the session ends at midnight. Live prices stream. "
                       "Kotak has no GTT: TradeSetu keeps GTT stoplosses and targets itself, so they work only while "
                       "the desk runs. Orders work only from the static IP registered with Kotak."},
    "shoonya": {"label": "Shoonya (Finvasia)", "status": "experimental", "cls": Shoonya,
                "notes": "Shoonya API (free). Signs in through Shoonya's page with the client ID and secret code "
                         "from trade.shoonya.com → API Key. Orders work only from the static IP saved there."},
    "sahi": {"label": "Sahi", "status": "experimental", "cls": Sahi,
             "notes": "Sahi trading API. Make a TOTP API key in Sahi → API keys: the desk then signs in by itself "
                      "(one sign-in lasts until 6 AM). Live prices stream; Sahi's own margin for a basket of legs. "
                      "No GTT at Sahi: the stoploss of a GTT rests at Sahi as an SL order, the desk watches the "
                      "target. Orders work only from the static IP registered with Sahi. NSE/BSE cash and F&O only "
                      "(Sahi has no MCX yet)."},
    "lemonn": {"label": "Lemonn", "status": "experimental", "cls": Lemonn,
               "notes": "Lemonn API Trading (app at lemonn-pro.lemonn.co.in/dashboards: API key, secret key, your "
                        "client ID, the redirect URL and your static IP). Sign in once a day on Lemonn's page with "
                        "mobile number, OTP and PIN. Lemonn has no live stream yet: prices update every second. No "
                        "GTT at Lemonn: the stoploss of a GTT rests at Lemonn as an SL order and the desk watches "
                        "the target, so targets work only while the desk runs. NSE/BSE cash and F&O only (no MCX). "
                        "Every call works only from the static IP on the app."},
}


def catalog() -> list[dict]:
    """The brokers and the settings each needs, for the Settings page."""
    out = []
    for name, info in BROKERS.items():
        cls = info["cls"]
        out.append({"name": name, "label": info["label"], "status": info["status"], "notes": info["notes"],
                    "login": cls.login_kind if cls else "mcp", "oauth": bool(cls and cls.login_kind == "oauth"),
                    "fields": [dict(f) for f in cls.fields] if cls else []})
    return out


def secret_fields(name: str) -> set[str]:
    cls = (BROKERS.get(name) or {}).get("cls")
    return {f["key"] for f in cls.fields if f.get("secret")} if cls else set()


def field_names(name: str) -> set[str]:
    cls = (BROKERS.get(name) or {}).get("cls")
    return {f["key"] for f in cls.fields} if cls else set()


def rest_broker_entry(settings, name: str, redirect_uri: str = "") -> dict:
    """The saved credentials of a REST broker, with this desk's sign-in return address when none is set."""
    entry = dict((settings.get("broker_keys") or {}).get(name) or {})
    if not entry.get("redirect_uri") and redirect_uri:
        entry["redirect_uri"] = redirect_uri
    return entry


def resume(switch, settings, redirect_uri: str = "") -> bool:
    """At start-up: reconnect the chosen REST broker with its saved keys, picking up today's sign-in if it is
    still good (Upstox: until 03:30 IST). True when signed in. Kite resumes in :func:`desk.kiteconnect.resume`."""
    name = settings.get("broker")
    if name == "kite" or name not in BROKERS or not isinstance(switch, Switch):
        return False
    cls = BROKERS[name]["cls"]
    entry = rest_broker_entry(settings, name, redirect_uri)
    if any(f.get("required") and not entry.get(f["key"]) for f in cls.fields):
        return False
    switch.use(name)
    try:
        status = switch.connect(entry)
    except KiteError:
        return False
    return bool(status.get("signed_in"))


class Switch:
    """The desk's one broker object. It forwards to the chosen broker; Kite until another is chosen.

    Every part of the desk holds this same object, so choosing a broker in Settings takes effect everywhere
    at the next connect, with nothing else rebuilt.
    """

    def __init__(self, kite: KiteMCP | KiteLink | None = None):
        self.kite = kite or KiteLink()
        self.active = self.kite
        self.name = "kite"
        self._adapters: dict[str, RestBroker] = {}

    def use(self, name: str):
        """Point the desk at ``name``; disconnects the broker in use if it changes."""
        if name not in BROKERS:
            raise KiteError(f'Unknown broker "{name}". Choose one of: {", ".join(BROKERS)}.')
        if name == self.name:
            return self.active
        if self.active.connected:
            self.active.disconnect()
        if name == "kite":
            self.active = self.kite
        else:
            if name not in self._adapters:
                self._adapters[name] = BROKERS[name]["cls"]()
            self.active = self._adapters[name]
        self.name = name
        return self.active

    def status(self) -> dict:
        out = dict(self.active.status())
        out.setdefault("broker", self.name)
        out.setdefault("broker_label", BROKERS[self.name]["label"])
        out.setdefault("login_kind", "mcp")
        out["broker_status"] = BROKERS[self.name]["status"]
        return out

    def complete_login(self, params: dict) -> dict:
        if not hasattr(self.active, "complete_login"):
            raise KiteError("Zerodha Kite through an MCP server signs in on the server's own page, not here. "
                            "Save your Kite Connect API key and secret in Settings to sign in here.")
        return self.active.complete_login(params)

    def __getattr__(self, attr):
        # Only reached for names not defined above: connected, tools, candles, place_order, ...
        active = self.__dict__.get("active")
        if active is None:
            raise AttributeError(attr)
        return getattr(active, attr)


__all__ = ["BROKERS", "Switch", "catalog", "rest_broker_entry", "resume", "secret_fields", "field_names", "RestBroker"]
