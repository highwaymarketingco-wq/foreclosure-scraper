"""Public hosts that refused the pull and now rest on every machine.

A refused source is not retried from another machine or a new route. Add the host here with the
date it may be tried again; the scrapers that list several hosts skip just that one.
"""
from __future__ import annotations

from datetime import date

#: host -> first day it may be asked again. Refusals read from the VM3 obituary harvest log,
#: 2026-12-25 to 12-28 (429 or 403 on every round).
RESTED_UNTIL: dict[str, date] = {
    "thedigitalcourier.com": date(2027, 1, 17),
    "wataugademocrat.com": date(2027, 1, 17),
    "averyjournal.com": date(2027, 1, 17),
    "grocefuneralhome.com": date(2027, 1, 17),
}


def is_rested(host: str, today: date | None = None) -> bool:
    until = RESTED_UNTIL.get((host or "").lower().removeprefix("www."))
    return until is not None and (today or date.today()) < until
