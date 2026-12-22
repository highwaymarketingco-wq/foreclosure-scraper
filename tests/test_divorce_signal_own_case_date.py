"""The divorce signal's date comes only from the owner's own case (fixed 2026-12-22)."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper.distress_score import _divorce_signal
from foreclosure_scraper.name_normalize import caption_case_agrees, owner_full_middle

TODAY = date(2026, 12, 22)


def dv(*cases):
    return {"divorce": {"case_count": len(cases),
                        "cases": [{"filed_date": d, "parties": p, "role": "Plaintiff"} for d, p in cases]}}


def test_another_persons_recent_case_no_longer_dates_the_signal():
    # the owner's own divorce is from 1998; a different David Taylor divorced last year
    row = dv(("1998-03-16", "DAVID CARROLL TAYLOR vs. ANN B TAYLOR"),
             ("2025-11-02", "KAREN B TAYLOR vs. DAVID L TAYLOR"))
    assert _divorce_signal(row, TODAY, "TAYLOR DAVID CARROLL") is None


def test_the_owners_own_recent_case_still_scores():
    row = dv(("1996-12-11", "DEBORAH F TAYLOR vs. DAVID R TAYLOR"),
             ("2025-06-10", "Toni Roberts Taylor vs. David Carroll Taylor"))
    assert _divorce_signal(row, TODAY, "TAYLOR DAVID CARROLL JR")[0] == "divorce"


def test_an_initial_is_not_enough_when_the_cases_name_several_people():
    row = dv(("1999-03-04", "JOSE ALFREDO LOPEZ vs. ELIZABETH ANN LOPEZ"),
             ("2025-04-11", "Jose Antonio Lopez vs. Maria Goins"))
    assert _divorce_signal(row, TODAY, "LOPEZ JOSE A") is None
    # one person only on the row: the initial is still enough, as before
    one = dv(("2025-04-11", "Jose Antonio Lopez vs. Maria Goins"))
    assert _divorce_signal(one, TODAY, "LOPEZ JOSE A")[0] == "divorce"
    # an initial and a full name that fit each other are one person, not several
    same = dv(("2019-06-21", "LANA GILCHRIST vs. ALLAN JEROME HARDEN"), ("2024-08-09", "Allan J. Harden vs. Lana Gilchrist"))
    assert _divorce_signal(same, TODAY, "HARDEN ALLAN J")[0] == "divorce"


def test_both_co_owners_as_the_two_parties_counts_even_among_several_people():
    parties = ["WILLIAM ROBERT BROWN vs. SUE ANN BROWN", "William M Brown, Jr vs. Tammera J Brown"]
    owner = "BROWN WILLIAM M JR BROWN TAMMERA J"
    assert caption_case_agrees(owner, parties[1], parties)
    assert not caption_case_agrees(owner, parties[0], parties)
    row = dv(("2001-01-05", parties[0]), ("2026-07-16", parties[1]))
    assert _divorce_signal(row, TODAY, owner)[0] == "divorce"


def test_owner_full_middle_reads_both_name_orders():
    assert owner_full_middle("TAYLOR DAVID CARROLL JR") == "CARROLL"
    assert owner_full_middle("David Carroll Taylor") == "CARROLL"
    assert owner_full_middle("Taylor, David C") == "C"
    assert owner_full_middle("TAYLOR DAVID") == "" and owner_full_middle(None) == ""
