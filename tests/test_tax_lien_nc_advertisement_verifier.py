"""The NC advertisement reader dates a listing and never calls a balance confirmed."""
import asyncio
from datetime import datetime

from foreclosure_scraper.verification.verifiers import tax_lien_nc_advertisement as V

ROW = {"source": V.ROW_SOURCE, "county": "McDowell",
       "raw": {V.BLOCK: {"county_id": "000000000001", "tax_year": 2025}}}
NOTICE = "shown below\nwere not paid as of April 21st , 2026 and I am hereby advertising"


def test_applies():
    assert V.applies(ROW)
    assert not V.applies({**ROW, "county": "Catawba"})
    assert not V.applies({**ROW, "source": "other"})


def test_dates():
    assert V.as_of(NOTICE, None) == ("2026-04-21", "printed")
    assert V.as_of("OWNER-NAME", datetime(2026, 3, 18)) == ("2026-03-18", "pdf_file")
    assert V.build_list([("o", "1", 1.0)], NOTICE, None) is None          # too few rows


def _run(monkeypatch, lst):
    async def fake(client, county):
        return lst
    monkeypatch.setattr(V, "_list_for", fake)
    return asyncio.run(V.verify(ROW, object()))


def test_verdicts(monkeypatch):
    lst = V.build_list([("o", "000000000001", 10.0), ("o", "000000000001", 5.5)],
                       NOTICE, None, min_records=1)
    r = _run(monkeypatch, lst)
    assert r.verdict == "unconfirmed"
    assert r.evidence["reason"] == "listed_unpaid_as_of_advertisement"
    assert r.evidence["amount_advertised"] == 15.5
    assert r.evidence["list_as_of"] == "2026-04-21"
    r = _run(monkeypatch, {**lst, "by_id": {}})
    assert (r.verdict, r.evidence["reason"]) == ("unconfirmed", "not_on_advertisement")
    assert _run(monkeypatch, None).evidence["reason"] == "list_unavailable"
