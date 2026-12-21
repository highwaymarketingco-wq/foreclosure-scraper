"""A refused write must leave the published parts and manifest exactly as they were.

Committing parts and THEN refusing leaves new parts behind an old manifest (a torn board).
"""
from __future__ import annotations

import collections
from pathlib import Path

import pytest

from foreclosure_scraper import web_artifact as wa
from foreclosure_scraper.models import Listing, ListingType

_Usage = collections.namedtuple("_Usage", "total used free")


def _lead(i: int) -> Listing:
    return Listing(source="src", source_url=f"https://example.test/u{i}",
                   listing_type=ListingType.FORECLOSURE_SALE, state="NC", county="Gaston",
                   street_address=f"{i + 1} Main St", zip_code="28052")


@pytest.fixture
def docs(tmp_path, monkeypatch):
    d = tmp_path / "docs"
    wa._LOAD_STAMPS.clear()
    wa._VERIFIED.clear()
    wa.write_artifact([_lead(i) for i in range(5)], {"notes": "seed"}, docs_dir=d)
    monkeypatch.delenv("BOARD_ALLOW_SHRINK", raising=False)
    return d


def _published(docs: Path) -> dict:
    files = sorted(docs.glob("listings_part_*")) + [docs / wa.MANIFEST_NAME]
    return {p.name: p.read_bytes() for p in files}


def _patch(docs: Path):
    return wa.patch_existing_rows({_lead(2).dedupe_key(): {"parcel_id": "P999"}},
                                  {"notes": "patch"}, docs_dir=docs)


def _full_disk(monkeypatch):
    monkeypatch.setattr(wa.shutil, "disk_usage", lambda p: _Usage(10**12, 10**12 - 1, 1))


def _high_water(docs: Path):
    (docs / "board_highwater.json").write_text('{"count": 1000}')


@pytest.mark.parametrize("arrange,match", [(_full_disk, "DISK GUARD"), (None, "COUNT GUARD")])
def test_refused_patch_leaves_parts_and_manifest_untouched(docs, monkeypatch, arrange, match):
    arrange(monkeypatch) if arrange else _high_water(docs)
    before = _published(docs)
    with pytest.raises(RuntimeError, match=match):
        _patch(docs)
    assert _published(docs) == before
    assert not list(docs.glob("*.tmp")) and not list(docs.glob(".write_parts_staging*"))


def test_count_mismatch_refusal_leaves_parts_untouched(docs, monkeypatch):
    monkeypatch.setattr(wa, "load_manifest",
                        lambda d: {"files": {"listings.json": {"records": 19}}})
    before = _published(docs)
    with pytest.raises(wa.BoardPatchCountMismatch):
        _patch(docs)
    assert _published(docs) == before


def test_patch_that_matches_nothing_does_not_rewrite_parts(docs):
    part = next(docs.glob("listings_part_*"))
    inode = part.stat().st_ino
    stats = wa.patch_existing_rows({"parcel:NC:gaston:nope": {"parcel_id": "X"}}, {},
                                   docs_dir=docs)
    assert not stats["written"]
    assert part.stat().st_ino == inode


@pytest.mark.parametrize("count,match", [(None, "COUNT GUARD"), (5, "expected 5 rows")])
def test_refused_stream_write_leaves_parts_untouched(docs, count, match):
    before = _published(docs)
    with pytest.raises(RuntimeError, match=match):
        wa.write_board_stream(docs, iter(wa.read_board_records(docs)[:2]), {}, count=count)
    assert _published(docs) == before
