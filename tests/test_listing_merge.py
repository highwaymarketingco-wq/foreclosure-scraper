"""Pin Listing.merge() behavior (M1 fix).

Pre-fix bugs:
  - 0/0.0 in monetary fields blocked real values from filling
  - first_seen kept self's value instead of min(both)
  - raw merge was shallow — nested subkeys clobbered
  - No multi-source attribution recorded

These tests pin each fix so regressions can't sneak in.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from foreclosure_scraper.models import Listing, ListingType, _deep_merge_dict


def _li(**kw) -> Listing:
    base = dict(
        source="test_a",
        source_url="https://a.example.com/x",
        listing_type=ListingType.FORECLOSURE_SALE,
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
    )
    base.update(kw)
    return Listing(**base)


# ---- monetary-field falsy treatment ----

def test_zero_opening_bid_does_not_block_real_value():
    """Pre-M1, a scraper writing opening_bid=0.0 blocked the real
    bid from filling on merge. Now 0 is treated as falsy."""
    a = _li(opening_bid=0.0, street_address="123 Main St")
    b = _li(opening_bid=85_000.0, street_address="123 Main St")
    merged = a.merge(b)
    assert merged.opening_bid == 85_000.0


def test_zero_tax_value_does_not_block_real_value():
    a = _li(tax_value=0.0)
    b = _li(tax_value=125_000.0)
    merged = a.merge(b)
    assert merged.tax_value == 125_000.0


def test_real_opening_bid_kept_over_zero():
    """The other direction: don't OVERWRITE a real value with 0."""
    a = _li(opening_bid=85_000.0)
    b = _li(opening_bid=0.0)
    merged = a.merge(b)
    assert merged.opening_bid == 85_000.0


def test_non_money_zero_kept():
    """Non-monetary fields where 0 is a valid sentinel (e.g. bedrooms=0
    for studios) should NOT be treated as falsy."""
    a = _li(bedrooms=0)
    b = _li(bedrooms=3)
    merged = a.merge(b)
    # 0 bedrooms is a valid value for studio — keep self (current)
    assert merged.bedrooms == 0


# ---- first_seen / last_seen ----

def test_first_seen_uses_min():
    """Earliest sighting preserved across merges."""
    earlier = datetime(2026, 1, 1)
    later = datetime(2026, 5, 1)
    a = _li(first_seen=later)
    b = _li(first_seen=earlier)
    merged = a.merge(b)
    assert merged.first_seen == earlier


def test_last_seen_uses_max():
    """Most recent sighting preserved."""
    earlier = datetime(2026, 1, 1)
    later = datetime(2026, 5, 1)
    a = _li(last_seen=earlier)
    b = _li(last_seen=later)
    merged = a.merge(b)
    assert merged.last_seen == later


# ---- raw deep-merge ----

def test_deep_merge_preserves_nested_subkeys():
    """Pre-fix shallow merge wiped raw['gis'] entirely when both sides
    had it. Now nested dicts merge."""
    a_raw = {"gis": {"roof_age": 15, "stories": 2}}
    b_raw = {"gis": {"year_built": 1985}}
    a = _li(raw=a_raw)
    b = _li(raw=b_raw)
    merged = a.merge(b)
    assert merged.raw["gis"]["roof_age"] == 15
    assert merged.raw["gis"]["stories"] == 2
    assert merged.raw["gis"]["year_built"] == 1985


def test_deep_merge_b_wins_on_leaf_collision():
    """When both sides set the SAME nested leaf, b wins (it's the
    newer scrape)."""
    a = _li(raw={"gis": {"stories": 2}})
    b = _li(raw={"gis": {"stories": 3}})
    merged = a.merge(b)
    assert merged.raw["gis"]["stories"] == 3


def test_deep_merge_handles_disjoint_top_level():
    a = _li(raw={"gis": {"x": 1}})
    b = _li(raw={"zillow": {"y": 2}})
    merged = a.merge(b)
    assert merged.raw["gis"] == {"x": 1}
    assert merged.raw["zillow"] == {"y": 2}


# ---- multi-source attribution ----

def test_merge_records_secondary_source_slug():
    """When two listings from different sources merge, the secondary
    source goes into raw['also_seen_in']."""
    a = _li(source="law_firms.brock_scott", source_url="https://brockandscott.com/1")
    b = _li(source="counties_nc.nc_ecourts_lis_pendens",
            source_url="https://ecourts.nc.gov/2")
    merged = a.merge(b)
    assert merged.source == "law_firms.brock_scott"
    # also_seen_in keeps BOTH the secondary source slug AND its link (so an
    # investor can open the other portal too) — list of {source, url} dicts.
    also_seen = merged.raw.get("also_seen_in", [])
    assert any(e["source"] == "counties_nc.nc_ecourts_lis_pendens" for e in also_seen)
    assert any(e["url"] == "https://ecourts.nc.gov/2" for e in also_seen)


def test_merge_preserves_already_seen_in():
    """Three-way merge: A merged with B (a+b), then merged with C
    should retain attribution + link for all three sources."""
    a = _li(source="src.a", source_url="https://a.example/1")
    b = _li(source="src.b", source_url="https://b.example/2")
    c = _li(source="src.c", source_url="https://c.example/3")
    ab = a.merge(b)
    abc = ab.merge(c)
    also_seen = abc.raw.get("also_seen_in", [])
    seen_srcs = {e["source"] for e in also_seen}
    seen_urls = {e["url"] for e in also_seen}
    assert "src.b" in seen_srcs and "https://b.example/2" in seen_urls
    assert "src.c" in seen_srcs and "https://c.example/3" in seen_urls


def test_merge_keeps_self_attribution_when_other_has_its_own_list():
    """2026-10-06: _deep_merge_dict lets other's list leaf win, so (a+b).merge(c+d) used to
    keep only c's list: b vanished from the attribution, and with it the only trace that b had
    been folded in (the 2026-10-05 run audit found prior rows with no trace anywhere). Shapes
    from that run: eCourts lis pendens rows, one link per case."""
    u = "https://portal-nc.tylertech.cloud/app/NCJudgmentSearch/#/search?caseNumber="
    src = "counties_nc.nc_ecourts_lis_pendens"
    a = _li(source=src, source_url=u + "26M000535-640")
    b = _li(source=src, source_url=u + "26M000545-640")
    c = _li(source=src, source_url=u + "26M000752-640")
    d = _li(source="nc_ecourts_judgments", source_url=u + "26M000777-640")
    ab, cd = a.merge(b), c.merge(d)
    assert cd.raw.get("also_seen_in")             # precondition: other carries its own list
    merged = ab.merge(cd)
    urls = [e["url"] for e in merged.raw["also_seen_in"]]
    assert urls == [u + "26M000545-640", u + "26M000752-640", u + "26M000777-640"]
    assert {e["source"] for e in merged.raw["also_seen_in"]} == {src, "nc_ecourts_judgments"}
    # merging the same group again adds nothing
    assert [e["url"] for e in merged.merge(cd).raw["also_seen_in"]] == urls


def test_merge_keeps_self_entries_verbatim_and_never_lists_the_primary_link():
    a = _li(source="src.a", source_url="https://a.example/1",
            raw={"also_seen_in": [{"source": "src.b", "url": "https://b.example/2", "note": "x"}]})
    c = _li(source="src.c", source_url="https://c.example/3",
            raw={"also_seen_in": [{"source": "src.a", "url": "https://a.example/1"},
                                  {"source": "src.b", "url": "https://b.example/2"}]})
    seen = a.merge(c).raw["also_seen_in"]
    assert seen[0] == {"source": "src.b", "url": "https://b.example/2", "note": "x"}
    assert [e["url"] for e in seen] == ["https://b.example/2", "https://c.example/3"]


def test_merge_does_not_duplicate_source_in_also_seen():
    """Merging the same scraper twice (e.g. two separate scrape runs
    of the same source) doesn't pile up duplicate also_seen entries."""
    a = _li(source="src.a")
    b = _li(source="src.a")
    merged = a.merge(b)
    also_seen = merged.raw.get("also_seen_in", [])
    # same slug as the primary source -> never added to also_seen_in
    assert sum(1 for e in also_seen if e["source"] == "src.a") == 0


# ---- _deep_merge_dict directly ----

def test_deep_merge_dict_basic():
    a = {"x": 1, "y": {"a": 1}}
    b = {"y": {"b": 2}, "z": 3}
    out = _deep_merge_dict(a, b)
    assert out == {"x": 1, "y": {"a": 1, "b": 2}, "z": 3}


def test_deep_merge_dict_none_doesnt_overwrite():
    a = {"x": 5}
    b = {"x": None}
    out = _deep_merge_dict(a, b)
    assert out == {"x": 5}


def test_deep_merge_dict_handles_non_dict_b():
    out = _deep_merge_dict({"x": 1}, "not a dict")  # noqa
    assert out == {"x": 1}


# ---- re-gate after merge (a deep-merge union can resurrect a withheld figure) ----
#
# _deep_merge_dict can only overwrite or add a key that BOTH sides name; a key one
# side has already dropped (calc.to_dict()/withhold_equity both drop a gated field's
# key rather than writing None) is invisible to it. So merging an older, un-gated
# copy of a lead (max_bid_70/wholesale_mao/equity still published) with a freshly
# re-graded copy of the SAME lead (ARV now flagged contradicted, those fields
# correctly absent) used to keep the stale, ungated values -- board_selfcheck.py's
# "no {field} on a contradicted ARV" invariants (97/43/100 rows on the live board,
# 2026-09-30) caught exactly this. Listing.merge() now re-runs the same trust gate
# every other raw['calc']/raw['equity'] producer goes through.

def _contradicted_calc(**extra) -> dict:
    d = {"arv_expected": 378_000.0,
         "arv_flags": ["anchor_not_independent", "arv_land_sqft_mismatch"]}
    d.update(extra)
    return d


def test_merge_strips_stale_max_bid_and_wholesale_mao_on_contradicted_arv():
    old = _li(street_address="30 Henbit Way", raw={
        "calc": {"arv_expected": 378_000.0, "arv_flags": [],
                 "max_bid_70": 70_000.0, "wholesale_mao": 60_000.0,
                 "deal_status": "PASS"},
    })
    new = _li(source="test_b", source_url="https://b.example.com/x",
               street_address="30 Henbit Way",
               raw={"calc": _contradicted_calc()})
    merged = old.merge(new)
    calc = merged.raw["calc"]
    assert "max_bid_70" not in calc
    assert "wholesale_mao" not in calc
    assert "deal_status" not in calc
    assert calc["arv_flags"] == ["anchor_not_independent", "arv_land_sqft_mismatch"]


def test_merge_strips_stale_equity_on_contradicted_arv():
    old = _li(street_address="30 Henbit Way", raw={
        "calc": {"arv_expected": 378_000.0, "arv_flags": []},
        "equity": {"value": 125_100.0, "pct": 0.998},
    })
    new = _li(source="test_b", source_url="https://b.example.com/x",
               street_address="30 Henbit Way",
               raw={"calc": _contradicted_calc(),
                    "equity": {"withheld": True, "withheld_reason": "...",
                               "arv_trust": "contradicted",
                               "arv_flags": ["anchor_not_independent",
                                             "arv_land_sqft_mismatch"]}})
    merged = old.merge(new)
    eq = merged.raw["equity"]
    assert eq.get("value") is None
    assert eq["withheld"] is True
    assert eq["arv_trust"] == "contradicted"


def test_merge_regate_is_order_independent():
    """The stale copy can be either side of the merge — self or other."""
    fresh = _li(street_address="30 Henbit Way", raw={"calc": _contradicted_calc()})
    stale = _li(source="test_b", source_url="https://b.example.com/x",
                street_address="30 Henbit Way",
                raw={"calc": {"arv_expected": 378_000.0, "arv_flags": [],
                               "max_bid_70": 70_000.0, "wholesale_mao": 60_000.0}})
    merged = stale.merge(fresh)
    assert "max_bid_70" not in merged.raw["calc"]
    assert "wholesale_mao" not in merged.raw["calc"]


def test_merge_leaves_clean_merge_untouched():
    """No false positive: an ordinary (non-contradicted) merge keeps its money."""
    # as_is_value must be set on both sides: _regate_merged_valuation's post-merge
    # gate_calc_dict() withholds deal_status/deal_message/haircut_needed via as_is_trust()
    # whenever as_is_value is None (the 2026-11-10 as-is re-pointing -- "nothing to verify
    # a verdict against" -- see grading.as_is_trust's own comment), same as calc.py itself.
    a = _li(street_address="1 Main St", raw={
        "calc": {"arv_expected": 200_000.0, "arv_flags": [],
                 "max_bid_70": 130_000.0, "wholesale_mao": 120_000.0,
                 "as_is_value": 400_000.0, "deal_status": "GREAT"},
        "equity": {"value": 100_000.0, "pct": 0.5},
        "gis": {"roof": "shingle"},
    })
    b = _li(source="test_b", source_url="https://b.example.com/x",
            street_address="1 Main St",
            raw={"calc": {"arv_expected": 200_000.0, "arv_flags": [],
                          "max_bid_70": 130_000.0, "wholesale_mao": 120_000.0,
                          "as_is_value": 400_000.0, "deal_status": "GREAT"},
                 "gis": {"year_built": 1990}})
    merged = a.merge(b)
    assert merged.raw["calc"]["max_bid_70"] == 130_000.0
    assert merged.raw["calc"]["wholesale_mao"] == 120_000.0
    assert merged.raw["calc"]["deal_status"] == "GREAT"
    assert merged.raw["equity"]["value"] == 100_000.0
    assert merged.raw["gis"] == {"roof": "shingle", "year_built": 1990}


def test_merge_regate_no_equity_key_is_a_noop():
    """A lead with no raw['equity'] at all merges cleanly (no KeyError/crash)."""
    a = _li(street_address="1 Main St", raw={"calc": _contradicted_calc()})
    b = _li(source="test_b", source_url="https://b.example.com/x",
            street_address="1 Main St", raw={"calc": _contradicted_calc()})
    merged = a.merge(b)
    assert "equity" not in merged.raw or merged.raw["equity"] is None


# ---- volatile-field recency (2026-12-22) ----
#
# Pre-fix: the generic field loop only ever asked "null or not" -- once a volatile
# fact (sale_date, a deadline, a bid, status) was set once by ANY merge, a later,
# genuinely different value for that field could never win, because the field was
# already non-null. Real case: Guilford parcel 92526, source zacchaeus --
# first_seen 2026-09-15, last_seen 2026-12-16, sale_date stuck at 10/19 through a
# 12/16 re-scrape that actually read 10/7 off the live source, because
# scripts/ingest_lawfirms_zacchaeus_finkel.py's `dedupe(target_rows + new_rows)`
# put the stale existing row first, making it `self` in dedupe.py's two-live-rows
# `a.merge(b)` fallback -- self's non-null sale_date could never be displaced.

def test_guilford_92526_sale_date_updates_to_the_newer_scrape():
    """The exact reported case: an older row (stale sale_date, earlier last_seen)
    merged with a newer same-source row (updated sale_date, later last_seen) --
    regardless of which one is `self` -- must end up with the NEWER date."""
    old_scrape = _li(source="zacchaeus", parcel_id="92526", county="guilford", state="NC",
                      first_seen=datetime(2026, 9, 15),
                      last_seen=datetime(2026, 9, 15),
                      sale_date=datetime(2026, 10, 19))
    new_scrape = _li(source="zacchaeus", parcel_id="92526", county="guilford", state="NC",
                      first_seen=datetime(2026, 9, 15),
                      last_seen=datetime(2026, 12, 16),
                      sale_date=datetime(2026, 10, 7))
    # the bug's own mechanism: the STALE row ends up as `self`
    merged = old_scrape.merge(new_scrape)
    assert merged.sale_date == datetime(2026, 10, 7)
    # order-independent: the newer row as `self` must also win (it already did
    # pre-fix, since self's own non-null value was never displaced -- confirm the
    # fix doesn't break that direction)
    merged2 = new_scrape.merge(old_scrape)
    assert merged2.sale_date == datetime(2026, 10, 7)


def test_volatile_field_recency_requires_same_source():
    """A different, unranked source's last_seen says nothing about whether IT
    re-checked this field -- cross-source merges keep the existing fill-only rule
    (self wins when non-null) rather than trusting an arbitrary other source."""
    self_row = _li(source="zacchaeus", sale_date=datetime(2026, 10, 19),
                    last_seen=datetime(2026, 9, 15))
    other_row = _li(source="nc_upset_bids", sale_date=datetime(2026, 10, 7),
                     last_seen=datetime(2026, 12, 16))
    merged = self_row.merge(other_row)
    assert merged.sale_date == datetime(2026, 10, 19)  # self kept, not overridden


def test_volatile_field_newer_null_does_not_erase_older_value():
    """A source that doesn't re-report a field every pass is not announcing
    'it's gone' -- a later, null read must not erase an earlier real value."""
    older = _li(source="zacchaeus", sale_date=datetime(2026, 10, 19),
                last_seen=datetime(2026, 9, 15))
    newer_blank = _li(source="zacchaeus", sale_date=None,
                       last_seen=datetime(2026, 12, 16))
    merged = older.merge(newer_blank)
    assert merged.sale_date == datetime(2026, 10, 19)


def test_volatile_field_newer_null_erases_when_closed():
    """Exception: when the newer read explicitly reports the case closed, a null
    sale_date genuinely means 'no longer applicable', not 'we forgot to check'."""
    older = _li(source="zacchaeus", sale_date=datetime(2026, 10, 19),
                last_seen=datetime(2026, 9, 15))
    newer_closed = _li(source="zacchaeus", sale_date=None, auction_status="cancelled",
                        last_seen=datetime(2026, 12, 16))
    merged = older.merge(newer_closed)
    assert merged.sale_date is None


def test_volatile_field_non_terminal_status_does_not_erase():
    """A status like 'postponed' is not terminal -- the sale can still happen, so
    its date must survive a newer, null read."""
    older = _li(source="zacchaeus", sale_date=datetime(2026, 10, 19),
                last_seen=datetime(2026, 9, 15))
    newer_postponed = _li(source="zacchaeus", sale_date=None, auction_status="postponed",
                           last_seen=datetime(2026, 12, 16))
    merged = older.merge(newer_postponed)
    assert merged.sale_date == datetime(2026, 10, 19)


def test_volatile_field_history_keeps_superseded_value():
    """'nothing is lost': the superseded value lands in raw['_volatile_history']."""
    old_scrape = _li(source="zacchaeus", sale_date=datetime(2026, 10, 19),
                      last_seen=datetime(2026, 9, 15))
    new_scrape = _li(source="zacchaeus", sale_date=datetime(2026, 10, 7),
                      last_seen=datetime(2026, 12, 16))
    merged = old_scrape.merge(new_scrape)
    hist = merged.raw["_volatile_history"]["sale_date"]
    assert hist[-1]["value"] == datetime(2026, 10, 19).isoformat()


def test_volatile_field_history_is_capped():
    """A field that flips every run does not grow raw without bound."""
    row = _li(source="zacchaeus", sale_date=datetime(2026, 1, 1),
              last_seen=datetime(2026, 1, 1))
    for day in range(2, 10):
        nxt = _li(source="zacchaeus", sale_date=datetime(2026, 1, day),
                  last_seen=datetime(2026, 1, day))
        row = row.merge(nxt)
    assert len(row.raw["_volatile_history"]["sale_date"]) <= 5


# ---- volatile RAW blocks (2026-12-22 follow-up) ----
#
# current_bid and the owed-amount/unpaid-years fields have NO top-level Listing field
# at all -- they live only inside raw['upset_bid'] / raw['tax_owed']. _deep_merge_dict's
# generic "b wins on leaf collision" is backwards for these in board_persist.py's
# dominant fresh.merge(prior) call (self=fresh=a, other=prior=b -- prior's leaf wins),
# so they froze the same way a top-level field did. Real case: an Iredell row's
# current_bid stuck at 23,100 while the live source already showed 25,000.

def test_iredell_style_current_bid_updates_to_the_newer_scrape():
    older = _li(source="zacchaeus", last_seen=datetime(2026, 12, 10),
                raw={"upset_bid": {"current_bid": 23_100, "deadline_iso": "2026-12-20"}})
    newer = _li(source="zacchaeus", last_seen=datetime(2026, 12, 16),
                raw={"upset_bid": {"current_bid": 25_000, "deadline_iso": "2026-12-20"}})
    # the bug's own mechanism: the STALE row ends up as `self` (board_persist.py's
    # fresh.merge(prior) puts prior as `other`=b, whose leaf used to win)
    merged = older.merge(newer)
    assert merged.raw["upset_bid"]["current_bid"] == 25_000
    merged2 = newer.merge(older)
    assert merged2.raw["upset_bid"]["current_bid"] == 25_000


def test_tax_owed_block_updates_to_the_newer_scrape():
    older = _li(source="nc_ptscloud_delinquent_tax", last_seen=datetime(2026, 11, 1),
                raw={"tax_owed": {"balance": 4_200.0, "year": 2024, "years_delinquent": 1}})
    newer = _li(source="nc_ptscloud_delinquent_tax", last_seen=datetime(2026, 12, 16),
                raw={"tax_owed": {"balance": 5_650.0, "year": 2025, "years_delinquent": 2}})
    merged = older.merge(newer)
    assert merged.raw["tax_owed"]["balance"] == 5_650.0
    assert merged.raw["tax_owed"]["years_delinquent"] == 2


def test_volatile_raw_block_requires_same_source():
    """Cross-source: a different source's last_seen says nothing about whether IT
    re-checked this block -- keep the existing fill-only (deep-merge leaf) behavior."""
    self_row = _li(source="zacchaeus", last_seen=datetime(2026, 12, 10),
                    raw={"upset_bid": {"current_bid": 23_100}})
    other_row = _li(source="nc_upset_bids", last_seen=datetime(2026, 12, 16),
                     raw={"upset_bid": {"current_bid": 99_999}})
    merged = self_row.merge(other_row)
    # unaffected by the atomic-block rule; falls through to _deep_merge_dict's own
    # "other's leaf wins" behavior -- documented and tested separately.
    assert merged.raw["upset_bid"]["current_bid"] == 99_999


def test_volatile_raw_block_newer_missing_does_not_erase():
    older = _li(source="zacchaeus", last_seen=datetime(2026, 12, 10),
                raw={"upset_bid": {"current_bid": 23_100}})
    newer_blank = _li(source="zacchaeus", last_seen=datetime(2026, 12, 16), raw={})
    merged = older.merge(newer_blank)
    assert merged.raw["upset_bid"]["current_bid"] == 23_100


def test_volatile_raw_block_history_keeps_superseded_leaf():
    older = _li(source="zacchaeus", last_seen=datetime(2026, 12, 10),
                raw={"upset_bid": {"current_bid": 23_100}})
    newer = _li(source="zacchaeus", last_seen=datetime(2026, 12, 16),
                raw={"upset_bid": {"current_bid": 25_000}})
    merged = older.merge(newer)
    hist = merged.raw["_volatile_history"]["raw:upset_bid:current_bid"]
    assert hist[-1]["value"] == 23_100


def test_volatile_raw_block_other_side_only_leaf_is_filled_not_overridden():
    """A leaf only ONE side sets at all (not a same-source conflict) is filled in by
    the existing deep merge, same as before this fix -- e.g. nc_upset_bids.py's own
    _fold() merges a table-shape parse (has the real minimum_upset_bid) with a
    text-block parse of the SAME page (only a derived estimate) -- a whole-block swap
    would silently drop whichever side merge() didn't pick as newer."""
    has_real = _li(source="national.nc_upset_bids", last_seen=datetime(2026, 12, 10),
                    raw={"upset_bid": {"minimum_upset_bid": 48_620.25}})
    has_estimate_only = _li(source="national.nc_upset_bids", last_seen=datetime(2026, 12, 10),
                             raw={"upset_bid": {"minimum_upset_bid_estimated": 50_000.0}})
    merged = has_estimate_only.merge(has_real)
    assert merged.raw["upset_bid"]["minimum_upset_bid"] == 48_620.25
    assert merged.raw["upset_bid"]["minimum_upset_bid_estimated"] == 50_000.0


def test_non_volatile_field_unaffected_by_recency():
    """owner_name is an identity-adjacent field, not in the volatile set -- it must
    keep first-non-null-wins regardless of last_seen, even same-source."""
    self_row = _li(source="zacchaeus", owner_name="Jane Doe",
                    last_seen=datetime(2026, 9, 15))
    newer_other = _li(source="zacchaeus", owner_name="John Smith",
                       last_seen=datetime(2026, 12, 16))
    merged = self_row.merge(newer_other)
    assert merged.owner_name == "Jane Doe"  # unchanged: not a volatile field
