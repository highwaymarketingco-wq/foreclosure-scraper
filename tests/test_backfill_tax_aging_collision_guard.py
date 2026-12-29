"""backfill_tax_aging: the patch collision guard counts dedupe keys over the WHOLE board.

VM3, 2026-12-21: the same 4 patches were staged on 187 passes in a row. The guard counted
keys per county, but addr:<street>|<zip> and url:<page> keys do not include the county:
  * two rows at one address, filed under different counties, each had a "unique" key in its
    own county, so each pass wrote one row's tax_owed onto BOTH rows and the next pass wrote
    the other row's back;
  * an identity-less row keyed url:<statewide page> was staged every pass and refused every
    pass (unsafe identity: the key names dozens of rows in other counties).
"""
from __future__ import annotations

import contextlib
import importlib.util
import sys
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "backfill_tax_aging", Path(__file__).resolve().parent.parent / "scripts" / "backfill_tax_aging.py")
bta = importlib.util.module_from_spec(_SPEC)
sys.modules["backfill_tax_aging"] = bta
_SPEC.loader.exec_module(bta)  # type: ignore[union-attr]

DOR = "https://dor.sc.gov/delinquent-taxpayers"


def _row(source, county, **kw) -> dict:
    base = {"state": "SC", "county": county, "source": source, "listing_type": "tax_lien",
            "source_url": f"https://x.example/{source}/{county}", "raw": {"lien": {"amt": 1}}}
    base.update(kw)
    return base


BOARD = [
    # one address, two rows, filed under two counties: neither may be patched
    _row("counties_sc.sc_state_tax_lien", "Berkeley", street_address="102 Bayleaf Ct", zip_code="29483"),
    _row("counties_sc.sc_dew_lien_registry", "Dorchester", street_address="102 Bayleaf Ct", zip_code="29483"),
    # identity-less rows sharing a statewide url: key, one per county: none may be patched
    _row("counties_sc.sc_state_tax_lien", "Sumter", source_url=DOR),
    _row("counties_sc.sc_state_tax_lien", "Fairfield", source_url=DOR),
    # an ordinary row with its own parcel: patched
    _row("counties_sc.some_tax", "Sumter", parcel_id="123-45-67-890"),
    # a row whose raw is not a dict still counts toward the key count of its twin
    _row("counties_sc.some_tax", "Lee", parcel_id="555-00-11-222"),
    {**_row("counties_sc.other", "Lee", parcel_id="555-00-11-222"), "raw": None},
]


@pytest.fixture
def run(monkeypatch, tmp_path):
    import foreclosure_scraper.board_stream as bs
    import foreclosure_scraper.enrichment_tax_owed as eto
    import foreclosure_scraper.web_artifact as wa
    calls: list[dict] = []

    def fake_enrich(listings):
        for li in listings:
            li.raw["tax_owed"] = {"balance": 100.0, "source": li.source}

    def fake_patch(patches, summary, docs_dir=None):
        calls.append(dict(patches))
        return {"applied": len(patches), "existing": len(BOARD), "not_found": 0,
                "duplicate_key_matches": 0}

    monkeypatch.setattr(bs, "iter_board_rows", lambda _p: iter([dict(r) for r in BOARD]))
    monkeypatch.setattr(eto, "enrich_tax_owed", fake_enrich)
    monkeypatch.setattr(wa, "patch_existing_rows", fake_patch)
    monkeypatch.setattr(wa, "board_lock", lambda *a, **k: contextlib.nullcontext())
    monkeypatch.setattr(bta, "UNDO_DIR", tmp_path / "undo")
    monkeypatch.setattr(sys, "argv", ["backfill_tax_aging.py"])

    def _run():
        assert bta.main() == 0
        return calls
    return _run


def test_only_rows_whose_key_is_unique_on_the_whole_board_are_patched(run, capsys):
    calls = run()
    staged = {k: v for c in calls for k, v in c.items()}
    assert len(staged) == 1
    (key, patch), = staged.items()
    assert key.startswith("parcel:") and "1234567890" in key.replace("-", "")
    assert patch == {"raw": {"tax_owed": {"balance": 100.0, "source": "counties_sc.some_tax"}}}
    out = capsys.readouterr().out
    assert "patches staged: 1 (dropped as dedupe_key collisions: 5)" in out


def test_row_key_matches_the_board_key_and_tolerates_a_malformed_row():
    from foreclosure_scraper.models import Listing
    r = BOARD[4]
    assert bta._row_key(r) == Listing.model_construct(
        **{k: r.get(k) for k in bta._LIGHT_FIELDS}).dedupe_key()
    assert bta._row_key({"state": 5, "county": ["x"], "parcel_id": {"a": 1}}) is None or \
        isinstance(bta._row_key({"state": 5, "county": ["x"], "parcel_id": {"a": 1}}), str)
