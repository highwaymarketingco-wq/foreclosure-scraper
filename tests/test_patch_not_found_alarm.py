"""A by-key patch whose rows mostly cannot be found logs one error line a fleet check can grep
(board.patch_not_found_high). 2026-12-23: a key-rule change left stored keys behind and
writers re-sent unfindable patches for hours without a word."""
from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from foreclosure_scraper import board_db
from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing


def _lead(i):
    return Listing(source="t.src", source_url=f"https://x.test/{i}", state="NC",
                   county="Wake", street_address=f"{i} Oak St", zip_code="27601")


@pytest.fixture(params=["files", "database"])
def docs(request, tmp_path, monkeypatch):
    monkeypatch.delenv(board_db.ENV, raising=False)
    board_db._BOUND_CACHE.clear()
    d = tmp_path / "docs"
    d.mkdir(parents=True)
    wa.write_artifact([_lead(i) for i in range(1, 41)], {"notes": "seed"}, docs_dir=d)
    if request.param == "database":
        monkeypatch.setenv(board_db.ENV, str(tmp_path / "board.db"))
        board_db.import_from_docs(d)
    yield d
    board_db._BOUND_CACHE.clear()


def _events(patches, docs):
    with capture_logs() as logs:
        out = wa.patch_existing_rows(patches, {"my_writer": "n"}, docs_dir=docs)
    return out, [e for e in logs if e["event"] == "board.patch_not_found_high"]


def test_mostly_unfindable_patches_log_one_error_line(docs):
    good = {_lead(i).dedupe_key(): {"living_sqft": 1} for i in range(1, 4)}
    bad = {f"case:NC:wake:ust{i:05d}": {"living_sqft": 1} for i in range(20)}
    out, ev = _events({**good, **bad}, docs)
    assert out["applied"] == 3 and out["not_found"] == 20 and out["not_found_high"] is True
    assert len(ev) == 1 and ev[0]["log_level"] == "error"
    assert (ev[0]["patches"], ev[0]["not_found"], ev[0]["applied"]) == (23, 20, 3)
    assert ev[0]["share"] == 0.87 and ev[0]["key_forms"] == {"addr": 3, "case": 20}
    assert ev[0]["writer"] == "my_writer"


def test_a_few_misses_in_a_large_patch_are_not_an_alarm(docs):
    good = {_lead(i).dedupe_key(): {"living_sqft": 1} for i in range(1, 41)}
    out, ev = _events({**good, "case:NC:wake:gone1": {"living_sqft": 1},
                       "case:NC:wake:gone2": {"living_sqft": 1}}, docs)
    assert out["not_found"] == 2 and not ev and "not_found_high" not in out


def test_under_the_minimum_count_is_not_an_alarm(docs):
    out, ev = _events({f"case:NC:wake:gone{i}": {"living_sqft": 1} for i in range(4)}, docs)
    assert out["not_found"] == 4 and not ev
