from foreclosure_scraper.call_ready import death_fact


def _row(owner, raw):
    return {"owner_name": owner, "raw": raw}


def test_probate_date_wins_and_is_sourced_probate():
    raw = {"probate": {"decedent": "John Smith", "case_number": "26E001234",
                        "date_of_death": "2026-01-15"}}
    fact = death_fact(_row("SMITH JOHN ESTATE", raw))
    assert fact["date_of_death"] == "2026-01-15"
    assert fact["date_of_death_source"] == "probate"


def test_sc_probate_notice_date_used_when_no_probate_record():
    raw = {"sc_probate_notice": {"estate": "Jane Doe", "case_number": "2026ES0001",
                                  "date_of_death": "December 24, 2025"}}
    fact = death_fact(_row("DOE JANE HEIRS", raw))
    assert fact["date_of_death"] == "2025-12-24"
    assert fact["date_of_death_source"] == "sc_probate_notice"


def test_obituary_date_used_only_when_no_stronger_source_and_is_sourced_obituary():
    raw = {"obituary": {"decedent": "Mary Jones", "death_date": "August 3,2026"}}
    fact = death_fact(_row("JONES MARY HEIRS", raw))
    assert fact["date_of_death"] == "2026-08-03"
    assert fact["date_of_death_source"] == "obituary"
    assert "obituary" in fact["weak"]


def test_probate_date_takes_priority_over_obituary_when_both_present():
    raw = {
        "probate": {"decedent": "Mary Jones", "case_number": "26E009999",
                     "date_of_death": "2026-07-01"},
        "obituary": {"decedent": "Mary Jones", "death_date": "August 3, 2026"},
    }
    fact = death_fact(_row("JONES MARY HEIRS", raw))
    assert fact["date_of_death"] == "2026-07-01"
    assert fact["date_of_death_source"] == "probate"


def test_no_date_anywhere_leaves_source_none():
    fact = death_fact(_row("JONES MARY HEIRS", {}))
    assert fact["date_of_death"] is None
    assert fact["date_of_death_source"] is None


def test_obituary_with_unparseable_death_date_leaves_source_none():
    raw = {"obituary": {"decedent": "Mary Jones", "death_date": "unknown"}}
    fact = death_fact(_row("JONES MARY HEIRS", raw))
    assert fact["date_of_death"] is None
    assert fact["date_of_death_source"] is None
    assert "obituary" in fact["weak"]
