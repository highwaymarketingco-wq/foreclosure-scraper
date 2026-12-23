"""owner_mailing_refresh: county filter parsing and the snapshot memory guard."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import owner_mailing_refresh as m  # noqa: E402


def test_parse_counties():
    assert m.parse_counties("SC:Union, NC:Burke ,,SC:Laurens") == {"SC:Union", "NC:Burke", "SC:Laurens"}
    assert m.parse_counties("") == set() and m.parse_counties(None) == set()


def test_small_snapshot_is_used_as_is(tmp_path):
    p = tmp_path / "listings.json"
    p.write_text("[]")
    assert m.snapshot_for_scoring(p) == p


def test_huge_snapshot_is_never_parsed(tmp_path, monkeypatch):
    p = tmp_path / "listings.json"
    p.write_text("[]")
    monkeypatch.setattr(m, "_MAX_SNAPSHOT_BYTES", 1)          # pretend the file is "too big"
    out = m.snapshot_for_scoring(p)
    assert out != p and not out.exists()                       # score_board treats a missing file as no index


def test_missing_snapshot_passes_through(tmp_path):
    p = tmp_path / "listings.json"
    assert m.snapshot_for_scoring(p) == p


# --- withhold_unconfirmed_situs_matches (2026-12-23) --------------------------------

from datetime import datetime as _dt  # noqa: E402

from foreclosure_scraper.models import Listing, ListingType, PropertyKind  # noqa: E402

_NOW = _dt(2026, 12, 23, 12, 0, 0)


def _lead(raw):
    return Listing(source="counties_generic.test", source_url="https://example.test/x",
                   listing_type=ListingType.DISTRESSED, property_kind=PropertyKind.SINGLE_FAMILY,
                   state="NC", county="Test", first_seen=_NOW, last_seen=_NOW, raw=raw)


def test_situs_match_with_no_independent_evidence_is_withheld():
    li = _lead({"owner_mailing": {"owner": "JONES BOB", "mailing": "1 ELM ST", "matched_field": "situs"},
                "distressed": {"agent_name": "Jane Realtor"}})  # no owner/address field of its own
    withheld = m.withhold_unconfirmed_situs_matches([li])
    assert withheld == 1
    assert "owner_mailing" not in li.raw
    cands = li.raw["owner_mailing_candidates"]
    assert len(cands) == 1 and cands[0]["owner"] == "JONES BOB"
    assert "reason" in cands[0] and "withheld_at" in cands[0]


def test_situs_match_with_independent_evidence_stays_live():
    li = _lead({"owner_mailing": {"owner": "SMITH JOHN", "mailing": "104 MAIN ST", "matched_field": "situs"},
                "avalon_wildfire": {"owner": "SMITH JOHN", "situs_raw": "104 MAIN ST"}})
    withheld = m.withhold_unconfirmed_situs_matches([li])
    assert withheld == 0
    assert li.raw["owner_mailing"]["owner"] == "SMITH JOHN"
    assert "owner_mailing_candidates" not in li.raw


def test_parcel_exact_match_stays_live_even_with_no_independent_evidence():
    li = _lead({"owner_mailing": {"owner": "JONES BOB", "mailing": "1 ELM ST", "matched_field": "Record_Number"},
                "distressed": {"agent_name": "Jane Realtor"}})
    withheld = m.withhold_unconfirmed_situs_matches([li])
    assert withheld == 0
    assert li.raw["owner_mailing"]["owner"] == "JONES BOB"


def test_no_owner_mailing_result_is_a_no_op():
    li = _lead({"distressed": {"agent_name": "Jane Realtor"}})
    withheld = m.withhold_unconfirmed_situs_matches([li])
    assert withheld == 0
    assert "owner_mailing" not in li.raw
