from datetime import date

from foreclosure_scraper.call_ready import death_bound, estate_fact


def _row(owner, raw, first_seen=None):
    row = {"owner_name": owner, "raw": raw}
    if first_seen:
        row["first_seen"] = first_seen
    return row


TODAY = date(2026, 12, 22)


def test_probate_filing_date_gives_dead_on_or_before_bound():
    raw = {"probate": {"decedent": "John Smith", "case_number": "26E001234",
                        "filing_date": "2026-03-01"}}
    bound = death_bound(_row("SMITH JOHN ESTATE", raw), TODAY)
    assert bound == {"kind": "dead_on_or_before", "date": "2026-03-01"}


def test_nc_ecourts_estates_filed_date_gives_dead_on_or_before_bound_when_no_probate():
    raw = {"nc_ecourts_estates": {"case_type": "Estate", "decedent": "Jane Doe",
                                   "filed_date_iso": "2026-05-15", "executor": "Bob Doe"}}
    bound = death_bound(_row("DOE JANE HEIRS", raw), TODAY)
    assert bound == {"kind": "dead_on_or_before", "date": "2026-05-15"}


def test_probate_filing_date_wins_over_nc_ecourts_estates():
    raw = {
        "probate": {"decedent": "John Smith", "case_number": "26E001234",
                     "filing_date": "2026-03-01"},
        "nc_ecourts_estates": {"case_type": "Estate", "decedent": "John Smith",
                                "filed_date_iso": "2026-05-15"},
    }
    bound = death_bound(_row("SMITH JOHN ESTATE", raw), TODAY)
    assert bound == {"kind": "dead_on_or_before", "date": "2026-03-01"}


def test_tax_stop_bound_only_fires_with_heir_or_estate_wording():
    raw = {"verification": [{"signal": "tax_lien", "verdict": "confirmed",
                              "evidence": {"delinquent_by_year": {"2022": 100, "2023": 200}}}]}
    assert death_bound(_row("SMITH JOHN", raw), TODAY) is None
    bound = death_bound(_row("SMITH JOHN HEIRS", raw), TODAY)
    assert bound == {"kind": "stopped_paying_on_or_after", "date": "2022-01-01"}


def test_no_source_gives_no_bound():
    assert death_bound(_row("SMITH JOHN HEIRS", {}), TODAY) is None


def test_estate_fact_sees_nc_ecourts_estates_rows():
    raw = {"nc_ecourts_estates": {"case_type": "Estate", "decedent": "Jane Doe",
                                   "filed_date_iso": "2026-05-15", "executor": "Bob Doe"}}
    fact = estate_fact(_row("DOE JANE HEIRS", raw, first_seen="2026-12-01"), TODAY)
    assert fact["open"] != "none"
    assert fact["pr"] is True


def test_estate_fact_still_none_when_nc_ecourts_estates_block_is_empty():
    fact = estate_fact(_row("DOE JANE HEIRS", {"nc_ecourts_estates": {}}), TODAY)
    assert fact["open"] == "none"
