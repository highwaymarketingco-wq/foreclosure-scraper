"""The divorce signal's date comes only from the owner's own case (fixed 2026-12-22)."""
from __future__ import annotations

from datetime import date

from foreclosure_scraper.distress_score import _divorce_signal
from foreclosure_scraper.name_normalize import caption_case_agrees, owner_full_middle

TODAY = date(2026, 12, 22)


def dv(*cases):
    return {"county_deed_ref": {"date": "1990-01-01"},   # acquired before every case (owner rule 2026-12-22)
            "divorce": {"case_count": len(cases),
                        "cases": [{"filed_date": d, "parties": p, "role": "Plaintiff"} for d, p in cases]}}


def test_another_persons_recent_case_no_longer_dates_the_signal():
    # the owner's own divorce is from 1998; a different David Taylor divorced last year
    row = dv(("1998-03-16", "DAVID CARROLL TAYLOR vs. ANN B TAYLOR"),
             ("2025-11-02", "KAREN B TAYLOR vs. DAVID L TAYLOR"))
    assert _divorce_signal(row, TODAY, "TAYLOR DAVID CARROLL") is None


def test_the_owners_own_recent_case_still_scores():
    row = dv(("1996-12-11", "DEBORAH F TAYLOR vs. DAVID R TAYLOR"),
             ("2025-06-10", "Toni Roberts Taylor vs. David Carroll Taylor"))
    # Since 2026-12-23 the suffix must agree too: "... JR" is not the party "David Carroll Taylor".
    assert _divorce_signal(row, TODAY, "TAYLOR DAVID CARROLL JR") is None
    assert _divorce_signal(row, TODAY, "TAYLOR DAVID CARROLL")[0] == "divorce"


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
    parties = ["WILLIAM MARK BROWN vs. SUE ANN BROWN", "William Michael Brown vs. Jo Lee Brown",
               "William M Brown, Jr vs. Tammera J Brown"]
    owner = "BROWN WILLIAM M JR BROWN TAMMERA J"
    assert caption_case_agrees(owner, parties[2], parties)          # the two co-owners
    assert not caption_case_agrees(owner, parties[0], parties)      # one of two other William M.s
    row = dv(("2025-01-05", parties[0]), ("2025-02-05", parties[1]), ("2022-07-16", parties[2]))   # inside the 5-year window
    assert _divorce_signal(row, TODAY, owner)[0] == "divorce"
    assert _divorce_signal(dv(("2025-01-05", parties[0]), ("2025-02-05", parties[1])), TODAY, owner) is None


def test_people_who_do_not_fit_the_owners_initial_are_not_rivals():
    # three other Timothys on the row, none with a D: the one Timothy D. is the owner
    parties = ["LISA EDENS vs. TIMOTHY ENOS EDENS SR", "TAMARA BONDS vs. TIMOTHY ENOS EDENS JR",
               "Timothy David Edens vs. Andrea D. Edens"]
    assert caption_case_agrees("EDENS TIMOTHY D", parties[2], parties)
    assert not caption_case_agrees("EDENS TIMOTHY D", parties[0], parties)


def test_a_different_whole_middle_name_is_a_different_person_even_with_the_same_initial():
    parties = ["Dawn Renee Greene vs. Robert Kyle Greene"]
    assert not caption_case_agrees("GREENE ROBERT KEITH JR", parties[0], parties)
    assert _divorce_signal(dv(("2026-11-03", parties[0])), TODAY, "GREENE ROBERT KEITH JR") is None


def test_one_person_spelt_two_ways_against_the_same_spouse_is_one_person():
    parties = ["STEPHANIE CHARLENE ANGLIN vs. THOMAS WAYNE ANGLIN", "STEPHANIE CHARLES ANGLIN vs. THOMAS WAYNE ANGLIN"]
    assert caption_case_agrees("ANGLIN STEPHANIE C", parties[1], parties)


def test_the_sc_enricher_stamps_the_category_only_for_an_own_case():
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from foreclosure_scraper.enrichment_sc_divorce import _apply
    now = datetime(2026, 12, 22, tzinfo=timezone.utc)
    cases = [{"parties": "JOSE ALFREDO LOPEZ vs. ELIZABETH ANN LOPEZ", "filed_date": "1999-03-04"},
             {"parties": "Jose Antonio Lopez vs. Maria Goins", "filed_date": "2025-04-11"}]
    li = SimpleNamespace(raw={"distress_stack": {"categories": []}}, state="SC", county="Greenville", owner_name="LOPEZ JOSE A")
    _apply(li, cases, now)
    assert li.raw["divorce"]["match"] == "agrees" and li.raw["divorce"]["own_case_count"] == 0
    assert li.raw["distress_stack"]["categories"] == []             # two men fit the initial: not stamped
    li2 = SimpleNamespace(raw={"distress_stack": {"categories": []}}, state="SC", county="Greenville", owner_name="LOPEZ JOSE A")
    _apply(li2, cases[1:], now)
    assert li2.raw["distress_stack"]["categories"] == ["divorce"] and li2.raw["divorce"]["own_case_count"] == 1


def test_owner_full_middle_reads_both_name_orders():
    assert owner_full_middle("TAYLOR DAVID CARROLL JR") == "CARROLL"
    assert owner_full_middle("David Carroll Taylor") == "CARROLL"
    assert owner_full_middle("Taylor, David C") == "C"
    assert owner_full_middle("TAYLOR DAVID") == "" and owner_full_middle(None) == ""
