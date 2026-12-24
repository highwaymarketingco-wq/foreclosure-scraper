"""Which row sources this run actually re-read in full.

merge_prior_board() ages a prior row that was not re-scraped. Absence only means something if
its source ran, so only rows of a source in this set are aged. Anything short of a complete,
clean read (error, block, timeout, partial, zero rows, under the source's expected minimum, a
refused browser or solver step) leaves that source's rows untouched.
"""
from __future__ import annotations

from typing import Iterable


def ran_ok_sources(entries: Iterable[dict]) -> set[str]:
    """entries: {slug, count, outcome, expected_min, row_sources, blocked}, one per source run."""
    ok: set[str] = set()
    bad: set[str] = set()
    for e in entries:
        slug = str(e.get("slug") or "")
        if not slug:
            continue
        count = int(e.get("count") or 0)
        names = set(e.get("row_sources") or ()) or {slug}
        good = (str(e.get("outcome") or "") == "OK" and not e.get("blocked")
                and count > 0 and count >= int(e.get("expected_min") or 0))
        (ok if good else bad).update(names)
    return ok - bad
