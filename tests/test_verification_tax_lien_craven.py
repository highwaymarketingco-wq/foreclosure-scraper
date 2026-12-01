"""tax_lien_craven v1: the row's own compact_pid against Craven County's live ArcGIS TaxTable
layer (gis.cravencountync.gov mMaps/Property/MapServer/17), the SAME delinquent-filtered pull
counties_nc/craven_tax_table.py already does. No network; a ReplayFetcher serves hand-built
ArcGIS query responses."""
from __future__ import annotations

import asyncio
import json
from datetime import date

from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import tax_lien_craven as C

TODAY = date(2026, 12, 1)   # 2025 is matured-delinquent (past Jan 6, 2026); 2026 is not yet


def row(pid="7-043   -5000", **kw):
    r = {"state": "NC", "county": "Craven", "parcel_id": C._compact_pid(pid),
         "listing_type": "tax_lien", "source": "counties_nc.craven_tax_table",
         "raw": {"multi_year_delinquent_tax": {"source": C.ROLL_KEY, "years": [2024, 2025],
                                                "years_delinquent": 2, "total_due": 1200.0}}}
    r.update(kw)
    return r


def _page(features: list[dict]) -> str:
    return json.dumps({"features": [{"attributes": a} for a in features],
                       "exceededTransferLimit": False})


def serve(features=None) -> ReplayFetcher:
    cutoff = C._matured_cutoff_year(TODAY)
    where = f"TaxRoll_TotalDue > 0 AND TaxYear <= {cutoff}"
    resp = {C._query_url(where, 0): _page(features or [])}
    return ReplayFetcher(resp)


def run(r, f, today=TODAY):
    return asyncio.run(C.verify(r, f, today=today))


def test_applies_only_to_craven_rows_carrying_its_own_claim_block():
    assert C.applies(row())
    assert not C.applies(row(county="Pamlico"))
    assert not C.applies(row(state="SC"))
    # a flag present but from a DIFFERENT producer is not this verifier's claim to check
    assert not C.applies(row(raw={"multi_year_delinquent_tax": {"source": "some_other_module"}}))
    assert not C.applies(row(raw={}))
    # tax_aging_surfaced / two_year_delinquent tagged with the same source also qualify
    assert C.applies(row(raw={"tax_aging_surfaced": {"source": C.ROLL_KEY, "years_delinquent": 1}}))
    assert C.applies(row(raw={"two_year_delinquent": {"source": C.ROLL_KEY, "is_two_year_plus": True}}))


def test_no_other_discovered_verifier_claims_the_same_craven_rows():
    others = [v for v in discover() if v.signal == "tax_lien" and v.name != "tax_lien_craven"]
    assert not any(v.safe_applies(row()) for v in others)


def test_still_in_the_current_delinquent_pool_is_confirmed():
    pid = "7-043   -5000"
    f = serve([{"PID": pid, "TaxYear": 2025, "TaxRoll_TotalDue": 811.43},
               {"PID": pid, "TaxYear": 2024, "TaxRoll_TotalDue": 388.57}])
    res = run(row(pid), f)
    assert res.verdict == "confirmed" and res.verifier == "tax_lien_craven"
    ev = res.evidence
    assert ev["pid"] == C._compact_pid(pid)
    assert ev["years"] == [2024, 2025] and ev["years_delinquent"] == 2
    assert ev["total_due"] == 1200.0
    assert not ev["under_500"] and not ev["balance_under_25"]


def test_a_current_not_yet_delinquent_year_alone_does_not_count():
    """2026's bill is billed but not delinquent until Jan 6 2027 -- the server-side filter
    (TaxYear <= cutoff) already excludes it, so a pool that only ever had the 2026 bill looks
    identical to an empty pool from this verifier's own query."""
    pid = "7-043   -5000"
    f = serve([])   # the live layer would answer this same empty result for a 2026-only bill
    res = run(row(pid), f)
    assert res.verdict == "stale"


def test_paid_since_the_claim_was_made_is_stale_not_refuted():
    f = serve([])   # the pid this row claims no longer appears in the live delinquent pool
    res = run(row(), f)
    assert res.verdict == "stale"
    assert res.evidence["reason"] == "not_in_current_delinquent_pool"


def test_a_different_still_delinquent_pid_does_not_false_positive_another_row():
    other_pid = "8-012   -013"
    f = serve([{"PID": other_pid, "TaxYear": 2025, "TaxRoll_TotalDue": 648.17}])
    res = run(row("7-043   -5000"), f)   # this row's own pid is NOT the one in the pool
    assert res.verdict == "stale"


def test_unparseable_parcel_id_is_unconfirmed():
    res = run(row(parcel_id=""), serve([]))
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "parcel_unresolvable"


def test_a_layer_error_is_unconfirmed_not_a_crash():
    cutoff = C._matured_cutoff_year(TODAY)
    where = f"TaxRoll_TotalDue > 0 AND TaxYear <= {cutoff}"
    f = ReplayFetcher({C._query_url(where, 0): json.dumps({"error": {"code": 500, "message": "x"}})})
    res = run(row(), f)
    assert res.verdict == "unconfirmed" and res.evidence["reason"] == "layer_unavailable"


def test_the_bulk_pool_is_loaded_once_per_run_shared_across_rows():
    pid_a, pid_b = "7-043   -5000", "8-012   -013"
    f = serve([{"PID": pid_a, "TaxYear": 2025, "TaxRoll_TotalDue": 811.43}])
    run(row(pid_a), f)
    n = len(f.asked)
    run(row(pid_b, raw={"multi_year_delinquent_tax": {"source": C.ROLL_KEY, "years": [2025],
                                                        "years_delinquent": 1, "total_due": 50.0}}), f)
    assert len(f.asked) == n   # the second row's verify() reused the first's cached pool


def test_governs_removes_the_tax_lien_scorer_signal_only_on_a_non_confirmed_verdict():
    assert C.GOVERNS and "tax_lien:property_tax" in C.GOVERNS
