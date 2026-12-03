"""scrapers.counties_nc.gaston_elderly: Gaston County NC elderly/disabled/veteran tax EXCLUSIONS,
read per parcel from gastonnc.devnetwedge.com's own "Exclusions" panel (tax_lien_devnet.py's GIS
PIN->PID chain, reused verbatim; the parcel page itself fetched fresh here since
tax_lien_devnet.fetch_parcel only keeps the Payment History it parses, not the raw page). No
network -- a FakeSite stands in for the live GIS layer + parcel page, the same shape
test_gaston_multiyear_tax.py's own FakeSite already uses for this exact vendor.

The two REAL_* fixtures below are genuine markup (whitespace reformatted for readability, tags/
classes/ids/text verbatim), captured live 2026-12-03 from gastonnc.devnetwedge.com/parcel/view/
<PID>/2026 -- not reconstructed by hand:
  REAL_EXCLUSIONS_PANEL_111219 -- PID 111219, 712 Crestwood Ave: ELDERLY OR DISABLED, $76,180.
  REAL_EXCLUSIONS_PANEL_209302 -- PID 209302, 6301 Brockton Ct: DISABLED VETERANS, $45,000.
  REAL_NO_EXCLUSIONS_PANEL -- the vendor's own negative marker, identical on every one of the 74
    (of 80 sampled) parcels that carried no exclusion that day, e.g. PID 100044.
"""
from __future__ import annotations

import asyncio
from datetime import date

from foreclosure_scraper.models import Listing, ListingType, PropertyKind
from foreclosure_scraper.verification.verifiers import tax_lien_devnet as dn
from foreclosure_scraper.scrapers.counties_nc import gaston_elderly as mod
from foreclosure_scraper.scrapers.counties_nc.gaston_elderly import (
    active_exclusion, build_block, enrich_with_gaston_elderly, parse_exclusions,
    _resolve_and_fetch,
)

TODAY = date(2026, 12, 3)
PIN_111219 = "3555-13-3026"  # SIMPSON SAVANNAH S, 712 Crestwood Ave -- real board row/PIN,
                             # live-confirmed this session to resolve to PID 111219

#: Genuine markup (reformatted, content verbatim) -- gastonnc.devnetwedge.com/parcel/view/111219/2026.
REAL_EXCLUSIONS_PANEL_111219 = """
<div id="Exclusions1" class="panel panel-info">
  <h2 class='collapsable-panel-heading'>
    <button type="button" class="collapsable-panel-trigger panel-toggle-button" aria-expanded="true">
      <iconify-icon icon="ph:caret-down"></iconify-icon>
      <span class="collapsable-panel-title"> Exclusions </span>
    </button>
  </h2>
  <div class="panel-body">
    <div class="overflow-auto">
      <table class="table table-bordered table-hover">
        <thead>
          <tr><th>Exclusion Code</th><th>Status</th><th>Entered</th><th>Amount</th>
              <th>Exclusion %</th><th>Reason</th><th>Land</th><th>Building</th></tr>
        </thead>
        <tbody>
          <tr class="text-center">
            <td>ELDERLY OR DISABLED</td><td>ACTIVE</td><td>6/9/2020</td>
            <td class="text-right">76,180</td><td>1.00</td><td></td>
            <td>18,000</td><td>134,360</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</div>
<div id="Names1" class="panel panel-info">
  <h2 class='collapsable-panel-heading'><span class="collapsable-panel-title"> Owner Information </span></h2>
</div>
"""

#: Genuine markup -- gastonnc.devnetwedge.com/parcel/view/209302/2026.
REAL_EXCLUSIONS_PANEL_209302 = """
<div id="Exclusions1" class="panel panel-info">
  <h2 class='collapsable-panel-heading'>
    <span class="collapsable-panel-title"> Exclusions </span>
  </h2>
  <div class="panel-body"><div class="overflow-auto">
    <table class="table table-bordered table-hover">
      <thead>
        <tr><th>Exclusion Code</th><th>Status</th><th>Entered</th><th>Amount</th>
            <th>Exclusion %</th><th>Reason</th><th>Land</th><th>Building</th></tr>
      </thead>
      <tbody>
        <tr class="text-center">
          <td>DISABLED VETERANS</td><td>ACTIVE</td><td>1/13/2023</td>
          <td class="text-right">45,000</td><td>1.00</td><td></td>
          <td>59,000</td><td>528,990</td>
        </tr>
      </tbody>
    </table>
  </div></div>
</div>
<div id="Names1" class="panel panel-info"></div>
"""

#: Genuine markup, identical shape on every negative parcel sampled (e.g. PID 100044).
REAL_NO_EXCLUSIONS_PANEL = """
<div id="Exclusions1" class="panel panel-info">
  <div class="panel-heading"><h2 class="panel-title">No Exclusions</h2></div>
</div>
<div id="Names1" class="panel panel-info"></div>
"""


def _gis_payload(pin: str, pid: str) -> dict:
    return {"features": [{"attributes": {"PIN": pin, "PID": pid, "PHYSSTRADD": "HANNA WOODS DR"}}]}


class FakeSite:
    """Same shape as test_gaston_multiyear_tax.py's own FakeSite -- a client exposing the
    get_json/get_text pair tax_lien_devnet.lookup_pin / this module's own fetch actually call."""

    def __init__(self, page, *, gis=None, fail=0, portal_down=None):
        self.page, self.fail, self.portal_down = page, fail, portal_down
        self.gis = gis if gis is not None else _gis_payload(PIN_111219, "111219")
        self.asked: list[str] = []

    async def get_json(self, url, **_):
        self.asked.append(url)
        if self.portal_down:
            raise dn.PortalDown(self.portal_down)
        return self.gis

    async def get_text(self, url, **_):
        self.asked.append(url)
        if self.portal_down:
            raise dn.PortalDown(self.portal_down)
        if self.fail:
            self.fail -= 1
            raise RuntimeError("HTTP 503")
        return self.page


def _li(parcel, county="Gaston", state="NC", raw=None,
        listing_type=ListingType.DISTRESSED) -> Listing:
    return Listing(source="counties_nc.gaston_vacant", source_url="https://x/1",
                  listing_type=listing_type, property_kind=PropertyKind.UNKNOWN,
                  county=county, state=state, parcel_id=parcel, raw=raw or {})


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# parse_exclusions / active_exclusion / build_block: pure, real markup
# ---------------------------------------------------------------------------

def test_parse_exclusions_reads_the_real_elderly_or_disabled_row():
    rows = parse_exclusions(REAL_EXCLUSIONS_PANEL_111219)
    assert len(rows) == 1
    row = rows[0]
    assert row["code"] == "ELDERLY OR DISABLED"
    assert row["status"] == "ACTIVE"
    assert row["entered"] == "2020-06-09"
    assert row["amount"] == 76180.0
    assert row["exclusion_pct"] == 1.0
    assert row["reason"] is None
    assert row["land"] == 18000.0
    assert row["building"] == 134360.0


def test_parse_exclusions_reads_the_real_disabled_veterans_row():
    rows = parse_exclusions(REAL_EXCLUSIONS_PANEL_209302)
    assert len(rows) == 1
    row = rows[0]
    assert row["code"] == "DISABLED VETERANS"
    assert row["entered"] == "2023-01-13"
    assert row["amount"] == 45000.0


def test_parse_exclusions_returns_empty_for_the_real_no_exclusions_marker():
    assert parse_exclusions(REAL_NO_EXCLUSIONS_PANEL) == []


def test_parse_exclusions_returns_empty_when_the_panel_is_missing_entirely():
    assert parse_exclusions("<html>not a parcel page</html>") == []
    assert parse_exclusions("") == []


def test_active_exclusion_picks_the_active_known_code_row():
    rows = parse_exclusions(REAL_EXCLUSIONS_PANEL_111219)
    hit = active_exclusion(rows)
    assert hit is not None and hit["code"] == "ELDERLY OR DISABLED"


def test_active_exclusion_ignores_an_inactive_historical_row():
    """Synthetic (no live INACTIVE row was captured this session) -- a lapsed/removed exclusion
    must not read as a live claim."""
    rows = [{"code": "ELDERLY OR DISABLED", "status": "INACTIVE", "entered": "2015-01-01",
             "amount": 25000.0, "exclusion_pct": 1.0, "reason": None, "land": 10000.0,
             "building": 50000.0}]
    assert active_exclusion(rows) is None


def test_active_exclusion_ignores_an_unrecognized_code():
    rows = [{"code": "PRESENT USE VALUE", "status": "ACTIVE", "entered": "2020-01-01",
             "amount": 5000.0, "exclusion_pct": None, "reason": None, "land": None, "building": None}]
    assert active_exclusion(rows) is None


def test_build_block_maps_code_to_the_life_events_tag():
    rows = parse_exclusions(REAL_EXCLUSIONS_PANEL_111219)
    block = build_block(active_exclusion(rows), pid="111219", source_url="https://x/111219")
    assert block["code"] == "ELDERLY OR DISABLED"
    assert block["tag"] == "elderly_exemption"
    assert block["amount"] == 76180.0
    assert block["pid"] == "111219"
    assert block["source"] == "gaston_devnetwedge_exclusions"

    vrows = parse_exclusions(REAL_EXCLUSIONS_PANEL_209302)
    vblock = build_block(active_exclusion(vrows), pid="209302", source_url="https://x/209302")
    assert vblock["tag"] == "disabled_veteran_exemption"


# ---------------------------------------------------------------------------
# _resolve_and_fetch: the live GIS + parcel-page chain, faked
# ---------------------------------------------------------------------------

def test_resolve_and_fetch_ok_path_reuses_devnet_gis_chain_verbatim():
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219)
    pid, page, status = run(_resolve_and_fetch(site, PIN_111219, TODAY))
    assert (pid, status) == ("111219", "ok")
    assert "ELDERLY OR DISABLED" in page


def test_resolve_and_fetch_no_gis_match():
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219, gis={"features": []})
    pid, page, status = run(_resolve_and_fetch(site, PIN_111219, TODAY))
    assert (pid, page, status) == (None, None, "gis_no_match")


def test_resolve_and_fetch_portal_down_propagates_as_a_reason():
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219, portal_down="3 failures in a row")
    pid, page, status = run(_resolve_and_fetch(site, PIN_111219, TODAY))
    assert page is None and status.startswith("portal_unhealthy:")


def test_resolve_and_fetch_a_failed_parcel_page_fetch_is_reported_not_raised():
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219, fail=1)
    pid, page, status = run(_resolve_and_fetch(site, PIN_111219, TODAY))
    assert pid == "111219" and page is None and status.startswith("no_parcel_page:")


# ---------------------------------------------------------------------------
# enrich_with_gaston_elderly: end to end, eligibility + idempotency + privacy
# ---------------------------------------------------------------------------

def test_only_gaston_nc_rows_with_a_real_pin_are_eligible():
    rows = [
        _li(PIN_111219),                                     # eligible
        _li(PIN_111219, county="Lincoln"),                    # wrong county
        _li(PIN_111219, state="SC"),                          # wrong state
        _li(None),                                            # no parcel
        _li("not-a-pin"),                                     # not a 10-digit PIN
        _li(PIN_111219, raw={"gaston_exclusion": {"already": True}}),      # already done
        _li(PIN_111219, raw={"_gaston_elderly_checked": "no_active_exclusion"}),  # already checked
    ]
    stats = run(enrich_with_gaston_elderly(rows, client=FakeSite(REAL_EXCLUSIONS_PANEL_111219)))
    assert stats["eligible"] == 1 and stats["attempted"] == 1 and stats["confirmed"] == 1


def test_a_confirmed_exclusion_upgrades_listing_type_and_stamps_both_raw_keys():
    li = _li(PIN_111219)
    stats = run(enrich_with_gaston_elderly([li], client=FakeSite(REAL_EXCLUSIONS_PANEL_111219)))
    assert stats["confirmed"] == 1
    assert li.listing_type == ListingType.ELDERLY_DISABLED
    block = li.raw["gaston_exclusion"]
    assert block["code"] == "ELDERLY OR DISABLED" and block["amount"] == 76180.0
    assert block["pid"] == "111219"
    exempt = li.raw["gis_exempt"]
    assert exempt == {"code": "ELDERLY OR DISABLED", "tag": "elderly_exemption",
                      "source": "gaston_devnetwedge_exclusions"}
    assert "_gaston_elderly_checked" not in li.raw
    # Privacy: no owner/payer name is ever read or written into the block itself.
    assert "owner" not in block and "mailing" not in block and "name" not in block


def test_a_resolved_row_with_no_active_exclusion_gets_the_checked_sentinel_and_keeps_its_type():
    li = _li(PIN_111219)
    stats = run(enrich_with_gaston_elderly([li], client=FakeSite(REAL_NO_EXCLUSIONS_PANEL)))
    assert stats["confirmed"] == 0 and stats["no_active_exclusion"] == 1
    assert li.raw.get("_gaston_elderly_checked") == "no_active_exclusion"
    assert "gaston_exclusion" not in li.raw
    assert li.listing_type == ListingType.DISTRESSED  # unchanged


def test_an_unresolvable_row_gets_the_checked_sentinel_with_its_real_reason():
    li = _li(PIN_111219)
    stats = run(enrich_with_gaston_elderly(
        [li], client=FakeSite(REAL_EXCLUSIONS_PANEL_111219, gis={"features": []})))
    assert stats["no_gis_match"] == 1
    assert li.raw.get("_gaston_elderly_checked") == "gis_no_match"


def test_the_checked_sentinel_makes_the_next_run_a_no_op():
    """Without this, every run re-fetches the same negative parcel forever -- the same
    convergence property enrichment_gaston_multiyear_tax.py's own sentinel already relies on,
    confirmed here because this module mutates the SAME Listing object the board persists."""
    li = _li(PIN_111219, raw={"_gaston_elderly_checked": "gis_no_match"})
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219)
    stats = run(enrich_with_gaston_elderly([li], client=site))
    assert stats == {"eligible": 0, "attempted": 0, "confirmed": 0, "no_active_exclusion": 0,
                     "no_gis_match": 0, "no_parcel_page": 0, "fetch_errors": 0,
                     "skipped_cap": 0, "skipped_budget": 0}
    assert site.asked == []  # never even fetched


def test_the_kill_switch_short_circuits_with_no_network_at_all(monkeypatch):
    monkeypatch.setattr(mod, "ENABLED", False)
    li = _li(PIN_111219)
    site = FakeSite(REAL_EXCLUSIONS_PANEL_111219)
    stats = run(enrich_with_gaston_elderly([li], client=site))
    assert stats["eligible"] == 0
    assert site.asked == []


def test_the_per_run_cap_is_respected(monkeypatch):
    monkeypatch.setattr(mod, "MAX_ROWS", 2)
    rows = [_li(PIN_111219) for _ in range(5)]
    stats = run(enrich_with_gaston_elderly(rows, client=FakeSite(REAL_EXCLUSIONS_PANEL_111219)))
    assert stats["eligible"] == 5 and stats["attempted"] == 2 and stats["skipped_cap"] == 3


def test_a_disabled_veteran_hit_also_upgrades_the_listing_type():
    li = _li(PIN_111219)
    stats = run(enrich_with_gaston_elderly([li], client=FakeSite(REAL_EXCLUSIONS_PANEL_209302)))
    assert stats["confirmed"] == 1
    assert li.listing_type == ListingType.ELDERLY_DISABLED
    assert li.raw["gis_exempt"]["tag"] == "disabled_veteran_exemption"
