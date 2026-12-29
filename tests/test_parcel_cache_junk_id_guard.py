"""A cache holding placeholder / repeated-junk ids must never replace a real cache.

Beaufort NC and Hyde caches held '37013' x324, '0' x474, '9999999999' x58 (built 2026-09),
so no Beaufort or Hyde parcel could be found by id.
"""
import sqlite3
from pathlib import Path

import pytest

from foreclosure_scraper.parcel_cache import is_placeholder_id, junk_id_cache_reason

REAL = [(f"95001{i:05d}",) for i in range(1000)]


@pytest.mark.parametrize("k", ["", "0", "00000", "9999999999", "37013", "370950",
                               "370959999999999", "370130000000000"])
def test_placeholders(k):
    assert is_placeholder_id(k)


@pytest.mark.parametrize("k", ["7635289022", "370137635289022", "556909484", "9500186724",
                               "37013556909", "14142"])
def test_real_ids_are_not_placeholders(k):
    assert not is_placeholder_id(k)


def test_real_cache_passes_even_with_a_shared_condo_pin():
    assert junk_id_cache_reason([(f"95002{i:06d}",) for i in range(5000)] + [("7635289022",)] * 74) is None


@pytest.mark.parametrize("junk,n", [("37013", 324), ("0", 474), ("9999999999", 58), ("370950", 5)])
def test_cache_with_placeholder_rejected(junk, n):
    assert junk_id_cache_reason(REAL + [(junk,)] * n)


def test_one_real_looking_id_dominating_rejected():
    assert junk_id_cache_reason(REAL + [("1234567890",)] * 500)


@pytest.mark.parametrize("name", ["beaufort_nc", "hyde"])
def test_shipped_caches_have_no_placeholder_ids(name):
    p = Path(__file__).resolve().parent.parent / "data" / "parcel_cache" / f"{name}.sqlite"
    if not p.exists():
        pytest.skip("cache not present")
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    ids = [r[0] for r in con.execute("select distinct id from parcels")]
    con.close()
    assert junk_id_cache_reason([(i,) for i in ids]) is None
