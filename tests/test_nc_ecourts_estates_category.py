"""nc_ecourts_estates._select_case_category must VERIFY the filter stuck.

Regression (t_6da973d4): the old selector clicked any matching .k-item and
returned True without reading the widget back. The search then ran unfiltered
and a 100-county run pulled 990 bond-forfeiture/criminal rows (0 estates).

Offline: a FakePage models the Kendo Case Type combobox (hidden bound value +
visible text + popup options) so we can assert the function only reports
success when the *DOM state* shows an Estate value.
"""
from __future__ import annotations

import asyncio

from foreclosure_scraper.scrapers.counties_nc import nc_ecourts_estates as m

LABELS = m.ESTATE_CATEGORY_LABELS
LABELS_LC = [l.lower() for l in LABELS]
OPTIONS = ["All Public Records", "Bond Forfeiture", "Criminal and Infraction",
           "Estates", "Family", "Special Proceedings (non-confidential)"]


class _Opt:
    def __init__(self, page, text):
        self.page, self.text = page, text

    @property
    def first(self):
        return self

    async def click(self, timeout=None):
        if self.text is None:
            raise TimeoutError("no matching option")
        self.page.on_option_click(self.text)


class _Locator:
    def __init__(self, page):
        self.page = page

    def filter(self, has_text):
        typed = self.page.typed
        for o in OPTIONS:
            if has_text.search(o):
                return _Opt(self.page, o)
        return _Opt(self.page, None)


class FakePage:
    """sticks=False models the old bug: click 'works' but the bound value never changes."""

    def __init__(self, sticks=True, visible=True, resets_value=None):
        self.sticks, self.visible = sticks, visible
        self.value, self.shown, self.typed = "", "All Public Records", ""
        self.clicked_options = []
        self.resets_value = resets_value

    def on_option_click(self, text):
        self.clicked_options.append(text)
        if self.sticks:
            self.value = self.shown = text

    async def click(self, sel, timeout=None):
        return None

    async def fill(self, sel, text):
        self.typed = text

    async def type(self, sel, text, delay=0):
        self.typed = text

    async def wait_for_timeout(self, ms):
        return None

    def locator(self, sel):
        return _Locator(self)

    async def evaluate(self, js, *a):
        return {"present": True, "value": self.value, "shown": self.shown,
                "visible": self.visible}


def run(coro):
    return asyncio.run(coro)


def test_selects_estates_and_verifies_dom_state():
    p = FakePage(sticks=True)
    assert run(m._select_case_category(p, LABELS)) is True
    assert p.value == "Estates"
    assert p.clicked_options[-1] == "Estates"


def test_click_that_does_not_stick_is_reported_as_failure():
    """The original bug: click succeeds, filter never applied, must NOT be ok=True."""
    p = FakePage(sticks=False)
    assert run(m._select_case_category(p, LABELS)) is False
    assert p.clicked_options, "the option click was attempted"
    assert p.value == ""


def test_missing_option_is_failure():
    class NoOpt(FakePage):
        def locator(self, sel):
            class L:
                def filter(_s, has_text):
                    return _Opt(self, None)
            return L()
    assert run(m._select_case_category(NoOpt(), LABELS)) is False


def test_state_ok_requires_estate_bound_value():
    ok = m._category_state_ok
    assert ok({"present": True, "value": "Estates"}, LABELS_LC)
    assert ok({"present": True, "value": " estates "}, LABELS_LC)
    # visible text alone is not enough -- the bound (submitted) value must match
    assert not ok({"present": True, "value": "", "shown": "Estates"}, LABELS_LC)
    assert not ok({"present": True, "value": "Bond Forfeiture"}, LABELS_LC)
    assert not ok({"present": True, "value": "All Public Records"}, LABELS_LC)
    assert not ok({"present": True, "value": "Special Proceedings (non-confidential)"}, LABELS_LC)
    assert not ok({"present": False}, LABELS_LC)
    assert not ok({}, LABELS_LC)
    assert not ok(None, LABELS_LC)


def test_search_county_never_searches_unfiltered(monkeypatch):
    async def fail(page, labels):
        return False
    monkeypatch.setattr(m, "_select_case_category", fail)

    class P:
        async def evaluate(self, *a, **k):
            raise AssertionError("must not touch the form when the filter failed")

        async def click(self, *a, **k):
            raise AssertionError("must not submit an unfiltered search")

    assert run(m._search_county(P(), "Wake", 120)) == []
