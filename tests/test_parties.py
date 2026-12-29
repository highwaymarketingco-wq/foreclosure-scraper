from datetime import date

from foreclosure_scraper.parties import NOT_PUBLISHED, parties_block, split_names, surplus_block
from foreclosure_scraper.publish_internal import scrub_raw

D = date(2026, 12, 29)


def names(s):
    return [p["name"] for p in split_names(s)]


def test_split_people_and_keep_organizations_whole():
    assert names("Doe, John A; Doe, Jane B") == ["Doe, John A", "Doe, Jane B"]
    assert names("DOE JOHN A & JANE B") == ["DOE JOHN A", "JANE B"]
    assert names("Q & Z FARMS OF NOWHERE INC") == ["Q & Z FARMS OF NOWHERE INC"]
    assert split_names("Q & Z FARMS OF NOWHERE INC")[0]["kind"] == "organization"
    assert names("Doe, John H, III") == ["Doe, John H, III"]


def test_flags_and_junk():
    p = split_names("DOE JOHN (HEIRS) ETAL")[0]
    assert p["name"] == "DOE JOHN" and p["heirs_of"] and p["others_not_named"]
    assert split_names("DOE JOHN &") == [{"name": "DOE JOHN", "kind": "person"}]
    assert split_names("DOE JOHN & ROE")[1]["surname_printed"] is False
    assert names("Each successful bidder other than") == []
    assert names("someone@example.com") == []
    assert names("DOE JOHN C / O ACME AGENT") == ["DOE JOHN"]


def test_estate_and_survivor_words_are_not_names():
    assert names("DOE JOHN P; ESTATE") == ["DOE JOHN P"]
    assert split_names("DOE RUTH F ESTATE") == [{"name": "DOE RUTH F", "kind": "person", "estate_of": True}]
    assert names("DOE SUE & JIM M SURVI") == ["DOE SUE", "JIM M"]


def test_care_of_agents_are_not_parties():
    assert names("%Sam Agent") == names("ATTN: SAM AGENT") == names("C/0 SAM AGENT") == []
    assert names("DOE JANE Q  C/O") == ["DOE JANE Q"]
    assert names("DOE JANE %SAM AGENT") == ["DOE JANE"]
    assert names("DOE JANE; ROE ANN C/O SAM AGENT") == ["DOE JANE", "ROE ANN"]


def test_role_words_are_flags_not_names():
    for raw in ("WF DOE JANE Q", "DOE JANE Q WF", "DOE JANE Q MRS", "DOE JANE Q TRUSTEE OF", "DOE JANE Q TR"):
        assert split_names(raw) == [{"name": "DOE JANE Q", "kind": "person", "role_listed": True}], raw
    assert names("WIFE  C/O") == []
    assert names("Vandelay, Trustee, Pat") == ["Vandelay, Pat"]
    assert names("Pat Doe, As Pr Of Estate Of Sam Doe, Jr.") == ["Pat Doe"]
    assert split_names("QZX FAMILY TR")[0]["kind"] == "organization"


def test_html_entities_are_unescaped_before_splitting():
    assert names("Doe, Pat O&#39;Roe") == ["Doe, Pat O'Roe"]
    assert names("DOE PAT &amp; SAM") == ["DOE PAT", "SAM"]
    assert names("amp") == []
    assert names("DOE PAT &NOTNAMED ROE") == ["DOE PAT", "NOTNAMED ROE"]


def test_sentence_fragments_and_placeholders():
    for raw in ("Unknown Occupants of 12 Nowhere Lane, Raleigh, NC", "All Other Occupants", "OF", "John Doe",
                "IF Pat Doe be deceased then any children", "OF FILING OF COMPLAINT Pat Doe",
                "UNKNOWN OWNER (CONFLICT", "12 NOWHERE DRIVE", "patdoe1", "any spouse, if any"):
        assert names(raw) == [], raw
    for raw in ("Unknown Spouse of Pat Q. Doe", "Pat Q. Doe Unknown Spouse, if any"):
        assert split_names(raw) == [{"name": "Pat Q. Doe", "kind": "person", "spouse_not_named": True}], raw
    p = split_names("Unknown Heirs, Assigns and Devisees of Pat Doe")[0]
    assert p["name"] == "Pat Doe" and p["heirs_of"]
    assert names("of Pat Doe") == ["Pat Doe"]
    assert names("Null, Pat") == ["Null, Pat"]


def test_ownership_shares_are_not_names():
    assert names("DOE PAT Q  50%") == names("DOE PAT Q 1/4") == names("DOE PAT Q (1/") == ["DOE PAT Q"]
    assert names("DOE PAT (99.9%) ROE SAM 1/2 INT") == ["DOE PAT", "ROE SAM"]
    assert names("DOE PAT TIC ROE SAM TIC") == ["DOE PAT", "ROE SAM"]
    assert names("DOE PAT ESTATE 1/2 ROE SAM 1/6&OTHERS") == ["DOE PAT", "ROE SAM"]
    assert names("DOE PAT L/E") == ["DOE PAT"]


def test_roll_shorthand_seen_on_the_board():
    assert names("DOE PAT 1/2 INTERES; ROE SAM 1/2 INTER ESTATE") == ["DOE PAT", "ROE SAM"]
    assert names("UNDIVIDED INTEREST DOE PAT") == names("U/INT DOE PAT") == names("DOE PAT MARITAL INTEREST") \
        == ["DOE PAT"]
    assert names("DOE PAT 1/2INT ROE SAM 1/2INT") == ["DOE PAT", "ROE SAM"]
    assert names("DOE PAT (JTWROS) II") == ["DOE PAT"]
    assert names("DOE PAT Q (ESTATE") == names("DOE PAT Q OWNER") == names("DOE PAT Q ( )") == ["DOE PAT Q"]
    assert names("DOE PAT Q LIFE; ESTATE AKA") == ["DOE PAT Q"]
    assert names("DOE PAT, C\\O SAM AGENT") == names("DOE PAT C/OSAM AGENT") == ["DOE PAT"]
    assert names("Pat Doe, plaintiff") == names("Pat Doe, by") == ["Pat Doe"]
    for raw in ("All Lawful Heirs of Pat Doe", "Pat Doe at Law of", "at Law of Pat Doe"):
        assert names(raw) == ["Pat Doe"], raw


def test_one_heir_brackets_and_estate_phrases():
    for raw in ("DOE PAT (HEIR)", "DOE PAT (HEIR", "Doe, Heir, Pat", "Doe, Minor Heir, Pat", "Doe, The Estate of Pat",
                "DOE PAT (ESTATE)", "DOE PAT ESTATE OF THE", "DOE PAT-TRUSTEE", "DOE PAT FOR THE"):
        assert len(names(raw)) == 1 and names(raw)[0].upper().replace(",", "") in ("DOE PAT",), raw
    assert names("SOLE HEIR") == names("[-]") == names("balance of") == []
    assert names("Minor, Pat") == ["Minor, Pat"]
    assert [p["kind"] for p in split_names("QZX TIRE & OIL")] == ["organization"]


def test_captions_give_only_the_asked_side():
    assert split_names("Roe v. Doe") == []
    assert [p["name"] for p in split_names("Roe v. Doe", "defendant")] == ["Doe"]
    assert [p["name"] for p in split_names("Roe vs Doe", "plaintiff")] == ["Roe"]
    assert names("PAT V. DOE") == ["PAT V. DOE"] and names("DOE PAT V JR") == ["DOE PAT V JR"]


def test_suit_rows_are_named_by_plaintiff_with_nothing_invented():
    b = parties_block({"source": "x.lis_pendens", "defendant": "Doe, John", "owner_name": "ROE ANN"}, D)
    assert b["basis"] == "named by plaintiff"
    d = b["defendant"][0]
    assert d["note"] == "possibly wrongly joined" and d["service_date"] == NOT_PUBLISHED
    assert d["owner_of_record_match"] == "differs"


def test_roll_rows_need_two_names_and_logins_are_skipped():
    assert parties_block({"source": "x.delinquent_roll", "defendant": "DOE JOHN"}) is None
    b = parties_block({"source": "x.delinquent_roll", "defendant": "DOE JOHN & JANE"}, D)
    assert b["basis"] == "name as listed by source" and "note" not in b["defendant"][0]
    assert parties_block({"source": "counties_generic.liensnc", "defendant": "Builder15"}) is None


def test_surplus_block_and_both_blocks_are_internal():
    s = surplus_block({"source": "x.overage", "county": "York", "state": "SC",
                       "listing_type": "tax_sale_overage", "raw": {"tax_sale_overage": {"amount": 10}}}, D)
    assert s["computed_surplus"] == 10 and s["debt"] == NOT_PUBLISHED and s["claim_filed"] == NOT_PUBLISHED
    assert surplus_block({"source": "x", "raw": {}}) is None
    public, kept = scrub_raw({"parties": {"a": 1}, "surplus": s, "flags": []}, internal=True)
    assert set(public) == {"flags"} and set(kept) == {"parties", "surplus"}


def test_apply_and_undo_round_trip(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    from foreclosure_scraper import board_db
    from foreclosure_scraper.models import Listing, ListingType
    from foreclosure_scraper.web_artifact import board_lock, write_artifact

    docs = tmp_path / "docs"
    li = Listing(source="x.lis_pendens", source_url="http://x", listing_type=ListingType.TAX_LIEN,
                 state="NC", county="Wake", defendant="Doe, John; Doe, Jane", parcel_id="1234-56-7890")
    monkeypatch.delenv("BOARD_DB", raising=False)
    with board_lock(str(tmp_path), owner="t"):
        write_artifact([li], {}, docs)
    monkeypatch.setenv("BOARD_DB", str(tmp_path / "board.db"))
    board_db._BOUND_CACHE.clear()
    board_db.import_from_docs(docs)
    spec = importlib.util.spec_from_file_location(
        "aps", Path(__file__).resolve().parent.parent / "scripts" / "apply_parties_surplus.py")
    aps = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(aps)
    monkeypatch.setattr(aps, "ROOT", tmp_path)

    def raw():
        return next(iter(board_db.iter_records()))["raw"]

    aps.main([])
    assert "parties" not in raw()
    aps.main(["--apply"])
    assert len(raw()["parties"]["defendant"]) == 2
    undo = next((tmp_path / "data" / "undo").iterdir())
    aps.main(["--undo", str(undo), "--apply"])
    assert "parties" not in raw()


def test_care_of_before_the_separator_stops_the_agent():
    assert names("DOE PAT HEIRS C/O; ROE SAM") == ["DOE PAT"]
    assert names("DOE PAT ESTATE C\\O; ROE, SAM, JR.") == ["DOE PAT"]
    assert names("DOE PAT; C/O; ROE SAM") == ["DOE PAT"]
    assert names("DOE PAT & C/; ROE SAM") == ["DOE PAT"]


def test_role_and_ownership_words_become_flags():
    for raw in ("DOE PAT REMAINDER", "DOE PAT REMAINDERMAN", "DOE PAT LIFE EST", "DOE PAT LIFE/ESTATE",
                "DOE PAT LF ESTATE", "DOE PAT (DET. LIFE ESTATE)", "DOE PAT/LT", "DOE PAT (LE)", "DOE PAT LF"):
        assert split_names(raw) == [{"name": "DOE PAT", "kind": "person", "life_estate": True}], raw
    for raw in ("DOE PAT/EXR", "DOE PAT ADM.", "DOE PAT POA", "DOE PAT/ AGT", "DOE PAT AGENT"):
        assert split_names(raw) == [{"name": "DOE PAT", "kind": "person", "role_listed": True}], raw
    for raw in ("Pat Doe, Executor of the Estate of Sam Roe", "Pat Doe administratrix of the Estate of Sam Roe",
                "Pat Doe, Individually and as Guardian of S. R.", "Pat Doe in her own capacity as heir"):
        assert names(raw) == ["Pat Doe"], raw
    assert names("Metropolitan Life Insurance Company") == ["Metropolitan Life Insurance Company"]
    assert names("LE, PAT") == ["LE, PAT"]
    assert split_names("QZX HILLS POA")[0]["kind"] == "organization"


def test_dangling_joiners_are_cut():
    for raw in ("DOE PAT AND", "DOE PAT, et", "DOE PAT &ET", "DOE PAT SP", "DOE PAT HEIRS AND", "DOE PAT ETALS AND"):
        assert names(raw) == ["DOE PAT"], raw
    for raw in ("ET", "SP", "LF", "LE"):
        assert names(f"{raw}; DOE PAT") == ["DOE PAT"], raw


def test_business_names_split_on_and_stay_whole():
    for raw in ("QZX HEATING & AIR", "Qzx Bait and Tackle", "QZX TILE & MARBLE", "ZED AND SONS",
                "QZX ELECTRIC HEATING AND AIR"):
        assert [(p["name"], p["kind"]) for p in split_names(raw)] == [(raw, "organization")], raw
    assert names("BARBER PAT & BARBER SAM") == ["BARBER PAT", "BARBER SAM"]
    assert names("STONE PAT & JANE") == ["STONE PAT", "JANE"]


def test_legal_notice_fragments_and_spouse_leftovers():
    for raw in ("applied first to costs", "If for any reason the", "through his Guardian", "somelogin",
                "All heirs/assigns/devisees thereof", "Legal or Equitable Interest in Parcels"):
        assert names(raw) == [], raw
    p = split_names("Doe, Pat; Doe, Spouse if any of Pat; Roe, Sam")
    assert [x["name"] for x in p] == ["Doe, Pat", "Roe, Sam"]
    assert p[0]["spouse_not_named"] and "spouse_not_named" not in p[1]
    assert names("Doe, Unk Spouse and/or Successors in Interest Pat Q") == ["Doe, Pat Q"]
    assert names("Doe, Pat, all assignees, heirs at law, and devisees of") == ["Doe, Pat"]
    assert names("DOE ESTATE OF PAT") == ["DOE PAT"]
    assert split_names("DOE PAT ESTATE ROE SAM")[0]["check_name"]


def test_life_tenant_and_solely_clauses_and_single_successor_words():
    assert names("Doe, Life Tenant, Pat") == ["Doe, Pat"]
    assert names("PAT DOE, solely in his capacity as agent") == ["PAT DOE"]
    assert names("Doe, Estate of Pat") == ["Doe, Pat"]
    assert names("QZX BANK, Successor By Merger To ZED BANK") == ["QZX BANK, Successor By Merger To ZED BANK"]
    assert split_names("DOE PAT LIFE ESTATE SAM ROE")[0]["check_name"]
    assert names("DOE PAT, JR, CO-ADMIN.") == ["DOE PAT, JR"]
