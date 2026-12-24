"""The desk's margin estimate against Zerodha's own calculator.

Every row is a position worked out on https://zerodha.com/margin-calculator/SPAN/ on 24 Dec 2026 after the close, with
that day's settlement prices. SPAN is compared as is. Zerodha's page values the exposure margin on an older index
level, so exposure is checked against the rule itself (a % of today's contract value)."""

import pytest

from desk.spanmargin import default_margin_pct, position_margin

TODAY = "2026-12-24"
EXPIRY = {"dec": "2026-12-29", "w1": "2027-01-05", "jan": "2027-01-25", "feb": "2027-02-23"}
NIFTY, BANK = 25280.4, 62977.1


def leg(expiry, kind, strike, lots, price=0.0):
    return {"action": 1 if lots > 0 else -1, "ratio": abs(lots), "type": kind, "strike": float(strike), "entry": price,
            "expiry": EXPIRY[expiry]}


CASES = {
    "fly(user)": ("NIFTY", NIFTY, 65,
        [("jan", "CE", 26000, 1, 141.55), ("jan", "CE", 26200, -2, 94.35), ("jan", "CE", 26250, 1, 85.9)],
        0.5, 4.0),
    "fut": ("NIFTY", NIFTY, 65, [("jan", "FUT", 0, -1)], 153017, 2.0),
    "futDJ": ("NIFTY", NIFTY, 65, [("dec", "FUT", 0, 1), ("jan", "FUT", 0, -1)], 29972, 2 / 3),
    "atmC": ("NIFTY", NIFTY, 65, [("jan", "CE", 25250, -1, 470.85)], 158183, 2.0),
    "atmP": ("NIFTY", NIFTY, 65, [("jan", "PE", 25250, -1, 282.0)], 135486, 2.0),
    "strad": ("NIFTY", NIFTY, 65, [("jan", "CE", 25250, -1, 470.85), ("jan", "PE", 25250, -1, 282.0)], 158183, 4.0),
    "strang": ("NIFTY", NIFTY, 65, [("jan", "CE", 26200, -1, 94.35), ("jan", "PE", 24300, -1, 63.85)], 103860, 4.0),
    "condor": ("NIFTY", NIFTY, 65,
        [("jan", "CE", 26200, -1, 94.35), ("jan", "PE", 24300, -1, 63.85), ("jan", "CE", 26700, 1, 34.15), ("jan", "PE", 23800, 1, 27.6)],
        26522, 4.0),
    "bearcall": ("NIFTY", NIFTY, 65, [("jan", "CE", 25500, -1, 333.55), ("jan", "CE", 26000, 1, 141.55)], 31376, 2.0),
    "bullcall": ("NIFTY", NIFTY, 65, [("jan", "CE", 25500, 1, 333.55), ("jan", "CE", 26000, -1, 141.55)], 0.5, 2.0),
    "ratio": ("NIFTY", NIFTY, 65, [("jan", "CE", 25500, 1, 333.55), ("jan", "CE", 26000, -2, 141.55)], 85375, 4.0),
    "calC": ("NIFTY", NIFTY, 65, [("w1", "CE", 25500, -1, 133.65), ("jan", "CE", 25500, 1, 333.55)], 13197, 2.0),
    "calFeb": ("NIFTY", NIFTY, 65, [("jan", "CE", 25500, -1, 333.55), ("feb", "CE", 25500, 1, 602.95)], 14246, 2.0),
    "covcall": ("NIFTY", NIFTY, 65, [("jan", "FUT", 0, 1), ("jan", "CE", 26000, -1, 141.55)], 154385, 4.0),
    "deepC": ("NIFTY", NIFTY, 65, [("jan", "CE", 28500, -1, 3.55)], 39434, 3.0),
    "deepP": ("NIFTY", NIFTY, 65, [("jan", "PE", 22000, -1, 4.95)], 30908, 3.0),
    "23000P": ("NIFTY", NIFTY, 65, [("jan", "PE", 23000, -1, 9.4)], 52591, 2.0),
    "wkC": ("NIFTY", NIFTY, 65, [("dec", "CE", 25300, -1, 114.15)], 145600, 2.0),
    "ironfly": ("NIFTY", NIFTY, 65,
        [("jan", "CE", 25300, -1, 439.15), ("jan", "PE", 25300, -1, 300.85), ("jan", "CE", 25800, 1, 203.2), ("jan", "PE", 24800, 1, 140.85)],
        32603, 4.0),
    "bullput": ("NIFTY", NIFTY, 65, [("jan", "PE", 25000, -1, 190.8), ("jan", "PE", 24500, 1, 86.8)], 28411, 2.0),
    "batman": ("NIFTY", NIFTY, 65,
        [("jan", "CE", 25700, 1, 238.9), ("jan", "CE", 25900, -3, 170.7), ("jan", "CE", 26700, 2, 34.15)],
        75668, 6.0),
    "futhedge": ("NIFTY", NIFTY, 65, [("jan", "FUT", 0, 1), ("jan", "PE", 25000, 1, 190.8)], 36739, 2.0),
    "bnC": ("BANKNIFTY", BANK, 30, [("jan", "CE", 63000, -1, 1315.4)], 180574, 2.0),
    "bnCond": ("BANKNIFTY", BANK, 30,
        [("jan", "CE", 65000, -1, 432.9), ("jan", "PE", 61000, -1, 353.45), ("jan", "CE", 66000, 1, 204.5), ("jan", "PE", 60000, 1, 210.65)],
        24801, 4.0),
}


@pytest.mark.parametrize("name", CASES)
def test_span_matches_zerodhas_calculator(name):
    underlying, spot, qty, legs, span, sold_value_pct = CASES[name]
    got = position_margin([leg(*x) for x in legs], spot, qty, 0, underlying, TODAY)
    assert got["span"] == pytest.approx(span, rel=0.04, abs=2500)
    assert got["exposure"] == pytest.approx(sold_value_pct / 100 * spot * qty, rel=1e-6)


def test_the_hedged_butterfly_that_showed_2425():
    """1 × 26000 CE bought, 2 × 26200 CE sold, 1 × 26250 CE bought: SPAN is nil, the exposure of the 2 sold lots is not."""
    legs = [leg("jan", "CE", 26000, 1, 144.95), leg("jan", "CE", 26200, -2, 98.30), leg("jan", "CE", 26250, 1, 88.95)]
    got = position_margin(legs, 25256, 65, 0, "NIFTY", TODAY)
    assert got["span"] == 0
    assert got["exposure"] == pytest.approx(0.02 * 25256 * 130)
    assert got["premium"] == pytest.approx(37.3 * 65)
    assert got["total"] == pytest.approx(68_090, abs=10)


def test_only_bought_options_need_only_their_premium():
    got = position_margin([leg("jan", "CE", 25300, 1, 440)], NIFTY, 65, 0, "NIFTY", TODAY)
    assert got == {"span": 0, "exposure": 0, "premium": 440 * 65, "total": 440 * 65}


def test_exposure_rates():
    def exposure(legs, spot=NIFTY, underlying="NIFTY", today=TODAY):
        return position_margin(legs, spot, 1, 0, underlying, today)["exposure"] / spot * 100

    assert exposure([leg("jan", "CE", 25300, -1, 440)]) == pytest.approx(2)
    assert exposure([leg("jan", "CE", 28500, -1, 3)]) == pytest.approx(3)              # over 10% out of the money
    assert exposure([leg("jan", "PE", 28500, -1, 3100)]) == pytest.approx(2)           # in the money
    assert exposure([leg("dec", "CE", 25300, -1, 40)], today="2026-12-29") == pytest.approx(4)       # expiry day
    assert exposure([leg("jan", "CE", 1500, -1, 1)], 1228.8, "RELIANCE") == pytest.approx(3.5)
    assert exposure([{**leg("jan", "CE", 25300, -1, 2500), "years": 1.0}]) == pytest.approx(5)       # over nine months


def test_no_calendar_benefit_on_the_near_expiry_day():
    legs = [leg("dec", "CE", 25300, -1, 40), leg("jan", "CE", 25300, 1, 440)]
    before = position_margin(legs, NIFTY, 65, 0, "NIFTY", "2026-12-28")["span"]
    on_day = position_margin(legs, NIFTY, 65, 0, "NIFTY", "2026-12-29")["span"]
    assert on_day > 4 * before


def test_margin_pct_raises_the_estimate_but_never_below_the_exchange_minimum():
    fut = [leg("jan", "FUT", 0, 1)]
    at = lambda pct, name="NIFTY": position_margin(fut, 100.0, 1, pct, name, TODAY)["total"]  # noqa: E731
    assert at(5) == at(0) == pytest.approx(default_margin_pct("NIFTY")) == pytest.approx(11.3)
    assert at(20) == pytest.approx(20)
    assert at(0, "RELIANCE") == pytest.approx(default_margin_pct("RELIANCE")) == pytest.approx(17.7)
