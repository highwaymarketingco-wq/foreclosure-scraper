"""The coverage cube of the published board, counts only: columns x counties x check depth.

WHAT IT MEASURES (one read-only pass over the board, board_stream.iter_board_rows_with_detail,
which is iter_board_rows plus the index-aligned lazy-detail sidecar for the one detail key
"comps"; ~300 MB peak, never writes the board).

  Dimension 1, the columns. The owner's own 73 columns from
  ~/Desktop/county_signal_coverage_FINAL.csv (2026-10-01): computed here with the 10/1
  script's definitions, character for character, so the two files compare. Plus nine
  attorney-checklist columns, prefixed atty_ (legal description, deed book/page, taxpayer of
  record, heir candidates, obituary match, register-of-deeds lien check, deed chain fetched,
  probate case, tax claim verified).
  Dimension 2, the counties: 100 NC + 46 SC, plus the rows whose county is blank (UNKNOWN).
  Dimension 3, check depth. "X% of rows carry signal Y" is not "we check Y in this county".
  For every column and county the cube also says: is the check APPLICABLE (rows it applies
  to), is a SOURCE known (docs/county_records/county_records_matrix.json, or a statewide
  source), is it BUILT (rows show it, or the producing code names the county, or it is
  statewide), did it RUN here (board evidence: a hit, or a negative-result wrapper), what share
  of applicable rows were CHECKED, and what share carry a VERIFIED verdict
  (docs/handoff/verification/*.json and raw.verification, read only).

THE GAP LIST. Every (county, column) cell under 100% of its target gets a class:
  sourced-not-built | built-but-low-yield | built-not-verified | walled (<the wall>) |
  no source known | not applicable
with a one-line next action and the rows it affects. The target is the FILL share for a field
column (every applicable row should carry the value) and the CHECKED share for a signal column
(every applicable row should be screened; a low hit rate after a full screen is a county with
little of that distress, not a gap).

`built-not-verified` is layer `verify`'s own counterpart to `sourced-not-built`: it means the
signal IS built and DID run (real hit rows exist, built=ran/code), but no registered verifier
covers them yet (Spec.ledger names a signal, but the verifier registered under that signal's own
`applies()` does not recognize this cell's rows -- commonly because the producer that wrote them
was added after the verifier's own producer/source allowlist, or is a differently-shaped producer
of the same raw key the verifier never learned about; see e.g. heir_roll.py's HEIR_SOURCE, which
names only nc_heir_estate_parcels.py and not the later counties_sc.sc_heir_estate_parcel_cache.py).
Before this class existed, that exact situation (verifier scope narrower than the real producer
set) read as a plain `sourced-not-built` row (layer `verify`) -- textually IDENTICAL to layer
`check`'s "no code reads this signal here" -- even though code is built, ran, and produced every
one of the real hits the est_rows_affected count names (2026-11-16: SC heir_estate, 20 counties,
e.g. Colleton 1,817/1,817, confirmed built=ran/ran=True while still reading "sourced-not-built").
Always read `layer` alongside `gap_class`, but `built-not-verified`'s own text no longer depends
on a reader remembering to.

PRIVACY. The repo is public. Everything written is a count, a percentage, a county name, a
column name, a source slug or a format shape ("9999-99-9999"). No owner names, phones,
e-mails or street addresses are written or printed.

Usage:
  uv run python scripts/gap_matrix.py                  # docs/gap_matrix/*, today's date
  uv run python scripts/gap_matrix.py --desktop ~/Desktop --baseline ~/Desktop/county_signal_coverage_FINAL.csv
  uv run python scripts/gap_matrix.py --limit 5000     # smoke test on the first rows
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import statistics
import sys
import time
import tokenize
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from foreclosure_scraper.county_name import canonical_county  # noqa: E402
from foreclosure_scraper.validation import NC_COUNTIES, SC_COUNTIES  # noqa: E402
from foreclosure_scraper.enrichment_bankruptcy_stay import _FORECLOSURE_TYPES as _BK_STAY_TYPES  # noqa: E402

PKG = SRC / "foreclosure_scraper"
STATE_COUNTIES = {"NC": NC_COUNTIES, "SC": SC_COUNTIES}
UNKNOWN = "UNKNOWN"

# =============================================================================================
# The owner's 73 columns, in the 10/1 file's order, with the 10/1 definitions
# =============================================================================================

FIELD_COLS = ["address", "parcel_id", "owner_name", "phone", "email",
              "sqft", "beds_baths", "lot_size", "assessed_value", "comps", "comps_tight"]

LISTING_TYPE_COLS = {
    "lt_foreclosure_sale": "foreclosure_sale", "lt_sheriff_sale": "sheriff_sale",
    "lt_lis_pendens": "lis_pendens", "lt_tax_lien": "tax_lien", "lt_tax_sale": "tax_sale",
    "lt_auction": "auction", "lt_reo": "reo", "lt_hoa_sale": "hoa_sale",
    "lt_distressed": "distressed", "lt_divorce_notice": "divorce_notice",
    "lt_probate_notice": "probate_notice", "lt_estate_lead": "estate_lead",
    "lt_elderly_disabled": "elderly_disabled", "lt_tax_sale_overage": "tax_sale_overage",
    "lt_bankruptcy": "bankruptcy",
}

SIMPLE_PRESENCE_COLS = [
    "multi_year_delinquent_tax", "repeat_tax_loss",
    "heir_estate", "heir_naming_publication", "owner_cluster",
    "divorce_no_subsequent_deed", "marriage_license",
    "bankruptcy_stay", "bankruptcy_tax_combo",
    "condemned", "vacant_lot", "vacant", "storm_damage", "usps_vacancy",
    "liens", "child_support", "sc_state_tax_lien", "lien_priority", "rollback_exposure",
    "jail_booking", "jail_booking_new", "incarceration", "bop_federal",
    "builder_distress", "liensnc_related", "liensnc_posthumous_filing", "sos_dissolution",
    "title_risk", "owner_mismatch", "notice_service_defect",
]

NAME_TOKENS = (
    ("name_estate_of", re.compile(r"\bEST(?:ATE)?\s+OF\b", re.I)),
    ("name_deceased", re.compile(r"\b(?:DECEASED|DEC'?D)\b", re.I)),
    ("name_life_estate", re.compile(r"\bLIFE\s+EST", re.I)),
    ("name_heirs", re.compile(r"\bHEIRS?\b", re.I)),
    ("name_et_al", re.compile(r"\bET\.?\s*AL\b", re.I)),
    ("name_trust", re.compile(r"\bTRUST(?:EE)?\b", re.I)),
    ("name_care_of", re.compile(r"\bC\s*/\s*O\b|\bC/O\b", re.I)),
)

CORRECTED_COLS = [
    "two_year_delinquent", "tax_aging_surfaced", "divorce", "probate",
    "vacancy", "code_enforcement",
    "deed_chain_has_history", "deed_chain_break", "deed_chain_distress_transfer",
]

OWNER_COLUMNS: list[str] = (FIELD_COLS + list(LISTING_TYPE_COLS) + SIMPLE_PRESENCE_COLS
                            + [t[0] for t in NAME_TOKENS] + CORRECTED_COLS + ["quiet_title"])

ATTY_COLUMNS: list[str] = [
    "atty_legal_description", "atty_deed_ref", "atty_taxpayer_of_record", "atty_heir_candidates",
    "atty_obituary_match", "atty_rod_lien_checked", "atty_deed_chain_fetched", "atty_probate_case",
    "atty_tax_verified_confirmed",
]

ALL_COLUMNS: list[str] = OWNER_COLUMNS + ATTY_COLUMNS

_EMPTY = (None, [], {}, "", False)


def _present(v: Any) -> bool:
    """The 10/1 script's presence test, kept exactly (0 and 0.0 count as empty, like False)."""
    return v not in _EMPTY


def owner_columns(rec: dict) -> set[str]:
    """The owner's 73 columns this row counts toward, with the 2026-10-01 script's definitions
    exactly (county_signal_coverage_FINAL.csv). Pure."""
    raw = rec.get("raw") or {}
    if not isinstance(raw, dict):
        raw = {}
    out: set[str] = set()
    if rec.get("street_address"):
        out.add("address")
    if rec.get("parcel_id"):
        out.add("parcel_id")
    owner_name = rec.get("owner_name") or ""
    if owner_name:
        out.add("owner_name")
    ph = raw.get("owner_phone")
    if isinstance(ph, dict) and ph.get("phone"):
        out.add("phone")
    em = raw.get("owner_email")
    if isinstance(em, dict) and em.get("best_email"):
        out.add("email")
    if rec.get("living_sqft"):
        out.add("sqft")
    if rec.get("bedrooms") and rec.get("bathrooms"):
        out.add("beds_baths")
    if rec.get("acreage") or rec.get("lot_size_sqft"):
        out.add("lot_size")
    if rec.get("assessed_value") or rec.get("market_value") or rec.get("tax_value"):
        out.add("assessed_value")
    comps = raw.get("comps")
    if isinstance(comps, list) and comps:
        out.add("comps")
        if any(isinstance(c, dict) and "sqft" in (c.get("match_quality") or "")
               and "beds" in (c.get("match_quality") or "") for c in comps):
            out.add("comps_tight")
    lt = rec.get("listing_type")
    for col, val in LISTING_TYPE_COLS.items():
        if lt == val:
            out.add(col)
    for k in SIMPLE_PRESENCE_COLS:
        if _present(raw.get(k)):
            out.add(k)
    # "vacant" (vacant-STRUCTURE registry, not vacant_lot/vacancy) has two real producers
    # (enrichment_arcgis.py's _cohort_flags, nc_lincoln_bulk.py) that write to
    # raw["gis"]["vacant"], never the top-level raw["vacant"] key above alone checks --
    # confirmed live 2026-10-16: Gaston/Lincoln's already-landed signal was invisible to
    # this column for exactly that reason (226,121-row gap-list total, most of it this).
    gis_vacant = (raw.get("gis") or {}).get("vacant") if isinstance(raw.get("gis"), dict) else None
    if _present(gis_vacant):
        out.add("vacant")
    if isinstance(owner_name, str) and owner_name:
        for col, pat in NAME_TOKENS:
            if pat.search(owner_name):
                out.add(col)
    ty = raw.get("two_year_delinquent")
    if isinstance(ty, dict) and ty.get("is_two_year_plus"):
        out.add("two_year_delinquent")
    ta = raw.get("tax_aging_surfaced")
    if isinstance(ta, dict) and ta.get("status") != "current" and (ta.get("years_delinquent") or 0) > 0:
        out.add("tax_aging_surfaced")
    if divorce_positive(raw):
        out.add("divorce")
    if probate_positive(raw):
        out.add("probate")
    vc = raw.get("vacancy")
    if isinstance(vc, dict) and (vc.get("vacant") or vc.get("boarded_up") or vc.get("utility_status")):
        out.add("vacancy")
    ce = raw.get("code_enforcement")
    if (isinstance(ce, dict) and (ce.get("condemned") or ce.get("has_open") or ce.get("severe"))) or ce is True:
        out.add("code_enforcement")
    dc = raw.get("deed_chain")
    if isinstance(dc, dict):
        out.add("deed_chain_has_history")
        summ = dc.get("summary") or {}
        if isinstance(summ, dict):
            if summ.get("chain_breaks"):
                out.add("deed_chain_break")
            if summ.get("distress_transfers"):
                out.add("deed_chain_distress_transfer")
    for k2 in ("column", "court", "case", "rod_docs", "heir_naming_publication"):
        blk = raw.get(k2)
        if (isinstance(blk, dict) and blk.get("is_quiet_title")) or (
                isinstance(blk, list) and any(isinstance(x, dict) and x.get("is_quiet_title") for x in blk)):
            out.add("quiet_title")
            break
    return out


def divorce_positive(raw: dict) -> bool:
    dv = raw.get("divorce")
    return isinstance(dv, dict) and ((dv.get("case_count") or 0) > 0
                                     or (isinstance(dv.get("cases"), list) and len(dv["cases"]) > 0))


def probate_positive(raw: dict) -> bool:
    pr = raw.get("probate")
    return isinstance(pr, dict) and bool(pr.get("decedent") or pr.get("es_case_number")
                                         or pr.get("nc_estate_file_no"))


# =============================================================================================
# Attorney-checklist columns, row predicates
# =============================================================================================

_LEGAL_KEYS = re.compile(r"(?i)^(legal_?desc|legaldescription|legal_descr|txt_legaldesc|legalreference|property_descr)")
_DEED_BOOK_KEYS = ("DeedBook", "DEED_BOOK", "DBOOK", "txt_deedbook", "Deed_Book", "DEED_BK", "DEEDREF",
                   "DEED_BOOK_PAGE", "deed_book")


def legal_description_present(rec: dict) -> bool:
    if rec.get("legal_description"):
        return True
    raw = rec.get("raw") or {}
    ga = raw.get("gis_attrs_full")
    if isinstance(ga, dict) and any(_LEGAL_KEYS.match(str(k)) and v not in _EMPTY for k, v in ga.items()):
        return True
    cl = raw.get("county_legal")           # gis_fill.py: the assessor's short legal off the county parcel record
    if isinstance(cl, dict) and cl.get("text"):
        return True
    dl = raw.get("deed_latest")            # lawyer_lane: the register index's description of the bound deed
    if isinstance(dl, dict) and dl.get("bound") and dl.get("legal_description"):
        return True
    mp = raw.get("mcdowell_probate")
    if isinstance(mp, dict) and mp.get("legal_description"):
        return True
    # enrichment_bt_parcel_info.py (BT TaxPayer Portal, 2026-10-16) writes solely to this
    # key -- nothing copies it into gis_attrs_full/county_legal/deed_latest/mcdowell_probate,
    # so its fill was invisible to this scorer (audit 2026-10-16).
    bt = raw.get("bt_parcel_info")
    return isinstance(bt, dict) and bool(bt.get("legal_description"))


def deed_ref_present(raw: dict) -> bool:
    """A deed book and page (or an instrument number) the attorney can pull."""
    dc = raw.get("deed_chain")
    if isinstance(dc, dict):
        for t in dc.get("transfers") or []:
            if isinstance(t, dict) and t.get("book") and t.get("page"):
                return True
    g = raw.get("gis")
    if isinstance(g, dict):
        ls = g.get("last_sale")
        if isinstance(ls, dict) and ((ls.get("book") and ls.get("page"))
                                     or (ls.get("deed_book") and ls.get("deed_page")) or ls.get("instrument")):
            return True
    for k in ("rod", "nc_rod"):
        b = raw.get(k)
        # the register scrapers (nc_rod_logan, sc_rod_cott, sc_rod_acclaim) write 'instrument'
        if isinstance(b, dict) and ((b.get("book") and b.get("page")) or b.get("instrument_no")
                                    or b.get("instrument")):
            return True
    rd = raw.get("rod_docs")
    if isinstance(rd, list) and any(isinstance(x, dict) and x.get("book") and x.get("page") for x in rd):
        return True
    ga = raw.get("gis_attrs_full")
    if isinstance(ga, dict) and any(ga.get(k) not in _EMPTY for k in _DEED_BOOK_KEYS):
        return True
    cd = raw.get("county_deed_ref")        # gis_fill.py / county_deed_ref.py: the county parcel record's own deed ref
    if isinstance(cd, dict) and cd.get("book") and cd.get("page"):
        return True
    dl = raw.get("deed_latest")            # lawyer_lane: the register-index deed BOUND to this parcel
    if isinstance(dl, dict) and dl.get("bound") and dl.get("book") and dl.get("page"):
        return True
    mp = raw.get("mcdowell_probate")
    if isinstance(mp, dict) and mp.get("deed_book_page"):
        return True
    # enrichment_bt_parcel_info.py (BT TaxPayer Portal, 2026-10-16) writes solely to this
    # key -- same blind spot already fixed in legal_description_present() (zero current
    # impact: live-measured 0 of 437,170 board rows have raw.bt_parcel_info yet, since
    # that enricher hasn't produced a match in production so far -- but the key would be
    # invisible here forever once it does, same as legal_description was).
    bt = raw.get("bt_parcel_info")
    return isinstance(bt, dict) and bool(bt.get("deed_book") and bt.get("deed_page"))


def taxpayer_of_record_present(rec: dict) -> bool:
    """A name read from the county's tax roll / parcel record (not from a notice or a court
    caption)."""
    raw = rec.get("raw") or {}
    g = raw.get("gis")
    if isinstance(g, dict) and g.get("owner"):
        return True
    om = raw.get("owner_mailing")
    # 2026-10-09: not a LiensNC filing's owner block (liensnc_handoff, source 'liensnc_filing': what the
    # contractor wrote, not the roll), and not `addressee` (sc_probate_notices writes the personal
    # representative there)
    if isinstance(om, dict) and om.get("owner") and om.get("source") != "liensnc_filing":
        return True
    for k, f in (("qpaybill_roll", "owner"), ("lrcpwa", "owner"), ("heir_estate", "owner_of_record"),
                 ("mcdowell_probate", "ownname")):
        b = raw.get(k)
        if isinstance(b, dict) and b.get(f):
            return True
    # a tax roll row's owner is the roll's; a LiensNC lien-agent filing typed tax_lien is not a roll
    return (bool(rec.get("owner_name")) and rec.get("listing_type") in ("tax_lien", "tax_sale")
            and not _is_liensnc_row(rec))


def heir_candidates_present(raw: dict) -> bool:
    # 2026-10-09: raw['heir_candidates'] (enrichment_heir_candidates, the published candidate list the
    # dashboard renders) was not read here, so a row with candidates counted as having none
    hc = raw.get("heir_candidates")
    if isinstance(hc, list) and any(isinstance(h, dict) and h.get("name") for h in hc):
        return True
    he = raw.get("heir_estate")
    if isinstance(he, dict) and he.get("heir_names"):
        return True
    pr = raw.get("probate")
    if isinstance(pr, dict) and pr.get("personal_representative"):
        return True
    for k in ("sc_probate_notice", "sc_probate_net"):
        b = raw.get(k)
        if isinstance(b, dict) and b.get("personal_representative"):
            return True
    ob = raw.get("obituary")
    return isinstance(ob, dict) and bool(ob.get("survivors"))


def probate_case_present(rec: dict) -> bool:
    raw = rec.get("raw") or {}
    pr = raw.get("probate")
    # 2026-10-09: + case_number (enrichment_probate_search, horry_probate, greenville_hard_distress
    # write it; signal_freshness.has_real_probate already reads it)
    if isinstance(pr, dict) and (pr.get("es_case_number") or pr.get("nc_estate_file_no")
                                 or str(pr.get("case_number") or "").strip()):
        return True
    sn = raw.get("sc_probate_notice")
    if isinstance(sn, dict) and sn.get("case_number"):
        return True
    sp = raw.get("sc_probate_net")
    if isinstance(sp, dict) and sp.get("docket"):
        return True
    return rec.get("listing_type") in ("probate_notice", "estate_lead") and bool(rec.get("case_number"))


def obituary_present(raw: dict) -> bool:
    return isinstance(raw.get("obituary"), dict) or raw.get("life_event") == "death"


def obituary_matched(raw: dict) -> bool:
    """atty_obituary_match: an obituary block. life_event == 'death' alone is not one: the SC probate
    notice readers stamp it too (sc_probate_notices, publicnoticesc_estates), so a probate notice
    counted as an obituary match (audit 2026-10-09).

    2026-12-22: ALSO credit raw['obituary_match'] (backfill_obituary_match_boardwide.py /
    enrichment_obituary_match.match_rows()) when attached -- a DIFFERENT mechanism than
    raw['obituary'] (the lead's OWN row being an obituary-sourced row at harvest time):
    this one cross-references an ordinary foreclosure lead against the separate ObituaryStore.
    Without this, the boardwide backfill's credited rows would be "built but unwired" the same
    way lien_stack_screened was before its own companion gap_matrix change."""
    if isinstance(raw.get("obituary"), dict) and bool(raw.get("obituary")):
        return True
    om = raw.get("obituary_match")
    return isinstance(om, dict) and om.get("status") == "attached"


def rod_pull(raw: dict) -> Any:
    """raw['rod'] when it is a register-of-deeds pull about this row. A block that holds only the
    instruments bound to the parcel (rod_binding, scope 'bound_instruments_only') is the vesting
    deed, not a lien pull, so it is not one."""
    rod = raw.get("rod")
    if isinstance(rod, dict) and rod.get("scope") == "bound_instruments_only":
        return None
    return rod


def rod_searched_by_name(raw: dict) -> bool:
    """A deed-office search by owner name is on file but NOT counted as checked: it is stored in
    raw['rod_candidates'] because a name search is not tied to the parcel (2026-12-23). Counted
    beside 'checked' so the work is visible without being credited."""
    return isinstance(raw.get("rod_candidates"), dict) and not rod_checked(raw)


def rod_checked(raw: dict) -> bool:
    rod = rod_pull(raw)
    if isinstance(rod, dict) and (rod.get("instrument_count") is not None or rod.get("book")):
        return True
    sweep = raw.get("rod_lien_sweep")
    if isinstance(sweep, dict) and sweep.get("status") and sweep.get("checked_at"):
        return True               # county-wide lien sweep (top80 Logan/Harris): dated, window-bounded
    return bool(raw.get("rod_docs")) or isinstance(raw.get("nc_rod"), dict)


def deed_chain_fetched(raw: dict) -> bool:
    dc = raw.get("deed_chain")
    return isinstance(dc, dict) and bool(dc.get("transfers"))


_TAX_KEY = re.compile(r"delinquent|^tax_owed$|^qpaybill_roll$|^catalis_roll$|_tax$|tax_list$|^tax_aging")
_NOT_PROPERTY_TAX = {"sc_state_tax_lien", "bankruptcy_tax_combo"}


def tax_status_known(raw: dict) -> bool:
    """The county tax roll was read for this parcel (delinquent or not)."""
    for k, v in raw.items():
        if k in _NOT_PROPERTY_TAX or v in _EMPTY:
            continue
        if _TAX_KEY.search(k):
            return True
    return False


def tax_claim(rec: dict, raw: dict, owner: set[str]) -> bool:
    if rec.get("listing_type") in ("tax_lien", "tax_sale"):
        return True
    to = raw.get("tax_owed")
    if isinstance(to, dict) and "delinq" in str(to.get("kind") or ""):
        return True
    return bool(owner & {"two_year_delinquent", "multi_year_delinquent_tax", "tax_aging_surfaced"})


# =============================================================================================
# Applicability, positives and row-level check evidence (the second view)
# =============================================================================================

_DECEASED_NAME = re.compile(r"\b(EST(?:ATE)?\s+OF|DECEASED|DEC'?D|HEIRS?)\b", re.I)
PERSON_TYPES = {"individual", "unknown", ""}


def entity_type(raw: dict) -> str:
    v = raw.get("entity_type")
    return v if isinstance(v, str) else ""


def is_deceased_owner(rec: dict, raw: dict, owner: set[str]) -> bool:
    if rec.get("listing_type") in ("probate_notice", "estate_lead") or "probate" in owner:
        return True
    if raw.get("heir_estate") or raw.get("obituary") or raw.get("life_event") == "death":
        return True
    if raw.get("mcdowell_probate") or raw.get("sc_probate_notice") or raw.get("sc_probate_net"):
        return True
    le = raw.get("life_events")
    if isinstance(le, list) and any(e in ("estate_probate", "multiple_heirs") for e in le if isinstance(e, str)):
        return True
    if entity_type(raw) == "estate":
        return True
    name = rec.get("owner_name")
    return isinstance(name, str) and bool(_DECEASED_NAME.search(name))


def is_improved(rec: dict, raw: dict) -> bool:
    return rec.get("property_kind") not in ("land", "commercial") and not raw.get("vacant_lot")


_OCEANFRONT: Optional[frozenset] = None


def oceanfront_counties() -> frozenset:
    """main.OCEANFRONT_COASTAL_COUNTIES ((county, state) pairs), read from main.py's source with
    ast so the cube does not import the orchestrator."""
    global _OCEANFRONT
    if _OCEANFRONT is None:
        import ast
        out: set = set()
        try:
            tree = ast.parse((PKG / "main.py").read_text())
            for node in tree.body:
                tgt = node.target if isinstance(node, ast.AnnAssign) else (
                    node.targets[0] if isinstance(node, ast.Assign) and node.targets else None)
                if isinstance(tgt, ast.Name) and tgt.id == "OCEANFRONT_COASTAL_COUNTIES" and node.value is not None:
                    for el in ast.walk(node.value):
                        if isinstance(el, ast.Tuple) and len(el.elts) == 2 and all(
                                isinstance(e, ast.Constant) for e in el.elts):
                            out.add((el.elts[0].value, el.elts[1].value))
        except (OSError, SyntaxError):
            pass
        _OCEANFRONT = frozenset(out)
    return _OCEANFRONT


def in_flip_scope(state: str, county: Optional[str]) -> bool:
    """The owner's flip scope: config.in_scope (the 18 footprint counties) or an oceanfront
    coastal county (beach-drive flips). A row with no county is in scope (it cannot be ruled out)."""
    if not county:
        return True
    from foreclosure_scraper.config import in_scope
    return bool(in_scope(county, state)) or (county, state) in oceanfront_counties()


_STORM_FOOTPRINT: Optional[frozenset] = None


def storm_footprint() -> frozenset:
    """(county, state) pairs with a FEMA Individual-Assistance registration under the Helene
    declarations (DR-4827 NC, DR-4829 SC; enrichment_fema_disaster.HELENE_DISASTERS), read from
    the same cached data/fema_disaster/ia_county_<disaster>.json files that enricher writes.
    Broader than the 3 counties storm_damage's own producer currently covers on purpose -- it is
    the real disaster footprint, so counties no producer has reached yet still show as a gap
    instead of being hidden (2026-10-17 gap-sweep)."""
    global _STORM_FOOTPRINT
    if _STORM_FOOTPRINT is None:
        out: set = set()
        for state, dn in (("NC", 4827), ("SC", 4829)):
            p = REPO / "data" / "fema_disaster" / f"ia_county_{dn}.json"
            try:
                data = json.loads(p.read_text())
            except (OSError, ValueError):
                continue
            for county in data.get("counties") or ():
                out.add((canonical_county(county), state))
        _STORM_FOOTPRINT = frozenset(out)
    return _STORM_FOOTPRINT


def in_storm_scope(state: str, county: Optional[str]) -> bool:
    """A row is in Helene's real disaster footprint (or has no county, which cannot be ruled
    out). storm_damage's own producer only covers 3 of these counties today -- that is a build
    gap within scope, which this function deliberately does not hide."""
    if not county:
        return True
    return (canonical_county(county), state) in storm_footprint()


def row_rules(rec: dict, raw: dict, owner: set[str]) -> set[str]:
    """Which applicability rules hold for the row. Pure."""
    st = (rec.get("state") or "").strip().upper()
    et = entity_type(raw)
    lt = rec.get("listing_type")
    r = {"all", st}
    if in_flip_scope(st, canonical_county(rec.get("county"))):
        r.add("flip_scope")
    if in_storm_scope(st, canonical_county(rec.get("county"))):
        r.add("storm_scope")
    if is_improved(rec, raw):
        r.add("improved")
    if et != "government":
        r.add("contactable")
    if et in PERSON_TYPES:
        r.add("person")
    if et == "entity":
        r.add("entity")
    if is_deceased_owner(rec, raw, owner):
        r.add("deceased")
    if lt == "bankruptcy" or raw.get("bankruptcy") or raw.get("courtlistener") or raw.get("bankruptcy_stay"):
        r.add("bankrupt")
    # bankruptcy_stay's real producer only ever processes a FORECLOSURE-class lead with a
    # bankruptcy match (a standalone bankruptcy lead is never "stayed") -- the broader shared
    # 'bankrupt' tag above over-applies to it ~70x (2026-10-17 gap-sweep); kept in sync with
    # enrichment_bankruptcy_stay._FORECLOSURE_TYPES by importing it rather than re-typing it.
    if isinstance(raw.get("bankruptcy"), dict) and lt in _BK_STAY_TYPES:
        r.add("bankrupt_stay_eligible")
    # bankruptcy_tax_combo's real producer (enrichment_bankruptcy_tax_combo.py) requires a real
    # bankruptcy match (raw.bankruptcy a dict with date_filed) AND raw.tax_owed with a positive
    # balance -- no listing_type restriction at all, unlike bankrupt_stay_eligible above. The
    # shared 'bankrupt' tag over-applies here too (self-scan 2026-12-16, same precedent as
    # bankrupt_stay_eligible's 2026-10-17 fix): it fires on lt=='bankruptcy' with no bankruptcy
    # dict at all, and on courtlistener-only/bankruptcy_stay-only signals -- live-measured 1,519
    # rows vs 225 with a real bankruptcy dict. Requiring tax_status_known() too (not the full
    # tax_owed>0 hit condition itself, which would collapse applies into checked) narrows further
    # to 136 -- a real, non-trivial remaining gap (38 of 136, 28%), not an artifact of the
    # eligibility rule itself matching the hit condition exactly.
    if isinstance(raw.get("bankruptcy"), dict) and tax_status_known(raw):
        r.add("bankrupt_tax_combo_eligible")
    if "divorce" in owner or lt == "divorce_notice":
        r.add("divorced")
    if lt in ("foreclosure_sale", "lis_pendens", "auction", "sheriff_sale", "hoa_sale"):
        r.add("foreclosure")
    if rec.get("defendant"):
        r.add("court_party")
    if tax_claim(rec, raw, owner):
        r.add("tax_claim")
    if rod_pull(raw) or raw.get("liens"):
        r.add("has_rod")
    if raw.get("liensnc"):
        r.add("liensnc")
    if raw.get("nc_ecourts") or raw.get("court") or raw.get("court_record"):
        r.add("court_case")
    return r


@dataclass(frozen=True)
class Spec:
    kind: str                 # "field": target = fill share | "signal": target = checked share
    scope: str                # row | derived | county | state | feed (see SCOPES)
    family: str               # source family (county records matrix or a named statewide source)
    applies: str = "all"      # a row_rules() rule
    states: tuple = ("NC", "SC")
    ledger: Optional[str] = None
    verify_family: Optional[str] = None   # the matrix family of the VERIFYING source when it differs from
                                          # the detecting one (a notice is detected statewide, verified at the county probate court)
    producers: tuple = ()     # src/foreclosure_scraper-relative files whose code names counties
    statewide: tuple = ()     # ((state, source name), ...): a free statewide source the code reads
    statewide_except: tuple = ()   # ((state, county), ...): counties that statewide source does NOT reach;
                                   # there the state's `walls` entry (if any) applies instead
    sources: tuple = ()       # ((state, source name), ...): a free statewide source NOT yet read
    walls: tuple = ()         # ((state, wall), ...): the state's source is walled
    walls_except: tuple = ()  # ((state, county), ...): counties the state's `walls` entry does NOT
                              # cover (a verifier's own per-row logic -- e.g. court_walls.card_of() --
                              # already excludes them because that county's copy of the source is
                              # open) -- there source_status() reads past the wall exactly as it
                              # would for a county with no statewide/wall verdict at all. Mirrors
                              # statewide_except, same shape, opposite field.
    doc: str = ""             # how the column is computed (README)
    ambiguity: str = ""       # where the 10/1 definition is ambiguous


def ledger_signals(spec: "Spec") -> tuple:
    """The verifier signal names a column's hit rows are verified by (Spec.ledger, 'a|b' = either)."""
    return tuple(x for x in (spec.ledger or "").split("|") if x)


SCOPES = {
    "row": "checked when the row carries the value or a negative-result wrapper",
    "derived": "computed from inputs already on the row: checked when the inputs are present",
    "county": "a county-wide roster/source: when it ran in the county every applicable row was screened",
    "state": "a statewide roster: when it ran anywhere in the state every applicable row was screened",
    "feed": "a listing type: the county has a feed that emits it (a scraper of that type has rows there)",
}

NC_ONEMAP = "NC OneMap statewide parcel layer (free ArcGIS REST)"
NOTICES = (("NC", "NC public notices (ncpublicnotices scraper)"), ("SC", "SC public notices (sc_public_notices scraper)"))
_F = "field"
_S = "signal"
#: Quiet-title suits naming heirs by publication are parsed only in Column's SC estate lane
#: (column_legal_notices._parse_sc_quiet_title); no NC notice parser looks for them (2026-10-09).
SC_QUIET_TITLE = (("SC", "SC estate notices via Column (column_legal_notices, SC estate lane)"),)
NC_QUIET_TITLE_SOURCE = ()      # was: NC notices known, no parser. scrapers/public_notices/nc_heir_notices.py reads them
NC_QUIET_TITLE_WALL = (("NC", "no Column paper in this county; ncnotices.com bodies are CAPTCHA-walled"),)
SC_QUIET_TITLE_WALL = (("SC", "Column's SC estate lane only queries 21 of 46 counties per run "
                              "(19 by exact county match + Orangeburg/Calhoun recovered from a "
                              "shared newspaper-region tag, fixed 2026-11-16); the other 25 were "
                              "probed 2026-10-02, RE-PROBED 2026-10-23, and RE-PROBED AGAIN "
                              "2026-11-16 -- all three times found empty (the 3rd pass checked "
                              "the server's own total_results over a 10-year window for the "
                              "biggest rows, York and Lexington included) -- periodic recheck, "
                              "not a technical wall"),)
NC_QUIET_TITLE_READ = (("NC", "NC quiet-title / heir notices via Column (nc_heir_notices, notices searched by text)"),)


def _nc_without_column_paper() -> tuple:
    """The NC counties nc_heir_notices cannot reach (no Column notice in 365 days, measured
    2026-10-09): there the source is a verdict (walled), not a gap."""
    try:
        from foreclosure_scraper.scrapers.public_notices.nc_heir_notices import COLUMN_NC_COUNTIES
        from foreclosure_scraper.validation import NC_COUNTIES
        return tuple(("NC", c) for c in NC_COUNTIES if c not in set(COLUMN_NC_COUNTIES))
    except Exception:  # noqa: BLE001 - without the module every NC county reads as unreached
        return ()


def _sc_without_column_probate() -> tuple:
    """The SC counties column_legal_notices's SC estate lane never queries (its fetch() loop is
    scoped to SC_FOOTPRINT + SC_DISTRESSED_ONLY + SC_PROBATE_EXTRA_COUNTIES + the real counties
    recovered from SC_PROBATE_REGION_TAGS, 21 of 46 counties; the rest were probed 2026-10-02,
    re-probed 2026-10-23, and re-probed again 2026-11-16 -- all three times zero notices): there
    the source is a verdict (walled), not a gap."""
    try:
        from foreclosure_scraper.scrapers.newspapers.column_legal_notices import (
            SC_FOOTPRINT, SC_DISTRESSED_ONLY, SC_PROBATE_EXTRA_COUNTIES, SC_PROBATE_COVERED_COUNTIES,
        )
        from foreclosure_scraper.validation import SC_COUNTIES
        active = (set(SC_FOOTPRINT) | set(SC_DISTRESSED_ONLY) | set(SC_PROBATE_EXTRA_COUNTIES)
                  | set(SC_PROBATE_COVERED_COUNTIES))
        return tuple(("SC", c) for c in SC_COUNTIES if c not in active)
    except Exception:  # noqa: BLE001 - without the module every SC county reads as unreached
        return ()

SPECS: dict[str, Spec] = {
    # ---- fields --------------------------------------------------------------------------
    "address": Spec(_F, "row", "gis", statewide=(("NC", NC_ONEMAP),),
                    doc="street_address is non-empty",
                    ambiguity="counts placeholders ('0 MAIN ST') and road-only situs as filled"),
    "parcel_id": Spec(_F, "row", "gis", statewide=(("NC", NC_ONEMAP),), doc="parcel_id is non-empty",
                      ambiguity="no format check: a mis-parsed value counts as filled; NC OneMap is "
                                "reached by a SPATIAL point lookup (enrichment_parcel_from_geo.py), not "
                                "gis_fill.py -- that module's own queries are keyed BY parcel_id (where "
                                "parno/altparno IN ...), so it structurally cannot discover one that's "
                                "missing. 'existing enrichers' for a parcel_id backfill means "
                                "parcel_from_geo, never gis_fill (2026-10-16 gap-sweep)"),
    "owner_name": Spec(_F, "row", "gis", statewide=(("NC", NC_ONEMAP),), doc="owner_name is non-empty",
                       ambiguity="the name may come from a court caption or notice, not the tax roll"),
    "phone": Spec(_F, "row", "contact", applies="contactable",
                  statewide=(("NC", "NC voter file (ncsbe, free download)"),),
                  # PERMANENTLY EXCLUDED (owner decision 2026-12-19, docs/DPA_LEAD_RULES.md 0.4): SC voter
                  # data is not to be bought or scraped. The class stays "walled" (not achievable);
                  # the text says so, so the cell is not re-investigated as open work.
                  walls=(("SC", "permanently excluded by the owner (2026-12-19): SC voter list "
                                "is sold, not free, and is not to be bought"),),
                  doc="raw.owner_phone.phone is non-empty",
                  ambiguity="includes phones from NC lien-agent appointment filings (liensnc) and "
                            "voter-file name matches; not every phone is proven to be the owner's"),
    "email": Spec(_F, "row", "email", applies="contactable", doc="raw.owner_email.best_email is non-empty",
                  ambiguity="a wrapper with no best_email is not counted (correct); emails come from "
                            "notices and filings only"),
    # 2026-12-09: producers tuple added (same bug class already fixed for marriage_license/
    # lien_priority/repeat_tax_loss) -- these two Specs had no `producers` at all, so
    # built_in_code() could never credit ANY county with "code" here regardless of what
    # adapters existed (files=[] -> `if files else set()` -> empty set, every time). Confirmed
    # by direct read that each file below actually sets living_sqft/bedrooms/bathrooms (not just
    # market_value/assessed_value): the 4 assessor_cards/*.py adapters (each is a single-county
    # file, so a blanket name-match only ever hits its own county) and enrichment_bt_appraisal_card.py
    # (TENANTS dict names exactly the ~3 counties it serves; McDowell/Moore/Martin NC already
    # have real board rows via this). parcel_cache.py was deliberately LEFT OUT after testing:
    # it's a ~100-county ArcGIS-layer registry, so a blanket counties_named_in() grep against it
    # credits ~130 counties indiscriminately (verified live) -- including Hoke and Mitchell NC,
    # which this project's own audit confirmed genuinely have NO sqft/bed/bath field on their
    # configured layer. That's the same "blanket over-crediting" failure already documented
    # elsewhere in this file for arcgis_distress_layers.py/vacant.
    #
    # 2026-12-09 (third pass): built the precise per-county credit function for parcel_cache.py
    # flagged above as missing -- _parcel_cache_credit() calls resolve_layer_cfg(county, state),
    # the SAME resolution the real enrichment path uses, for every real NC/SC county, and checks
    # the resolved map for living_sqft / bedrooms+bathrooms. Live-tested: 12 counties for sqft,
    # 7 for beds_baths -- nowhere near the ~130 a blanket grep would produce, and correctly
    # excludes Hoke/Mitchell (both fall through to the generic NC OneMap config, whose own map
    # has none of these three fields). Added to both producers tuples below; see built_in_code()
    # for the override wiring.
    #
    # 2026-12-09 (second pass): individually verified the remaining 11 assessor_cards/*.py files
    # flagged above as unchecked. 4 explicitly disclaim this data in their own docstrings and were
    # LEFT OUT of both tuples: anderson_sc.py/greenville_sc.py/laurens_sc.py ("heated sqft/sqft is
    # NOT available here... price-only") and york_sc.py (beds_baths "would need the OCR step
    # first" -- not wired). The other 7 genuinely set res.living_sqft (confirmed real assignments,
    # not just docstring mentions): alamance_nc/buncombe_nc/cherokee_sc/florence_sc/gaston_nc/
    # georgetown_sc/henderson_nc -- all added to "sqft". Of those, georgetown_sc.py sets sqft only
    # (zero bedrooms/bathrooms mentions anywhere in the file) so it's excluded from "beds_baths";
    # henderson_nc.py sets bathrooms but not bedrooms (partial, but real code, same bar as the
    # already-shipped entries above) so it's included. Known residual imprecision, NOT introduced
    # here: cherokee_sc.py is SC-only, but "Cherokee" is also an NC county name, and
    # counties_named_in()'s own docstring already documents shared names (Union/Cherokee/Lee/
    # Beaufort) as crediting both states indiscriminately -- a pre-existing, accepted limitation
    # of the whole mechanism, not unique to this file.
    "sqft": Spec(_F, "row", "assessor", applies="improved", doc="living_sqft is non-zero",
                 producers=("assessor_cards/lincoln_nc.py", "assessor_cards/rutherford_nc.py",
                            "assessor_cards/cleveland_nc.py", "assessor_cards/polk_nc.py",
                            "assessor_cards/alamance_nc.py", "assessor_cards/buncombe_nc.py",
                            "assessor_cards/cherokee_sc.py", "assessor_cards/florence_sc.py",
                            "assessor_cards/gaston_nc.py", "assessor_cards/georgetown_sc.py",
                            "assessor_cards/henderson_nc.py",
                            "enrichment_bt_appraisal_card.py", "parcel_cache.py"),
                 ambiguity="counts footprint x stories ESTIMATES (living_sqft_estimated) as filled; "
                           "10/1 divided by all rows, land included"),
    "beds_baths": Spec(_F, "row", "assessor", applies="improved", doc="bedrooms and bathrooms both non-zero",
                       producers=("assessor_cards/lincoln_nc.py", "assessor_cards/rutherford_nc.py",
                                  "assessor_cards/cleveland_nc.py", "assessor_cards/polk_nc.py",
                                  "assessor_cards/alamance_nc.py", "assessor_cards/buncombe_nc.py",
                                  "assessor_cards/cherokee_sc.py", "assessor_cards/florence_sc.py",
                                  "assessor_cards/gaston_nc.py", "assessor_cards/henderson_nc.py",
                                  "enrichment_bt_appraisal_card.py", "parcel_cache.py"),
                       ambiguity="10/1 divided by all rows, vacant land included"),
    "lot_size": Spec(_F, "row", "gis", statewide=(("NC", NC_ONEMAP),), doc="acreage or lot_size_sqft non-zero"),
    "assessed_value": Spec(_F, "row", "gis", statewide=(("NC", NC_ONEMAP),),
                           doc="assessed_value, market_value or tax_value non-zero",
                           ambiguity="market_value can be a model value, not the county's assessment"),
    "comps": Spec(_F, "row", "sales", applies="improved", ledger="comps", verify_family="sales",
                  statewide=(("NC", "comps engine over county sales"), ("SC", "comps engine over county sales")),
                  doc="raw.comps (lazy-detail sidecar) is a non-empty list",
                  ambiguity="any comp counts, including kind-only matches across a whole county"),
    "comps_tight": Spec(_F, "row", "sales", applies="improved", ledger="comps", verify_family="sales",
                        statewide=(("NC", "comps engine over county sales"), ("SC", "comps engine over county sales")),
                        doc="at least one comp whose match_quality has both +sqft and +beds"),
    # ---- listing types (feeds) -----------------------------------------------------------
    "lt_foreclosure_sale": Spec(_S, "feed", "foreclosure", ledger="foreclosure_rod|foreclosure_sale_list|court_wall",
                                statewide=(("NC", "trustee/law-firm sale lists + NC public notices"),),
                                doc="listing_type == foreclosure_sale"),
    "lt_sheriff_sale": Spec(_S, "feed", "notices", statewide=NOTICES,
                            doc="listing_type == sheriff_sale",
                            ambiguity="NC forecloses by trustee/clerk, SC by Master-in-Equity; sheriff "
                                      "execution sales of land are rare, so 0 is expected"),
    # 2026-12-03 (gap_matrix classification audit): walls= used to read "SC Public Index terms
    # forbid automated querying" -- inaccurate. The real blocker, per
    # sc_public_index_lis_pendens.py's own docstring, is an F5/Shape JS "Client Challenge" bot
    # detector on PISearch.aspx (court_walls.py kind A, the same family as the SC SoS/CAPTCHA
    # walls elsewhere in this file) -- not a ToS objection; this project's standing policy never
    # treats robots.txt/ToS alone as a wall. Separately, court_walls.py's own card_of()
    # (verification/verifiers/court_walls.py) already excludes Charleston from this exact wall
    # ("Charleston's own copy of the index is open; no verifier reads it yet, so its rows carry
    # no label"). Confirmed live: Charleston carries 1,406 real board rows for this column
    # (1,327 source=national.sc_public_index, which IS in court_walls.SC_INDEX_SOURCES), none
    # flagged by that verifier. Without walls_except, source_status()'s blanket per-state lookup
    # overrode that per-county verdict and the gap list mislabeled Charleston's cell "walled"
    # even though its data is open and already on the board -- it now reads
    # built-not-verified (needs a verifier, not a human lane), which is what it actually is.
    # 2026-12-03 (same-day follow-up, commit fa238109): that verifier now exists --
    # verification/verifiers/sc_public_index_charleston.py live-rechecks exactly these rows
    # (case number + party names against jcmsweb.charlestoncounty.org, Charleston's own
    # plain-curl_cffi copy of the index, no stealth browser needed). Added to ledger= below so
    # a real verification_sweep --signal sc_public_index_charleston run gets credited here
    # instead of reading "built-not-verified" forever despite a verifier existing.
    "lt_lis_pendens": Spec(_S, "feed", "court",
                           ledger="foreclosure_rod|nc_ecourts_case|court_wall|sc_public_index_charleston",
                           statewide=(("NC", "NC eCourts Judgment Search (open JSON) + register indexes"),),
                           walls=(("SC", "SC Public Index gated behind an F5/Shape JS 'Client "
                                        "Challenge' bot detector (not a ToS restriction)"),),
                           walls_except=(("SC", "Charleston"),),
                           doc="listing_type == lis_pendens"),
    "lt_tax_lien": Spec(_S, "feed", "tax", ledger="tax_lien|lien_registry_wall|nc_ecourts_case", doc="listing_type == tax_lien"),
    "lt_tax_sale": Spec(_S, "feed", "tax", ledger="tax_lien|lien_registry_wall|foreclosure_sale_list", doc="listing_type == tax_sale"),
    "lt_auction": Spec(_S, "feed", "auction",
                       statewide=(("NC", "national auction sites"), ("SC", "national auction sites")),
                       doc="listing_type == auction"),
    "lt_reo": Spec(_S, "feed", "reo", statewide=(("NC", "HUD/HomePath/bank REO"), ("SC", "HUD/HomePath/bank REO")),
                   doc="listing_type == reo"),
    "lt_hoa_sale": Spec(_S, "feed", "notices", statewide=NOTICES, doc="listing_type == hoa_sale",
                        ambiguity="10/2 note: a working source exists but its rows are typed foreclosure_sale"),
    "lt_distressed": Spec(_S, "feed", "county_layers", doc="listing_type == distressed (generic distress layers)"),
    # 2026-12-03 (gap_matrix classification audit, follow-up to the lt_lis_pendens/Charleston fix
    # above): walls= used to read "SC family-court index (Public Index/FCCMS) terms forbid
    # automation" -- inaccurate on two counts. (1) ToS framing: this project's standing policy
    # never treats robots.txt/ToS alone as a wall. (2) FCCMS itself is not walled at all --
    # enrichment_sc_divorce.py already queries it live, default-on, for all 46 SC counties (its
    # own docstring documents a compliant, free, no-CAPTCHA/login/paywall PublicPersonSearch
    # flow), which is exactly why the sibling "divorce" Spec's SC wall was removed outright on
    # 2026-12-02 (see that Spec's own comment above). The real, structural reason this COLUMN (a
    # feed of NEW listing_type==divorce_notice leads, unlike the "divorce" Spec's augmentation of
    # an already-known lead) stays unbuilt: FCCMS's PublicPersonSearch only looks up a PARTY NAME
    # already on hand -- it is not a bulk/date-indexed feed and cannot surface a new lead with no
    # existing owner_name to search. The other candidate source, SC Public Index
    # (publicindex.sccourts.org), is a separate, foreclosure-focused portal -- confirmed by
    # sc_public_index_lis_pendens.py's own docstring, which hardcodes Circuit Court/Common
    # Pleas/case-subtype "420 Foreclosure"; nothing in this codebase confirms it even carries a
    # Family Court / domestic-relations option -- and is gated behind the same F5/Shape JS
    # "Client Challenge" bot detector as the lis_pendens fix above: a technical wall, not a ToS
    # one. No walls_except carve-out applies here (unlike lis_pendens/Charleston): this is a
    # uniform SC-wide gap with no per-county exception, so only the wording changes.
    "lt_divorce_notice": Spec(_S, "feed", "court", ledger="nc_ecourts_case|divorce",
                              statewide=(("NC", "NC eCourts Judgment Search (open JSON)"),),
                              walls=(("SC", "no public bulk/date-indexed feed of SC family-court "
                                            "filings for NEW-lead discovery: FCCMS supports only "
                                            "name-lookup of an already-known person, and SC "
                                            "Public Index (a separate, foreclosure-focused "
                                            "portal) is gated behind an F5/Shape JS 'Client "
                                            "Challenge' bot detector, not a ToS restriction"),),
                              doc="listing_type == divorce_notice"),
    "lt_probate_notice": Spec(_S, "feed", "notices", statewide=NOTICES, ledger="probate_heir|court_wall", verify_family="probate", doc="listing_type == probate_notice"),
    "lt_estate_lead": Spec(_S, "feed", "probate", ledger="probate_heir|heir_roll|court_wall", verify_family="probate", doc="listing_type == estate_lead"),
    "lt_elderly_disabled": Spec(_S, "feed", "gis_exempt", ledger="elderly_disabled",
                                doc="listing_type == elderly_disabled"),
    "lt_tax_sale_overage": Spec(_S, "feed", "tax", doc="listing_type == tax_sale_overage",
                                ambiguity="SC counties publish excess-funds lists; NC clerks hold surplus "
                                          "without a published list"),
    "lt_bankruptcy": Spec(_S, "feed", "federal", ledger="bankruptcy_stay",
                          statewide=(("NC", "CourtListener/RECAP (federal)"), ("SC", "CourtListener/RECAP (federal)")),
                          doc="listing_type == bankruptcy"),
    # ---- raw signals ---------------------------------------------------------------------
    "multi_year_delinquent_tax": Spec(_S, "row", "tax", ledger="tax_lien|lien_registry_wall",
                                      producers=("enrichment_tax_owed.py",
                                                 "scrapers/counties_generic/multi_year_delinquent_tax.py",
                                                 "enrichment_gaston_multiyear_tax.py",
                                                 "enrichment_pasquotank_delinquent_tax.py",
                                                 # 2026-11-17 (round 18): Craven's own
                                                 # gis.cravencountync.gov ArcGIS "TaxTable" layer --
                                                 # see craven_tax_table.py's own module docstring for
                                                 # the live evidence (3,570 real matured-arrears rows,
                                                 # TaxYear<=2025, e.g. parcel 6-064-091, $3,311.43
                                                 # still owed since 2017).
                                                 "scrapers/counties_nc/craven_tax_table.py",
                                                 # 2026-11-17 (round 19): producers-tuple-omission fix,
                                                 # same bug class flagged but not yet fixed in round 18's
                                                 # own notes. nc_its_public_tax.py's _canonical_multi_year()
                                                 # DOES write raw['multi_year_delinquent_tax'] (byte-shape-
                                                 # compatible with the generic multi_year_delinquent_tax.py
                                                 # module) for every one of its 15 covered counties
                                                 # (Onslow/Graham/Alleghany/Anson/Caswell/Duplin/Granville/
                                                 # Harnett/Jones/Person/Scotland/Yadkin/Brunswick/Carteret/
                                                 # Moore) whenever a parcel has >=2 distinct years with at
                                                 # least one matured -- but was only ever in
                                                 # two_year_delinquent's own producers tuple below, never
                                                 # this one, so counties_named_in()'s blanket grep never
                                                 # looked inside it for THIS column. Moore (this round's own
                                                 # 1,557-row gap) is the one of those 15 counties in this
                                                 # round's scope; confirmed via classify_cell()'s own logic
                                                 # that Moore reading "no source known" here (not
                                                 # built-but-low-yield) requires ran=False, i.e. zero real
                                                 # Moore board rows currently carry a qualifying multi-year
                                                 # block -- a real, measured zero-yield-so-far result once
                                                 # this fix lands, not a wiring gap.
                                                 "scrapers/counties_nc/nc_its_public_tax.py",
                                                 # 2026-12-02: SC Aiken "sourced-not-built" ask (gap
                                                 # list next_action: "add a tax-roll reader for tax/
                                                 # property card: aikencountysctax.com"). That reader
                                                 # already existed (scrapers/counties_sc/
                                                 # sc_catalis_delinquent_roll.py, Aiken since
                                                 # 2026-09-21) and already aggregates the full
                                                 # multi-year history per parcel into its own
                                                 # raw['catalis_roll'] key -- the gap was identical in
                                                 # shape to qpaybill's/Gaston's/ptscloud's own fixes:
                                                 # nothing ever restated it under THIS shared key.
                                                 # enrichment_catalis_multiyear_tax.py is that
                                                 # restatement (pure, no network, does not touch the
                                                 # scraper itself). Listed here rather than that
                                                 # (fully vendor-generic, no county names) module
                                                 # because counties_named_in()'s blanket grep needs a
                                                 # literal county name in real code, and this file's
                                                 # own CATALIS_COUNTIES dict is where Aiken/Chester/
                                                 # Hampton/Fairfield/Georgetown actually live --
                                                 # ALSO over-credits Pickens (same dict, literal name),
                                                 # which never qualifies (its own CountyRule keeps the
                                                 # original one-bill-per-row shape, no 'years' list) --
                                                 # a cosmetic single-county over-credit, the same class
                                                 # the qpaybill module's own docstring already flagged
                                                 # and left alone for Horry/Sumter.
                                                 "scrapers/counties_sc/sc_catalis_delinquent_roll.py",
                                                 # 2026-12-03: Dare/Davie built tonight
                                                 # (enrichment_dare_tax_search.py,
                                                 # enrichment_davie_tax_search.py) both already write
                                                 # raw['multi_year_delinquent_tax'] directly (confirmed
                                                 # by grep of their own source) via
                                                 # enrichment_ustaxdata_multiyear_tax.py's shared
                                                 # build_block() -- same producers-tuple-omission class
                                                 # as Moore's round-19 fix above, just never added here.
                                                 "enrichment_dare_tax_search.py",
                                                 "enrichment_davie_tax_search.py",
                                                 # 2026-12-15: Currituck's own Tax Billing Files bulk
                                                 # download (a plain unauthenticated flat-file export,
                                                 # not a vendor portal) -- live-verified real 2+ year
                                                 # delinquency cross-checking the 2025 and 2026 files
                                                 # directly, parcel_id matches confirmed exact against
                                                 # the real board. See the module's own docstring.
                                                 "enrichment_currituck_multiyear_tax.py"),
                                      doc="raw.multi_year_delinquent_tax present; checked = the tax roll was read "
                                          "(any property-tax block on the row)"),
    "repeat_tax_loss": Spec(_S, "derived", "tax", producers=("enrichment_repeat_tax_loss.py",),
                            doc="raw.repeat_tax_loss present; checked = tax roll read"),
    "heir_estate": Spec(_S, "county", "gis", ledger="probate_heir|heir_roll",
                        producers=("scrapers/counties_nc/nc_heir_estate_parcels.py",
                                   "scrapers/counties_nc/henderson_foreclosure_parcels.py",
                                   # 2026-10-19: pure-local SC equivalent, reads parcel_cache's
                                   # already-cached owner column instead of a live GIS query --
                                   # 18 SC counties nc_heir_estate_parcels.py's own COUNTY_GIS
                                   # registry never covered (York/Charleston/Beaufort overlap
                                   # and stay on the live producer). Its county coverage is
                                   # resolved at RUNTIME from parcel_cache's own registries (see
                                   # _SC_HEIR_ESTATE_PARCEL_CACHE_REL's own docstring in
                                   # built_in_code() for why its credit is read directly from
                                   # that function rather than via this tuple's own blanket grep).
                                   "scrapers/counties_sc/sc_heir_estate_parcel_cache.py"),
                        doc="raw.heir_estate present (a parcel owner-of-record naming heirs/estate)"),
    "heir_naming_publication": Spec(_S, "county", "notices", statewide=SC_QUIET_TITLE + NC_QUIET_TITLE_READ,
                                    statewide_except=_nc_without_column_paper() + _sc_without_column_probate(),
                                    sources=NC_QUIET_TITLE_SOURCE, walls=NC_QUIET_TITLE_WALL + SC_QUIET_TITLE_WALL,
                                    producers=("scrapers/newspapers/column_legal_notices.py",
                                               "scrapers/public_notices/nc_heir_notices.py"),
                                    doc="raw.heir_naming_publication present",
                                    ambiguity="SC: Column estate lane; NC: Column notices searched by text (nc_heir_notices); 75 of 100 NC counties have a Column paper"),
    "owner_cluster": Spec(_S, "derived", "derived", producers=("enrichment_owner_cluster.py",),
                          statewide=(("NC", "board-wide owner clustering"), ("SC", "board-wide owner clustering")),
                          doc="raw.owner_cluster present; checked = owner_name present"),
    "divorce_no_subsequent_deed": Spec(_S, "derived", "rod", applies="divorced", states=("NC",),
                                       producers=("enrichment_divorce_no_subsequent_deed.py",),
                                       doc="raw.divorce_no_subsequent_deed present; applies to divorce rows; "
                                           "checked = resolved_from_name present",
                                       ambiguity="NC-only: the producer hard-skips every SC row (enrichment_sc_divorce.py "
                                                 "went statewide 2026-10-07, after this Spec assumed SC family court "
                                                 "was access-restricted; 2026-10-17 gap-sweep)"),
    "marriage_license": Spec(_S, "row", "rod", applies="person",
                             producers=("enrichment_register_checks.py", "rod/register_checks.py",
                                        # 2026-10-19: enrichment_county_lien_sweep.py's Beaufort NC
                                        # marriage job (rod/county_sweeps.py's MarriageReader)
                                        # writes the same raw['marriage_license'] shape; see
                                        # _COUNTY_LIEN_SWEEP_REL's own docstring in built_in_code()
                                        # for why its county credit is read from SWEEP_COUNTIES
                                        # directly rather than via this tuple's own blanket grep.
                                        "enrichment_county_lien_sweep.py", "rod/county_sweeps.py",
                                        # 2026-12-03: Greenville SC's apps/MLSearch (Clerk/Probate
                                        # Court marriage-license name search, free/un-walled, live-
                                        # verified) -- the one real exception to the statewide SC
                                        # decline below. Credited by this tuple's own blanket grep
                                        # (the filename itself matches _county_patterns()'s
                                        # ['"/_]greenville(['"_.]|...) regex), no SWEEP_COUNTIES-
                                        # style precise-credit function needed.
                                        "scrapers/counties_sc/greenville_marriage_license.py",
                                        # 2026-12-03: Richland SC's MarriageLicenseCertifiedCopy
                                        # (Probate Court's certified-copy portal, free/un-walled,
                                        # live-verified) -- a SECOND exception to the statewide SC
                                        # decline, but a CONFIRMATION-only shape, not a discovery
                                        # one: the real search requires both parties' full names
                                        # already known (both server-side required -- a deliberate
                                        # mismatched-name live probe returned a real, dynamic "0
                                        # licenses found", not a payment funnel), so it only fires
                                        # on a board row whose own owner_name already names two
                                        # full co-owners. Credited the same way as Greenville, by
                                        # this tuple's own blanket grep ('richland' matches
                                        # _county_patterns()'s regex the same way).
                                        "scrapers/counties_sc/richland_marriage_license.py",
                                        # 2026-12-04: Anderson SC's ACPASS Probate_Search.htm
                                        # (Probate Court's own marriage-license search, free/
                                        # un-walled, live-verified) -- a THIRD exception to the
                                        # statewide SC decline. Single-party discovery search like
                                        # Greenville's, not Richland's dual-name-required shape --
                                        # but the Bride/Groom radio genuinely restricts which side
                                        # matches (confirmed live: a Groom-side and Bride-side
                                        # search for the same surname return disjoint license
                                        # sets), so the module always searches both sides and
                                        # merges them. Credited the same way as Greenville/
                                        # Richland, by this tuple's own blanket grep.
                                        "scrapers/counties_sc/anderson_marriage_license.py"),
                             doc="raw.marriage_license present",
                             ambiguity="10/1 counts the {'status': 'no_match'} wrapper as a hit; the second "
                                       "view counts only a found license; enrichment_marriage_license.py "
                                       "(the original producer) was retired 2026-10-09 -- live coverage is "
                                       "the 6 Cott counties enrichment_register_checks.py's marriage-index "
                                       "search reaches. Buncombe has none: its only marriage lane depended "
                                       "on the retired module, and enrichment_aumentum_rod.py's own fetch "
                                       "discards the marriage rows it already pulls (2026-10-16 gap-sweep). "
                                       "SC is blanket-declined statewide (declined_registry.json: licenses "
                                       "sit with county PROBATE COURT, not the Register of Deeds this "
                                       "project's SC ROD adapters reach) EXCEPT Greenville (2026-12-03), "
                                       "whose own site runs a free public name search at apps/MLSearch, AND "
                                       "Richland (2026-12-03), whose MarriageLicenseCertifiedCopy portal "
                                       "only CONFIRMS a marriage between two already-named co-owners (both "
                                       "full names are server-side required) rather than discovering an "
                                       "unknown spouse the way Greenville's search can -- real yield there "
                                       "is narrow, limited to rows whose owner_name already carries two "
                                       "full person names. The other 44 SC counties were not independently "
                                       "re-checked and stay declined; no equivalent was found for "
                                       "Horry/Berkeley/Anderson"),
    "bankruptcy_stay": Spec(_S, "row", "federal", applies="bankrupt_stay_eligible", ledger="bankruptcy_stay",
                            producers=("enrichment_bankruptcy_stay.py",),
                            statewide=(("NC", "CourtListener/RECAP (federal)"), ("SC", "CourtListener/RECAP (federal)")),
                            doc="raw.bankruptcy_stay present; applies to a FORECLOSURE-class row with a "
                                "bankruptcy match (not a standalone bankruptcy lead)",
                            ambiguity="the shared 'bankrupt' tag over-applied here ~70x (includes every "
                                     "listing_type=='bankruptcy' row itself, which the real producer always "
                                     "skips); narrowed to its own applies rule 2026-10-17 gap-sweep"),
    "bankruptcy_tax_combo": Spec(_S, "derived", "federal", applies="bankrupt_tax_combo_eligible",
                                 producers=("enrichment_bankruptcy_tax_combo.py",),
                                 statewide=(("NC", "derived"), ("SC", "derived")),
                                 doc="raw.bankruptcy_tax_combo present; applies = a real bankruptcy match "
                                     "with any property-tax signal on the row; checked = its own key",
                                 ambiguity="the shared 'bankrupt' tag over-applied here too (includes "
                                          "lt=='bankruptcy' with no bankruptcy dict, and courtlistener-only/"
                                          "bankruptcy_stay-only signals); narrowed to its own eligibility "
                                          "rule 2026-12-16 self-scan, same precedent as bankruptcy_stay above"),
    "condemned": Spec(_S, "county", "code", ledger="vacant_structure",
                      # 2026-11-10 (vacant/condemned coverage-gap research pass): three real
                      # producers were missing from this tuple entirely -- gastonia_code_
                      # enforcement.py, kinston_proposed_demolition.py and rocky_mount_blight_
                      # survey.py each write a literal raw["condemned"]=True on a real subset of
                      # their rows (confirmed by reading each file's own code, not inferred from
                      # its docstring), so Gaston/Lenoir/Nash/Edgecombe were reading as unbuilt
                      # here despite having real, already-running code. kinston and rocky_mount
                      # were already correctly in the "vacancy" producers tuple below -- this was
                      # a condemned-tuple-specific omission, not a missing module.
                      producers=("scrapers/city_websites/charlotte_open_data.py",
                                 "scrapers/counties_generic/arcgis_distress_layers.py",
                                 "scrapers/counties_nc/hendersonville_vacant_structures.py",
                                 "scrapers/counties_nc/gastonia_code_enforcement.py",
                                 "scrapers/counties_nc/kinston_proposed_demolition.py",
                                 "scrapers/counties_nc/rocky_mount_blight_survey.py",
                                 "scrapers/counties_sc/spartanburg_city_condemned.py",
                                 "scrapers/counties_sc/spartanburg_condemned.py"),
                      doc="raw.condemned is true"),
    "vacant_lot": Spec(_S, "derived", "gis", producers=("enrichment_vacant_landuse.py",),
                       statewide=(("NC", NC_ONEMAP + " land use"),),
                       doc="raw.vacant_lot present; checked = a land-use value is on the row"),
    "vacant": Spec(_S, "county", "code", ledger="vacant_structure",
                   # hendersonville_vacant_structures.py writes raw.vacancy, the SEPARATE
                   # "vacancy" column's own producer -- not this one (fixed 2026-10-16).
                   # nc_burke_spine.py deliberately never writes this signal at all, per
                   # its own code comment ("this is the assessor's land class for
                   # UNIMPROVED LAND... downstream lead-signal code reads a bare 'vacant'
                   # as an empty STRUCTURE") -- it was never a real producer here.
                   #
                   # 2026-11-11 (vacant/vacancy "no source known" breadth pass): enrichment_
                   # arcgis.py's own Gaston-only VacantImpro cohort flag and nc_lincoln_bulk.py's
                   # own VACANT flag are BOTH confirmed, by this same file's "vacant_lot" family
                   # audit above (_VACANT_LAND_NOT_CODE_VACANCY_SOURCES's docstring, 2026-09-30),
                   # to read the county's VACANT-LAND CAMA flag ("no improvement on the parcel"),
                   # not a vacant-STRUCTURE determination -- i.e. the two producers already
                   # listed here are themselves mislabeled, not genuinely this column's signal.
                   # Left in place (not this pass's scope to rewrite enrichment_arcgis.py's
                   # cohort logic), but real board-level coverage from them should be read with
                   # that caveat. Five NEW, correctly-labeled producers added this pass -- each
                   # already had a real per-row "this structure is vacant" determination (a
                   # code officer's case classification or a dedicated vacant-registry layer
                   # scope) flowing into raw["vacancy"]/raw["vacant"] already, just never
                   # mirrored into the raw["gis"]["vacant"] key this column actually checks
                   # (the exact bug class charlotte_open_data.py's fof_ordered branch was fixed
                   # for 2026-10-20): gastonia_code_enforcement.py (Order to Vacate/Demolish,
                   # Gaston NC), kinston_proposed_demolition.py (utility-cutoff vacancy basis,
                   # Lenoir NC), rocky_mount_blight_survey.py (vacant_boarded class, Nash/
                   # Edgecombe NC), spartanburg_vacant.py (every row is the city's own "City_
                   # Owned_and_Vacant_Properties" registry, Spartanburg SC -- its real per-row
                   # data was writing to a bare top-level raw["vacant"] key neither this column
                   # nor distress_score's PROPERTY vacancy signal has ever read), and
                   # counties_generic/arcgis_distress_layers.py (two already-live layers opted
                   # in via the new Layer.vacancy field: columbia_code_vacant_boarded -- Richland
                   # SC, where= pre-filtered to Boarded Building/Demolition/Vacant Building
                   # cases, 1,020 live rows re-verified 2026-11-11 -- and rockhill_code_demolition
                   # -- York SC, 17 live rows re-verified same day).
                   # lincoln_code_violations.py added 2026-11-16 alongside the identical fix to
                   # the 'vacancy' Spec above -- same raw["gis"]["vacant"] mirror, same 2-row
                   # "Abandoned structure" subset (see that Spec's own comment for detail).
                   # wake_code_cases.py added 2026-11-16 (round 9, same day, same bug class): its
                   # 'vacant' classification tag (DESCRIPTION matched vacant|abandon|boarded) was
                   # already computed and fed vacancy_adjacent, but never mirrored into either of
                   # this column's two real keys -- thin (1 of 144 live open cases sampled), but
                   # real -- single-county text match, live-verified correct before this edit.
                   #
                   # 2026-11-17 (round 14): hendersonville_vacant_structures.py was ALSO missing
                   # from this tuple entirely -- same bug class, found by direct code inspection
                   # rather than a county-specific gap_list lookup. It was already correctly in
                   # BOTH the 'condemned' and 'vacancy' producers tuples (it writes a bare
                   # raw["condemned"]=True and a real raw["vacancy"] wrapper), but its vacancy
                   # determination (occupied is False, a code officer's on-site confirmation) was
                   # never mirrored into raw["gis"]["vacant"] either -- fixed in that module
                   # directly, same dual-key shape as kinston_proposed_demolition.py/lincoln_code_
                   # violations.py above. This was Henderson NC's own 'vacant'-column "no source
                   # known" gap, the #1 cell by est_rows_affected (3,977 rows) in the whole
                   # 2026-11-16 ledger sweep -- 'condemned'/'vacancy' were already correctly
                   # credited for this county via this same file, 'vacant' alone had the omission.
                   # 2026-11-17 (round 15): charlotte_open_data.py was missing from this tuple too --
                   # same omission as the 'vacancy' Spec below (see that Spec's own 2026-11-17 note
                   # for the full detail; its fof_ordered branch mirrors into raw["gis"]["vacant"]
                   # directly, the exact key this column checks). No cell-count movement (Mecklenburg
                   # is not in the current "no source known" list), fixed for correctness only.
                   producers=("enrichment_arcgis.py", "scrapers/counties_sc/spartanburg_vacant.py",
                              "nc_lincoln_bulk.py", "scrapers/counties_nc/gastonia_code_enforcement.py",
                              "scrapers/counties_nc/kinston_proposed_demolition.py",
                              "scrapers/counties_nc/rocky_mount_blight_survey.py",
                              "scrapers/counties_generic/arcgis_distress_layers.py",
                              "scrapers/counties_nc/lincoln_code_violations.py",
                              "scrapers/counties_nc/wake_code_cases.py",
                              "scrapers/counties_nc/hendersonville_vacant_structures.py",
                              "scrapers/city_websites/charlotte_open_data.py"),
                   doc="raw.vacant present (a city/county vacant-structure registry); the real "
                       "check elsewhere in this file is raw['gis']['vacant'] specifically"),
    #: 2026-11-16 (round 10 individual recheck): the 7 thinnest-sample counties in this 58-cell
    #: list flagged by the 2026-11-16 survey pass for "a future individual check" -- NC Clay,
    #: Graham, Lee, Yadkin, Stanly, Surry, Cherokee -- were each pulled individually (not a
    #: statewide aggregate) from OpenFEMA HousingAssistanceOwners+Renters, DR-4827, same formula
    #: 2612ed64's declined_registry entries use (sum(totalDamage)/sum(totalInspected),
    #: sum(femaInspectedDamageGreaterThan30000), sum(totalMaxGrants)). All 7 score $985-$2,461
    #: avg-damage-per-inspected-home (Lee $985, Clay $1,145, Graham $1,253, Stanly $1,263,
    #: Yadkin $1,299, Cherokee $2,145, Surry $2,461) -- every one ABOVE the confirmed dead-end
    #: ceiling (Mecklenburg $810) and at-or-above the explicitly-left-open Lexington SC tier
    #: ($1,112-1,384) that 2612ed64 itself declined to decline. None has a county-published
    #: parcel-level damage-assessment dataset (GIS layer, Accela, placards, etc.) -- web
    #: research found only the generic statewide NC process (contact the tax assessor, who may
    #: informally adjust value on request); Graham's own local reporting explicitly calls its
    #: damage "minimal" at the ground level, consistent with its low raw inspection count being
    #: a population-size artifact (pop. ~8.6K) rather than a signal the storm never reached it
    #: (it is in FEMA's IA footprint and its severity score clears the dead-end bar).
    #: Conclusion: real, open build gaps for all 7, same as the other 51 in this list -- a
    #: genuine producer-capability gap (no source exists to point a scraper at), NOT a
    #: classification bug and NOT sourced-not-built. No declined_registry change. Do not
    #: re-flag these 7 for "individual check" again without new county-side evidence.
    #: 2026-11-17 (round 12, source-availability pass): round 10's "no county-published
    #: source" finding was individually checked for only 7 thin-sample counties; this pass
    #: extended the same real source search to the 18 highest-est_rows_affected counties in
    #: this list (minus the thin-7, already closed) -- SC York (81,350 est_rows), SC Lexington
    #: (31,402), NC Transylvania (12,528), NC Rutherford (11,207), NC Catawba (8,310), SC
    #: Pickens (5,795), SC Greenville (5,548), NC Rowan (4,734), SC Orangeburg (4,676), SC
    #: Oconee (3,888), SC Laurens (3,624), NC McDowell (3,534), SC Cherokee (3,423), SC Anderson
    #: (3,388), NC Polk (3,385), NC Iredell (2,870), SC Richland (2,316), SC Barnwell (2,110) --
    #: together ~70% of this column's total est_rows_affected. ~13 targeted web searches per
    #: county/cluster found NO county tax-assessor, emergency-management, or GIS-department
    #: page publishing a parcel- or structure-level post-Helene damage-assessment dataset
    #: (ArcGIS FeatureServer, Socrata/CKAN portal, Accela export, placard roll) for any of the
    #: 18 -- only the generic SCEMD/SC-Emergency-Manager-app and NC-tax-assessor self-report
    #: processes already documented for the thin-7 above, plus county press releases describing
    #: an internal assessment with no published roster. Re-confirmed (via an independent search
    #: hit, not just re-reading the code) that the one real ArcGIS layer touching Rutherford/
    #: McDowell/Polk -- the statewide SARCOP "Helen_Work_Map_WFL1" FeatureServer -- is an
    #: ICEYE-derived flood-INUNDATION polygon layer (clipped to the SFHA boundary), not a
    #: structural damage-assessment layer; this matches, independently, what this file's own
    #: storm_footprint()/SOURCES docstring already concluded, so it is NOT a newly-available
    #: source. Severity (avg FEMA-inspected-damage/inspected-home) for all 18 was NOT
    #: re-derived here -- the 2026-11-16 round-8 survey already computed it for literally all
    #: 58 remaining cells (stated range $1,130-$10,340/home board-wide, with the western-NC
    #: corridor including Rutherford/McDowell/Polk/Transylvania individually named at
    #: $4,650-$6,730, all far above the $810 dead-end ceiling) -- redoing that math here would
    #: just reproduce round 8's own answer. Conclusion: same shape as the thin-7, real and open
    #: for all 18 -- a genuine producer-capability gap, NOT a classification bug. No
    #: declined_registry change, no producer wired, no gap_matrix regen run (a documentation-
    #: only diff has no classification movement to confirm, and the dated snapshot files are
    #: shared with other concurrently-active agents -- same reasoning round 10 used). Do not
    #: re-flag these 18 for "source check" again without new county-side evidence; the
    #: remaining ~33 unchecked cells in this 58-list (the smaller-est_rows tail) are still open
    #: for a future pass.
    "storm_damage": Spec(_S, "county", "disaster", applies="storm_scope",
                         producers=("enrichment_helene_damage.py",),
                         doc="raw.storm_damage present (post-Helene damage-assessment layers); applies "
                             "only to counties with a FEMA Helene IA registration",
                         ambiguity="applied to all 437,170 rows statewide until 2026-10-17 (a 392,412-row "
                                  "false gap: Helene structural damage cannot occur in a county the storm "
                                  "never reached). Narrowed to storm_scope -- the real FEMA IA-declared "
                                  "footprint (~71 counties), broader than the 3 the producer currently "
                                  "covers on purpose, so still-unbuilt in-footprint counties stay visible "
                                  "as a real gap rather than being hidden along with the out-of-footprint "
                                  "ones"),
    # 2026-12-03 (doc/xlsx source audit follow-up): walls= used to read "needs a registered
    # login" -- technically true but misleading, since it implies any registrant gets in. Per
    # enrichment_usps_vacancy.py's own docstring, HUD restricts USPS vacancy registration to
    # governmental entities and non-profits with a "stated purpose" sublicense agreement -- a
    # hard eligibility restriction this project categorically cannot pass, not a login wall a
    # commercial actor could get past by registering. Corrected wording only; still correctly
    # walled either way.
    "usps_vacancy": Spec(_S, "county", "usps", producers=("enrichment_usps_vacancy.py",),
                         # PERMANENTLY EXCLUDED (owner decision 2026-12-19, DPA_LEAD_RULES.md 0.4:
                         # HUD sources are not scraped). Still "walled" as a class.
                         walls=(("NC", "permanently excluded by the owner (2026-12-19): HUD USPS "
                                       "vacancy data is restricted to governmental/non-profit "
                                       "registrants (eligibility wall, not a login any registrant "
                                       "could pass)"),
                                ("SC", "permanently excluded by the owner (2026-12-19): HUD USPS "
                                       "vacancy data is restricted to governmental/non-profit "
                                       "registrants (eligibility wall, not a login any registrant "
                                       "could pass)")),
                         doc="raw.usps_vacancy present"),
    "liens": Spec(_S, "row", "rod", producers=("enrichment_dew_liens.py", "enrichment_irs_lien.py",
                                               "enrichment_lien_stack.py",
                                               # the register-of-deeds name readers (raw['rod'] is this
                                               # column's check): the platform registry names the counties
                                               "enrichment_generic_rod.py", "enrichment_rod_chain.py",
                                               # 2026-11-17: same enrichment_county_lien_sweep.py /
                                               # rod/county_sweeps.py omission as atty_rod_lien_checked's
                                               # own Spec comment just above (sibling column, identical
                                               # check -- checked_columns()'s own 'liens' credit a few
                                               # hundred lines up already reads raw['rod_lien_sweep'] the
                                               # same way rod_checked() does). Precise credit below
                                               # (_county_lien_sweep_lien_credit), not a blanket text
                                               # match, for the same reason.
                                               "enrichment_county_lien_sweep.py", "rod/county_sweeps.py",
                                               # 2026-12-02 (walled/declined audit follow-up,
                                               # project_walled_declined_audit_COMPLETE_2026-12-02.md,
                                               # NC/Rowan atty_rod_lien_checked + liens, ~9,532 rows):
                                               # nc_rowan_cott.py's own date-range sweep already fetched
                                               # every recorded-instrument kind (deeds, mortgages, liens,
                                               # judgments, satisfactions) on every run but discarded all
                                               # but the deed rows before building a Listing; fixed to
                                               # classify every row via rod/classify.classify_rod_docs()
                                               # (same shared classifier as the other producers in this
                                               # tuple) and stamp raw['rod'] on it, same as that county's
                                               # entry in county_records_matrix.json#NC/Rowan's
                                               # column_access, fixed in the same pass.
                                               "scrapers/counties_nc/nc_rowan_cott.py"),
                  doc="raw.liens present; checked = a register-of-deeds pull is on the row (raw.rod)"),
    "child_support": Spec(_S, "derived", "court", applies="court_case",
                          producers=("enrichment_case_detail.py", "enrichment_nc_case_status_tyler.py"),
                          doc="raw.child_support present; applies to rows with a court case"),
    "sc_state_tax_lien": Spec(_S, "state", "state_lien", states=("SC",),
                              statewide=(("SC", "SC state tax lien registry"),),
                              producers=("scrapers/counties_sc/sc_state_tax_lien.py",
                                         "scrapers/counties_sc/sc_dew_lien_registry.py"),
                              doc="raw.sc_state_tax_lien present (SC only)"),
    "lien_priority": Spec(_S, "derived", "rod", applies="has_rod", producers=("rod/enrich.py",),
                          doc="raw.lien_priority present; applies to rows with a register pull"),
    #: 2026-11-16 rollback_exposure Dorchester check (same gap_matrix "sourced-not-built"
    #: sweep as the qpaybill fix below, a SEPARATE county/vendor question): is Dorchester on
    #: the qPayBill family the fix below just extended to 29 counties? No -- Dorchester's
    #: delinquent-tax vendor is BillTrax (dorchestercountyscdelinquenttaxapi.billtrax.com,
    #: see dorchester_billtrax_delinquent_tax.py), a wholly different host/vendor/data model,
    #: not a qPayBill tenant under another name. Live-pulled BillTrax's own full per-bill
    #: field schema that day (2,025 real bills sampled: 25 inspected in full, 2,000 more
    #: scanned for the literal text "ROLLBACK" in any field): exactly 13 fields total --
    #: AccountNumber, AllowPartialPayment, BillDate, BillNumber, BlockPayment, ContainerName,
    #: IsDeliquent, PdfName, PropertyLocation, PropertyOwner, ReasonToBlockPayment,
    #: StickerNo, TotalDueNow -- no free-text Description/BillType/LevyType field of any
    #: kind (unlike qPayBill's grid Description cell, which is what the fix below detects),
    #: and zero of the 2,025 sampled bills' field values contained "ROLLBACK" anywhere. This
    #: vendor genuinely carries no rollback-tax signal for Dorchester. The county's two
    #: live-reachable public GIS hosts were also checked and carry no rollback/ag-deferral
    #: field either -- see parcel_cache.py's PARCEL_LAYERS["Dorchester"] entry (its own
    #: 2026-11-16 comments) for that check. Not added to declined_registry.json: the
    #: configured GIS source (gisportal.dorchestercounty.net) is down, not confirmed to
    #: lack such a field forever, so this stays a real, open sourced-not-built gap -- see
    #: project_dorchester_cluster_2026-11-16.md.
    "rollback_exposure": Spec(_S, "county", "tax", producers=("enrichment_rollback_deferral.py",
                                                              "enrichment_tax_relief.py",
                                                              "enrichment_transylvania_rollback_exposure.py",
                                                              "enrichment_greenville_rollback_exposure.py",
                                                              "enrichment_harnett_rollback_exposure.py",
                                                              "enrichment_rowan_rollback_exposure.py",
                                                              "enrichment_brunswick_rollback_exposure.py",
                                                              "enrichment_duplin_rollback_exposure.py",
                                                              "enrichment_johnston_rollback_exposure.py",
                                                              # Pender NC, round 63 (2026-11-19): the county's own
                                                              # live GIS parcels layer (iasWorld-linked) carries a
                                                              # literal DEFERRED_VALUE field -- see that module's
                                                              # own docstring for the live-verified join/yield.
                                                              "enrichment_pender_rollback_exposure.py",
                                                              # Durham NC, round 64 (2026-11-19): the county's own
                                                              # live GIS parcels layer (webgis2.durhamnc.gov
                                                              # PublicServices/Property) carries a literal
                                                              # TOTAL_DEFERRED_VALUE field (present-use + historic
                                                              # deferral, split into USE_VALUE_DEFERRED/
                                                              # HISTORIC_VALUE_DEFERRED) -- the single biggest
                                                              # rollback_exposure no-source-known gap on the whole
                                                              # matrix (5,967 est_rows_affected) closed via the
                                                              # same literal-field shortcut Pender's module found.
                                                              # See that module's own docstring for the
                                                              # live-verified join/yield (11 real matches of 2,657
                                                              # eligible board rows).
                                                              "enrichment_durham_rollback_exposure.py",
                                                              # Hertford NC, round 66 (2026-11-19): the county's
                                                              # own live GIS parcels layer (gis.hertfordcounty.org
                                                              # TaxParcels) carries a literal TOTAL_DEFERRED_VALUE
                                                              # field, same vendor-template field names as
                                                              # Durham's but the opposite TOTAL_PROP_VALUE
                                                              # orientation (already reduced here, not full
                                                              # market value) -- see that module's own docstring
                                                              # for the live-verified join (13-digit REID, not
                                                              # bare PIN) and yield (46 real matches of 448
                                                              # eligible board rows).
                                                              "enrichment_hertford_rollback_exposure.py",
                                                              # Round 66 (2026-11-19) also checked Martin and
                                                              # Northampton NC (both no-source-known) for the same
                                                              # shortcut and found genuine dead ends, not missed
                                                              # sources -- both live-confirmed, see
                                                              # declined_registry.json: Martin's own GIS server
                                                              # (gis.martincountyncgov.com, 4 services checked) only
                                                              # carries a single CURRENT_TOTAL_VALUE field, no
                                                              # land/building split; Northampton's AGD-vendor layer
                                                              # only carries Tax_Value (a second candidate host,
                                                              # geodecisions.com, refused every connection attempt
                                                              # and was NOT checked -- re-verify if it comes back).
                                                              # 2026-11-16 rollback_exposure sweep: these two were
                                                              # missing entirely, which is WHY 6 of the 9 qPayBill
                                                              # counties the ROLLBACK-TAX Description-text detector
                                                              # (enrichment_qpaybill_tax.py, added 2026-11-05) and the
                                                              # weekly full-roster sweep (qpaybill_delinquent_roll.py,
                                                              # detector added same day) actually cover still showed
                                                              # "sourced-not-built" instead of built-but-low-yield --
                                                              # same bug class as the nc_harris/marriage_license and
                                                              # ustaxdata/tax_aging_surfaced omissions above: a real
                                                              # producer simply wasn't in this tuple, so the blanket
                                                              # counties_named_in() grep never looked inside it. See
                                                              # project_rollback_exposure_systematic_sweep_2026-11-16.md.
                                                              "enrichment_qpaybill_tax.py",
                                                              "scrapers/counties_sc/qpaybill_delinquent_roll.py",
                                                              # 2026-11-17 (round 18, the tax-cluster gap_matrix
                                                              # sweep): Davidson's own taxsearch.co.davidson.nc.us
                                                              # ItsPublic/BT portal carries NO rollback-relevant field
                                                              # on its search GRID (same vendor-wide limitation
                                                              # already declined for Anson/Yadkin/Caswell/etc. above)
                                                              # -- but its per-bill ViewTaxBill DETAIL page (the SAME
                                                              # page verification/verifiers/tax_lien_itspublic.py's
                                                              # own view()/parse_view() already reads for "Current
                                                              # Balance") carries a real "Deferred Value" line never
                                                              # checked before: live-sampled 109 real-property bills
                                                              # with 5+ acres, 6 nonzero (e.g. parcel 0100900000046/
                                                              # 47.12 AC, Deferred Value $325,610 of $342,800 Parcel
                                                              # Value Total; Taxable Value = Parcel Value Total -
                                                              # Deferred Value, exact on every sample) -- a genuine
                                                              # present-use/ag-deferral signal, not yet a "declined"
                                                              # vendor limitation for this specific deployment. See
                                                              # enrichment_davidson_rollback_exposure.py's own module
                                                              # docstring for the full evidence; the real board's own
                                                              # 1,008 eligible Davidson rows (owner_name+street_
                                                              # address, excluding entities) were run for real against
                                                              # the live portal this round -- 44 confirmed address
                                                              # matches, 0 of them currently carry a nonzero Deferred
                                                              # Value (this board's Davidson population skews urban/
                                                              # subdivision, not the large-acreage shape the nonzero
                                                              # examples above came from) -- a genuine, measured
                                                              # zero-yield-so-far result, not a wiring gap.
                                                              "enrichment_davidson_rollback_exposure.py",
                                                              # 2026-11-17 (round 18): Craven's own
                                                              # gis.cravencountync.gov ArcGIS "Parcels in Use Value
                                                              # Program" layer -- see craven_tax_table.py's own module
                                                              # docstring for the live evidence (1,817 real nonzero
                                                              # Deferred Value rows, e.g. parcel 2-018-013, owner
                                                              # NORMAN CATHY WHITFORD, $65,290 of $98,320 market
                                                              # value).
                                                              "scrapers/counties_nc/craven_tax_table.py",
                                                              # 2026-11-17 (round 18): Macon's own
                                                              # gis.maconnc.org ArcGIS "Tax Parcels"
                                                              # layer (DEFERMENT field, 1,273 real
                                                              # nonzero rows) and Haywood's own
                                                              # maps.haywoodcountync.gov ArcGIS
                                                              # "Public_Access" layer (Defer_Value
                                                              # field, 2,416 real nonzero rows) -- see
                                                              # each module's own docstring for the
                                                              # live evidence. Haywood's SIBLING
                                                              # columns (multi_year_delinquent_tax/
                                                              # two_year_delinquent/tax_aging_surfaced)
                                                              # are deliberately NOT wired to this same
                                                              # layer -- its own TaxYear1/TaxYear2/
                                                              # Taxbill1_Amt/Taxbill2_Amt fields are
                                                              # frozen at 2019/2020 on every sampled
                                                              # row despite the rest of the layer being
                                                              # actively current (real sales dated into
                                                              # 2026) -- a vendor-side stale/abandoned
                                                              # field, not usable for a current
                                                              # delinquency claim. See
                                                              # enrichment_haywood_rollback_exposure.py's
                                                              # own module docstring and
                                                              # declined_registry.json.
                                                              "enrichment_macon_rollback_exposure.py",
                                                              "enrichment_haywood_rollback_exposure.py",
                                                              # 2026-11-17 (round 19): Currituck's own
                                                              # NC-DOR "AA502" certified-parcel export
                                                              # (currituckcountync.gov/tax/tax-data/,
                                                              # a direct XLSX download, not an ArcGIS
                                                              # REST service -- the county's own live
                                                              # GIS carries no CAMA/tax field at all,
                                                              # confirmed again this round). See
                                                              # enrichment_currituck_rollback_exposure.py's
                                                              # own module docstring for the live
                                                              # evidence (1,013 real nonzero USE_VALUE_
                                                              # deferrals parsed) and the parcel-join
                                                              # derivation (board parcel_id = the
                                                              # county's own GLOBAL_PIN digits-only,
                                                              # zero-padded). Backfilled for real against
                                                              # the live board this round: 435 eligible
                                                              # rows, 3 real matches -- a genuine,
                                                              # measured low-yield result (this board's
                                                              # own Currituck population mostly isn't the
                                                              # large-acreage present-use shape), not a
                                                              # wiring gap.
                                                              "enrichment_currituck_rollback_exposure.py",
                                                              # Watauga NC (2026-12-09): county GIS open ArcGIS
                                                              # TaxParcels/parcelsdbf layer 0, APTOTALVAL - TAXTOTAL
                                                              # gap (1,579 parcels), bulk fetch + PIN join. See
                                                              # docs/watauga_rollback_source_findings.md.
                                                              "enrichment_watauga_rollback_exposure.py",
                                                              # Bertie NC (2026-12-03): the county's own public
                                                              # Tax Mapping "Shape File Downloads" page
                                                              # (co.bertie.nc.us/departments/tm/shapedownload.html)
                                                              # links a plain, unauthenticated MontyData.zip ->
                                                              # MONTYDATA.dbf with a literal DEFRVAL field --
                                                              # live-confirmed across the full 19,099-parcel file:
                                                              # LANDVAL + BLDGVAL - DEFRVAL == TAXVAL exactly on
                                                              # every row, 3,031 parcels (15.9%) nonzero, $187.8M
                                                              # deferred county-wide. The county's live tax-bill
                                                              # site (bertie.webtaxpay.com) and ArcGIS parcels
                                                              # layer (both already walled/field-less per
                                                              # declined_registry.json) are bypassed entirely --
                                                              # this is a separate, CAPTCHA-free shapefile export.
                                                              # See enrichment_bertie_rollback_exposure.py's own
                                                              # docstring for the live evidence and the parcel-join
                                                              # derivation (GEOPIN/GEOPINF10 vs this board's own
                                                              # bare-10-digit/zero-padded-15 parcel_id split).
                                                              "enrichment_bertie_rollback_exposure.py",
                                                              # Marion SC (2026-12-15): sc_wthgis_heir_estate.py's
                                                              # own getftr.aspx detail page (already fetched for
                                                              # its heir/estate sweep) carries 6 "Property Class"
                                                              # slots; an "A4" (SC ag-use) code among them now also
                                                              # stamps raw.rollback_exposure (flag-only, no dollar
                                                              # amount -- same shape enrichment_tax_relief.py's own
                                                              # SC ag-use hits use). Live-verified: 2 of the
                                                              # county's 7 real heir/estate rows genuinely qualify.
                                                              "scrapers/counties_sc/sc_wthgis_heir_estate.py"),
                              doc="raw.rollback_exposure present (present-use/ag deferral rollback)"),
    "jail_booking": Spec(_S, "county", "jail", applies="person", ledger="jail_booking",
                         producers=("enrichment_jail_bookings.py", "scrapers/national/jail_bookings.py",
                                    "jail_matching.py"),
                         doc="raw.jail_booking present = a positive roster match; checked = a hit OR a "
                             "healthy roster that matched nobody (raw.jail_booking_screen, a separate key "
                             "so a no-match wrapper is never misread by _gate_jail as an active booking)",
                         ambiguity="counts released bookings and every confidence level"),
    "jail_booking_new": Spec(_S, "county", "jail", applies="person", ledger="jail_booking",
                             producers=("enrichment_jail_bookings.py",), doc="raw.jail_booking_new present"),
    "incarceration": Spec(_S, "row", "prison", applies="person",
                          producers=("enrichment_incarceration.py",),
                          statewide=(("NC", "NC DAC offender search"), ("SC", "SC DOC inmate search")),
                          doc="raw.incarceration present; checked = incarceration or incarceration_check",
                          ambiguity="incarceration_check ({'result': 'no_match'}) is a negative record; 10/1 "
                                    "rightly ignores it for hits; here it counts as 'checked'"),
    "bop_federal": Spec(_S, "row", "prison", applies="person", producers=("enrichment_bop_federal.py",),
                        statewide=(("NC", "federal BOP inmate locator"), ("SC", "federal BOP inmate locator")),
                        doc="raw.bop_federal present; checked = bop_federal or bop_check"),
    "builder_distress": Spec(_S, "state", "liensnc", states=("NC",),
                             statewide=(("NC", "liensnc.com lien-agent filings"),),
                             doc="raw.builder_distress present (NC only)"),
    "liensnc_related": Spec(_S, "state", "liensnc", states=("NC",),
                            statewide=(("NC", "liensnc.com lien-agent filings"),),
                            doc="raw.liensnc_related present (NC only)"),
    "liensnc_posthumous_filing": Spec(_S, "derived", "liensnc", applies="liensnc", states=("NC",),
                                      producers=("enrichment_liensnc_posthumous.py",),
                                      statewide=(("NC", "derived from liensnc + death records"),),
                                      doc="raw.liensnc_posthumous_filing present; applies to NC rows with a liensnc filing"),
    "sos_dissolution": Spec(_S, "row", "sos", applies="entity", producers=("enrichment_sos_dissolution.py",),
                            statewide=(("NC", "NC Secretary of State business search"),),
                            walls=(("SC", "SC Secretary of State search is CAPTCHA-walled"),),
                            doc="raw.sos_dissolution present = a positive dissolution/suspension hit; "
                                "checked = an SoS lookup is on the row, hit or not (sos_agent, sos_dissolution "
                                "or sos_screen -- the last one is the active/unknown negative result, a "
                                "separate key from the positive hit so a clean entity is never misread as "
                                "dissolved)"),
    "title_risk": Spec(_S, "derived", "derived", applies="foreclosure", producers=("enrichment_title_risk.py",),
                       statewide=(("NC", "derived"), ("SC", "derived")),
                       doc="raw.title_risk present; applies to foreclosure-type rows",
                       ambiguity="60% of title_risk blocks are kind 'unknown' (no senior/junior call)"),
    "owner_mismatch": Spec(_S, "derived", "derived", applies="court_party",
                           producers=("enrichment_court_owner_verify.py",),
                           statewide=(("NC", "derived"), ("SC", "derived")),
                           doc="raw.owner_mismatch present; applies to rows with a defendant"),
    "notice_service_defect": Spec(_S, "derived", "derived", applies="foreclosure", states=("NC",),
                                  producers=("enrichment_notice_service_defect.py",),
                                  statewide=(("NC", "derived from notice text"),),
                                  doc="raw.notice_service_defect present; checked = notice text on the row",
                                  ambiguity="NC-only: the producer hard-skips every SC row -- SC's delinquent-tax "
                                            "process is purely administrative, no lawsuit/docket/service event "
                                            "exists to have a defect in (live-verified; 2026-10-17 gap-sweep)"),
    **{col: Spec(_S, "derived", "derived", statewide=(("NC", "derived from owner_name"), ("SC", "derived from owner_name")),
                 doc=f"owner_name matches /{pat.pattern}/; checked = owner_name present")
       for col, pat in NAME_TOKENS},
    "two_year_delinquent": Spec(_S, "row", "tax", ledger="tax_lien|lien_registry_wall",
                                producers=("scrapers/counties_nc/albemarle_observer_tax_lists.py",
                                           "scrapers/counties_nc/nc_its_public_tax.py",
                                           "scrapers/counties_sc/sc_catalis_delinquent_roll.py",
                                           # 2026-11-17 (round 18): see multi_year_delinquent_tax's
                                           # own comment above for the live evidence.
                                           "scrapers/counties_nc/craven_tax_table.py",
                                           # 2026-12-03: see multi_year_delinquent_tax's own comment
                                           # above -- same Dare/Davie producers-tuple omission.
                                           "enrichment_dare_tax_search.py",
                                           "enrichment_davie_tax_search.py",
                                           # 2026-12-15: see multi_year_delinquent_tax's own comment
                                           # above -- same Currituck bulk-file module, which writes
                                           # both raw keys from the one two-file cross-check.
                                           "enrichment_currituck_multiyear_tax.py"),
                                doc="raw.two_year_delinquent.is_two_year_plus is true; checked = tax roll read"),
    "tax_aging_surfaced": Spec(_S, "row", "tax", ledger="tax_lien|lien_registry_wall",
                               producers=("enrichment_tax_aging.py",
                                          # 2026-11-17 (round 18): see multi_year_delinquent_tax's
                                          # own comment above for the live evidence.
                                          "scrapers/counties_nc/craven_tax_table.py"),
                               # 2026-12-03: Dare/Davie need NO separate entry here -- confirmed
                               # (enrichment_tax_aging.py lines 136/185) it's a generic restatement
                               # that reads ANY county's raw['multi_year_delinquent_tax'] and writes
                               # raw['tax_aging_surfaced'] itself; already-listed and covers them
                               # transitively the moment their multi_year_delinquent_tax write runs.
                               doc="raw.tax_aging_surfaced.status != 'current' and years_delinquent > 0; "
                                   "checked = tax roll read"),
    # SC `walls=` entry REMOVED 2026-12-02 (walled/declined audit, wf_94059dc8-e35): it was
    # stale and directly contradicted by enrichment_sc_divorce.py, this column's own live
    # producer -- its own module docstring documents a reproduced, compliant, FREE flow (no
    # CAPTCHA / login / paywall defeated; FCCMS PublicAccess has none on this name-index
    # search) and is "RE-ENABLED 2026-10-02 per owner direction" + genuinely wired into
    # main.py's real pipeline (not a dead/unwired script), default-on
    # (FORECLOSURE_SC_DIVORCE defaults to "1", unset in .env/.env.example). All 46 SC
    # counties are literal code (enrichment_sc_divorce.py's _COUNTY_CODE dict), so
    # code_counties["divorce"] already credits built="code" for every one of them. With the
    # stale wall, classify_cell() read "walled" for any SC county this HOT/stale-first capped
    # producer simply hadn't reached yet this cycle (ran=False) -- status=="walled" is checked
    # BEFORE built=="code" there, by design (see the sibling divorce_no_subsequent_deed guard
    # test) -- even though the code demonstrably already runs there. Removing it lets those
    # cells fall through to source_status()'s "unknown" default (no `fam == "court"` branch
    # exists), which correctly reads "built-but-low-yield" once ran=False and built=="code" --
    # same bucket divorce_no_subsequent_deed's own 2026-11-16 fix uses for this exact shape.
    # 33 cells / 167,532 rows, confirmed live (project_walled_audit_major_debunks_2026-12-02.md,
    # project_walled_declined_audit_COMPLETE_2026-12-02.md). lt_divorce_notice's OWN separate
    # `walls=` entry (a different column, below) is untouched -- its 46 empty cells are a
    # distinct, still-genuinely-unbuilt question this audit explicitly left open.
    "divorce": Spec(_S, "row", "court", applies="person", ledger="divorce",
                    producers=("enrichment_nc_divorce.py", "enrichment_sc_divorce.py"),
                    statewide=(("NC", "NC eCourts Judgment Search (open JSON)"),),
                    doc="raw.divorce.case_count > 0 or cases non-empty; checked = the divorce wrapper is present"),
    "probate": Spec(_S, "county", "probate", applies="person", ledger="probate_heir",
                    # enrichment_probate_search.py is RETIRED 2026-10-09 (deploy/oracle/
                    # run_profile.json's own unwired_allowlist: "module and board keys kept, not
                    # run" -- its own module docstring repeats the same line almost verbatim).
                    # main.py, the actual production pipeline, never imports it; the one place
                    # that still does (scripts/enrich_board.py) is itself one of the "four ad-hoc
                    # scripts... NEVER wired into the run" main.py's own enrich_deed_chain comment
                    # names as superseded, not the live pipeline. It was never a real producer
                    # here (2026-10-19 systematic gap_matrix.py producers-tuple sweep): its own
                    # SC_PROBATE_COUNTY_CODES literal (Anderson/Bamberg/Cherokee/Greenville/
                    # Laurens/Oconee/Pickens/Spartanburg/Union/York) is real code text, not a
                    # comment, so a blanket counties_named_in() grep over it credited all 10 of
                    # those -- live-measured, 3 (SC Bamberg, SC Greenville, SC York) have no OTHER
                    # 'probate' producer at all (sc_public_notices.py, the column's only live
                    # producer, never queries them), so those 3 county cells wrongly read "built"
                    # from code that never actually runs.
                    #
                    # 2026-11-17 ("no source known" probate/liens research round): two more real,
                    # live producers were missing from this tuple, same bug class as the omission
                    # just above. (1) scrapers/newspapers/column_legal_notices.py's SC/NC estate
                    # lanes (SC_PROBATE_EXTRA_COUNTIES/SC_PROBATE_COVERED_COUNTIES/
                    # NC_ESTATE_EXTRA_COUNTIES -- the EXACT same verified-live county lists
                    # quiet_title's own statewide_except already reads via
                    # _sc_without_column_probate()/_nc_without_column_paper()) genuinely reaches
                    # Chesterfield SC (3 real notices/year, live-verified 2026-11-16) among others,
                    # but was never named here. (2) scrapers/counties_sc/sc_probate_notices.py and
                    # scrapers/public_notices/publicnoticesc_estates.py are each genuinely
                    # STATEWIDE (own docstrings: "all 46, not only the 7-county footprint" /
                    # "statewide list of estates being opened, all 46 counties") -- they derive
                    # county from the estate case number's own embedded code via a SHARED import
                    # (sc_case_county.SC_COUNTY_BY_CODE), so neither file's own text names a single
                    # county (a blanket counties_named_in() grep finds zero), same dynamic-registry
                    # shape as the lien-sweep/marriage-license and NC heir-estate fixes elsewhere in
                    # this file. All three get a precise producers-tuple credit below
                    # (_column_probate_credit/_sc_probate_notice_statewide_credit) rather than a
                    # blanket text match, for the same over-crediting reason those other fixes use
                    # one: column_legal_notices.py alone also carries foreclosure/tax/quiet-title
                    # county lists that have nothing to do with probate. Neither new producer writes
                    # raw['probate'] itself (they write raw['sc_probate_notice'], which
                    # probate_case_present() -- the SEPARATE atty_probate_case predicate -- already
                    # reads) so this moves 'built', not a live has_real_probate() hit; see
                    # classify_cell()'s own ran-before-built ordering for why that is still the
                    # correct class (code genuinely reaches these counties today).
                    producers=("scrapers/counties_sc/sc_public_notices.py",
                               "scrapers/newspapers/column_legal_notices.py",
                               "scrapers/counties_sc/sc_probate_notices.py",
                               "scrapers/public_notices/publicnoticesc_estates.py"),
                    doc="raw.probate names a decedent, es_case_number or nc_estate_file_no"),
    "vacancy": Spec(_S, "row", "code", ledger="vacant_structure",
                    # 2026-11-10: gastonia_code_enforcement.py also writes a real raw["vacancy"]
                    # block on a subset of its case types (confirmed by reading the file, not its
                    # docstring's older "code_vacancy" terminology) -- a fourth tiny source, not
                    # the 3 the 2026-10-17 sweep's ambiguity note below counted.
                    #
                    # 2026-11-16 (vacant_structure "no source known" research pass): arcgis_distress_
                    # layers.py was MISSING from this tuple entirely -- the exact omission already
                    # fixed for 'condemned'/'vacant'/'code_enforcement' above and below, just never
                    # swept for this fourth sibling column. Its own Layer.vacancy flag feeds raw.vacancy
                    # AND raw["gis"]["vacant"] on the SAME two live entries (see Layer.vacancy's own
                    # docstring) -- columbia_code_vacant_boarded (Richland SC, 1,020 rows) and
                    # rockhill_code_demolition (York SC, 17 rows) -- so both counties were reading "no
                    # source known" here despite that already-running, already-wired code. Added to
                    # producers below; _arcgis_distress_layers_credit() grows a matching 'vacancy' key
                    # (identical set to 'vacant', since it is the same underlying flag) and
                    # built_in_code()'s existing precise-credit loop picks it up with no further change.
                    #
                    # lincoln_code_violations.py (NOT the generic arcgis_distress_layers.py entry of
                    # the same name -- a separate, dedicated scraper with its own TLS workaround for
                    # this host) also added 2026-11-16: live-sampled its 66 open cases, only
                    # "Abandoned structure" (2 rows) is vacant-structure evidence; now stamps
                    # raw.vacancy/raw["gis"]["vacant"] on that subset (was computing `severe`/
                    # `distressed` from the same VIOLATEDESC match already, just never wrote either
                    # of this column's two keys). Real but small: 2 live rows, Lincoln NC.
                    #
                    # 2026-11-16 (round 9): scrapers/counties_sc/spartanburg_vacant.py was ALSO
                    # missing from this tuple -- same bug class again, third time found in this
                    # one column. The module has written a real raw["vacancy"] = {"vacant": True,
                    # "boarded_up": None, "utility_status": None, "source": "spartanburg_city_
                    # registry"} on every one of its ~5,000 rows since its own 2026-11-11
                    # "vacant column breadth pass" docstring note (see that file directly above its
                    # raw["vacancy"] assignment) -- the EXACT dict shape _gate_vacancy() checks --
                    # but was only ever in the SIBLING "vacant" column's producers tuple below, not
                    # this one. It is already in this column's own _VACANT_COHORT_REL-style precise
                    # path for "vacant" (confirmed correct there, single-county hardcoded literal);
                    # no such refinement exists for "vacancy" because none was needed -- the plain
                    # counties_named_in() blanket text-grep over this one file alone already
                    # resolves to the exact correct {('SC', 'Spartanburg')}, live-verified directly
                    # against built_in_code()'s own helper before this edit. This is why Spartanburg
                    # vacancy (19,381 rows, the single biggest "no source known" cell in this whole
                    # ledger family after Wake) was reading unbuilt despite already-running,
                    # already-correct code -- zero new scraping, pure producers-tuple omission.
                    #
                    # 2026-11-17 (round 15, producers-tuple symmetry re-check): charlotte_open_data.py
                    # was ALSO missing from this tuple -- same bug class, found by re-running round
                    # 14's own "diff each producer's condemned/vacancy/vacant coverage against itself"
                    # check against all 11 named producer files. Its fof_ordered branch has written a
                    # real raw["vacancy"] wrapper (see that file's own 2026-10-20 docstring note) on
                    # every "order to vacate" case since that date, and was already correctly in the
                    # 'condemned'/'vacant' producers tuples -- just never added here. NOTE: this does
                    # NOT move Mecklenburg's cell count (it is not in the current "no source known"
                    # list at all -- confirmed via gap_list_2026-11-16.csv) because Mecklenburg's
                    # vacancy/vacant/condemned cells already read built-but-low-yield via `ran=True`
                    # real board data, which classify_cell() checks before the static producers-tuple
                    # credit this fix touches. Fixed anyway for correctness (a county whose board data
                    # got cleared and re-run from scratch would otherwise silently fall back to a wrong
                    # "no source known" read for this column alone).
                    producers=("scrapers/counties_nc/hendersonville_vacant_structures.py",
                               "scrapers/counties_nc/rocky_mount_blight_survey.py",
                               "scrapers/counties_nc/kinston_proposed_demolition.py",
                               "scrapers/counties_nc/gastonia_code_enforcement.py",
                               "scrapers/counties_generic/arcgis_distress_layers.py",
                               "scrapers/counties_nc/lincoln_code_violations.py",
                               "scrapers/counties_sc/spartanburg_vacant.py",
                               "scrapers/counties_nc/wake_code_cases.py",
                               "scrapers/city_websites/charlotte_open_data.py"),
                    doc="raw.vacancy.vacant/boarded_up/utility_status truthy; checked = vacancy wrapper",
                    ambiguity="a code-officer vacant-structure registry is a rare open-data product; only "
                             "4 tiny city/county sources exist in all of NC+SC as of 2026-11-10 (was 3 at "
                             "the 2026-10-17 gap-sweep; gastonia_code_enforcement.py added since, and was "
                             "always missing from this tuple)"),
    "code_enforcement": Spec(_S, "row", "code", ledger="code_enforcement",
                             # 2026-11-10: gastonia_code_enforcement.py was missing from this tuple too
                             # (same omission as the condemned/vacancy tuples above) -- Gaston never read
                             # as built here despite the module's own comment explicitly tracking this
                             # exact column's literal requirement (see the file's gap_matrix.py reference
                             # near its raw["code_enforcement"] assignment).
                             #
                             # 2026-11-16 ("no source known" bucket research, round 10): this tuple's own
                             # omission bug struck a THIRD time, this one far bigger than Gastonia's --
                             # scrapers/counties_sc/charleston_energov_history.py has unconditionally
                             # written a real raw["code_enforcement"] block (county="Charleston",
                             # open_violations, violations list, the exact Henderson/Gastonia shape) for
                             # every one of its Charleston County SC leads since the file was added
                             # (main.py's own 2026-10-07 DATELESS_OK_SOURCES comment dates it), sourced
                             # from the county's own live EnerGov history MapServer (confirmed live
                             # 2026-11-16: gisccapps.charlestoncounty.org, 0.2s response, 1,873 real
                             # Building-Services code cases all-time per the module's own 2026-10-14
                             # date-coverage audit) -- yet it was never in this tuple, so Charleston SC
                             # (11,212 est_rows, the #2 cell in this whole "no source known" bucket) read
                             # as having no source at all. The scraper IS correctly auto-discovered by
                             # scrapers/_registry.py (every BaseScraper subclass under scrapers/ is found
                             # by package scan, no main.py-side class import needed -- confirmed by
                             # reading that registry, not by guessing), so this was a pure gap_matrix.py
                             # labelling gap, not a missing-from-the-pipeline gap; it had simply never
                             # actually been run to completion before today (0 board rows prior to this
                             # date, confirmed via a real board_stream pass). No separate bug: a direct
                             # `safe_run()` of the real scraper (not a copy) finished clean in 126.3s, well
                             # inside its own 180.0s `timeout_s` -- 5,080 live cases -> 2,789 real leads,
                             # landed via the new `scripts/land_charleston_energov_history.py`. Same shape
                             # as `project_round8_sources_landed_2026-11-16.md`: "wired wasn't run."
                             # 2026-12-03: added scrapers/counties_nc/cityofgreenvillenc_code_enforcement.py
                             # (Pitt County -- City of Greenville EnerGov self-service Code Cases).
                             # Scope is Greenville city + adjacent ETJ, not full unincorporated Pitt
                             # County (see that module's own docstring) -- do not read a "built" cell
                             # for Pitt here as full-county coverage. The module's search backend was
                             # confirmed live-broken (unconditional HTTP 500) the night it was built,
                             # so it ships 0 real rows today; same reason this tuple already carries
                             # asheville_code_enforcement.py (also currently 0-emitting) above --
                             # a wired-but-not-yet-returning-data source still belongs in this tuple
                             # so it reads as "built" rather than "no source known" the moment either
                             # backend heals.
                             producers=("enrichment_code_enforcement.py", "enrichment_charlotte_code.py",
                                        "enrichment_greensboro_code.py", "scrapers/counties_nc/asheville_code_enforcement.py",
                                        "scrapers/counties_nc/gastonia_code_enforcement.py",
                                        "scrapers/counties_nc/cityofgreenvillenc_code_enforcement.py",
                                        "scrapers/counties_sc/charleston_energov_history.py",
                                        "scrapers/counties_generic/arcgis_distress_layers.py"),
                             doc="raw.code_enforcement condemned/has_open/severe (or True); checked = wrapper present"),
    "deed_chain_has_history": Spec(_F, "row", "gis_deed", producers=("enrichment_deed_chain.py",),
                                   doc="raw.deed_chain is a dict (history fetched; not a distress signal)",
                                   ambiguity="a dict with an empty transfers list counts as history"),
    "deed_chain_break": Spec(_S, "derived", "gis_deed", producers=("enrichment_deed_chain.py",),
                             doc="raw.deed_chain.summary.chain_breaks truthy; checked = deed chain present"),
    "deed_chain_distress_transfer": Spec(_S, "derived", "gis_deed", producers=("enrichment_deed_chain.py",),
                                         doc="raw.deed_chain.summary.distress_transfers truthy; checked = deed chain present"),
    "quiet_title": Spec(_S, "county", "court", statewide=SC_QUIET_TITLE + NC_QUIET_TITLE_READ,
                        statewide_except=_nc_without_column_paper() + _sc_without_column_probate(),
                        sources=NC_QUIET_TITLE_SOURCE,
                        walls=NC_QUIET_TITLE_WALL + SC_QUIET_TITLE_WALL,
                        producers=("scrapers/newspapers/column_legal_notices.py",
                                   "scrapers/public_notices/nc_heir_notices.py"),
                        doc="is_quiet_title on raw.column/court/case/rod_docs/heir_naming_publication"),
    # ---- attorney checklist --------------------------------------------------------------
    # 2026-11-17 (round-19 misc residual "no source known" sweep): same bug-class as
    # atty_heir_candidates/atty_probate_case/atty_rod_lien_checked above -- `producers` was
    # never set at all (empty by the dataclass default), so built_in_code()'s counties_named_in()
    # grep had nothing to scan for it and classify_cell() could never return "built-but-low-yield"
    # for this column no matter how much real code covers a county; every county with a gap read
    # "no source known" categorically. legal_description_present() (above) already names the real
    # raw keys this column's claim can come from: gis_attrs_full (enrichment_gis_attrs.py), the
    # gis_fill.py-written county_legal, lawyer_lane.py's deed_latest, mcdowell_probate.py, and
    # enrichment_bt_parcel_info.py's bt_parcel_info (that last one found uncredited anywhere, same
    # exact shape, by its own 2026-10-16 module comment on legal_description_present itself).
    "atty_legal_description": Spec(_F, "row", "gis_legal",
                                   producers=("gis_fill.py", "lawyer_lane.py",
                                              "scrapers/counties_nc/mcdowell_probate.py",
                                              "enrichment_bt_parcel_info.py", "enrichment_gis_attrs.py"),
                                   doc="legal_description, or a legal field in raw.gis_attrs_full / mcdowell_probate"),
    # Same omission, same fix, for deed_ref_present()'s own raw keys: deed_chain
    # (enrichment_deed_chain.py), gis.last_sale (enrichment_gis_attrs.py -- NOT also
    # enrichment_arcgis.py: that file's gis["last_sale"] writer sits in the SAME module as
    # SC_LAYER, a 46-county SC numbering crosswalk unrelated to deed data (every SC county is a
    # key there, for the now-token-walled SCDOT layer id, per that dict's own 2026-08-12
    # comment) -- a blanket counties_named_in() grep over the whole file credits all 46 SC
    # counties (confirmed live: 69 state/county pairs matched 2026-11-17, not a small plausible
    # subset), which would mislabel real "no source known" gaps statewide as built-but-low-yield.
    # Excluded for that reason; a future round could re-add it IF it writes a scoped
    # per-county credit helper the way _deed_chain_credit()/_county_lien_sweep_lien_credit() do
    # for their own producers, not via this blanket producers-tuple grep), rod/nc_rod (the
    # register scrapers -- nc_rod_logan.py, sc_rod_cott.py, sc_rod_acclaim.py, same three already
    # named on atty_rod_lien_checked's producers for the identical raw.rod/nc_rod shape), rod_docs
    # (rod/enrich.py), county_deed_ref (gis_fill.py and county_deed_ref.py directly, plus
    # enrichment_rod_chain.py and enrichment_florence_colleton_deed_ref.py, which both write the
    # same key per deed_ref_present()'s own inline comments), and bt_parcel_info
    # (enrichment_bt_parcel_info.py).
    # 2026-11-18 (round-31 gap sweep): producers was missing the two ACTUAL per-county chain
    # readers enrichment_rod_chain.py's own chain_registry() dispatches to for the "older Cott
    # eSearch" and "Online Record System" platform families -- rod/sc_online_record_system.py
    # (SC_ORS_COUNTIES: Abbeville/Barnwell/Berkeley/Colleton/Dorchester/Florence/Georgetown/
    # Lancaster/Laurens/York) and rod/sc_cott_esearch.py (COTT_ESEARCH_COUNTIES: Marlboro).
    # enrichment_florence_colleton_deed_ref.py was already named (crediting 2 of the 10 ORS
    # counties by ITS OWN filename text, not by naming the other 8), so Abbeville specifically
    # read "sourced-not-built" despite enrichment_rod_chain.chain_registry() already dispatching
    # to it via CHAIN_ONLY_CONFIG -- live-confirmed this round (search_by_name_status('SC',
    # 'Abbeville', 'SMITH JOHN') returns 4 real DEED rows with book/page off the live site) and a
    # scoped dry-run (scripts/backfill_abbeville_rod_chain.py) that staged 30 real chain
    # attempts cleanly. Marlboro (sc_cott_esearch.py) was not named anywhere in this tuple at
    # all, despite being enabled by default in enrichment_generic_rod.ROD_CONFIG and already
    # spot-tested successfully per that file's own 2026-10-07 comment ("Marlboro 2 chains of 5")
    # -- live-reconfirmed this round at a much larger scale (scripts/backfill_marlboro_rod_chain.py,
    # 30 real chain attempts: 27 ok + 1 partial, a ~93% real-deed-found rate). Neither produced a
    # CONFIRMED-bound hit yet (Marlboro's bind_chain() can never return "book_page"/"sale_date"
    # -- only "name_only" -- because this county has no parcel_cache.py entry at all, so
    # county_deed_ref() never has a parcel-side sale date/book-page to match against; Abbeville's
    # ceiling is the ORS platform's own measured low name-match rate, same as Florence's), so
    # c["pos"] stays 0 for both and this fix does not, by itself, change their classification to
    # "built-but-low-yield" is the correct and accurate read: real, live, wired code already
    # covers both counties for this exact claim, zero confirmed hits YET is a true yield report,
    # not an absence of a reader. (Marlboro's bound-hit ceiling is a SEPARATE, larger gap --
    # parcel_cache coverage -- out of this round's scope; flagged for a future round, not
    # declined, since it is not a dead end.)
    "atty_deed_ref": Spec(_F, "row", "gis_deed", sources=(("NC", NC_ONEMAP + " (deed reference field)"),),
                          producers=("enrichment_deed_chain.py", "enrichment_gis_attrs.py",
                                     "scrapers/counties_nc/nc_rod_logan.py", "scrapers/counties_sc/sc_rod_cott.py",
                                     "scrapers/counties_sc/sc_rod_acclaim.py", "rod/enrich.py", "gis_fill.py",
                                     "county_deed_ref.py", "enrichment_rod_chain.py",
                                     "enrichment_florence_colleton_deed_ref.py", "enrichment_bt_parcel_info.py",
                                     "rod/sc_online_record_system.py", "rod/sc_cott_esearch.py"),
                          doc="a deed book+page (or instrument no.) in deed_chain, gis.last_sale, rod, nc_rod, "
                              "rod_docs, gis_attrs_full or mcdowell_probate"),
    "atty_taxpayer_of_record": Spec(_F, "row", "tax", statewide=(("NC", NC_ONEMAP + " (owner of record)"),),
                                    producers=("parcel_cache.py", "enrichment_qpaybill_tax.py"),
                                    doc="a name read from the tax roll/parcel record: gis.owner, owner_mailing.owner, "
                                        "qpaybill_roll, lrcpwa, heir_estate, mcdowell_probate, or owner_name on a "
                                        "tax_lien/tax_sale row"),
    # 2026-11-17 (round-17-misc small-columns survey): same bug-class the 2026-11-16
    # atty_probate_case gap sweep found and fixed on its sibling column below --
    # `producers` was never set at all (empty by the dataclass default), so
    # built_in_code()'s counties_named_in() grep had nothing to scan for it, and
    # EVERY county read "no source known" regardless of real coverage. This column
    # shares atty_probate_case's exact ledger family (probate_heir|heir_roll) and
    # applies("deceased"), and its own doc already names "probate, SC probate" as
    # valid sources -- the same claim shape, just a different predicate (heir names/
    # personal representative vs. a case number) on the SAME underlying rows. Reusing
    # atty_probate_case's already-vetted producer list (each confirmed wired in
    # main.py's own scraper registry by that sweep, not by filename alone):
    # publicnoticesc_estates.py's own raw['sc_probate_notice'] shape explicitly
    # carries `personal_representative` -- a direct heir-candidate claim -- and is
    # statewide (all 46 SC counties named in its own SC_COUNTY_CODES crosswalk,
    # confirmed by reading the file, including every one of this round's 8 target
    # counties: Bamberg/Lee/Dillon/Allendale/Clarendon/McCormick/Chesterfield/
    # Fairfield). sc_probate_net.py/sc_probate_notices.py do NOT reach those 8
    # (their own COUNTIES tuples are narrower), so this fix's real effect for this
    # round's cells rides on publicnoticesc_estates.py specifically; it is included
    # here because it is a real, live, wired producer of this column's claim, not
    # because it targets these 8 counties by design.
    "atty_heir_candidates": Spec(_F, "row", "probate", applies="deceased", ledger="probate_heir|heir_roll",
                                 producers=("scrapers/counties_sc/sc_probate_net.py",
                                            "scrapers/counties_sc/sc_probate_notices.py",
                                            "scrapers/public_notices/publicnoticesc_estates.py",
                                            "scrapers/counties_sc/horry_probate.py",
                                            "scrapers/counties_sc/greenville_hard_distress.py"),
                                 doc="heir names or a personal representative (heir_estate, probate, SC probate, "
                                     "obituary survivors); applies to rows whose owner is dead or an estate"),
    "atty_obituary_match": Spec(_S, "county", "obituary", applies="person",
                                producers=("scrapers/public_notices/gannett_obituaries.py",
                                           "scrapers/public_notices/funeral_home_rss.py",
                                           "scrapers/public_notices/obituary_feeds.py",
                                           "scrapers/public_notices/echovita_obituaries.py",
                                           "scrapers/national/legacy_obituaries.py",
                                           "enrichment_richland_polaris_obituary.py"),
                                doc="raw.obituary present or life_event == 'death'. 2026-11-11: "
                                    "producers list was stale (only 2 of 5 live obituary readers "
                                    "listed); legacy_obituaries.py was also silently uncredited "
                                    "for a separate reason until that date -- it built raw['legacy'] "
                                    "instead of raw['obituary'], see its own module docstring. "
                                    "2026-12-03: added enrichment_richland_polaris_obituary.py -- "
                                    "SC/Richland only, a live per-owner lookup against Richland "
                                    "Library's Polaris catalog (not a feed scraper like the other "
                                    "five), writes raw.obituary with citation_only=True and no "
                                    "death_date (citation-level only: who/what paper/when, not "
                                    "the full obituary text)."),
    "atty_rod_lien_checked": Spec(_F, "row", "rod",
                                  # 2026-11-17 ("no source known" probate/liens research round):
                                  # enrichment_county_lien_sweep.py (+ the rod/county_sweeps.py it
                                  # drives) was missing from this tuple -- the exact "lien" job half
                                  # of the SAME registry marriage_license's own Spec comment already
                                  # fixed for the "marriage" half (_COUNTY_LIEN_SWEEP_REL, defined
                                  # near that fix). It stamps raw['rod_lien_sweep'] with status+
                                  # checked_at on 30 NC + 2 SC counties (SWEEP_COUNTIES, lien job) --
                                  # rod_checked() above already recognizes that exact shape as a real
                                  # ROD check -- but neither producers tuple ever named the file, so
                                  # a county whose sweep has run with zero board hits yet (the
                                  # backfill script's own board scan found several still at zero)
                                  # reads 'no source known' instead of built-but-low-yield. Given a
                                  # precise credit below (_county_lien_sweep_lien_credit), same
                                  # reason the marriage-license fix uses one instead of a blanket
                                  # producers-tuple text match: this pair also names Orange/Stanly/
                                  # Surry NC, Sumter/Oconee SC and (via HOSTED_CCHS) 17 more NC
                                  # counties for the SAME file, and Beaufort/Watauga for the
                                  # unrelated marriage job. Live-checked against today's gap list:
                                  # none of the 32 real lien-job counties are in the current 12-cell
                                  # "no source known" bucket for this column (those 12 -- NC Lee/
                                  # Hoke, SC Dillon/Edgefield/Chesterfield/Bamberg/Allendale/Saluda/
                                  # McCormick/Chester/Marion/Fairfield -- are a genuinely different,
                                  # confirmed-walled/no-index cluster; see declined_registry.json)
                                  # -- fixed anyway for correctness, same as the other producer-
                                  # credit helpers in this file.
                                  producers=("enrichment_aumentum_rod.py", "enrichment_cchs_rod.py", "enrichment_gaston_rod.py",
                                             "enrichment_generic_rod.py", "enrichment_spartanburg_rod.py",
                                             "scrapers/counties_nc/nc_rod_logan.py", "scrapers/counties_sc/sc_rod_acclaim.py",
                                             "scrapers/counties_sc/sc_rod_cott.py",
                                             "enrichment_county_lien_sweep.py", "rod/county_sweeps.py",
                                             # 2026-12-02 (walled/declined audit follow-up, same fix as
                                             # this column's sibling "liens" Spec above -- see its own
                                             # comment for the full finding): nc_rowan_cott.py now stamps
                                             # raw['rod'] (instrument_count) on every row via the shared
                                             # classify_rod_docs(), not just deed rows.
                                             "scrapers/counties_nc/nc_rowan_cott.py"),
                                  doc="a register-of-deeds instrument pull on the row (raw.rod with instrument_count, "
                                      "rod_docs or nc_rod)"),
    "atty_deed_chain_fetched": Spec(_F, "row", "gis_deed", producers=("enrichment_deed_chain.py",),
                                    doc="raw.deed_chain.transfers is non-empty"),
    # 2026-11-16 (SC Colleton atty_probate_case gap sweep): this column's `producers` was never
    # set at all (empty by the dataclass default), so built_in_code()'s blanket counties_named_in()
    # grep has nothing to scan for it -- code_counties["atty_probate_case"] is permanently empty,
    # same bug-class shape as repeat_tax_loss/deed_chain_*/divorce_no_subsequent_deed above, just
    # never applied to this column before. Live-confirmed effect: SC/Colleton (2,125 applicable,
    # 0 hit) reads "sourced-not-built" / "add a probate reader for probate: www.southcarolinaprobate.net"
    # even though scrapers/counties_sc/sc_probate_net.py's own COUNTIES tuple already queries
    # Colleton every run (RE-confirmed live today, board_stream.iter_board_rows, no load_board():
    # 0 of 507 accumulated sc_probate_net-sourced rows statewide are Colleton's, vs 386
    # Charleston/101 Dorchester/19 York -- a real, reliably-reached, genuinely-empty court per
    # that module's own docstring, NOT a repeat of York's rotation-starvation bug
    # (project_york_sc_probate_starvation_fix_2026-10-29.md): Colleton sits 2nd in COUNTIES,
    # before the Charleston-Marriage/Dorchester entries that York memory's own two timed-out
    # unscoped dry-runs both reached before stopping -- so Colleton IS reached every run, it just
    # never returns a hit; SC_PROBATE_NET_COUNTIES scoping would not change that). Named here:
    # every LIVE producer of this predicate's raw keys (probate_case_present() above), each
    # confirmed wired in main.py's own scraper registry today (checked by slug, not filename --
    # greenville_hard_distress.py's real slug is "counties_sc.greenville_tax_distress", gated
    # behind FORECLOSURE_INCLUDE_GREENVILLE, the same "flag-off hold, not missing code" shape as
    # nc_harris marriage_license elsewhere in this file): sc_probate_net.py (raw.sc_probate_net/
    # top-level case_number), sc_probate_notices.py + publicnoticesc_estates.py (raw.
    # sc_probate_notice.case_number), horry_probate.py/greenville_hard_distress.py (raw.probate.
    # case_number). Deliberately NOT included: enrichment_probate_search.py -- also writes raw.
    # probate.case_number, and names 10 SC counties as real code text (SC_PROBATE_COUNTY_CODES),
    # but is RETIRED 2026-10-09 (confirmed fresh today: zero references in main.py; see the
    # sibling 'probate' column's own Spec comment just above, which already caught and excluded
    # this exact false-credit source for a different column -- reusing it here would reintroduce
    # the identical bug-class this file's own tests guard against,
    # test_built_in_code_drops_retired_probate_search_false_credit). Also NOT included:
    # column_legal_notices.py (writes raw.probate.nc_estate_file_no) -- a much larger, separately-
    # scoped NC-wide newspaper-notice vendor already being actively re-scoped this same session
    # (commit 39655cca, a different column pair) -- deferred to its own dedicated pass rather
    # than bundled in here unverified. Georgetown/Oconee already read built-but-low-yield today
    # purely because each happens to carry exactly 1 incidental hit (ran=True via pos>0, unrelated
    # to this fix); this is what makes a GENUINELY zero-hit probate-covered county read correctly
    # too. Live-measured on today's gap list: Colleton was not the only one -- Barnwell (1,152
    # applicable) and Lancaster (125) carry the identical fill-layer shape (0 hit, "sourced-not-
    # built"), and both are also on sc_probate_net.py's own already-probed "no records" list
    # (its module docstring's 2026-10-02 BREADTH EXTENSION note) -- this one fix resolves all
    # three. The column's separate "verify" layer (probate_heir|heir_roll ledger coverage over
    # the rows that DO have a case number -- Charleston/Dorchester/Sumter/York/etc.) is a
    # different mechanism entirely (not built_in_code()-driven) and is NOT touched by this fix.
    "atty_probate_case": Spec(_F, "row", "probate", applies="deceased", ledger="probate_heir|heir_roll",
                              producers=("scrapers/counties_sc/sc_probate_net.py",
                                         "scrapers/counties_sc/sc_probate_notices.py",
                                         "scrapers/public_notices/publicnoticesc_estates.py",
                                         "scrapers/counties_sc/horry_probate.py",
                                         "scrapers/counties_sc/greenville_hard_distress.py"),
                              doc="an estate file number (probate, sc_probate_notice, sc_probate_net, or a "
                                  "probate_notice/estate_lead row's case_number); applies to dead/estate owners"),
    "atty_tax_verified_confirmed": Spec(_S, "row", "tax", applies="tax_claim", ledger="tax_lien",
                                        doc="hit = a tax_lien verdict 'confirmed'; checked = any decisive tax_lien "
                                            "verdict (confirmed/refuted/stale); applies to rows claiming delinquent tax"),
}
#: The owner's flip scope (2026-09-15, main._FLIP_LISTING_TYPES / _flip_outside_footprint): a flip
#: type is wanted only in the 18 footprint counties (config.in_scope), plus the oceanfront coastal
#: counties' beach-drive flips (owner, 2026-10-06). Outside them the run drops flip rows by design,
#: so the flip feed columns do not apply there: the cell is "not applicable", not a gap.
FLIP_FEED_COLS = ("lt_foreclosure_sale", "lt_sheriff_sale", "lt_auction", "lt_reo", "lt_hoa_sale")
for _c in FLIP_FEED_COLS:
    SPECS[_c] = replace(SPECS[_c], applies="flip_scope",
                        doc=SPECS[_c].doc + "; applies in the owner's flip scope (18 footprint counties + "
                                            "oceanfront beach-drive counties)")
assert set(SPECS) == set(ALL_COLUMNS), set(ALL_COLUMNS) ^ set(SPECS)
assert len(OWNER_COLUMNS) == 73


# ---------------------------------------------------------------------------------------------
# Scorer-consistent hits (audit 2026-10-09, drops_lineage). The 10/1 definitions count a raw key's
# PRESENCE; for these columns the writer also stores negative results, ended states or weak matches,
# and the scorer (distress_score / signal_freshness / the phone gate) counts a hit only when its own
# predicate says so. The second view now asks the scorer's own predicate (one source of truth), so
# a column means what the scorer acts on. owner_columns() keeps the 10/1 rule for comparability.
# Each gate: column -> (raw key that, when present, still means "checked", predicate).
# ---------------------------------------------------------------------------------------------

def _gate_stay(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.distress_score import _stay_block
    return _stay_block(raw, today) is not None              # {'status': 'lapsed'} or an old stay: no


def _gate_code(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.signal_freshness import code_enforcement_open
    ce = raw.get("code_enforcement")
    return ce not in _EMPTY and code_enforcement_open(ce, today)   # TTL, vacancy_adjacent, lists


def _gate_divorce(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.distress_score import _divorce_signal
    return _divorce_signal(raw, today, rec.get("owner_name")) is not None


def _gate_storm(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.distress_score import _storm_signal
    return _storm_signal(raw.get("storm_damage")) is not None      # moderate or worse


def _gate_vacancy(rec: dict, raw: dict, today: date) -> bool:
    v = raw.get("vacancy")                                          # distress_score._vacant_structure
    return isinstance(v, dict) and (v.get("vacant") is True or v.get("boarded_up") is True)


def _gate_title(rec: dict, raw: dict, today: date) -> bool:
    trs = raw.get("title_risk")
    trs = trs if isinstance(trs, list) else [trs]
    return any(isinstance(t, dict) and t.get("surviving_senior_debt_risk") for t in trs)


def _gate_incarceration(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.signal_freshness import incarceration_active
    return incarceration_active(raw.get("incarceration"), raw.get("jail_booking"), today)


def _gate_jail(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.signal_freshness import custody_ended
    jb = raw.get("jail_booking")
    return isinstance(jb, dict) and bool(jb) and not custody_ended(jb, today)


def _gate_bop(rec: dict, raw: dict, today: date) -> bool:
    b = raw.get("bop_federal")
    return isinstance(b, dict) and b.get("in_custody") is True


def _gate_usps(rec: dict, raw: dict, today: date) -> bool:
    u = raw.get("usps_vacancy")
    return isinstance(u, dict) and str(u.get("vacancy_level") or "").lower() in ("high", "moderate")


def _gate_lien_priority(rec: dict, raw: dict, today: date) -> bool:
    lp = raw.get("lien_priority")
    return isinstance(lp, dict) and any(lp.get(k) for k in ("senior_liens", "junior_liens",
                                                            "super_priority_warnings"))


def _gate_phone(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.enrichment_sc_phone import is_owner_phone_usable
    op = raw.get("owner_phone")
    return isinstance(op, dict) and bool(op.get("phone")) and is_owner_phone_usable(op)


def _gate_email(rec: dict, raw: dict, today: date) -> bool:
    # not a scorer predicate: the outreach one. best_email can be an attorney's or agent's, and the
    # LiensNC owner e-mail has no best_email (enrichment_email_extract.owner_email_of)
    from foreclosure_scraper.enrichment_email_extract import owner_email_of
    return bool(owner_email_of(raw))


def _gate_probate(rec: dict, raw: dict, today: date) -> bool:
    from foreclosure_scraper.signal_freshness import has_real_probate
    return has_real_probate(raw.get("probate"))


def _is_liensnc_row(rec: dict) -> bool:
    return "liensnc" in [p for p in str(rec.get("source") or "").split(".") if p]   # ds._is_liensnc


def _gate_lt_tax_lien(rec: dict, raw: dict, today: date) -> bool:
    # 46,989 LiensNC lien-agent filings are typed tax_lien; the scorer treats them as context only
    return rec.get("listing_type") == "tax_lien" and not _is_liensnc_row(rec)


SCORER_GATES: dict[str, tuple[str, Any]] = {
    "bankruptcy_stay": ("bankruptcy_stay", _gate_stay),
    "code_enforcement": ("code_enforcement", _gate_code),
    "divorce": ("divorce", _gate_divorce),
    "storm_damage": ("storm_damage", _gate_storm),
    "vacancy": ("vacancy", _gate_vacancy),
    "title_risk": ("title_risk", _gate_title),
    "incarceration": ("incarceration", _gate_incarceration),
    "jail_booking": ("jail_booking", _gate_jail),
    "bop_federal": ("bop_federal", _gate_bop),
    "usps_vacancy": ("usps_vacancy", _gate_usps),
    "lien_priority": ("lien_priority", _gate_lien_priority),
    "phone": ("owner_phone", _gate_phone),
    "email": ("owner_email", _gate_email),
    "probate": ("probate", _gate_probate),
    "lt_tax_lien": ("", _gate_lt_tax_lien),
}


def scorer_consistent_hits(rec: dict, owner: set[str], today: Optional[date] = None) -> set[str]:
    """`owner` (the 10/1 hits) with every SCORER_GATES column set to the scorer's own verdict:
    removed where the scorer would not count it, added where the 10/1 rule could not see it (a
    list-shaped code_enforcement block). Pure, given `today`."""
    raw = rec.get("raw") or {}
    if not isinstance(raw, dict):
        raw = {}
    today = today or date.today()
    out = set(owner)
    for col, (_key, gate) in SCORER_GATES.items():
        try:
            hit = bool(gate(rec, raw, today))
        except Exception:  # noqa: BLE001 - an odd block is not a hit
            hit = False
        if hit:
            out.add(col)
        else:
            out.discard(col)
    return out


def positive_columns(rec: dict, owner: set[str], verdicts: dict[str, Optional[str]],
                     today: Optional[date] = None) -> set[str]:
    """The second view's hits: the 10/1 hits with marriage_license's no-match wrapper removed and
    the SCORER_GATES columns set to the scorer's own verdict, plus the attorney columns. Pure."""
    raw = rec.get("raw") or {}
    pos = scorer_consistent_hits(rec, owner, today)
    ml = raw.get("marriage_license")
    if "marriage_license" in pos and not (isinstance(ml, dict) and (ml.get("spouse_name") or ml.get("license_date"))
                                          and ml.get("status") != "no_match"):
        pos.discard("marriage_license")
    if legal_description_present(rec):
        pos.add("atty_legal_description")
    if deed_ref_present(raw):
        pos.add("atty_deed_ref")
    if taxpayer_of_record_present(rec):
        pos.add("atty_taxpayer_of_record")
    if heir_candidates_present(raw):
        pos.add("atty_heir_candidates")
    if obituary_matched(raw):
        pos.add("atty_obituary_match")
    if rod_checked(raw):
        pos.add("atty_rod_lien_checked")
    if deed_chain_fetched(raw):
        pos.add("atty_deed_chain_fetched")
    if probate_case_present(rec):
        pos.add("atty_probate_case")
    if verdicts.get("tax_lien") == "confirmed":
        pos.add("atty_tax_verified_confirmed")
    return pos


def checked_columns(rec: dict, pos: set[str], verdicts: dict[str, Optional[str]]) -> set[str]:
    """Columns whose check observably ran for this row: a hit, a negative-result wrapper, or
    (derived columns) the inputs being present. County/state/feed-scope columns only show a
    hit here; the county roll-up decides the rest. Pure."""
    raw = rec.get("raw") or {}
    out = set(pos)
    # a scorer-gated column whose block is on the row was checked, hit or not (scorer_consistent_hits)
    out |= {c for c, (k, _g) in SCORER_GATES.items() if k and raw.get(k) not in _EMPTY}
    tax = tax_status_known(raw)
    if tax:
        # multi_year_delinquent_tax, two_year_delinquent and tax_aging_surfaced all split out
        # of this broad "any tax-ish key landed" predicate (audit 2026-10-16): it marked each
        # checked from unrelated keys on rows their own real producers never touched. For
        # multi_year_delinquent_tax, live-measured 150,198 false-"checked" rows against its
        # 3-county-only producer (Buncombe/Oconee/Pickens). For two_year_delinquent, its 3
        # real producers (albemarle_observer_tax_lists.py, nc_its_public_tax.py,
        # sc_catalis_delinquent_roll.py) all write raw["two_year_delinquent"] directly, and
        # live-measured 122,976 false-"checked" rows carried no such key at all (broad
        # 161,620 vs narrow 38,644). tax_aging_surfaced IS a genuinely board-wide, growing
        # producer (enrichment_tax_aging.py, wired every run, no county restriction) -- but
        # the broad predicate still overcounts it by 37,566 rows (161,620 broad vs 124,054
        # narrow) against keys that have nothing to do with tax_aging_surfaced's own
        # precondition (raw.tax_owed.year / raw.nc_ptscloud_delinquent_tax.tax_year). Each
        # column's own raw key is the only honest signal.
        #
        # bankruptcy_tax_combo never got the same 2026-10-16 fix (self-audit, 2026-12-16): its
        # real precondition is raw.bankruptcy (a dict with date_filed) AND raw.tax_owed with a
        # positive balance -- enrichment_bankruptcy_tax_combo.py's own enrich_bankruptcy_tax_combo()
        # checks exactly that, nothing else. tax_status_known() only requires ANY property-tax
        # key (does not require tax_owed specifically, and never requires bankruptcy at all), so
        # it fires on every row with, say, a multi_year_delinquent_tax hit and no bankruptcy
        # match whatsoever. Live-measured on the real board (913,536 rows): the broad gate reads
        # 271,378 rows "checked" against only 98 rows where raw.bankruptcy_tax_combo is actually
        # present (every one of those 98 is already inside the 271,378, so the key's own presence
        # loses nothing) -- a ~2,768x overcount, same failure mode and same fix shape as the
        # three columns above.
        out.add("repeat_tax_loss")
    if raw.get("bankruptcy_tax_combo") not in _EMPTY:
        out.add("bankruptcy_tax_combo")
    # Gaston's own producer (enrichment_gaston_multiyear_tax.py) deliberately does NOT write
    # raw["multi_year_delinquent_tax"] on a negative screen (avoids a null placeholder on
    # ~85-90% of rows); it stamps raw["_gaston_mydt_checked"] instead. Without this, the
    # 2026-10-16 "each column's own raw key is the only honest signal" fix (above) silently
    # undercounts every genuinely-screened-but-negative Gaston row as still open. Pasquotank
    # NC's own producer (enrichment_pasquotank_delinquent_tax.py, wired 2026-11-10, first
    # actually RUN 2026-11-16 -- see scripts/backfill_pasquotank_delinquent_tax.py) does the
    # identical thing for the identical reason: MIN_YEARS=2 and the county has only ever
    # published one year's advertisement, so a real screen on a no-match/ambiguous-owner row
    # never earns the literal key -- it stamps raw["_pasquotank_tax_checked"] instead.
    # New Hanover's own producer (nc_county_csv_delinquent_tax.py, fixed 2026-11-17 in the
    # same gap_matrix "no source known" tax-cluster survey) does the identical thing for the
    # identical reason: it aggregates real per-parcel bill-year sets every run, but a parcel
    # that genuinely carries only one unpaid year is a real screen, not an unchecked row --
    # it stamps raw["_nc_csv_tax_mydt_checked"] instead. Hoke/Lee/Davidson/Randolph's shared
    # producer (nc_tax_lien_ads.py, same 2026-11-17 survey) does the identical thing for a
    # DIFFERENT reason: each county's annual 105-369 ad is a single-levy-year publication by
    # nature (no multi-year history is even possible to read from it), so every row it emits
    # stamps raw["_nc_tax_lien_ads_mydt_checked"] instead. Craven's own producer
    # (craven_tax_table.py, round 18, 2026-11-17) does the identical thing for the same reason
    # as New Hanover: a parcel with exactly one matured delinquent year is a real screen, not an
    # unchecked row -- it stamps raw["_craven_tax_mydt_checked"] instead.
    if (raw.get("multi_year_delinquent_tax") not in _EMPTY
            or raw.get("_gaston_mydt_checked") or raw.get("_pasquotank_tax_checked")
            or raw.get("_nc_csv_tax_mydt_checked") or raw.get("_nc_tax_lien_ads_mydt_checked")
            or raw.get("_craven_tax_mydt_checked")):
        out.add("multi_year_delinquent_tax")
    if raw.get("two_year_delinquent") not in _EMPTY:
        out.add("two_year_delinquent")
    ta = raw.get("tax_aging_surfaced")
    # "default" is the dead one-shot-script stamp (scripts/surface_tax_aging.py /
    # fill_all_gaps.py's old "TAX AGING" section); the current enrich_tax_aging() producer
    # only ever writes source="nc_ptscloud" or "tax_owed" -- a row still carrying "default"
    # was never touched by the current producer and must not count as checked.
    if isinstance(ta, dict) and ta and ta.get("source") != "default":
        out.add("tax_aging_surfaced")
    # assessed_value (2026-12-22): the GIS attributes lane found this parcel in the county's layer
    # (raw.gis_attrs.matched) and the county's record carries no value. That is the source's answer
    # for this parcel, a checked negative. A query that found NO parcel is not credited: it can be a
    # parcel-id format miss rather than an answer.
    ga = raw.get("gis_attrs")
    if isinstance(ga, dict) and ga.get("matched") is True:
        out.add("assessed_value")
    # gis_fill.py screened this parcel in its county layer and the record is blank for the field: a dated
    # per-row 'screened, none found' verdict for the four fill columns it covers (roll_up counts it)
    from foreclosure_scraper import gis_fill as _gf
    out |= _gf.verdict_columns(raw)
    if isinstance(raw.get("divorce"), dict):
        out.add("divorce")
    if isinstance(raw.get("vacancy"), dict):
        out.add("vacancy")
    if raw.get("code_enforcement") is not None and raw.get("code_enforcement") != {}:
        out.add("code_enforcement")
    if isinstance(raw.get("deed_chain"), dict):
        out |= {"deed_chain_break", "deed_chain_distress_transfer"}
    if isinstance(raw.get("resolved_from_name"), dict):
        out.add("divorce_no_subsequent_deed")
    ml = raw.get("marriage_license")
    if isinstance(ml, dict) and (ml.get("checked_at") or ml.get("license_date") or ml.get("spouse_name")):
        out.add("marriage_license")          # an undated no-match (retired module) is not a check
    if raw.get("incarceration") or raw.get("incarceration_check"):
        out.add("incarceration")
    if raw.get("bop_federal") or raw.get("bop_check"):
        out.add("bop_federal")
    if raw.get("bankruptcy_stay"):
        out.add("bankruptcy_stay")
    if rec.get("owner_name"):
        out |= {"owner_cluster"} | {c for c, _ in NAME_TOKENS}
    if rec.get("land_use") or raw.get("vacant_lot"):
        out.add("vacant_lot")
    if rod_pull(raw) or raw.get("liens"):
        out.add("liens")
    sweep = raw.get("rod_lien_sweep")
    if isinstance(sweep, dict) and sweep.get("status") and sweep.get("checked_at"):
        out.add("liens")          # 'screened, none found' is a check; the stamp carries its window
    lss = raw.get("lien_stack_screened")
    if isinstance(lss, dict) and lss.get("checked_at"):
        # scripts/backfill_lien_stack_boardwide.py (2026-12-21): the SCDOR state-tax-lien join
        # (enrichment_lien_stack.py), a DIFFERENT mechanism from rod_lien_sweep's register-of-
        # deeds sweep above -- its own stamp, 'screened, none found' is a check here too.
        #
        # 2026-12-22 correction (owner caught this before trusting the credit count):
        # enrich_lien_stack()'s lien_index is built ONLY from raw['sc_state_tax_lien'] rows --
        # SCDOR, South Carolina only -- and its own matching loop skips any subject whose owner
        # name resolves to under 3 tokens or reads as a business (mirrors the index's own 3-token
        # minimum). A row outside SC, or one with no usable owner name, was never eligible to be
        # checked against that index in the first place, so a stamp on it is not a real "screened,
        # none found" -- crediting it would inflate 'liens' coverage with a check that never
        # applied. The backfill script itself still stamps every row it considers (simpler, and
        # the raw stamp is a true "this row went through the pass" record); this is deliberately
        # the ONLY place that gates on eligibility, so a re-scoped backfill later doesn't also
        # need a matching gap_matrix change.
        if (rec.get("state") or "").strip().upper() == "SC":
            from foreclosure_scraper.enrichment_lien_stack import _is_business, _name_tokens
            gis = raw.get("gis") or {}
            toks: frozenset = frozenset()
            for cand in (gis.get("owner"), rec.get("defendant")):
                toks = _name_tokens(cand)
                if toks:
                    break
            if len(toks) >= 3 and not _is_business(toks):
                out.add("liens")
    # lien_priority and child_support are DERIVED signals a step further downstream than their
    # own applies= gate (has_rod / court_case): rod/enrich.py only ever computes lien_priority
    # when its OWN narrow vendor coverage (cchs/aumentum/cott/kofile counties, a subset of every
    # has_rod-gated row) finds at least one document; enrichment_case_detail._apply_court_detail /
    # enrichment_nc_case_status_tyler._promote_court_detail only ever compute child_support after
    # the real court-detail PAGE was fetched, a step further than merely having a court case.
    # Found 2026-12-16 self-auditing gap_matrix: both columns used to reuse their own bare
    # applies= predicate as their "checked" signal too (has_rod for lien_priority, court_case for
    # child_support), which makes chk == app on every row by construction -- the column can never
    # show a gap no matter how little of the real downstream work has happened. Live-confirmed on
    # the board: both columns read 100% "resolved" in gap_matrix while raw.lien_priority /
    # raw.child_support were literally never set anywhere (0 of 31,268 / 0 of 30,405 applicable
    # rows). The correct "checked" evidence is the derived key's own presence, or (child_support
    # only) a reliable upstream trace the detail fetch ran regardless of what it found:
    # raw["nc_case_status"] (NC Tyler path, set unconditionally once a case is captured, before
    # _promote_court_detail even runs) or raw["court_record_url"] (both paths, set only when the
    # case-detail page was actually fetched and parsed as a real case, not merely requested).
    # rod/enrich.py has no equivalent "searched, found zero docs" stamp for lien_priority -- a row
    # it searched-and-found-nothing on is indistinguishable from one it never reached at all, so
    # this undercounts "checked" there exactly the same documented way this file's own "What this
    # does not measure" section already flags for every other roster-scope signal with no per-row
    # negative record; it does not falsely report a gap as resolved, which is the one failure mode
    # that matters here.
    if _present(raw.get("lien_priority")):
        out.add("lien_priority")
    if raw.get("nc_case_status") or raw.get("court_record_url"):
        out.add("child_support")
    if raw.get("liensnc"):
        out.add("liensnc_posthumous_filing")
    if raw.get("sos_agent") or raw.get("sos_dissolution") or raw.get("sos_screen"):
        out.add("sos_dissolution")
    if raw.get("jail_booking_screen"):
        out.add("jail_booking")   # a healthy roster that matched nobody is still a check
    if raw.get("rollback_exposure_checked"):
        out.add("rollback_exposure")   # a Harnett owner-search that found no deferral is still a check
    if rec.get("plaintiff"):
        out.add("title_risk")
    if rec.get("owner_name") and rec.get("defendant"):
        out.add("owner_mismatch")
    if rec.get("description"):
        out.add("notice_service_defect")
    if verdicts.get("tax_lien") in ("confirmed", "refuted", "stale"):
        out.add("atty_tax_verified_confirmed")
    else:
        out.discard("atty_tax_verified_confirmed")
    # email/phone (audit 2026-10-19): SCORER_GATES' own "any non-empty owner_email/owner_phone
    # dict" credit above (line ~1141) counts a row as checked even when that dict is nothing but
    # frozen scan exhaust from a module RETIRED 2026-10-09 (enrichment_email_extract.py,
    # enrichment_surface_contacts.py, enrichment_sc_voter_xref.py, enrichment_ocr.py -- see
    # deploy/oracle/run_profile.json's unwired_allowlist) that will never run again. A row whose
    # ONLY touch is dead-scanner exhaust was never really checked by a live producer; only a
    # genuine fill (already in pos) or a dict from a still-live source counts. Same anti-pattern
    # class, same fix shape, as the "undated no-match (retired module) is not a check" guard
    # already applied to marriage_license just above.
    _LIVE_EMAIL_SOURCES = {"liensnc_filing"}
    _LIVE_PHONE_SOURCES = {"ncsbe_voter", "buncombe_accela", "lincoln_taxpayer", "liensnc_filing"}
    if "email" not in pos and "email" in out:
        oe = raw.get("owner_email")
        if not (isinstance(oe, dict) and oe.get("source") in _LIVE_EMAIL_SOURCES):
            out.discard("email")
    if "phone" not in pos and "phone" in out:
        op = raw.get("owner_phone")
        if not (isinstance(op, dict) and op.get("source") in _LIVE_PHONE_SOURCES):
            out.discard("phone")
    return out


def applicable_columns(rec: dict, rules: set[str]) -> set[str]:
    st = (rec.get("state") or "").strip().upper()
    return {c for c, s in SPECS.items() if s.applies in rules and st in s.states}


# =============================================================================================
# Verification verdicts (ledgers + raw.verification), read only
# =============================================================================================

LEDGER_DIR = REPO / "docs" / "handoff" / "verification"
DECISIVE = ("confirmed", "refuted", "stale")


def load_ledger_index(directory: Path = LEDGER_DIR) -> tuple[dict[str, dict[str, Optional[str]]], dict]:
    """{signal: {property key: latest verdict}} from every ledger, either layout (the single
    <signal>.json or the <signal>/ shard directory, both merged while a ledger is in transition:
    verification.ledger LAYOUTS), and per-signal summary counts by (state, county, verdict). A
    case-scoped key '<case>@<key>' indexes by its property part. One ledger in memory at a time."""
    from foreclosure_scraper.verification import ledger as VL

    idx: dict[str, dict[str, Optional[str]]] = {}
    by_county: dict = {}
    for name in VL.signals_on_disk(directory):
        led = VL.Ledger.load(name, directory, strict=False)
        for what, why in {**led.problems, **led.warnings}.items():
            print(f"  ledger {what}: {why} ({'skipped' if what in led.problems else 'read'})",
                  file=sys.stderr)
        if not led.rows:
            continue
        sig = led.signal or name
        m = idx.setdefault(sig, {})
        bc = by_county.setdefault(sig, Counter())
        for k, e in led.rows.items():
            if not isinstance(e, dict):
                continue
            verdict = (e.get("latest") or {}).get("verdict")
            row = e.get("row") or {}
            bc[f"{(row.get('state') or '').upper()}|{canonical_county(row.get('county')) or UNKNOWN}|{verdict}"] += 1
            for key in [k] + list(e.get("keys") or []):
                pp = str(key).split("@", 1)[1] if "@" in str(key) else str(key)
                if pp.startswith("row:"):
                    continue
                prev = m.get(pp)
                if prev in DECISIVE and verdict not in DECISIVE:
                    continue
                m[pp] = verdict
    return idx, {s: dict(c) for s, c in by_county.items()}


def row_verdicts(rec: dict, idx: dict[str, dict[str, Optional[str]]], keys: Iterable[str]) -> dict[str, Optional[str]]:
    """{signal: verdict} for the row: raw.verification records first (what the VM attached),
    then the ledgers by any of the row's property keys."""
    out: dict[str, Optional[str]] = {}
    raw = rec.get("raw") or {}
    ver = raw.get("verification")
    if isinstance(ver, list):
        for v in ver:
            if isinstance(v, dict) and v.get("signal"):
                out[v["signal"]] = v.get("verdict")
    keys = list(keys)
    for sig, m in idx.items():
        if sig in out and out[sig] in DECISIVE:
            continue
        for k in keys:
            if k in m:
                v = m[k]
                if sig not in out or (v in DECISIVE and out.get(sig) not in DECISIVE):
                    out[sig] = v
                break
    return out


# =============================================================================================
# County records matrix: source status per (family, county)
# =============================================================================================

ACCESS_WALL = {"captcha": "CAPTCHA", "blocked": "bot check (Cloudflare/WAF)", "login": "login",
               "payment": "paywall"}
ACCESS_FREE = {"open", "disclaimer_click"}


def load_matrix(path: Path) -> dict[tuple[str, str], dict]:
    try:
        m = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    return {((c.get("state") or "").upper(), canonical_county(c.get("county"))): c for c in m.get("counties") or []}


def _host(url: Any) -> str:
    m = re.match(r"https?://([^/]+)", str(url or ""))
    return m.group(1) if m else ""


def _access_status(block: dict, free_flag: str) -> tuple[str, str]:
    acc = str(block.get("access") or "").lower()
    if acc in ACCESS_WALL:
        return "walled", ACCESS_WALL[acc]
    if str(block.get("terms_forbid_automation") or "") == "yes":
        return "walled", "terms forbid automation"
    if acc in ACCESS_FREE or str(block.get(free_flag) or "") == "yes":
        return "free", ""
    if acc == "unreachable":
        return "unknown", "site unreachable on 2026-10-07"
    return "unknown", ""


def source_status(spec: Spec, state: str, crec: Optional[dict], col: str = "") -> tuple[str, str, str]:
    """(status, wall, where): status free | walled | unknown. `where` names the source.
    `col` lets a county's register block carry a per-column verdict (rod.column_access[col]:
    a wall kind from ACCESS_WALL, or 'none' = no free source), for the columns whose source is a
    different system of the same office (marriage licenses: the vital-records login, the probate
    court) than the name index the rest of the block describes."""
    sw = dict(spec.statewide).get(state)
    if sw and spec.statewide_except and crec and \
            (state, canonical_county(crec.get("county"))) in set(spec.statewide_except):
        sw = None
    if sw:
        return "free", "", f"statewide: {sw}"
    wall = dict(spec.walls).get(state)
    if wall and spec.walls_except and crec and \
            (state, canonical_county(crec.get("county"))) in set(spec.walls_except):
        wall = None
    if wall:
        return "walled", wall, f"statewide: {wall}"
    known = dict(spec.sources).get(state)
    if known:
        return "free", "", f"statewide (not read yet): {known}"
    fam = spec.family
    if not crec:
        return "unknown", "", "county missing from the county records matrix" if fam in (
            "rod", "probate", "tax", "assessor", "gis", "gis_legal", "gis_deed") else ""
    rod, pro, tax, gis = (crec.get(k) or {} for k in ("rod", "probate", "tax", "gis"))
    if fam == "rod":
        ca = str((rod.get("column_access") or {}).get(col) or "").lower() if col else ""
        if ca in ACCESS_WALL:
            return "walled", ACCESS_WALL[ca], f"register: {_host(rod.get('url'))} ({col}: {ca})"
        if ca == "none":
            return "unknown", "", f"register: {_host(rod.get('url'))} ({col}: no free source)"
        # 2026-12-02 (walled/declined audit follow-up, NC/Brunswick liens +
        # divorce_no_subsequent_deed, ~9,364 rows): column_access previously could only TIGHTEN
        # a column's verdict past the blanket rod.access (an ACCESS_WALL key, or "none" ->
        # unknown) -- there was no way to LOOSEN one column's verdict below a walled blanket
        # access, because this branch fell straight through to _access_status(rod, ...) for any
        # other ca value, including an ACCESS_FREE one, making it a silent no-op. That mattered
        # here: Brunswick's blanket rod.access is "captcha" (true for a human arriving fresh --
        # a real math CAPTCHA gate exists, confirmed live 2026-10-07), which correctly keeps
        # quiet_title.county_records's OWN separate ACCESS_WORDS reading of this SAME field
        # (its "where a person goes" sheet) saying so -- that fact hasn't changed and this fix
        # does not touch it. But nc_rod_captcha.py's own module docstring (CORRECTION
        # 2026-10-14/2026-10-14 (cont. x2)/2026-11-29) documents, with live end-to-end evidence
        # re-verified against the real code this pass (fetch()'s gate=="math" branch, unconditional
        # for county=="brunswick", no feature flag), that THIS codebase's own math_captcha.py
        # OCRs the image-rendered question via Gemini vision and clears the gate, then
        # _fetch_brunswick walks the real "Combined Real Property / MAPS" search -- i.e. the
        # register's free name-index search (rod.free_name_search is already "yes") genuinely IS
        # script-reachable today for THIS project's own automation, even though a person without
        # this code still sees a real CAPTCHA. Extending column_access to also recognize an
        # ACCESS_FREE value (open/disclaimer_click) lets a specific column's verdict be loosened
        # below the blanket one for exactly this "we proved our own CAPTCHA-solver clears this
        # one" shape, without relabeling the shared rod.access field (which would also silently
        # change Brunswick's OTHER rod-family columns -- marriage_license, lien_priority -- never
        # independently re-verified this pass, and would weaken the human-facing sheet above).
        # Zero retroactive effect on any other county/column: live-checked 2026-12-02, no
        # existing column_access value anywhere in county_records_matrix.json is "open" or
        # "disclaimer_click" today (the real values in use are "blocked"/"index"/"login"/"none"),
        # so this branch was unreachable before this pass and only ever fires where this fix's
        # own new column_access entries put it.
        if ca in ACCESS_FREE:
            return "free", "", f"register: {_host(rod.get('url'))} ({col}: {ca})"
        st, w = _access_status(rod, "free_name_search")
        return st, w, f"register: {rod.get('platform') or ''} {_host(rod.get('url'))}".strip()
    if fam == "probate":
        st, w = _access_status(pro, "free_search")
        return st, w, f"probate: {_host(pro.get('url'))}"
    if fam in ("tax", "assessor"):
        st, w = _access_status(tax, "free_by_parcel")
        return st, w, f"tax/property card: {_host(tax.get('url'))}"
    if fam == "gis":
        if gis.get("url") or str(gis.get("owner_field")) == "yes":
            return "free", "", f"county GIS: {_host(gis.get('url'))}"
        return "unknown", "", ""
    if fam == "gis_legal":
        if str(gis.get("legal_description_field")) == "yes":
            return "free", "", f"county GIS legal field: {_host(gis.get('url'))}"
        if str(rod.get("legal_description_in_index")) == "yes":
            st, w = _access_status(rod, "free_name_search")
            return st, w, f"register index: {_host(rod.get('url'))}"
        if str(gis.get("legal_description_field")) == "no" and str(rod.get("legal_description_in_index")) == "no":
            return "walled", "only on the deed image", f"register: {_host(rod.get('url'))}"
        return "unknown", "", ""
    if fam == "sales":
        # the VERIFYING source of a sold comp is a recorded sale price keyed to an address. Read
        # 2026-10-09: NC OneMap carries a sale date but no price; the only county layers with a
        # price are Buncombe (verified: verifiers/comps_buncombe), Anderson (SALOCA is a legal
        # description, no address key) and Cleveland (no address; a two-hop join nobody validated)
        return "unknown", "", "no free per-sale price record outside Buncombe"
    if fam == "gis_deed":
        if str(gis.get("deed_book_page_field")) == "yes":
            return "free", "", f"county GIS deed book/page: {_host(gis.get('url'))}"
        st, w = _access_status(rod, "free_name_search")
        return st, w, f"register index: {_host(rod.get('url'))}"
    return "unknown", "", ""


# =============================================================================================
# "Built in code": which counties each producer file names
# =============================================================================================

def _county_patterns() -> list[tuple[str, str, re.Pattern]]:
    out = []
    for st, names in STATE_COUNTIES.items():
        for n in names:
            slug = r"[ _-]?".join(re.escape(w) for w in n.lower().split())
            out.append((st, n, re.compile(r"(?i)(?:['\"/_]" + slug + r"(?:['\"_.]|\s+county)|\b" + slug
                                          + r"\s+county\b)")))
    return out


def _blank_span(buf: list[str], src_lines: list[str], start: tuple[int, int], end: tuple[int, int]) -> None:
    """Overwrite buf's characters spanning tokenize (row, col) start/end with spaces, leaving
    line/col positions (and thus every other token's position) untouched."""
    row0, col0 = start
    row1, col1 = end
    off0 = sum(len(ln) for ln in src_lines[: row0 - 1]) + col0
    off1 = sum(len(ln) for ln in src_lines[: row1 - 1]) + col1
    for i in range(off0, off1):
        if buf[i] != "\n":
            buf[i] = " "


def _strip_comments_and_docstrings(src: str) -> str:
    """Blank out COMMENT tokens and bare/docstring STRING statements (a STRING token that is a
    whole statement on its own -- a module/class/function docstring, or any other orphaned
    string-literal statement), keeping every other character -- including string literals that
    are actually part of a data structure (a tuple/set/dict entry, a default argument, an f-string
    concatenation) -- exactly where it was, so line/column offsets for every remaining token are
    unchanged. A county name that only ever appears in a comment or a docstring example is never
    real producer coverage: 2026-10-19 audit found 47 (county, column) credits -- including 4
    reported false positives (Lee NC/SC via a name-parsing docstring example in jail_bookings.py,
    plus a previously-known Gaston/condemned rejection-comment false positive) -- that vanish under
    this filter and ZERO new matches appear, confirming it only ever removes spurious credit."""
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(src).readline))
    except (tokenize.TokenizeError, SyntaxError, IndentationError):
        return src  # a file that doesn't even tokenize: fall back to the raw, unstripped text
    buf = list(src)
    lines = src.splitlines(keepends=True)
    prev_significant = tokenize.NEWLINE  # file start counts as "after a statement boundary"
    for tok in toks:
        toktype, _tokstr, start, end, _line = tok
        if toktype == tokenize.COMMENT:
            _blank_span(buf, lines, start, end)
        elif toktype == tokenize.STRING and prev_significant in (
            tokenize.NEWLINE, tokenize.NL, tokenize.INDENT, tokenize.ENCODING,
        ):
            # a STRING immediately after a statement boundary with nothing else on the logical
            # line is a bare string statement (the universal docstring shape) -- not a tuple/set/
            # dict element or a function argument, which would instead follow '(' / ',' / '=' / '['
            _blank_span(buf, lines, start, end)
        if toktype not in (tokenize.COMMENT, tokenize.NL, tokenize.INDENT, tokenize.DEDENT):
            prev_significant = toktype
    return "".join(buf)


def counties_named_in(paths: Iterable[Path], pats=None) -> set[tuple[str, str]]:
    """(state, county) pairs a set of source files name (quoted, in a slug/filename, or as
    'X County'). A county name shared by both states (Union, Cherokee, Lee, Beaufort) counts for
    both: a grep cannot tell them apart. Comments and docstrings are stripped first (see
    `_strip_comments_and_docstrings`) so an illustrative example or an unrelated aside doesn't
    manufacture false coverage credit -- this does NOT catch every false positive (a real county
    name belonging to a same-named city/town/person inside actual code, e.g. a town list, still
    matches; that needs per-file semantic knowledge this grep doesn't have and isn't attempted
    here), only ones whose only textual evidence was a comment or docstring."""
    pats = pats or _county_patterns()
    found: set[tuple[str, str]] = set()
    for p in paths:
        try:
            rel = str(p.relative_to(PKG)) if p.is_relative_to(PKG) else p.name
            raw = p.read_text(errors="ignore")
            text = "/" + rel.lower() + "\n" + _strip_comments_and_docstrings(raw)
        except OSError:
            continue
        for st, n, rx in pats:
            if rx.search(text):
                found.add((st, n))
    return found


def listing_type_producers(lt: str) -> list[Path]:
    rx = re.compile(r"ListingType\." + lt.upper() + r"\b|listing_type\s*=\s*['\"]" + lt + r"['\"]")
    out = []
    for p in (PKG / "scrapers").rglob("*.py"):
        try:
            if rx.search(p.read_text(errors="ignore")):
                out.append(p)
        except OSError:
            continue
    return out


#: scrapers/counties_generic/arcgis_distress_layers.py is a single multi-county, multi-PROCESS
#: module (tax/storm_damage/flood_zone/demolition_permit/buyout_applicant/poor_condition/
#: code_enforcement all share its one LAYERS registry) that is listed as a producer for both
#: "condemned" and "code_enforcement". A plain county-name text match (counties_named_in) cannot
#: tell which process a county's own Layer entry belongs to, so it credits a county for either
#: column whenever its name appears ANYWHERE in the file -- even on an entry tagged a wholly
#: different process. Live audit 2026-10-19 (the Richland/condemned investigation's follow-up):
#: Transylvania and Buncombe are named only on storm_damage/tax/buyout_applicant entries (zero
#: process="code_enforcement" or condemned=True entries anywhere for either), yet both were
#: credited "built" for BOTH condemned and code_enforcement; Lincoln/Guilford/Durham each have a
#: real process="code_enforcement" entry but, same as Richland, ZERO condemned=True entry, yet
#: were also credited "built" for condemned. This is the mislabel in the OPPOSITE direction from
#: Richland's own (which was a correct "built-but-low-yield" credit, just a confusing next_action):
#: here the county cell reads "built-but-low-yield: code covers this county... run it and stamp
#: screened, none found" when no producer for that specific signal shape exists in this file (or
#: anywhere else) at all, hiding what should be a "no source known" gap. The module's own LAYERS
#: registry carries the exact (state, county, process, condemned) ground truth the Layer
#: dataclass's own fields already discriminate (see its condemned/process field comments) --
#: read it directly for just these two columns instead of trusting the blanket file-level name
#: match this file's many unrelated processes would otherwise manufacture.
_ARCGIS_DISTRESS_LAYERS_REL = "scrapers/counties_generic/arcgis_distress_layers.py"


def _arcgis_distress_layers_credit() -> dict[str, set[tuple[str, str]]]:
    """{'condemned': {...}, 'code_enforcement': {...}, 'vacant': {...}, 'vacancy': {...}} read
    from arcgis_distress_layers.py's own LAYERS registry: only an entry's own condemned=True /
    process=='code_enforcement' / vacancy=True counts, never mere co-location in the file.
    'vacant' added 2026-11-11 (same bug, same fix, for the same file's new Layer.vacancy
    opt-in -- see Layer.vacancy's own docstring in that module): columbia_code_vacant_boarded
    (Richland SC) and rockhill_code_demolition (York SC) are the only two entries that set it,
    out of ~26 layers spanning a dozen+ counties for unrelated processes in this one file.
    'vacancy' added 2026-11-16, same Layer.vacancy flag as 'vacant' (one raw["gis"]["vacant"]
    AND raw["vacancy"] write per entry, per that field's own docstring) -- the SAME two entries,
    just never read for this sibling column before. Empty dict if the module can't be imported."""
    try:
        from foreclosure_scraper.scrapers.counties_generic import arcgis_distress_layers as _adl
    except Exception:  # noqa: BLE001 - a missing/broken module leaves the blanket grep in place
        return {}
    _vacancy_flagged = {(lay.state, lay.county) for lay in _adl.LAYERS if lay.vacancy}
    return {
        "condemned": {(lay.state, lay.county) for lay in _adl.LAYERS if lay.condemned},
        "code_enforcement": {(lay.state, lay.county) for lay in _adl.LAYERS if lay.process == "code_enforcement"},
        "vacant": _vacancy_flagged,
        "vacancy": _vacancy_flagged,
    }


#: Same bug class, found in the 'vacant' column's own producers tuple (2026-10-19 vacant-sweep
#: follow-up to the condemned/code_enforcement fix above). enrichment_arcgis.py is a producer of
#: 'vacant', but its blanket counties_named_in() text match is driven entirely by its NC_GIS/
#: SC_GIS registries -- the per-county parcel/address/owner/deed-lookup config it uses for a dozen
#: UNRELATED columns -- not by anything to do with the vacant-structure cohort flag. Live-measured:
#: the file's name-match alone credits 69 counties "built" for vacant; the REAL vacant cohort flag
#: (VacantImpro -> out['vacant'] in _cohort_flags()) is only ever populated for a county whose
#: out_fields actually requests that source column, gated by the module's own
#: `_COHORT_FLAG_COUNTIES` frozenset -- today just Gaston. spartanburg_vacant.py, the other
#: producer, is a genuinely single-county scraper (its Listing() literal hardcodes state="SC",
#: county="Spartanburg"), so its own text match already happens to be correct -- it's folded into
#: this helper too so both files' credit to this one column comes from a real constant, matching
#: _arcgis_distress_layers_credit()'s own pattern, never a grep. nc_lincoln_bulk.py, the third
#: producer, is untouched (a real single-county NC/Lincoln bulk scraper, not part of this bug).
_VACANT_COHORT_REL = frozenset({"enrichment_arcgis.py", "scrapers/counties_sc/spartanburg_vacant.py"})


def _vacant_cohort_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for the 'vacant' column from enrichment_arcgis.py and
    spartanburg_vacant.py (see _VACANT_COHORT_REL's own docstring). Always includes Spartanburg
    (spartanburg_vacant.py's hardcoded single-county literal); adds whichever of
    enrichment_arcgis.py's `_COHORT_FLAG_COUNTIES` can be resolved to a state via its own
    NC_GIS/SC_GIS registries, or nothing more if that module can't be imported."""
    out: set[tuple[str, str]] = {("SC", "Spartanburg")}
    try:
        from foreclosure_scraper import enrichment_arcgis as _ea
    except Exception:  # noqa: BLE001 - a missing/broken module leaves just the Spartanburg literal
        return out
    for county in _ea._COHORT_FLAG_COUNTIES:
        if county in _ea.NC_GIS:
            out.add(("NC", county))
        elif county in _ea.SC_GIS:
            out.add(("SC", county))
    return out


#: Same bug class, found in the 'heir_estate' column's own producers tuple (2026-10-19 wave3
#: follow-up). sc_heir_estate_parcel_cache.py is a real producer of 'heir_estate' -- 18+ SC
#: counties, resolved live from parcel_cache's own PARCEL_LAYERS/SC_DUAL_LAYERS registries (any
#: county whose `map` carries an `owner` field, minus the three nc_heir_estate_parcels.py already
#: covers live) -- but that list is built entirely at RUNTIME inside its own _candidate_counties(),
#: never written as literal county-name text anywhere in the file. counties_named_in() can only
#: match literal text, and the handful of REAL county names that do appear as literal text in this
#: file (Greenville, Dorchester, in prose) live only inside its module docstring, which
#: _strip_comments_and_docstrings() removes before the match ever runs -- so none of the 20
#: counties this module actually reads get credited this way. The blanket grep is NOT simply empty,
#: though: its own `_ALREADY_LIVE_COVERED = frozenset({"York", "Charleston", "Beaufort"})` literal
#: (the three counties this module deliberately EXCLUDES, since they stay on
#: nc_heir_estate_parcels.py's live producer) sits in plain code, not a docstring, so the blanket
#: grep over this file alone wrongly credits (NC, "Beaufort"), (SC, "Beaufort"), (SC, "Charleston")
#: and (SC, "York") -- live-measured -- exactly the counties this module does NOT cover, while
#: missing Greenville/Orangeburg/Dorchester/Jasper/Aiken/Greenwood (among others) that it DOES.
#: _sc_heir_estate_parcel_cache_credit() calls the module's own _candidate_counties() directly --
#: the exact same registry read the scraper itself uses to decide what to fetch -- instead of
#: trusting the blanket grep either way.
_SC_HEIR_ESTATE_PARCEL_CACHE_REL = "scrapers/counties_sc/sc_heir_estate_parcel_cache.py"


def _sc_heir_estate_parcel_cache_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for the 'heir_estate' column from
    sc_heir_estate_parcel_cache.py: every county its own _candidate_counties() resolves live from
    parcel_cache's PARCEL_LAYERS/SC_DUAL_LAYERS registries (already excludes York/Charleston/
    Beaufort, which stay on nc_heir_estate_parcels.py's live producer). Empty set if the module
    (or parcel_cache) can't be imported, leaving the blanket grep's own (wrong-direction) credit
    in place."""
    try:
        from foreclosure_scraper.scrapers.counties_sc import sc_heir_estate_parcel_cache as _shc
    except Exception:  # noqa: BLE001 - a missing/broken module leaves the blanket grep in place
        return set()
    return {("SC", c) for c in _shc._candidate_counties()}  # noqa: SLF001 - the scraper's own registry read


#: Same bug class again, in 'marriage_license''s own producers tuple (2026-10-19 wave3 follow-up).
#: enrichment_county_lien_sweep.py (and the shared rod/county_sweeps.py it drives) is a real
#: producer of raw['marriage_license'] -- SWEEP_COUNTIES["NC", "Beaufort"] carries a
#: Job("marriage", ...) that stamps the exact shape checked_columns() recognizes -- but neither
#: file was even listed as a producer for this column before this fix (SPECS only named
#: enrichment_register_checks.py/rod/register_checks.py), under-crediting Beaufort's real built
#: status. Adding the pair as a plain producers-tuple entry would reproduce the SAME text-grep bug
#: these other helpers exist to fix: SWEEP_COUNTIES also names Orange/Stanly/Surry NC, Sumter/Oconee
#: SC, and (via rod/county_sweeps.py's HOSTED_CCHS constant) 17 more NC counties, every one of them
#: for the unrelated "lien" job only -- live-measured, a blanket grep over both files credits 24
#: counties to marriage_license when exactly 1 (NC/Beaufort) is real.
_COUNTY_LIEN_SWEEP_REL = frozenset({"enrichment_county_lien_sweep.py", "rod/county_sweeps.py"})


def _county_lien_sweep_marriage_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'marriage_license' from enrichment_county_lien_sweep.py's
    own SWEEP_COUNTIES registry: only a key whose Job tuple carries a kind=='marriage' entry counts
    (today just NC/Beaufort), never the many other counties the same registry (or rod/
    county_sweeps.py's own HOSTED_CCHS/platform-reader constants) names for the unrelated "lien"
    job. Empty set if the module can't be imported."""
    try:
        from foreclosure_scraper import enrichment_county_lien_sweep as _cls
    except Exception:  # noqa: BLE001 - a missing/broken module leaves this column's other credit in place
        return set()
    return {key for key, jobs in _cls.SWEEP_COUNTIES.items() if any(j.kind == "marriage" for j in jobs)}


def _county_lien_sweep_lien_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'atty_rod_lien_checked'/'liens' from the SAME
    enrichment_county_lien_sweep.py registry just above, this time the "lien" job half (today 30
    NC + 2 SC: Orange/Stanly/Surry/Beaufort/Watauga + the 17 HOSTED_CCHS counties, Sumter/Oconee
    SC) rather than the "marriage" one. Same reason a precise credit is used instead of a blanket
    producers-tuple text match: the pair's text also names Johnston (marriage-only, no lien job)
    and would double-credit it here if read as a flat grep. Empty set if the module can't be
    imported."""
    try:
        from foreclosure_scraper import enrichment_county_lien_sweep as _cls
    except Exception:  # noqa: BLE001 - a missing/broken module leaves this column's other credit in place
        return set()
    return {key for key, jobs in _cls.SWEEP_COUNTIES.items() if any(j.kind == "lien" for j in jobs)}


_COLUMN_PROBATE_REL = "scrapers/newspapers/column_legal_notices.py"


def _column_probate_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for the 'probate' column from column_legal_notices.py's own
    verified estate/probate-notice coverage: SC_PROBATE_EXTRA_COUNTIES + SC_PROBATE_COVERED_COUNTIES
    and NC_ESTATE_EXTRA_COUNTIES -- the SAME two SC lists quiet_title's own statewide_except already
    reads via _sc_without_column_probate() (its complement), just never wired into THIS column's own
    producers tuple before now. A blanket producers-tuple text match over the whole file would
    over-credit: the file also carries separately-scoped foreclosure/tax/quiet-title county lists
    (NC_QUIET_TITLE_READ, the SC/NC foreclosure footprints, ...) that have nothing to do with
    probate. Deliberately NOT a guess at the lane's full default-query breadth: the 23 NC and 25 SC
    counties the module's own 2026-10-02/10-23/11-16 live probes found genuinely, repeatedly empty
    stay excluded, since only the verified-hit lists are named here. Empty set if the module can't
    be imported."""
    try:
        from foreclosure_scraper.scrapers.newspapers import column_legal_notices as _cln
    except Exception:  # noqa: BLE001 - a missing/broken module leaves this column's other credit in place
        return set()
    out: set[tuple[str, str]] = {("SC", c) for c in _cln.SC_PROBATE_EXTRA_COUNTIES}
    out |= {("SC", c) for c in _cln.SC_PROBATE_COVERED_COUNTIES}
    out |= {("NC", c) for c in _cln.NC_ESTATE_EXTRA_COUNTIES}
    return out


_SC_PROBATE_NOTICE_REL = frozenset({"scrapers/counties_sc/sc_probate_notices.py",
                                    "scrapers/public_notices/publicnoticesc_estates.py"})


def _sc_probate_notice_statewide_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'probate': sc_probate_notices.py (own docstring, 2026-10-08
    BREADTH EXTENSION: "all 46, not only the 7-county footprint") and publicnoticesc_estates.py (own
    docstring: "the statewide list of estates being opened, all 46 counties") are both genuinely
    statewide SC Notice-to-Creditors readers -- but neither names a single SC county in its OWN file
    text: both derive county from the estate case number's embedded 2-digit code via a SHARED import
    (sc_case_county.SC_COUNTY_BY_CODE), so a blanket counties_named_in() text-grep over either file
    finds zero of the real 46. Same dynamic-registry bug class as rod/enrich.py's VENDORS dict and
    the county-lien-sweep pair above, a third shape: a shared import neither file's own text repeats,
    not a colon-literal regex miss or a cross-module runtime union. Neither module writes
    raw['probate'] (they write raw['sc_probate_notice']; probate_case_present(), the SEPARATE
    atty_probate_case predicate, already reads that key) -- so this credit moves 'built' without
    claiming a has_real_probate() hit the narrower scorer predicate would recognize; see
    classify_cell()'s ran-before-built ordering for why that is still the correct class here (code
    genuinely, repeatedly reaches every one of these 46 counties today, regardless of which raw key
    or predicate later reads the result). Empty set if the shared module can't be imported."""
    try:
        from foreclosure_scraper.sc_case_county import SC_COUNTY_BY_CODE
    except Exception:  # noqa: BLE001 - a missing/broken module leaves this column's other credit in place
        return set()
    return {("SC", c) for c in SC_COUNTY_BY_CODE.values()}


#: 2026-10-19 systematic sweep of EVERY Spec's producers tuple (the follow-up this session's own
#: 5 one-at-a-time catches above called for). Same bug class again, but in nc_heir_estate_parcels.py's
#: OWN text, not a dynamic registry or a shared/multi-purpose file: its COUNTY_GIS dict is keyed by
#: literal "ST:County" strings ("NC:Cleveland", "SC:York", ...), but counties_named_in()'s own regex
#: requires a quote/slash/underscore immediately before the county name (or a trailing "County"
#: suffix) for a match -- a colon is neither, so EVERY one of this file's 20 real COUNTY_GIS entries
#: (11 NC + 9 SC) silently fails to match, live-confirmed (zero matches from this file alone, despite
#: it being a real, wired, single-purpose county-GIS producer, not a shared/dynamic one). The SC side
#: overlaps with sc_heir_estate_parcel_cache_credit()'s own set (harmless double-credit via set union);
#: the NC side (Buncombe/Burke/Cleveland/Gaston/Henderson/Lincoln/McDowell/Mitchell/Polk/Rutherford/
#: Transylvania) has no other credit source at all today besides henderson_foreclosure_parcels.py's
#: own single county. Live-measured: this has ZERO effect on today's published gap matrix (every one
#: of those 11 NC counties already shows ran=True from real board hits, so classify_cell() never even
#: consults code_counties for them) -- fixed anyway for correctness, the same way the other producer-
#: credit helpers are, since it is a genuine, confirmed mismatch, not a guess.
_NC_HEIR_ESTATE_PARCELS_REL = "scrapers/counties_nc/nc_heir_estate_parcels.py"


def _nc_heir_estate_parcels_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'heir_estate' from nc_heir_estate_parcels.py's own
    COUNTY_GIS registry keys (see _NC_HEIR_ESTATE_PARCELS_REL's own docstring for why the file's
    blanket text match is empty despite 20 real entries). Empty set if the module can't be
    imported."""
    try:
        from foreclosure_scraper.scrapers.counties_nc import nc_heir_estate_parcels as _nhep
    except Exception:  # noqa: BLE001 - a missing/broken module leaves the blanket grep (empty) in place
        return set()
    out: set[tuple[str, str]] = set()
    for key in _nhep.COUNTY_GIS:
        st, _, co = key.partition(":")
        if st and co:
            out.add((st, co))
    return out


#: 'assessed_value''s own Spec carries NO producers tuple at all for SC (only a NC statewide
#: entry) -- confirmed 2026-11-18, gap_matrix built-not-verified/sourced-not-built sweep. That
#: makes `out["assessed_value"]` unconditionally `set()` for every SC county regardless of what
#: real code exists (built_in_code()'s own `if files else set()` branch, line ~2531), the SAME
#: bug class as the heir_estate/marriage_license cases above, just with zero producers to grep
#: instead of a wrong-direction blanket match. scripts/backfill_orangeburg_assessed_value.py (see
#: its own module docstring, commit e891e88c) is a real, live-verified, wired mechanism for
#: Orangeburg SC specifically: qpaybill_delinquent_roll.py's own staged detail pass already
#: parses `"Total Assessed:"` into the canonical Listing.assessed_value field, and that commit's
#: own county-scoped sibling (reusing the SAME production parse_detail()/sweep_county()
#: functions, matched by qpaybill's own account-number identification_no) applies it against
#: Orangeburg's 3,470 real board rows. A plain producers-tuple entry is not used here because the
#: real reader (qpaybill_delinquent_roll.py's detail pass) ALSO backs ~19-26 other qPayBill
#: counties for OTHER columns entirely unrelated to assessed_value (its own DETAIL_MAX budget is
#: spent globally, ranked by tier/balance -- see that backfill script's own docstring) -- a
#: blanket producers-tuple grep over that file would over-credit every one of them for THIS
#: column too, the identical wrong-direction bug the heir_estate helpers above exist to avoid.
#: Scoped to Orangeburg alone, the one county this script's own county-scoped sibling actually
#: targets today; a future county needs its own sibling script (same shape) before it earns a
#: literal here, never added by analogy alone.
_ORANGEBURG_ASSESSED_VALUE_CREDIT = frozenset({("SC", "Orangeburg")})


def _orangeburg_assessed_value_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'assessed_value' from scripts/backfill_orangeburg_
    assessed_value.py (see this constant's own docstring above for why a literal, not a blanket
    producers-tuple grep)."""
    return set(_ORANGEBURG_ASSESSED_VALUE_CREDIT)


#: Same sweep, 'lien_priority' column. Its only producer, rod/enrich.py, carries ZERO literal
#: county-name text of its own: its VENDORS dict is built entirely at import time from four OTHER
#: modules' own constants (rod/cchs.py's CCHS_COUNTIES, rod/aumentum.py's AUMENTUM_COUNTIES,
#: rod/cott.py's COTT_COUNTIES, rod/kofile.py's KOFILE_COUNTIES) -- bug-class shape (b), a county
#: set resolved entirely at RUNTIME from other modules' registries, with nothing in THIS file for a
#: blanket grep to find (live-confirmed: zero matches). rod.enrich.enrich_all() is wired live in
#: main.py (not retired), so the real credit is 11 (state, county) pairs, not zero. Live-measured:
#: this ALSO has zero effect on today's published gap matrix (every county with an applicable
#: lien_priority row already shows ran=True, since rod.enrich already stamped it) -- fixed anyway,
#: same reasoning as the heir_estate fix just above.
def _rod_enrich_lien_priority_credit() -> set[tuple[str, str]]:
    """Precise (state, county) credit for 'lien_priority' from rod/enrich.py's own VENDORS dict
    (see this function's own docstring above for why the file's blanket text match is empty).
    Empty set if the module can't be imported."""
    try:
        from foreclosure_scraper.rod import enrich as _rod_enrich
    except Exception:  # noqa: BLE001 - a missing/broken module leaves the blanket grep (empty) in place
        return set()
    return set(_rod_enrich.VENDORS.keys())


#: Same sweep, 'repeat_tax_loss' column. Its only producer, enrichment_repeat_tax_loss.py, carries
#: ZERO per-county logic of any kind -- its enrich_repeat_tax_loss() loop takes li.county/li.state
#: straight off whatever row it is handed, with no allowlist, registry or skip-list anywhere in the
#: file (the same cross-parcel deed-chain join runs for every county, NC or SC alike). Live-confirmed:
#: the file names zero literal county text (0 counties_named_in() matches) -- bug-class shape (b),
#: just with no registry to read back INSTEAD of a blanket grep: the real "built" set already is the
#: full state/county universe. Live-measured impact: 53 (state, county) cells currently read
#: "sourced-not-built"/"no source known" for repeat_tax_loss purely because code_counties has nothing
#: in it for this column at all, even though the module genuinely already runs there; a handful of
#: others separately read "walled" from the unrelated 'tax' family's own portal-access wall, which
#: this derived, deed-chain-only module never touches -- those stay walled regardless, since
#: classify_cell() checks a declared wall before it ever looks at code_counties (a county_records_matrix
#: family assignment question, outside this fix's scope, flagged for a future round, not touched here).
def _repeat_tax_loss_credit() -> set[tuple[str, str]]:
    """Every (state, county) pair in STATE_COUNTIES: enrichment_repeat_tax_loss.py's own
    enrich_repeat_tax_loss() loop (see this function's own docstring above) applies uniformly to
    whatever county/state a row carries, with no per-county registry, allowlist or skip-list of
    any kind -- the real 'built' set already is the full state/county universe, not whatever a
    blanket counties_named_in() text match over the file happens to find (zero, since the file
    names no county as literal text at all)."""
    return {(st, co) for st, counties in STATE_COUNTIES.items() for co in counties}


#: Same sweep, 'child_support' column. enrichment_nc_case_status_tyler.py, one of its two
#: producers, applies to EVERY NC county uniformly (is_target(): li.state == 'NC' and a case
#: number already on the row -- no county registry, allowlist or skip-list anywhere in the file),
#: so its real coverage is all 100 NC counties, but it names zero literal county text
#: (live-confirmed: zero counties_named_in() matches) -- bug-class shape (b) again, this time with
#: no registry to read back at all, just the state-wide-uniform coverage fact itself.
#: enrichment_case_detail.py, the column's other producer, keeps its own (already-correct,
#: SC_COUNTY_BY_CODE-driven) text-grep credit untouched. Live-measured: zero effect on today's
#: published gap matrix (every NC county with an applicable child_support row already shows
#: ran=True) -- fixed anyway, same reasoning as the other zero-impact-today fixes above.
def _nc_case_status_tyler_credit() -> set[tuple[str, str]]:
    """Every NC county: enrichment_nc_case_status_tyler.py's own is_target() gates only on
    li.state == 'NC' plus a case number already on the row, never a county (see this function's
    own docstring above)."""
    return {("NC", c) for c in NC_COUNTIES}


#: Same sweep, the 4 deed_chain_* / atty_deed_chain_fetched columns (deed_chain_has_history,
#: deed_chain_break, deed_chain_distress_transfer, atty_deed_chain_fetched) -- all 4 share a
#: single producer, enrichment_deed_chain.py, with the exact same universal, zero-restriction
#: shape as repeat_tax_loss above ("a chronological ownership timeline synthesised from data
#: other enrichers already gathered... Pure-Python, offline, no network, no quota", wired
#: unconditionally in main.py): no county appears anywhere in the file, confirmed live (zero
#: counties_named_in() matches), so the real 'built' set already is the full state/county
#: universe. Unlike repeat_tax_loss/lien_priority/child_support, this one has REAL, non-zero
#: impact today: SC/Fairfield (208 applicable rows, all 4 columns) currently reads "no source
#: known" purely because code_counties has nothing for these columns at all, even though the
#: module genuinely already ran there (live-measured: every other county with app>0 already
#: shows ran=True, so Fairfield is the one place this mattered).
def _deed_chain_credit() -> set[tuple[str, str]]:
    """Every (state, county) pair in STATE_COUNTIES: enrichment_deed_chain.py applies uniformly
    to whatever county/state a row carries, with no per-county registry, allowlist or skip-list
    of any kind (see this function's own docstring above)."""
    return {(st, co) for st, counties in STATE_COUNTIES.items() for co in counties}


#: 'divorce_no_subsequent_deed' column, 2026-11-16 gap-sweep (ask: a likely repeat of the
#: storm_damage classification bug just fixed in 2612ed64). Its only producer,
#: enrichment_divorce_no_subsequent_deed.py, carries ZERO per-county logic of any kind: the
#: module gates only on listing_type == DIVORCE_NOTICE and li.state == 'NC' (see its own
#: module docstring/enrich_divorce_no_subsequent_deed -- no county registry, allowlist or
#: skip-list anywhere in the file), and is a pure OFFLINE re-read of raw['resolved_from_name']
#: (written by the SHARED enrichment_resolve_name_to_property.py name-resolver) -- it never
#: calls a register, a court site or any county-specific network endpoint at all. It is wired
#: unconditionally in main.py (~line 4690, every run) and in
#: scripts/run_pending_signal_enrichers.py (PENDING_SIGNAL_JOBS/dispatch). Confirmed by
#: project_divorce_no_subsequent_deed_false_gap_2026-11-12.md (this exact column, found
#: 2026-11-12) and RE-confirmed live today (2026-11-16, board_stream.iter_board_rows, no
#: load_board): 7,244 NC divorce_notice rows, 0.68% (49) have a raw['resolved_from_name']
#: block -- essentially unchanged from the 2026-09-28 reading (48/6,678, 0.7%) the module's own
#: docstring cites, so the shared resolver-backlog ceiling this column's yield depends on is
#: still real today, not stale. bug-class shape (b): a blanket counties_named_in() text match
#: over the file does NOT read as empty here the way it does for repeat_tax_loss/deed_chain_*
#: above -- it finds exactly ONE false-positive, ('NC', 'Person'), from the English word
#: "PERSON" inside a sentence in the module's docstring ("the SAME PERSON is captioned as both
#: plaintiff and defendant"), not any real per-county code (live-confirmed: Person's own board
#: rows show zero rows resolved/tagged, identical to every other flagged county). That one
#: accidental match is why Person alone currently reads built-but-low-yield while its 99 NC
#: siblings read sourced-not-built/no source known for identical code and identical (zero)
#: local yield. Live-measured impact on the 2026-11-16 gap list: 63 (state, county) cells read
#: "sourced-not-built" (4,043 est_rows combined -- the single highest cell-count column in that
#: bucket) and 3 more (New Hanover, Lee, Hoke) read "no source known" purely because
#: code_counties has nothing real for this column, even though the module genuinely already
#: runs in every one of them; the correct read for both groups is built-but-low-yield (code
#: exists and runs here; the missing input is the shared resolver's backlog, not missing
#: code) -- next_action's own spec.scope == "derived" branch already says exactly that
#: ("N rows lack the inputs ... fill the inputs, then recompute"), no next_action change
#: needed. The other 12 counties already read ran=True (at least one row resolved there by the
#: backlog's own order) and so already correctly read built-but-low-yield; the 16 "walled"
#: rows read that from the unrelated 'rod' family's OWN register-portal wall for that county
#: (source_status(), family == "rod") -- the SAME imprecision repeat_tax_loss's docstring
#: above already flags and explicitly leaves alone (a county_records_matrix family-assignment
#: question, outside this fix's scope) -- classify_cell() checks a declared wall before it
#: ever looks at code_counties, so those 16 stay walled regardless of this fix. NOT a
#: declined_registry.json case (unlike storm_damage): there is no per-county dead end here --
#: every one of the 66 reclassified cells is the SAME board-wide, self-clearing backlog, not a
#: confirmed "nothing's there."
def _divorce_no_subsequent_deed_credit() -> set[tuple[str, str]]:
    """Every NC county: enrichment_divorce_no_subsequent_deed.py's own
    enrich_divorce_no_subsequent_deed() loop (see this function's own docstring above) applies
    uniformly to any NC divorce_notice row handed to it, with no per-county registry, allowlist
    or skip-list of any kind -- the real 'built' set already is every NC county, not whatever a
    blanket counties_named_in() text match over the file happens to find (one false positive,
    'Person', from an unrelated English sentence, not real per-county code)."""
    return {("NC", c) for c in NC_COUNTIES}


#: Found 2026-12-09 while verifying enrichment_bt_appraisal_card.py's producer credit for
#: sqft/beds_baths: the module's own docstring documents a source sweep of 19 proposed NC
#: counties, 14 of which work (TENANTS) and 5 of which were tried and found dead -- "142-1,244
#: byte stubs with no county name" (REJECTED_TENANTS: Craven/Graham/Jones/Surry/Gates). Both
#: dicts' keys are just county-name strings sitting in the same file, so a blanket
#: counties_named_in() text match can't tell "works" from "tried and dead" and credits all 19.
_BT_APPRAISAL_CARD_REL = "enrichment_bt_appraisal_card.py"


def _bt_appraisal_card_credit() -> set[tuple[str, str]]:
    """Precise override for _BT_APPRAISAL_CARD_REL (see its own comment above): read TENANTS'
    own keys directly -- the 14 counties actually verified working, all NC per the module's own
    title -- instead of trusting a blanket grep that can't exclude the 5 dead REJECTED_TENANTS
    entries. Empty set if the module can't be imported (leaves the blanket grep in place, same
    convention as _arcgis_distress_layers_credit)."""
    try:
        from foreclosure_scraper import enrichment_bt_appraisal_card as _btac
    except Exception:  # noqa: BLE001 - import failure leaves the blanket grep in place
        return set()
    return {("NC", county) for county in _btac.TENANTS}


#: 2026-12-09: parcel_cache.py was deliberately left OUT of sqft/beds_baths' producers tuples
#: (see the long comment above those two Specs) because a blanket counties_named_in() grep
#: against it credits ~130 counties indiscriminately -- it's a ~100-county ArcGIS-layer
#: registry, so nearly every county name in NC+SC appears in the file somewhere, regardless of
#: whether that county's OWN layer actually publishes the field. The precise replacement: call
#: parcel_cache.resolve_layer_cfg(county, state) -- the SAME function the real enrichment path
#: uses -- for every real NC/SC county, and check the resolved config's own "map" dict for
#: living_sqft (sqft) or both bedrooms AND bathrooms (beds_baths, matching that Spec's own
#: doc="bedrooms and bathrooms both non-zero"). This also correctly returns nothing for any NC
#: county that only has the generic NC OneMap statewide fallback (nc_onemap_cfg's own map has
#: none of these three fields), which a text grep could never distinguish from a county with a
#: real dedicated layer.
_PARCEL_CACHE_REL = "parcel_cache.py"


def _parcel_cache_credit() -> dict[str, set[tuple[str, str]]]:
    """Precise override for _PARCEL_CACHE_REL (see its own comment above): resolve every real
    NC/SC county's actual layer config via resolve_layer_cfg() -- the same resolution the
    enrichment path itself uses, NC OneMap fallback included -- and credit 'sqft' only where
    that county's own resolved map carries living_sqft, and 'beds_baths' only where it carries
    BOTH bedrooms and bathrooms. Empty dict if the module can't be imported (leaves the blanket
    grep in place, same convention as _arcgis_distress_layers_credit)."""
    try:
        from foreclosure_scraper import parcel_cache as _pc
        from foreclosure_scraper.validation import NC_COUNTIES, SC_COUNTIES
    except Exception:  # noqa: BLE001 - import failure leaves the blanket grep in place
        return {}
    sqft: set[tuple[str, str]] = set()
    beds_baths: set[tuple[str, str]] = set()
    for state, counties in (("NC", NC_COUNTIES), ("SC", SC_COUNTIES)):
        for county in counties:
            try:
                cfg = _pc.resolve_layer_cfg(county, state)
            except Exception:  # noqa: BLE001 - one bad county must not drop the rest
                continue
            m = (cfg or {}).get("map", {})
            if m.get("living_sqft"):
                sqft.add((state, county))
            if m.get("bedrooms") and m.get("bathrooms"):
                beds_baths.add((state, county))
    return {"sqft": sqft, "beds_baths": beds_baths}


def built_in_code() -> dict[str, set[tuple[str, str]]]:
    pats = _county_patterns()
    out: dict[str, set[tuple[str, str]]] = {}
    for col, spec in SPECS.items():
        files = [PKG / f for f in spec.producers]
        if spec.scope == "feed":
            files += listing_type_producers(LISTING_TYPE_COLS[col])
        out[col] = counties_named_in([f for f in files if f.exists()], pats) if files else set()
    # enrichment_bt_appraisal_card.py refinement (see _bt_appraisal_card_credit's own docstring):
    # drop that one file's blanket name-match contribution (which can't exclude its own 5 dead
    # REJECTED_TENANTS counties) to every column it produces, and replace it with TENANTS' own
    # precise, real-code credit, keeping every OTHER producer file's text-grep credit untouched.
    btac_credit = _bt_appraisal_card_credit()
    for col, spec in SPECS.items():
        if _BT_APPRAISAL_CARD_REL not in spec.producers:
            continue
        other_files = [PKG / f for f in spec.producers if f != _BT_APPRAISAL_CARD_REL]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out[col] = base | btac_credit
    # parcel_cache.py refinement (see _parcel_cache_credit's own docstring): drop that one
    # file's blanket name-match contribution (unusable -- it's a ~100-county registry, so the
    # text match hits nearly every county regardless of whether that county's own layer
    # actually has the field) to sqft/beds_baths, and replace it with resolve_layer_cfg()'s own
    # precise, real-code credit, keeping every OTHER producer file's text-grep credit untouched.
    pcache_credit = _parcel_cache_credit()
    for col, precise in pcache_credit.items():
        spec = SPECS[col]
        if _PARCEL_CACHE_REL not in spec.producers:
            continue
        other_files = [PKG / f for f in spec.producers if f != _PARCEL_CACHE_REL]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out[col] = base | precise
    # arcgis_distress_layers.py refinement (see _arcgis_distress_layers_credit's own docstring):
    # drop that one file's blanket name-match contribution to condemned/code_enforcement and
    # replace it with the registry's own precise per-entry credit, keeping every OTHER producer
    # file's text-grep credit for these two columns untouched.
    adl_credit = _arcgis_distress_layers_credit()
    for col, precise in adl_credit.items():
        spec = SPECS[col]
        if _ARCGIS_DISTRESS_LAYERS_REL not in spec.producers:
            continue
        other_files = [PKG / f for f in spec.producers if f != _ARCGIS_DISTRESS_LAYERS_REL]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out[col] = base | precise
    # vacant: same refinement, scoped to just this column (see _VACANT_COHORT_REL's own docstring)
    # -- drop enrichment_arcgis.py's/spartanburg_vacant.py's blanket name-match contribution and
    # replace it with the precise cohort-flag/single-county credit, keeping nc_lincoln_bulk.py's
    # own (already-correct) text-grep credit untouched.
    vacant_spec = SPECS.get("vacant")
    if vacant_spec and _VACANT_COHORT_REL & set(vacant_spec.producers):
        # 2026-11-11: also drop arcgis_distress_layers.py from this column's blanket text match
        # (same reason the generic adl_credit loop above drops it for condemned/code_enforcement)
        # -- that one file now carries Layer.vacancy=True for exactly 2 of its ~26 county entries
        # (Richland SC, York SC), and a bare counties_named_in() scan would otherwise credit
        # every OTHER county the file mentions for unrelated processes (Buncombe, Transylvania,
        # Durham, Greenville, ...), reintroducing the identical over-crediting bug this refinement
        # exists to prevent. The precise replacement is adl_credit["vacant"], computed above.
        _drop = _VACANT_COHORT_REL | {_ARCGIS_DISTRESS_LAYERS_REL}
        other_files = [PKG / f for f in vacant_spec.producers if f not in _drop]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out["vacant"] = base | _vacant_cohort_credit() | adl_credit.get("vacant", set())
    # heir_estate: sc_heir_estate_parcel_cache.py's dynamic-list refinement (see
    # _SC_HEIR_ESTATE_PARCEL_CACHE_REL's own docstring) -- drop that one file's blanket (wrong-
    # direction: it credits the 3 counties this module deliberately EXCLUDES, via its own
    # _ALREADY_LIVE_COVERED literal, while missing the 20 it actually covers) name-match
    # contribution and replace it with the registry-derived precise credit, keeping
    # henderson_foreclosure_parcels.py's own text-grep credit for this column untouched. Also
    # drops nc_heir_estate_parcels.py's own blanket contribution (see
    # _NC_HEIR_ESTATE_PARCELS_REL's own docstring: a "ST:County" colon-literal its own regex
    # cannot see) and replaces it with that file's own COUNTY_GIS-derived precise credit.
    heir_spec = SPECS.get("heir_estate")
    if heir_spec and _SC_HEIR_ESTATE_PARCEL_CACHE_REL in heir_spec.producers:
        drop = {_SC_HEIR_ESTATE_PARCEL_CACHE_REL, _NC_HEIR_ESTATE_PARCELS_REL}
        other_files = [PKG / f for f in heir_spec.producers if f not in drop]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out["heir_estate"] = base | _sc_heir_estate_parcel_cache_credit() | _nc_heir_estate_parcels_credit()
    # assessed_value: SC has NO producers tuple at all on this Spec (see
    # _ORANGEBURG_ASSESSED_VALUE_CREDIT's own docstring) -- nothing to drop, just add the one
    # real, precise county this column's real SC mechanism covers today.
    out["assessed_value"] = out.get("assessed_value", set()) | _orangeburg_assessed_value_credit()
    # marriage_license: same refinement for enrichment_county_lien_sweep.py/rod/county_sweeps.py
    # (see _COUNTY_LIEN_SWEEP_REL's own docstring) -- drop that pair's blanket name-match
    # contribution (24 counties, almost all from the unrelated "lien" job) and replace it with the
    # precise marriage-job-only credit, keeping enrichment_register_checks.py's/rod/register_checks.py's
    # own text-grep credit for this column untouched.
    marriage_spec = SPECS.get("marriage_license")
    if marriage_spec and _COUNTY_LIEN_SWEEP_REL & set(marriage_spec.producers):
        other_files = [PKG / f for f in marriage_spec.producers if f not in _COUNTY_LIEN_SWEEP_REL]
        base = counties_named_in([f for f in other_files if f.exists()], pats) if other_files else set()
        out["marriage_license"] = base | _county_lien_sweep_marriage_credit()
    # atty_rod_lien_checked / liens: same _COUNTY_LIEN_SWEEP_REL pair, the "lien" job half of the
    # identical registry (see _county_lien_sweep_lien_credit's own docstring for why a blanket grep
    # over the pair is wrong here too, same as the marriage refinement just above).
    for _lien_col in ("atty_rod_lien_checked", "liens"):
        _lien_spec = SPECS.get(_lien_col)
        if _lien_spec and _COUNTY_LIEN_SWEEP_REL & set(_lien_spec.producers):
            _other = [PKG / f for f in _lien_spec.producers if f not in _COUNTY_LIEN_SWEEP_REL]
            _base = counties_named_in([f for f in _other if f.exists()], pats) if _other else set()
            out[_lien_col] = _base | _county_lien_sweep_lien_credit()
    # probate: column_legal_notices.py (SC/NC estate lanes) + sc_probate_notices.py/
    # publicnoticesc_estates.py (both genuinely statewide via a shared county-code import) --
    # see _column_probate_credit()/_sc_probate_notice_statewide_credit()'s own docstrings for why
    # each needs a precise credit instead of a blanket producers-tuple text match.
    probate_spec = SPECS.get("probate")
    if probate_spec and (_COLUMN_PROBATE_REL in probate_spec.producers
                          or _SC_PROBATE_NOTICE_REL & set(probate_spec.producers)):
        _drop = {_COLUMN_PROBATE_REL} | _SC_PROBATE_NOTICE_REL
        _other = [PKG / f for f in probate_spec.producers if f not in _drop]
        _base = counties_named_in([f for f in _other if f.exists()], pats) if _other else set()
        out["probate"] = _base | _column_probate_credit() | _sc_probate_notice_statewide_credit()
    # marriage licenses: the Cott v4 tenants whose guest search carries a MARRIAGES index are read by
    # enrichment_register_checks (rod/register_checks.MARRIAGE_ADAPTER); the module names no county in text
    try:
        from foreclosure_scraper.rod import register_checks as _rc
        out.setdefault("marriage_license", set()).update(("NC", c) for c in _rc.MARRIAGE_ADAPTER.counties)
    except Exception:  # noqa: BLE001 - a missing optional module only leaves the cell 'not built'
        pass
    # marriage_license, Mecklenburg + Carteret: rod/nc_harris.marriage_search (the Marriage index of
    # the SAME Harris 'ROD Web Access' app rod/nc_harris.py's real-estate adapter already covers) is
    # wired live in main.py (enrichment_nc_rod_render.enrich_marriage_render, called from
    # enrich_nc_rod_render, main.py:3189) -- not a retired/unwired module. It reads 0 rows in
    # production today only because FORECLOSURE_NC_HARRIS_MARRIAGE (and the FORECLOSURE_NC_HARRIS_ROD
    # platform flag it depends on) default to 0, a deliberate cost hold pending a memory/time
    # measurement (HANDOFF item 82: a browser lookup here runs 15-20s / ~540MB peak) -- a flag-off
    # hold, not missing code, so this cell should read built-but-low-yield, not sourced-not-built.
    # Not found by the blanket counties_named_in() grep because nc_harris.py is not one of this
    # column's declared `producers` (the files that write raw['marriage_license'] through THIS path
    # are enrichment_nc_rod_render.py + rod/nc_harris.py, neither listed), same bug-class shape as the
    # register_checks credit just above. Mecklenburg's gap-list entry (2026-10-20 ask) named
    # meckrod.manatron.com as a single source; it is actually TWO separate apps on that host -- the
    # curl_cffi rod/aumentum.py path (/External/LandRecords) is LIVE-RECONFIRMED broken 2026-10-20
    # (county-side System.Web.HttpException "Session state is not available in this context", not a
    # wall, not a code bug, matches enrichment_marriage_license.py's 2026-10-09 finding verbatim) --
    # it is the SEPARATE /RealEstate + /Marriage app rod/nc_harris.py targets (live-reconfirmed
    # working 2026-10-20: a real marriage_search('Mecklenburg', ...) call returned 108 real 1881-2026
    # licence rows, no login, no CAPTCHA) that earns this credit.
    try:
        from foreclosure_scraper.rod import nc_harris as _nh
        out.setdefault("marriage_license", set()).update(("NC", c) for c in _nh.COUNTIES)
    except Exception:  # noqa: BLE001 - a missing optional module only leaves the cell 'not built'
        pass
    # lien_priority: rod/enrich.py refinement (see _rod_enrich_lien_priority_credit's own
    # docstring) -- its only producer has no literal county text at all; replace the (correctly
    # empty) blanket grep with its own VENDORS registry.
    if SPECS.get("lien_priority") and SPECS["lien_priority"].producers:
        out["lien_priority"] = _rod_enrich_lien_priority_credit()
    # repeat_tax_loss: enrichment_repeat_tax_loss.py refinement (see _repeat_tax_loss_credit's own
    # docstring) -- its only producer has no literal county text and no per-county restriction at
    # all; replace the (correctly empty) blanket grep with the full state/county universe it
    # genuinely runs against.
    if SPECS.get("repeat_tax_loss") and SPECS["repeat_tax_loss"].producers:
        out["repeat_tax_loss"] = _repeat_tax_loss_credit()
    # child_support: enrichment_nc_case_status_tyler.py refinement (see
    # _nc_case_status_tyler_credit's own docstring) -- add its real, state-wide-uniform NC credit
    # on top of enrichment_case_detail.py's own (already-correct) text-grep credit, which is left
    # untouched.
    cs_spec = SPECS.get("child_support")
    if cs_spec and "enrichment_nc_case_status_tyler.py" in cs_spec.producers:
        out["child_support"] = out.get("child_support", set()) | _nc_case_status_tyler_credit()
    # tax_aging_surfaced, Robeson/Alexander/Rockingham NC: same bug-class as the nc_harris
    # marriage_license fix above, found 2026-10-20 chasing a Rockingham "sourced-not-built" ask.
    # enrichment_ustaxdata_tax_search.py (TENANTS=Robeson by parcel_id, NAME_SEARCH_TENANTS=
    # Alexander/Rockingham by owner-name + address confirmation, commits 8feaf6fe/ae2ca7df) writes
    # raw['ustaxdata_delinquent_tax'] -- which is in enrichment_tax_owed.py's own _LIVE_ROLL_BLOCKS,
    # so Pass B there folds it into raw['tax_owed'] generically (no per-county code needed there) --
    # and enrichment_tax_aging.py (tax_aging_surfaced's ONLY producer, wired every run, no county
    # restriction) then derives raw['tax_aging_surfaced'] from THAT raw['tax_owed'] the same way it
    # already does for every qpaybill/catalis county. The chain is real and LIVE-VERIFIED 2026-10-20:
    # a real name-search enrich_ustaxdata() call against live Rockingham board rows (owner
    # "KNOWLES CAROL FAYE...", "OAKES LEA ANN") returned real multi-year (2019-2026) paid/unpaid
    # bill histories with address-confirmed accounts and a real 2026 unpaid year on both. counties_
    # named_in()'s blanket grep never sees Robeson/Alexander/Rockingham here because neither real
    # producer (enrichment_tax_owed.py, enrichment_tax_aging.py) names a county at all -- both are
    # fully generic -- and enrichment_ustaxdata_tax_search.py (where the county names actually live)
    # is correctly NOT in tax_aging_surfaced's own `producers` tuple (it doesn't write that key
    # itself). Credited directly from the vendor module's own TENANTS/NAME_SEARCH_TENANTS registries.
    #
    # NOT touched: two_year_delinquent and multi_year_delinquent_tax, the OTHER two columns the
    # 2026-10-20 gap list attributed to this same vendor. Checked and confirmed those two columns'
    # own raw keys (raw['two_year_delinquent'], raw['multi_year_delinquent_tax'] -- both read as a
    # literal SIMPLE_PRESENCE_COLS/explicit-key check, by this project's own 2026-10-16 per-column-
    # raw-key discipline just above in checked_columns()) are never written by this vendor's data at
    # all -- only raw['ustaxdata_delinquent_tax'] and, through it, raw['tax_owed']/raw[
    # 'tax_aging_surfaced']. This is the SAME vendor-attribution imprecision already documented for
    # rollback_exposure against this exact vendor (enrichment_ustaxdata_tax_search.py's own
    # docstring) and against bttaxpayerportal.com tenants elsewhere -- a real, separate gap for
    # these two columns, not a credit bug, and not fixed by crediting tax_aging_surfaced here.
    try:
        from foreclosure_scraper import enrichment_ustaxdata_tax_search as _utx
        out.setdefault("tax_aging_surfaced", set()).update(
            ("NC", c) for c in {**_utx.TENANTS, **_utx.NAME_SEARCH_TENANTS})
    except Exception:  # noqa: BLE001 - a missing optional module only leaves the cell 'not built'
        pass
    # deed_chain_has_history/deed_chain_break/deed_chain_distress_transfer/atty_deed_chain_fetched:
    # enrichment_deed_chain.py refinement (see _deed_chain_credit's own docstring) -- its only
    # producer has no literal county text and no per-county restriction at all; replace the
    # (correctly empty) blanket grep with the full state/county universe it genuinely runs against.
    for _col in ("deed_chain_has_history", "deed_chain_break", "deed_chain_distress_transfer",
                 "atty_deed_chain_fetched"):
        _spec = SPECS.get(_col)
        if _spec and _spec.producers == ("enrichment_deed_chain.py",):
            out[_col] = _deed_chain_credit()
    # divorce_no_subsequent_deed: enrichment_divorce_no_subsequent_deed.py refinement (see
    # _divorce_no_subsequent_deed_credit's own docstring) -- its only producer has no real
    # per-county text (just one accidental 'Person' match); replace the blanket grep with the
    # full NC county universe it genuinely runs against.
    dnsd_spec = SPECS.get("divorce_no_subsequent_deed")
    if dnsd_spec and dnsd_spec.producers == ("enrichment_divorce_no_subsequent_deed.py",):
        out["divorce_no_subsequent_deed"] = _divorce_no_subsequent_deed_credit()
    return out


# =============================================================================================
# Data-correctness invariants (pure, counts only)
# =============================================================================================

_ADDR_LIKE = re.compile(r"^\s*\d+\s+\S+.*\b(ST|STREET|RD|ROAD|AVE|AVENUE|DR|DRIVE|LN|LANE|CT|COURT|HWY|BLVD|WAY|"
                        r"CIR|PL|TRL|PKWY|PO BOX)\b", re.I)
_PO_BOX = re.compile(r"\bP\.?\s*O\.?\s*BOX\b", re.I)
STATE_BBOX = {"NC": (33.7, 36.65, -84.4, -75.3), "SC": (31.95, 35.3, -83.45, -78.45)}
ZIP_PREFIX = {"NC": ("27", "28"), "SC": ("29",)}


def parcel_shape(pid: Any) -> str:
    """'9999-99-9999' style shape of a parcel id: digits -> 9, letters -> A, runs kept."""
    s = str(pid or "").strip()
    return re.sub(r"[A-Za-z]", "A", re.sub(r"\d", "9", s))[:40]


def parcel_junk(pid: Any) -> bool:
    s = re.sub(r"[^A-Za-z0-9]", "", str(pid or ""))
    if not s:
        return False
    return (len(s) < 4 or not re.search(r"\d", s) or set(s) <= {"0"}
            or bool(re.search(r"(?i)unknown|none|^na$|tbd|various", s)))


def phone_problem(phone: Any) -> Optional[str]:
    """None for a well-formed NANP 10-digit number, else the problem."""
    d = re.sub(r"\D", "", str(phone or ""))
    if len(d) == 11 and d.startswith("1"):
        d = d[1:]
    if len(d) != 10:
        return "not_10_digits"
    if d[0] in "01" or d[3] in "01":
        return "bad_area_or_exchange"
    if d[3:6] == "555" and d[6:8] == "01":
        return "fictional_555"
    if len(set(d)) == 1:
        return "repeated_digit"
    return None


def _norm(s: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _parse_dt(v: Any) -> Optional[datetime]:
    if not v:
        return None
    try:
        s = str(v).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s[:32])
    except ValueError:
        try:
            dt = datetime.strptime(str(v)[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return dt.replace(tzinfo=None) if dt.tzinfo else dt


def row_invariants(rec: dict, today: date) -> set[str]:
    """Names of the data-correctness invariants the row breaks. Pure."""
    out: set[str] = set()
    raw = rec.get("raw") or {}
    st = (rec.get("state") or "").strip().upper()
    co_raw = (rec.get("county") or "").strip()
    co = canonical_county(co_raw)
    if not co_raw:
        out.add("county_blank")
    elif co not in STATE_COUNTIES.get(st, ()):
        out.add("county_not_in_state")
    elif co_raw != co:
        out.add("county_noncanonical_spelling")
    z = str(rec.get("zip_code") or "").strip()
    if z and st in ZIP_PREFIX and not z.startswith(ZIP_PREFIX[st]):
        out.add("zip_not_in_state")
    lat, lon = rec.get("latitude"), rec.get("longitude")
    if isinstance(lat, (int, float)) and isinstance(lon, (int, float)) and st in STATE_BBOX:
        a, b, c, d = STATE_BBOX[st]
        if not (a <= lat <= b and c <= lon <= d):
            out.add("latlon_outside_state")
    if rec.get("parcel_id") and parcel_junk(rec.get("parcel_id")):
        out.add("parcel_junk")
    name = rec.get("owner_name")
    if isinstance(name, str) and name:
        if _ADDR_LIKE.search(name) or _PO_BOX.search(name):
            out.add("owner_name_looks_like_address")
        om = raw.get("owner_mailing")
        mail = om.get("mailing") if isinstance(om, dict) else om
        if mail and _norm(name) and _norm(name) == _norm(mail):
            out.add("owner_name_equals_mailing")
    if raw.get("address_was_owner_mailing"):
        out.add("situs_was_owner_mailing")
    calc = raw.get("calc") or {}
    arv = calc.get("arv_expected") if isinstance(calc, dict) else None
    if isinstance(arv, (int, float)):
        if arv <= 0:
            out.add("arv_nonpositive")
        elif arv > 5_000_000:
            out.add("arv_over_5m")
        base = rec.get("tax_value") or rec.get("assessed_value") or rec.get("market_value")
        if isinstance(base, (int, float)) and base >= 10_000 and arv > 0:
            if arv / base > 5:
                out.add("arv_over_5x_assessed")
            elif arv / base < 0.2:
                out.add("arv_under_0.2x_assessed")
        sq = rec.get("living_sqft")
        if isinstance(sq, (int, float)) and sq >= 300 and arv > 0:
            if arv / sq > 1000:
                out.add("arv_over_1000_per_sqft")
            elif arv / sq < 15:
                out.add("arv_under_15_per_sqft")
    now = datetime(today.year, today.month, today.day)
    sd = _parse_dt(rec.get("sale_date"))
    if sd and (sd < datetime(1990, 1, 1) or sd > now + timedelta(days=730)):
        out.add("sale_date_impossible")
    fs, ls = _parse_dt(rec.get("first_seen")), _parse_dt(rec.get("last_seen"))
    if fs and ls and fs > ls + timedelta(seconds=1):
        out.add("first_seen_after_last_seen")
    if ls and ls > now + timedelta(days=2):
        out.add("last_seen_in_future")
    yb = rec.get("year_built")
    if isinstance(yb, (int, float)) and yb and (yb < 1700 or yb > today.year + 1):
        out.add("year_built_impossible")
    ub = _parse_dt(rec.get("upset_bid_deadline"))
    if ub and sd and ub < sd:
        out.add("upset_deadline_before_sale")
    rd = _parse_dt(rec.get("redemption_deadline"))
    if rd and sd and rd < sd:
        out.add("redemption_before_sale")
    lsale = raw.get("last_sale")
    lsd = _parse_dt(lsale.get("date")) if isinstance(lsale, dict) else None
    if lsd and lsd > now + timedelta(days=2):
        out.add("last_sale_in_future")
    ph = raw.get("owner_phone")
    if isinstance(ph, dict) and ph.get("phone"):
        prob = phone_problem(ph["phone"])
        if prob:
            out.add("phone_" + prob)
    return out


# =============================================================================================
# The pass
# =============================================================================================

# ---------------------------------------------------------------------------------------------
# Row kinds (second headline, 2026-12-22). Every row counts for about 57 columns whatever it is,
# so a court filing that names a person and a case number but no property is counted for comps,
# bedrooms and lot size. The first headline keeps counting it that way. The second headline
# reports the same cells split by what kind of row they sit on, so "property rows only" can be
# read on its own.
# ---------------------------------------------------------------------------------------------
ROW_KINDS = ("property", "no_parcel_or_address", "arcgis_copy")
ROW_KIND_LABELS = {
    "property": "property rows (the row has a parcel id or a street address)",
    "no_parcel_or_address": "rows with no parcel id and no street address (mostly court filings: "
                            "a name and a case number)",
    "arcgis_copy": "address-less rows from three ArcGIS point layers (copies of one feature)",
}
ARCGIS_COPY_SOURCES = ("buncombe_landslide_damage", "greenville_city_demolition_permits",
                       "spartanburg_property_cleanup")
NOT_ACHIEVABLE_CLASSES = ("walled", "declined", "no source")


def row_kind(rec: dict) -> str:
    if not rec.get("street_address") and str(rec.get("source") or "").endswith(ARCGIS_COPY_SOURCES):
        return "arcgis_copy"
    if rec.get("parcel_id") or rec.get("street_address"):
        return "property"
    return "no_parcel_or_address"


def cell_target(spec: "Spec", col: str, app: int, pos: int, chk: int, ran: bool, screened: bool) -> int:
    """How many of a cell's applicable rows count as done. One rule, used for the cell as a
    whole (roll_up) and for the part of it that sits on each kind of row (by_row_kind)."""
    from foreclosure_scraper import screen_ledger as SL
    if spec.kind == "field":
        # a fill column gis_fill screens: a row whose county parcel record is blank for it carries a
        # 'screened, none found' verdict (checked), which closes the row like a hit
        return chk if col in GIS_FILL_VERDICT_COLS else pos
    if spec.scope in ("county", "state", "feed"):
        return app if ran else 0
    if screened and col in SL.COUNTY_ROSTER_ROW_COLUMNS:
        return app
    return chk


def county_key(rec: dict) -> tuple[str, str]:
    st = (rec.get("state") or "?").strip().upper() or "?"
    return st, canonical_county(rec.get("county")) or UNKNOWN


def _h(s: str) -> bytes:
    return hashlib.blake2b(s.encode(), digest_size=8).digest()


@dataclass
class Cube:
    today: date
    ledger_idx: dict = field(default_factory=dict)
    verifiers: list = field(default_factory=list)
    rows: Counter = field(default_factory=Counter)
    owner: dict = field(default_factory=lambda: defaultdict(Counter))      # 10/1 hits
    app: dict = field(default_factory=lambda: defaultdict(Counter))
    pos: dict = field(default_factory=lambda: defaultdict(Counter))
    chk: dict = field(default_factory=lambda: defaultdict(Counter))
    v_any: dict = field(default_factory=lambda: defaultdict(Counter))      # hit rows with any verdict
    v_dec: dict = field(default_factory=lambda: defaultdict(Counter))      # hit rows with a decisive verdict
    v_conf: dict = field(default_factory=lambda: defaultdict(Counter))
    v_applies: dict = field(default_factory=lambda: defaultdict(Counter))  # hit rows a verifier covers
    v_wall: dict = field(default_factory=lambda: defaultdict(Counter))     # hit rows only a WALL verifier covers
    jbn_roster_hits: Counter = field(default_factory=Counter)  # (state, ROSTER county) -> real jail_booking_new hits;
                                                                # see roll_up()'s jail_booking_new "ran" override
    name_searched: Counter = field(default_factory=Counter)   # county -> rows with a deed search by owner name, not bound
    slug_county: Counter = field(default_factory=Counter)
    slug_lt: Counter = field(default_factory=Counter)
    slug_rows: Counter = field(default_factory=Counter)
    inv: dict = field(default_factory=lambda: defaultdict(Counter))         # invariant -> county -> n
    shapes: dict = field(default_factory=lambda: defaultdict(Counter))      # county -> parcel shape -> n
    parcels: dict = field(default_factory=dict)                            # hash -> count
    phone_owner: dict = field(default_factory=dict)                        # phone hash -> (owner hash, multi)
    phone_rows: Counter = field(default_factory=Counter)
    phone_source: Counter = field(default_factory=Counter)
    unknown_sources: Counter = field(default_factory=Counter)
    # second headline: the same app/pos/chk counts, split by row_kind(): kind -> county -> column -> n
    k_rows: Counter = field(default_factory=Counter)
    k_app: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(Counter)))
    k_pos: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(Counter)))
    k_chk: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(Counter)))
    n: int = 0

    def add(self, rec: dict) -> None:
        self.n += 1
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            raw = rec["raw"] = {}
        key = county_key(rec)
        self.rows[key] += 1
        if rod_searched_by_name(raw):
            self.name_searched[key] += 1
        owner = owner_columns(rec)
        keys: list[str] = []
        if self.ledger_idx:
            from foreclosure_scraper.verification.core import row_keys
            try:
                keys = row_keys(rec)
            except Exception:  # noqa: BLE001 - an odd row has no key
                keys = []
        verdicts = row_verdicts(rec, self.ledger_idx, keys) if (self.ledger_idx or raw.get("verification")) else {}
        pos = positive_columns(rec, owner, verdicts)
        rules = row_rules(rec, raw, owner)
        app = applicable_columns(rec, rules)
        chk = checked_columns(rec, pos, verdicts)
        for c in owner:
            self.owner[key][c] += 1
        for c in app:
            self.app[key][c] += 1
        for c in pos & app:
            self.pos[key][c] += 1
        for c in chk & app:
            self.chk[key][c] += 1
        kind = row_kind(rec)
        self.k_rows[kind] += 1
        for c in app:
            self.k_app[kind][key][c] += 1
        for c in pos & app:
            self.k_pos[kind][key][c] += 1
        for c in chk & app:
            self.k_chk[kind][key][c] += 1
        # jail_booking_new is written by match_cross_county(), which permanently skips a hit
        # landing in the SAME county as the roster that produced it ("same-county lane's job",
        # enrichment_jail_bookings.py) -- so this hit's OWN county_key(rec) (the home county the
        # matched owner's OTHER property sits in) is never the roster county, by construction.
        # The stamp carries the roster's own identity (state/county) separately; attribute the
        # hit there too so roll_up() can tell "this county's roster produced a real hit" apart
        # from "no row anywhere shows one" without relying on the home county's own app/pos/chk
        # (see 2026-11-16 fix, project_jail_booking_new_ran_detector_fix).
        jbn = raw.get("jail_booking_new")
        if isinstance(jbn, dict) and jbn:
            rk = (str(jbn.get("state") or "").strip().upper(), canonical_county(jbn.get("county")))
            if rk[0] and rk[1]:
                self.jbn_roster_hits[rk] += 1
        # verification depth, for hit rows of columns that have a ledger
        sig_applies: dict[str, str] = {}
        for v in self.verifiers:
            if v.signal in sig_applies and sig_applies[v.signal] == "live":
                continue
            try:
                ok = v.applies(rec)
            except Exception:  # noqa: BLE001 - a verifier that chokes on a row covers nothing
                ok = False
            if ok:
                sig_applies[v.signal] = "wall" if v.wall else "live"
        for c in pos & app:
            sigs = ledger_signals(SPECS[c])
            if not sigs:
                continue
            if c == "atty_tax_verified_confirmed":
                continue
            # a column may name several verifier signals ("a|b"): the best verdict of any of them
            vds = [verdicts.get(sg) for sg in sigs]
            vd = next((v for v in vds if v in DECISIVE), None) or next((v for v in vds if v), None)
            if vd:
                self.v_any[key][c] += 1
            if vd in DECISIVE:
                self.v_dec[key][c] += 1
            if vd == "confirmed":
                self.v_conf[key][c] += 1
            kinds = {sig_applies.get(sg) for sg in sigs}
            if "live" in kinds:
                self.v_applies[key][c] += 1
            elif "wall" in kinds:
                self.v_wall[key][c] += 1
        src = str(rec.get("source") or "")
        self.slug_county[(src, key)] += 1
        self.slug_lt[(src, str(rec.get("listing_type")))] += 1
        self.slug_rows[src] += 1
        if key[1] == UNKNOWN:
            self.unknown_sources[(key[0], src)] += 1
        # correctness
        for name in row_invariants(rec, self.today):
            self.inv[name][key] += 1
        pid = rec.get("parcel_id")
        if pid:
            self.shapes[key][parcel_shape(pid)] += 1
            from foreclosure_scraper.models import _normalize_parcel
            np_ = _normalize_parcel(pid)
            if np_:
                hk = _h(f"{key[0]}|{key[1]}|{np_}")
                self.parcels[hk] = self.parcels.get(hk, 0) + 1
        ph = raw.get("owner_phone")
        if isinstance(ph, dict) and ph.get("phone"):
            d = re.sub(r"\D", "", str(ph["phone"]))[-10:]
            hp = _h(d)
            ho = _h(_norm(rec.get("owner_name")))
            prev = self.phone_owner.get(hp)
            if prev is None:
                self.phone_owner[hp] = (ho, 1)
            elif prev[0] != ho:
                self.phone_owner[hp] = (prev[0], prev[1] + 1)
            self.phone_rows[hp] += 1
            self.phone_source[str(ph.get("source"))] += 1


# =============================================================================================
# Roll-up, classification, outputs
# =============================================================================================

def pct(a: float, b: float) -> float:
    return round(100.0 * a / b, 2) if b else 0.0


NEXT_ACTION = {
    ("sourced-not-built", "rod"): "build a register adapter for {where}",
    ("sourced-not-built", "probate"): "add a probate reader for {where}",
    ("sourced-not-built", "tax"): "add a tax-roll reader for {where}",
    ("sourced-not-built", "assessor"): "add a property-card (CAMA) reader for {where}",
    ("sourced-not-built", "gis"): "add the county parcel layer ({where}) to parcel_cache",
    ("sourced-not-built", "gis_legal"): "read the legal-description field from {where}",
    ("sourced-not-built", "gis_deed"): "read deed book/page from {where}",
}


def next_action(cls: str, col: str, spec: Spec, where: str, wall: str, crec: Optional[dict], missing: int,
                ran: bool = True) -> str:
    if cls == "not applicable":
        return "none"
    if cls.startswith("walled"):
        lane = (crec or {}).get("manual_lane") if spec.family in ("rod", "probate", "tax", "gis_legal",
                                                                    "gis_deed", "assessor") else None
        if lane:
            return "manual lane: " + str(lane)[:140]
        return f"human lane or a lawful source: {where or wall}"[:160]
    if spec.family == "email" and not cls.startswith("walled"):
        return "no free owner-email source: e-mails come only from notices and filings; research a lawful source"
    if cls == "built-but-low-yield":
        prod = ", ".join(Path(p).stem for p in spec.producers[:2]) or "existing enrichers"
        if spec.kind == "field":
            return f"backfill {col} for the {missing:,} applicable rows without it ({prod})"
        if spec.scope in ("county", "state", "feed") and not ran:
            return (f"code covers this county ({prod}) but nothing landed here: run it for this county and "
                    f"stamp 'screened, none found' so {missing:,} rows count as checked")[:200]
        if spec.scope == "derived":
            return f"{missing:,} rows lack the inputs {col} is computed from: fill the inputs, then recompute"
        return f"screen the {missing:,} unchecked rows ({prod}); write a negative result per row"
    if cls == "sourced-not-built":
        t = NEXT_ACTION.get((cls, spec.family))
        if t:
            return t.format(where=where or "the county portal")[:160]
        return f"build {col} for this county from {where or 'the known source'}"[:160]
    return f"research a free source for {col} in this county"


#: fill columns whose per-row 'screened, none found' verdict (gis_fill.verdict_columns) counts as checked
GIS_FILL_VERDICT_COLS = frozenset({"atty_deed_ref", "atty_legal_description", "assessed_value", "lot_size"})


def fill_verdict_class(st: str, co: str, col: str, cls: Optional[str]) -> Optional[str]:
    """A fill cell that ENDS as a verdict (gis_fill.VERDICTS: the county's only source is behind a bot check, or
    no free source exists) reads walled / no source known instead of built-but-low-yield. Pure."""
    if cls is None or not cls.startswith("built-but-low-yield"):
        return cls
    from foreclosure_scraper import gis_fill as _gf
    v = _gf.verdict_for(st, co, col)
    if not v:
        return cls
    return "walled (Cloudflare check on the county property card)" if v[0] == "walled" else "no source known"


#: 2026-10-21: without this, a cell this project has already live-verified as having NO real
#: path forward (not "haven't looked yet" -- "looked, confirmed nothing's there") keeps
#: re-appearing as "sourced-not-built"/"walled"/"no source known" on every regeneration,
#: costing real re-investigation time to re-derive the same answer (see memory:
#: feedback_check_before_reinvestigating.md, the exact complaint this fixes). Loaded once per
#: process, not per-cell -- this file is small and read-only after load.
_DECLINED_REGISTRY_PATH = REPO / "docs" / "gap_matrix" / "declined_registry.json"
_declined_registry_cache: Optional[dict[tuple[str, Optional[str], str], str]] = None


def _load_declined_registry() -> dict[tuple[str, Optional[str], str], str]:
    global _declined_registry_cache
    if _declined_registry_cache is not None:
        return _declined_registry_cache
    reg: dict[tuple[str, Optional[str], str], str] = {}
    try:
        data = json.loads(_DECLINED_REGISTRY_PATH.read_text())
        for e in data.get("entries", ()):
            reg[(e["state"], e.get("county"), e["column"])] = e["reason"]
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        pass
    _declined_registry_cache = reg
    return reg


def declined_override(st: str, co: str, col: str, cls: Optional[str]) -> Optional[str]:
    """A county-specific entry wins over a state-wide (county=None) one for the same column.
    Only overrides an "opportunity-shaped" class (sourced-not-built / walled / no source known)
    -- NEVER built-but-low-yield (code+data already exist there, which would directly
    contradict a declined entry; that mismatch is a sign the entry is stale, not something to
    paper over) or not applicable/None. Pure except for the lazily-cached file read."""
    if cls is None or cls == "not applicable" or cls.startswith("built-but-low-yield"):
        return cls
    reg = _load_declined_registry()
    reason = reg.get((st, co, col)) or reg.get((st, None, col))
    if not reason:
        return cls
    return f"declined ({reason})"[:300]


def classify_cell(spec: Spec, app: int, target: int, ran: bool, built: str, src: tuple[str, str, str]) -> Optional[str]:
    """The cell's gap class, or None when it is at 100% of its target. Pure."""
    if app == 0:
        return "not applicable"
    if target >= app:
        return None
    status, wall, _ = src
    if ran:
        return "built-but-low-yield"
    if built == "code" and status != "walled":
        return "built-but-low-yield"
    if status == "walled":
        return f"walled ({wall})"
    if status == "free":
        return "sourced-not-built"
    return "no source known"


def roll_up(cube: Cube, matrix: dict, code_counties: dict[str, set], screens: Optional[dict] = None,
            reads: Optional[dict] = None) -> dict:
    """screens: a screen ledger (foreclosure_scraper.screen_ledger, docs/screen_ledger.json) of the
    run that wrote the board. A county/state/feed-scope cell it records as screened RAN even with
    no hit on the board ('screened, none found'); a county-roster row column it records (the tax
    family) counts every applicable row as checked."""
    from foreclosure_scraper import screen_ledger as SL
    counties = sorted(cube.rows, key=lambda k: (k[0], k[1] == UNKNOWN, k[1]))
    # feeds: which slugs emit each listing type, and where they have rows
    lt_slugs: dict[str, set[str]] = defaultdict(set)
    for (slug, lt), n in cube.slug_lt.items():
        lt_slugs[lt].add(slug)
    slug_where: dict[str, set] = defaultdict(set)
    for (slug, key), n in cube.slug_county.items():
        slug_where[slug].add(key)
    state_hits: dict[str, Counter] = defaultdict(Counter)
    for key in counties:
        for c, n in cube.pos[key].items():
            state_hits[c][key[0]] += n
    # median hit rate per (column, state) among counties where the feed/roster ran: an
    # estimate of what a county that is blind would hold
    rates: dict[tuple[str, str], list[float]] = defaultdict(list)
    cells: dict[tuple, dict] = {}
    for key in counties:
        st, co = key
        crec = matrix.get(key)
        for col, spec in SPECS.items():
            app = cube.app[key][col]
            pos = cube.pos[key][col]
            chk = cube.chk[key][col]
            if spec.scope == "feed":
                lt = LISTING_TYPE_COLS[col]
                ran = any(key in slug_where[s] for s in lt_slugs.get(lt, ()))
            elif spec.scope == "state":
                ran = state_hits[col][st] > 0
            else:
                ran = pos > 0 or chk > 0
            # jail_booking_new (2026-11-16 fix): match_cross_county() never lets a hit land in
            # the SAME county as the roster that produced it (enrichment_jail_bookings.py's own
            # "same-county lane's job" skip) -- so pos/chk above, keyed on the HIT ROW's own
            # county, can never be >0 from THIS county's own roster, no matter how many genuine
            # cross-county hits it produces or how many times it has been fetched (confirmed
            # live: of 91 real hits on the board across 29 roster counties, zero have home
            # county == roster county -- a board-wide undercount, not a York/Stokes- or
            # first-fetch-specific quirk). cube.jbn_roster_hits is keyed by the hit's OWN
            # embedded roster identity (raw.jail_booking_new["state"]/["county"]), so a count
            # there is real evidence this county's own roster ran and found at least one
            # middle-corroborated hit elsewhere -- independent of where it landed. A roster that
            # ran and genuinely found nothing still reads ran=False here (same as any other
            # "ran but silent" county-scope roster: there is no on-board stamp distinguishing
            # that from "never attempted" for this cross-county lane, same as the detector's
            # general limitation elsewhere -- not fixed by this change).
            if col == "jail_booking_new":
                ran = ran or cube.jbn_roster_hits.get(key, 0) > 0
            scr = bool(screens) and co != UNKNOWN and SL.screened(screens, col, st, co)
            # a read record (foreclosure_scraper.read_records): dated proof that a standing lane
            # read this county's whole source. Same effect as a screen-ledger entry, and only for
            # the columns read_records allows.
            read = (reads or {}).get((col, st, co))
            if read is not None:
                scr = True
            if scr and spec.kind == "signal" and (spec.scope in ("county", "state", "feed")
                                                  or col in SL.COUNTY_ROSTER_ROW_COLUMNS):
                ran = True
            target = cell_target(spec, col, app, pos, chk, ran, scr)
            if spec.statewide and dict(spec.statewide).get(st):
                built = "ran" if ran else "code"
            elif ran:
                built = "ran"
            elif (st, co) in code_counties.get(col, set()):
                built = "code"
            else:
                built = "no"
            src = source_status(spec, st, crec, col) if co != UNKNOWN else ("unknown", "", "county unknown")
            cells[(st, co, col)] = dict(app=app, pos=pos, chk=chk, target=target, ran=ran, built=built, src=src,
                                        screened=scr, read_record=read,
                                        v_any=cube.v_any[key][col], v_dec=cube.v_dec[key][col],
                                        v_conf=cube.v_conf[key][col], v_applies=cube.v_applies[key][col],
                                        v_wall=cube.v_wall[key][col])
            if ran and app and spec.kind == "signal":
                rates[(col, st)].append(pos / app)
    med = {k: statistics.median(v) for k, v in rates.items() if v}
    gaps = []
    for (st, co, col), c in cells.items():
        spec = SPECS[col]
        crec = matrix.get((st, co))
        if co == UNKNOWN:
            cls = "built-but-low-yield" if c["app"] else "not applicable"
            if c["app"] and c["target"] >= c["app"]:
                cls = None
        else:
            cls = classify_cell(spec, c["app"], c["target"], c["ran"], c["built"], c["src"])
            cls = fill_verdict_class(st, co, col, cls)
            cls = declined_override(st, co, col, cls)
        c["class"] = cls
        if cls is None:
            continue
        missing = max(c["app"] - c["target"], 0)
        est = missing
        if spec.scope == "feed" and not c["ran"]:
            est = round(med.get((col, st), 0.0) * cube.rows[(st, co)])
        action = ("resolve the county (zip / lat-lon / city) before any county check can run"
                  if co == UNKNOWN and cls != "not applicable"
                  else next_action(cls, col, spec, c["src"][2], c["src"][1], crec, missing, c["ran"]))
        gaps.append(dict(state=st, county=co, column=col, layer="fill" if spec.kind == "field" else "check",
                         kind=spec.kind, scope=spec.scope, applicable=c["app"], target=c["target"],
                         pct=pct(c["target"], c["app"]), est_rows_affected=est, gap_class=cls,
                         next_action=action, source=c["src"][2], built=c["built"], ran=c["ran"],
                         matrix_ref=f"county_records_matrix.json#{st}/{co}" if crec else ""))
        c["est"] = est
    # the verification layer: hit rows of a ledger-backed column without a decisive verdict.
    # 2026-11-16 fix: this loop only ever reaches a cell when c["pos"] > 0 (the `continue` just
    # above requires it) -- i.e. a REAL hit row already exists on the board for this (state,
    # county, column). Its last two branches used to read "sourced-not-built"/"no source known",
    # the SAME strings layer `check` uses to mean "no code reads this signal here" -- textually
    # indistinguishable from that, even though a real hit row is the very thing that put this
    # cell in this loop at all. Live-confirmed (SC heir_estate, 20 counties: Colleton 1,817 real
    # published rows, Sumter 1,339, Berkeley 716, ... matching c["est"]/est_rows_affected almost
    # exactly) that this is not a rare edge case: it is what EVERY cell in this branch looks like,
    # because the branch cannot be reached any other way. The real cause there is heir_roll.py's
    # own HEIR_SOURCE allowlist naming only nc_heir_estate_parcels.py, never the later (2026-10-19)
    # counties_sc.sc_heir_estate_parcel_cache.py, so c["v_applies"] stays 0 for every one of those
    # rows and this loop falls through past the one branch that would read "built-but-low-yield".
    # `built-not-verified` says plainly what is actually true here: the signal is built and ran
    # (real hits exist), nothing here is unsourced -- only verification coverage is missing.
    for (st, co, col), c in cells.items():
        spec = SPECS[col]
        if not spec.ledger or col == "atty_tax_verified_confirmed" or c["pos"] == 0:
            continue
        if c["v_dec"] >= c["pos"]:
            continue
        missing = c["pos"] - c["v_dec"]
        vsrc = c["src"]
        if spec.verify_family:
            import dataclasses
            vsrc = source_status(dataclasses.replace(spec, family=spec.verify_family, statewide=(), sources=(),
                                                     walls=()), st, matrix.get((st, co)))
        if c["v_applies"] > 0:
            cls, act = "built-but-low-yield", f"run the {spec.ledger.replace('|', ' / ')} sweep over the {missing:,} unverified hit rows"
        elif c["v_wall"] > 0:
            cls, act = "walled (verifier is a declared wall)", f"human lane for {spec.ledger} in this county"
        elif vsrc[0] == "walled":
            cls, act = f"walled ({vsrc[1]})", f"human lane for {spec.ledger}: {vsrc[2]}"[:160]
        elif vsrc[0] == "free":
            cls, act = "built-not-verified", f"write a {spec.ledger} verifier for this county ({vsrc[2]})"[:160]
        else:
            cls, act = "built-not-verified (source status unknown)", f"find an authoritative page to verify {spec.ledger} here"
        cls = declined_override(st, co, col, cls)
        gaps.append(dict(state=st, county=co, column=col, layer="verify", kind=spec.kind, scope=spec.scope,
                         applicable=c["pos"], target=c["v_dec"], pct=pct(c["v_dec"], c["pos"]),
                         est_rows_affected=missing, gap_class=cls, next_action=act, source=vsrc[2],
                         built=c["built"], ran=c["ran"],
                         matrix_ref=f"county_records_matrix.json#{st}/{co}" if matrix.get((st, co)) else ""))
    gaps.sort(key=lambda g: (-g["est_rows_affected"], g["state"], g["county"], g["column"]))
    return dict(counties=counties, cells=cells, gaps=gaps, median_rates=med)


INVARIANTS = ("county_blank", "county_not_in_state", "county_noncanonical_spelling", "zip_not_in_state",
              "latlon_outside_state", "parcel_junk", "owner_name_looks_like_address", "owner_name_equals_mailing",
              "situs_was_owner_mailing", "arv_nonpositive", "arv_over_5m", "arv_over_5x_assessed",
              "arv_under_0.2x_assessed", "arv_over_1000_per_sqft", "arv_under_15_per_sqft", "sale_date_impossible",
              "first_seen_after_last_seen", "last_seen_in_future", "year_built_impossible",
              "upset_deadline_before_sale", "redemption_before_sale", "last_sale_in_future",
              "phone_not_10_digits", "phone_bad_area_or_exchange", "phone_fictional_555", "phone_repeated_digit")


def correctness(cube: Cube) -> dict:
    inv = {k: dict(total=sum(cube.inv[k].values()) if k in cube.inv else 0,
                   by_state=_by_state(cube.inv[k]) if k in cube.inv else {})
           for k in sorted(set(INVARIANTS) | set(cube.inv))}
    # parcel format by county: the shapes that cover 95% of the county's parcels; the rest off-pattern
    shape_out = {}
    for key, sh in cube.shapes.items():
        tot = sum(sh.values())
        acc, keep = 0, []
        for s, n in sh.most_common():
            if acc >= 0.95 * tot:
                break
            keep.append(s)
            acc += n
        off = tot - acc
        shape_out[f"{key[0]}|{key[1]}"] = dict(parcels=tot, shapes=len(sh), top=sh.most_common(3),
                                               off_pattern=off, off_pct=pct(off, tot))
    dup_groups = sum(1 for v in cube.parcels.values() if v > 1)
    dup_rows = sum(v for v in cube.parcels.values() if v > 1)
    shared = [(h, o) for h, o in cube.phone_owner.items() if o[1] >= 3]
    return dict(
        invariants=inv,
        parcel_format=dict(off_pattern_rows=sum(v["off_pattern"] for v in shape_out.values()),
                           worst=sorted(((k, v["off_pattern"], v["off_pct"], v["shapes"]) for k, v in shape_out.items()
                                         if v["off_pattern"]), key=lambda x: -x[1])[:25],
                           by_county=shape_out),
        duplicate_parcels=dict(groups=dup_groups, rows=dup_rows, distinct_parcels=len(cube.parcels)),
        phones=dict(rows_with_phone=sum(cube.phone_rows.values()), distinct_phones=len(cube.phone_rows),
                    phones_shared_by_3plus_owner_names=len(shared),
                    rows_on_those_phones=sum(cube.phone_rows[h] for h, _ in shared),
                    by_source=dict(cube.phone_source.most_common())),
        unknown_county_by_source=[(f"{st}|{s}", n) for (st, s), n in cube.unknown_sources.most_common(15)],
    )


def _by_state(c: Counter) -> dict:
    out: Counter = Counter()
    for (st, _), n in c.items():
        out[st] += n
    return dict(out)


def read_baseline(path: Optional[Path]) -> dict[tuple[str, str], dict]:
    if not path or not Path(path).exists():
        return {}
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            co = (r.get("County") or "").strip()
            out[((r.get("State") or "").upper(), UNKNOWN if co.upper() in ("", UNKNOWN) else canonical_county(co))] = r
    return out


def write_csvs(out_dir: Path, stamp: str, cube: Cube, roll: dict, baseline: dict,
               baseline_label: str = "2026-10-01") -> dict[str, Path]:
    paths = {}
    head = ["State", "County", "Rows"]
    p = out_dir / f"county_signal_coverage_{stamp}.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head + OWNER_COLUMNS)
        for key in roll["counties"]:
            n = cube.rows[key]
            w.writerow([key[0], key[1], n] + [pct(cube.owner[key][c], n) for c in OWNER_COLUMNS])
    paths["same_shape"] = p
    p = out_dir / f"county_signal_coverage_{stamp}_plus_attorney.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(head + OWNER_COLUMNS + ATTY_COLUMNS)
        for key in roll["counties"]:
            n = cube.rows[key]
            w.writerow([key[0], key[1], n] + [pct(cube.owner[key][c], n) for c in OWNER_COLUMNS]
                       + [pct(cube.pos[key][c], n) for c in ATTY_COLUMNS])
    paths["plus_attorney"] = p
    if baseline:
        p = out_dir / f"county_signal_coverage_delta_{baseline_label}_to_{stamp}.csv"
        with open(p, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["State", "County", f"Rows_{baseline_label}", f"Rows_{stamp}", "Rows_delta"]
                       + [f"{c}_pp" for c in OWNER_COLUMNS])
            keys = list(roll["counties"]) + [k for k in baseline if k not in cube.rows]
            for key in keys:
                b = baseline.get(key, {})
                n = cube.rows.get(key, 0)
                bn = int(float(b.get("Rows") or 0)) if b else 0
                row = [key[0], key[1], bn, n, n - bn]
                for c in OWNER_COLUMNS:
                    now = pct(cube.owner[key][c], n) if n else 0.0
                    then = float(b.get(c) or 0.0) if b else 0.0
                    row.append(round(now - then, 2))
                w.writerow(row)
        paths["delta"] = p
    p = out_dir / f"gap_list_{stamp}.csv"
    cols = ["state", "county", "column", "layer", "kind", "scope", "applicable", "target", "pct",
            "est_rows_affected", "gap_class", "next_action", "source", "built", "ran", "matrix_ref"]
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for g in roll["gaps"]:
            w.writerow([g[c] for c in cols])
    paths["gap_list"] = p
    return paths


def by_row_kind(cube: Cube, roll: dict) -> dict:
    """The matrix's cells split by the kind of row they sit on. Same credit rule as the cell
    (cell_target, with the cell's own ran/screened), so the kinds add up to the first headline.
    achievable leaves out cells the matrix classes as walled, declined or no source known."""
    out = {}
    for kind in ROW_KINDS:
        tot = Counter()
        cols: dict[str, Counter] = defaultdict(Counter)
        for (st, co, col), c in roll["cells"].items():
            app = cube.k_app[kind][(st, co)][col]
            if not app:
                continue
            tot["cells"] += app
            if str(c.get("class") or "").startswith(NOT_ACHIEVABLE_CLASSES):
                tot["not_achievable"] += app
                continue
            tgt = min(app, cell_target(SPECS[col], col, app, cube.k_pos[kind][(st, co)][col],
                                       cube.k_chk[kind][(st, co)][col], c["ran"], c.get("screened", False)))
            tot["achievable"] += app
            tot["filled"] += tgt
            cols[col]["achievable"] += app
            cols[col]["remaining"] += app - tgt
        out[kind] = dict(label=ROW_KIND_LABELS[kind], rows=cube.k_rows[kind], cells=tot["cells"],
                         not_achievable=tot["not_achievable"], achievable=tot["achievable"],
                         filled=tot["filled"], filled_pct=pct(tot["filled"], tot["achievable"]),
                         remaining=tot["achievable"] - tot["filled"],
                         columns={c: dict(v) for c, v in sorted(cols.items())})
    return out


def monitoring_line(headline: dict, with_credit: dict, since: Optional[str], cells_covered: int) -> dict:
    """The second line: the property-row figure with monitoring credit added, and what it adds.
    `moved_from_not_achievable` is the part of the added cells that the headline leaves out of
    its achievable total (classed no source or declined for the county's own roster)."""
    h, w = headline.get("property") or {}, with_credit.get("property") or {}
    return dict(
        label=f"including jail monitoring credit started {since}" if since else "including monitoring credit",
        since=since, county_columns=cells_covered,
        property=dict(achievable=w.get("achievable", 0), filled=w.get("filled", 0),
                      filled_pct=w.get("filled_pct", 0), remaining=w.get("remaining", 0)),
        cells_added=w.get("filled", 0) - h.get("filled", 0),
        moved_from_not_achievable=w.get("achievable", 0) - h.get("achievable", 0),
        note="These owners are compared with new jail bookings in other counties from the start date "
             "onward. They were not checked back to October. Not part of the headline.")


def property_closing_rate(now: dict, prev: Optional[dict]) -> dict:
    """Cells per day by which the remaining count on PROPERTY rows fell between two matrices.
    now / prev are the summary blocks of two gap_matrix_*.json files. None when the earlier
    matrix has no row-kind split (any matrix written before 2026-12-22) or the two were
    less than an hour apart (by board_as_of, else generated_at)."""
    cur = ((now.get("row_kinds") or {}).get("property") or {})
    old = (((prev or {}).get("row_kinds") or {}).get("property") or {})
    if not cur or not old:
        return dict(per_day=None, note="no earlier matrix with a row-kind split to compare against")
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    # board_as_of: the time the measured board is from. It differs from generated_at when an
    # old board snapshot is measured later (--as-of).
    t_now, t_prev = (x.get("board_as_of") or x["generated_at"] for x in (now, prev))
    days = (datetime.strptime(t_now, fmt) - datetime.strptime(t_prev, fmt)).total_seconds() / 86400
    if days < 1 / 24:
        return dict(per_day=None, note="the two boards are less than an hour apart")
    fell = old["remaining"] - cur["remaining"]
    per_day = fell / days
    return dict(per_day=round(per_day), days_between=round(days, 2), previous_generated_at=t_prev,
                previous_remaining=old["remaining"], remaining=cur["remaining"],
                achievable_added=cur["achievable"] - old["achievable"],
                days_to_zero=round(cur["remaining"] / per_day, 1) if per_day > 0 else None,
                note="remaining fell" if fell > 0 else "remaining did not fall")


def previous_matrix(out_dir: Path, stamp: str) -> Optional[Path]:
    """The newest gap_matrix_<date>.json in out_dir dated before `stamp`."""
    older = sorted(p for p in out_dir.glob("gap_matrix_????-??-??.json") if p.stem[-10:] < stamp)
    return older[-1] if older else None


def summarize(cube: Cube, roll: dict, baseline: dict, ledger_counts: dict, samples: Optional[dict]) -> dict:
    cells = roll["cells"]
    per_col = {}
    for col, spec in SPECS.items():
        agg = Counter()
        st_agg: dict[str, Counter] = defaultdict(Counter)
        for key in roll["counties"]:
            c = cells[(key[0], key[1], col)]
            for k in ("app", "pos", "chk", "target", "v_dec", "v_any", "v_conf"):
                agg[k] += c[k]
                st_agg[key[0]][k] += c[k]
            if key[1] == UNKNOWN:
                continue
            agg["counties_applicable"] += c["app"] > 0
            agg["counties_source_known"] += c["src"][0] == "free"
            agg["counties_walled"] += c["src"][0] == "walled"
            agg["counties_built"] += c["built"] in ("ran", "code")
            agg["counties_ran"] += c["ran"]
            agg["counties_verified"] += c["v_dec"] > 0
            agg["counties_at_target"] += c["app"] > 0 and c["target"] >= c["app"]
        all_rows = sum(cube.rows.values())
        per_col[col] = dict(kind=spec.kind, scope=spec.scope, family=spec.family, ledger=spec.ledger,
                            doc=spec.doc, ambiguity=spec.ambiguity,
                            pct_rows_10_01_def=pct(sum(cube.owner[k][col] for k in roll["counties"]), all_rows)
                            if col in OWNER_COLUMNS else None,
                            applicable=agg["app"], hits=agg["pos"], checked=agg["chk"], target=agg["target"],
                            target_pct=pct(agg["target"], agg["app"]), hit_pct_of_applicable=pct(agg["pos"], agg["app"]),
                            verified_decisive=agg["v_dec"], verified_confirmed=agg["v_conf"],
                            by_state={s: dict(applicable=v["app"], target_pct=pct(v["target"], v["app"]),
                                              hit_pct=pct(v["pos"], v["app"])) for s, v in st_agg.items()},
                            **{k: agg[k] for k in ("counties_applicable", "counties_source_known", "counties_walled",
                                                   "counties_built", "counties_ran", "counties_verified",
                                                   "counties_at_target")})
    named = {k for k in cube.rows if k[1] != UNKNOWN}
    expected = {(st, c) for st, names in STATE_COUNTIES.items() for c in names}
    gaps = roll["gaps"]
    cls_counts = Counter(re.sub(r" \(.*", "", g["gap_class"]) for g in gaps)
    # the 146 x 82 grid itself: one class per (county, column) cell, fill/check layer (the gap
    # entries above also hold verify-layer entries, so they are not a count of cells)
    cell_counts = Counter(re.sub(r" \(.*", "", c.get("class") or "at target")
                          for (st, co, col), c in roll["cells"].items() if co != UNKNOWN)
    cls_rows = Counter()
    for g in gaps:
        cls_rows[re.sub(r" \(.*", "", g["gap_class"])] += g["est_rows_affected"]
    return dict(
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        board_rows=sum(cube.rows.values()),
        rows_by_state=_by_state(cube.rows),
        counties_on_board=len(named), counties_expected=len(expected),
        counties_missing=sorted(f"{s}|{c}" for s, c in expected - named),
        extra_jurisdictions=sorted(f"{s}|{c}" for s, c in named - expected),
        unknown_county_rows={st: cube.rows.get((st, UNKNOWN), 0) for st in ("NC", "SC")},
        baseline_unknown_rows={st: int(float(baseline.get((st, UNKNOWN), {}).get("Rows") or 0)) for st in ("NC", "SC")}
        if baseline else {},
        columns=per_col,
        # not credit: rows whose only deed-office work is a search by owner name (raw.rod_candidates)
        rod_searched_by_name_not_bound=dict(total=sum(cube.name_searched.values()),
                                            by_state={st: sum(n for (s, _), n in cube.name_searched.items() if s == st)
                                                      for st in ("NC", "SC")},
                                            by_county={f"{s}|{c}": n for (s, c), n in sorted(cube.name_searched.items())}),
        row_kinds=by_row_kind(cube, roll),
        gap_class_counts=dict(cls_counts), gap_class_rows=dict(cls_rows), cell_class_counts=dict(cell_counts),
        ledger_entries_by_county=ledger_counts,
        median_hit_rate_where_ran={f"{c}|{s}": round(v, 5) for (c, s), v in roll["median_rates"].items()},
        top_sources=cube.slug_rows.most_common(30),
        source_samples=samples or {},
    )


def is_checkpoint(path: Path) -> bool:
    """A checkpoint directory (data/checkpoint: board.json.gz + manifest.json), or its board.json.gz."""
    p = Path(path)
    if p.is_file() and p.name == "board.json.gz":
        p = p.parent
    return p.is_dir() and (p / "board.json.gz").is_file() and (p / "manifest.json").is_file()


def board_rows(board: Path):
    """The rows to measure, one at a time. A published board (docs/listings.json.gz or a docs/
    directory) streams with the comps sidecar merged; a CHECKPOINT directory streams the rows it
    would publish, through board_selfcheck's reader (validated to a Listing, web_artifact._to_dict),
    exactly as compare_boards.py --candidate and audit_suite.py --checkpoint read it."""
    from foreclosure_scraper.board_stream import iter_board_rows_with_detail
    p = Path(board)
    if is_checkpoint(p):
        sd = str(Path(__file__).resolve().parent)
        if sd not in sys.path:
            sys.path.insert(0, sd)
        import board_selfcheck as BS
        yield from BS._checkpoint_rows(p if p.is_dir() else p.parent)
        return
    if p.is_dir():
        p = p / "listings.json.gz"
    yield from iter_board_rows_with_detail(p, keys=("comps",))


def run(board: Path, limit: Optional[int], use_verifiers: bool, today: date,
        exclude_source: str = "") -> Cube:
    """`exclude_source`: leave out rows whose source contains this text (a what-if run, e.g. the
    Greenville unpaid-tax layer). Write a what-if run to its own --out-dir."""
    idx, _ = load_ledger_index()
    vers = []
    if use_verifiers:
        from foreclosure_scraper.verification.registry import discover
        vers = discover()
    cube = Cube(today=today, ledger_idx=idx, verifiers=vers)
    t0 = time.time()
    for rec in board_rows(board):
        if exclude_source and exclude_source in str(rec.get("source") or ""):
            continue
        cube.add(rec)
        if cube.n % 50000 == 0:
            print(f"  ...{cube.n:,} rows ({time.time() - t0:.0f}s)", file=sys.stderr)
        if limit and cube.n >= limit:
            break
    print(f"  pass done: {cube.n:,} rows in {time.time() - t0:.0f}s", file=sys.stderr)
    return cube


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--board", default=str(REPO / "docs" / "listings.json.gz"),
                    help="docs/listings.json.gz, a board directory, or a checkpoint directory "
                         "(board.json.gz + manifest.json, read as compare_boards.py reads it)")
    ap.add_argument("--out-dir", default=str(REPO / "docs" / "gap_matrix"))
    ap.add_argument("--date", default=date.today().isoformat())
    ap.add_argument("--baseline", default=str(REPO / "docs" / "gap_matrix" / "county_signal_coverage_2026-10-01_baseline.csv"))
    ap.add_argument("--baseline-label", default="2026-10-01",
                    help="the baseline's date, for the delta file's name and header")
    ap.add_argument("--matrix", default=str(REPO / "docs" / "county_records" / "county_records_matrix.json"))
    ap.add_argument("--desktop", default="", help="also copy the coverage CSVs here")
    ap.add_argument("--samples", default="", help="JSON of source-page sample results (counts only) to embed")
    ap.add_argument("--screens", default=str(REPO / "docs" / "screen_ledger.json"),
                    help="the screen ledger of the run that wrote the board ('' = none); "
                         "ignored when older than screen_ledger.MAX_AGE_DAYS")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-verifiers", action="store_true")
    ap.add_argument("--read-records", default=str(REPO / "docs" / "read_records"),
                    help="folder of read records (*.jsonl) written by standing lanes ('' = none)")
    ap.add_argument("--exclude-source", default="",
                    help="what-if: leave out rows whose source contains this text (use with --out-dir)")
    ap.add_argument("--as-of", default="",
                    help="the UTC time the board is from, YYYY-MM-DDTHH:MM:SSZ (default: now). Set it "
                         "when measuring an old board snapshot, so the closing rate uses the right dates")
    ap.add_argument("--previous", default="",
                    help="an earlier gap_matrix_<date>.json to measure the property-row closing rate "
                         "against (default: the newest one in --out-dir dated before --date)")
    a = ap.parse_args(argv)
    stamp = a.date
    today = date.fromisoformat(stamp)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    cube = run(Path(a.board), a.limit or None, not a.no_verifiers, today, a.exclude_source)
    matrix = load_matrix(Path(a.matrix))
    code = built_in_code()
    from foreclosure_scraper import screen_ledger as SL
    screens = SL.load(a.screens) if a.screens else {}
    # 2026-12-16 fix: a ledger older than SL.MAX_AGE_DAYS used to be discarded wholesale
    # (screens = {}), which silently re-classified every cell it would have credited as an
    # unchecked gap even though the ledger's own screens are real completed work, just not
    # recent. We now keep using it (best available evidence beats "assume nothing happened")
    # and record the staleness honestly instead of hiding it.
    screens_stale_days = None
    if screens and not SL.fresh(screens, today):
        ra = str(screens.get("run_at") or "")[:10]
        try:
            screens_stale_days = (today - date.fromisoformat(ra)).days
        except ValueError:
            screens_stale_days = None
        age = f"{screens_stale_days}d" if screens_stale_days is not None else "unknown age"
        print(f"  screen ledger {a.screens} is stale (run_at {screens.get('run_at')}, {age} old "
              f"vs {SL.MAX_AGE_DAYS}d max): using anyway, flagged as stale", file=sys.stderr)
    from foreclosure_scraper import read_records as RR
    rr_all, rr_bad = RR.load(a.read_records) if a.read_records else ([], [])
    reads = RR.index(rr_all, today)
    for b in rr_bad[:20]:
        print(f"  read record skipped: {b}", file=sys.stderr)
    # Two lines, not one (2026-12-22). A monitoring record (the cross-county jail comparison) says
    # a county's owners are compared with new bookings from its first pass onward; it does not
    # say they were checked back through the past. Everything in this matrix (cells, classes,
    # CSVs, the headline) is computed WITHOUT that credit; the credit is shown as a second line.
    reads_monitoring = {k: r for k, r in reads.items() if RR.is_monitoring(r)}
    reads_proven = {k: r for k, r in reads.items() if k not in reads_monitoring}
    roll = roll_up(cube, matrix, code, screens, reads_proven)
    baseline = read_baseline(Path(a.baseline)) if a.baseline else {}
    _, ledger_counts = load_ledger_index()
    samples = json.loads(Path(a.samples).read_text()) if a.samples and Path(a.samples).exists() else None
    summary = summarize(cube, roll, baseline, ledger_counts, samples)
    summary["board_as_of"] = a.as_of or summary["generated_at"]
    summary["read_records"] = dict(
        accepted=len(rr_all), skipped=len(rr_bad), cells_covered=len(reads),
        credited=[dict(column=c, state=st, county=co, read_at=r["read_at"], source=r["source"],
                       evidence=r["evidence"].get("type"), rows_compared=r.get("rows_compared"),
                       counted_in="second line (monitoring)" if RR.is_monitoring(r) else "headline",
                       applicable=roll["cells"].get((st, co, c), {}).get("app", 0))
                  for (c, st, co), r in sorted(reads.items())])
    if reads_monitoring:
        summary["with_monitoring_credit"] = monitoring_line(
            summary["row_kinds"], by_row_kind(cube, roll_up(cube, matrix, code, screens, reads)),
            RR.monitoring_since(reads_monitoring.values()), len(reads_monitoring))
    prev_path = Path(a.previous) if a.previous else previous_matrix(out, stamp)
    prev_summary = None
    if prev_path and prev_path.exists():
        try:
            prev_summary = json.loads(prev_path.read_text()).get("summary")
        except (OSError, ValueError):
            prev_summary = None
    summary["property_closing_rate"] = property_closing_rate(summary, prev_summary)
    corr = correctness(cube)
    paths = write_csvs(out, stamp, cube, roll, baseline, a.baseline_label)
    cell_head = ["state", "county", "column", "applicable", "hits", "checked", "target", "target_pct", "ran",
                 "built", "source_status", "source_wall", "source", "verified_any", "verified_decisive",
                 "verified_confirmed", "verifier_covers_hits", "screened", "gap_class"]
    cells = [[st, co, col, c["app"], c["pos"], c["chk"], c["target"], pct(c["target"], c["app"]), c["ran"],
              c["built"], c["src"][0], c["src"][1], c["src"][2], c["v_any"], c["v_dec"], c["v_conf"],
              c["v_applies"], c.get("screened", False), c.get("class")] for (st, co, col), c in roll["cells"].items()]
    gap_head = list(roll["gaps"][0].keys()) if roll["gaps"] else []
    doc = dict(schema="gap-matrix-v1", date=stamp, board=str(Path(a.board).name), summary=summary,
               baseline_label=a.baseline_label,
               board_kind=("the reconciled pre-publish checkpoint (data/checkpoint)" if is_checkpoint(Path(a.board))
                           else "the published board"),
               screen_ledger=dict(run_at=screens.get("run_at"), cells=screens.get("cells_screened", 0),
                                   stale_days=screens_stale_days) if screens else None,
               scopes=SCOPES, correctness=corr,
               rows_by_county={f"{k[0]}|{k[1]}": n for k, n in sorted(cube.rows.items())},
               cells=dict(header=cell_head, rows=cells),
               gaps=dict(header=gap_head, rows=[[g[h] for h in gap_head] for g in roll["gaps"]]),
               files={k: p.name for k, p in paths.items()})
    jp = out / f"gap_matrix_{stamp}.json"
    jp.write_text(json.dumps(doc, separators=(",", ":"), default=str))
    (out / "README.md").write_text(render_readme(doc, roll, cube))
    if a.desktop:
        d = Path(a.desktop).expanduser()
        for k in ("same_shape", "plus_attorney", "delta"):
            if k in paths:
                (d / paths[k].name).write_bytes(paths[k].read_bytes())
    print(json.dumps(dict(rows=summary["board_rows"], by_state=summary["rows_by_state"],
                          counties=summary["counties_on_board"], missing=summary["counties_missing"],
                          extra=summary["extra_jurisdictions"], unknown=summary["unknown_county_rows"],
                          gaps=len(roll["gaps"]), classes=summary["gap_class_counts"],
                          files=[p.name for p in paths.values()] + [jp.name, "README.md"])))
    return 0


# =============================================================================================
# README
# =============================================================================================

def _tbl(head: list[str], rows: list[list[Any]]) -> str:
    out = ["| " + " | ".join(head) + " |", "|" + "|".join("---" for _ in head) + "|"]
    for r in rows:
        out.append("| " + " | ".join(str(x) for x in r) + " |")
    return "\n".join(out)


def render_readme(doc: dict, roll: dict, cube: Cube) -> str:
    s = doc["summary"]
    c = doc["correctness"]
    cols = s["columns"]
    L: list[str] = []
    L.append(f"# Gap matrix {doc['date']}: columns x counties x check depth\n")
    L.append(f"Generated by `scripts/gap_matrix.py` from {doc.get('board_kind') or 'the published board'} (one read-only pass; "
             "counts only, no names, phones or private addresses). Data: "
             f"`gap_matrix_{doc['date']}.json`; CSVs: " + ", ".join(f"`{v}`" for v in doc["files"].values()) + ".\n")
    L.append("## Headline\n")
    L.append(f"- Board: **{s['board_rows']:,} rows** ({', '.join(f'{k} {v:,}' for k, v in s['rows_by_state'].items())}).")
    L.append(f"- Counties: {s['counties_on_board']} of {s['counties_expected']} on the board; missing: "
             f"{', '.join(s['counties_missing']) or 'none'}; extra jurisdictions: {', '.join(s['extra_jurisdictions']) or 'none'}.")
    bu = s.get("baseline_unknown_rows") or {}
    L.append("- Rows with no county (UNKNOWN), a gap in themselves: " + ", ".join(
        f"{st} {n:,} ({doc.get('baseline_label') or '10/1'}: {bu.get(st, 0):,})"
        for st, n in s["unknown_county_rows"].items()) + ".")
    L.append(f"- Columns: the owner's **73** from county_signal_coverage_FINAL.csv (2026-10-01) plus **9** attorney "
             f"columns (`atty_*`) = {len(ALL_COLUMNS)}.")
    L.append("- Gap cells by class (count / estimated rows affected; a row counts once per column it misses): " + "; ".join(
        f"{k} {v:,} / {s['gap_class_rows'].get(k, 0):,}" for k, v in sorted(s["gap_class_counts"].items())) + ".")
    cc = s.get("cell_class_counts") or {}
    L.append(f"- The grid ({sum(cc.values()):,} cells = named counties x {len(ALL_COLUMNS)} columns, fill/check layer; "
             "the gap entries above add verification-layer entries, so they are not cells): " + "; ".join(
                 f"{k} {v:,}" for k, v in sorted(cc.items())) + ".")
    sl = doc.get("screen_ledger")
    L.append("- Screen ledger ('screened, none found', `docs/screen_ledger.json`): " + (
        (f"run of {sl.get('run_at')}, {sl.get('cells', 0):,} (column, county) screens" + (
            f" -- **{sl.get('stale_days'):,} days stale, used anyway** (it is completed work, just not current; "
            "re-run the pipeline to refresh it)." if sl.get("stale_days") else ".")) if sl else
        "none for this board (written beside run_health.json from the next run on).") + "\n")
    rk = s.get("row_kinds") or {}
    if rk:
        L.append("## Second headline: the same cells, by kind of row\n")
        L.append("The numbers above count every row for every column that applies to it. A court filing with a "
                 "name and a case number but no property is counted for comps, bedrooms and lot size. This table "
                 "splits the same cells by the kind of row they sit on; the three lines add up to the total. "
                 "`achievable` leaves out cells classed walled, declined or no source known. `filled` is the "
                 "matrix's own credit (a value is present, or the row was checked).\n")
        tot = Counter()
        rows = []
        for k in ROW_KINDS:
            v = rk.get(k) or {}
            for f in ("rows", "achievable", "filled", "remaining"):
                tot[f] += v.get(f, 0)
            rows.append([ROW_KIND_LABELS[k], f"{v.get('rows', 0):,}", f"{v.get('achievable', 0):,}",
                         f"{v.get('filled', 0):,}", v.get("filled_pct", 0), f"{v.get('remaining', 0):,}"])
        rows.append(["all rows", f"{tot['rows']:,}", f"{tot['achievable']:,}", f"{tot['filled']:,}",
                     pct(tot["filled"], tot["achievable"]), f"{tot['remaining']:,}"])
        L.append(_tbl(["kind of row", "rows", "achievable cells", "filled", "filled %", "remaining"], rows))
        wm = s.get("with_monitoring_credit") or {}
        if wm:
            hp, wp = (rk.get("property") or {}), wm["property"]
            L.append(f"\nProperty rows, two lines. **Headline: {hp.get('filled_pct', 0)}%** "
                     f"({hp.get('filled', 0):,} of {hp.get('achievable', 0):,}). "
                     f"**{wm['label'].capitalize()}: {wp['filled_pct']}%** ({wp['filled']:,} of "
                     f"{wp['achievable']:,}). The second line adds {wm['cells_added']:,} jail_booking_new cells, "
                     f"{wm['moved_from_not_achievable']:,} of them cells the headline counts as not achievable. "
                     f"{wm['note']}\n")
        cr = s.get("property_closing_rate") or {}
        if cr.get("per_day") is not None:
            L.append(f"\nProperty rows, against the board of {cr['previous_generated_at']} ({cr['days_between']} days "
                     f"earlier): remaining went from {cr['previous_remaining']:,} to {cr['remaining']:,}, "
                     f"**{cr['per_day']:,} cells a day**" + (
                         f", {cr['days_to_zero']:,} days to zero at that rate" if cr.get("days_to_zero") else "")
                     + f". Achievable cells on property rows changed by {cr['achievable_added']:,} in the same time.\n")
        else:
            L.append(f"\nProperty-row closing rate: not available ({cr.get('note') or 'no earlier matrix'}).\n")
    L.append("Two views. **Fill** (the 10/1 numbers): the share of a county's rows that carry a value or a hit. "
             "**Check depth**: for each column and county, is it applicable, is a source known, is it built, did "
             "it run, what share of applicable rows were checked, and what share of hits carry a verdict. A signal "
             "column is complete when every applicable row was screened, not when every row is a hit.\n")
    L.append("Scopes: " + "; ".join(f"**{k}** = {v}" for k, v in SCOPES.items()) + ".\n")
    # (a) fill by state
    L.append("## (a) Fill and check rate per column, by state\n")
    L.append("`10/1 def %` = share of ALL rows (the 10/1 file's definition, comparable to it). `target %` = share of "
             "APPLICABLE rows that are filled (field) or checked (signal). `hits %` = hits among applicable rows.\n")
    rows = []
    for col in ALL_COLUMNS:
        v = cols[col]
        bs = v["by_state"]
        rows.append([f"`{col}`", v["kind"], v["scope"],
                     "" if v["pct_rows_10_01_def"] is None else v["pct_rows_10_01_def"],
                     f"{v['applicable']:,}", v["target_pct"], bs.get("NC", {}).get("target_pct", ""),
                     bs.get("SC", {}).get("target_pct", ""), v["hit_pct_of_applicable"],
                     f"{v['counties_ran']}/{v['counties_applicable']}", v["counties_source_known"], v["counties_walled"],
                     v["verified_decisive"]])
    L.append(_tbl(["column", "kind", "scope", "10/1 def %", "applicable", "target %", "NC target %", "SC target %",
                   "hits %", "counties ran/applicable", "counties source free", "counties walled",
                   "hits verified"], rows))
    # 25 worst cells
    L.append("\n### The 25 worst fill cells (field columns; lowest fill %, then most rows; counties with >= 200 applicable rows)\n")
    worst = [(k, v) for k, v in roll["cells"].items()
             if k[1] != UNKNOWN and v["app"] >= 200 and SPECS[k[2]].kind == "field"]
    worst.sort(key=lambda kv: (pct(kv[1]["target"], kv[1]["app"]), -kv[1]["app"]))
    L.append(_tbl(["county", "column", "applicable", "target %", "ran", "built", "source", "class"],
                  [[f"{k[1]} {k[0]}", f"`{k[2]}`", f"{v['app']:,}", pct(v["target"], v["app"]), v["ran"], v["built"],
                    (v["src"][0] + (f" ({v['src'][1]})" if v["src"][1] else "")), v.get("class") or ""]
                   for k, v in worst[:25]]))
    # (b) check x county summary
    L.append("\n## (b) Check depth per column (counties)\n")
    L.append("Per column, how many of the 146 counties: the check applies, a free source is known, the source is "
             "walled, it is built (ran, or code names the county, or statewide), it ran (board evidence), at least one "
             "hit is verified, and the county is at 100% of target. Per-county cells: `cells` in the JSON.\n")
    L.append(_tbl(["column", "applicable", "source free", "walled", "built", "ran", "verified", "at 100%"],
                  [[f"`{col}`", cols[col]["counties_applicable"], cols[col]["counties_source_known"],
                    cols[col]["counties_walled"], cols[col]["counties_built"], cols[col]["counties_ran"],
                    cols[col]["counties_verified"], cols[col]["counties_at_target"]] for col in ALL_COLUMNS]))
    # (c) gap list
    gaps = roll["gaps"]
    L.append(f"\n## (c) Gap list ({len(gaps):,} cells under 100%; full list `gap_list_{doc['date']}.csv`)\n")
    L.append("Classes: `sourced-not-built` (a free source is known, nothing built here), `built-but-low-yield` "
             "(it runs or the code covers the county, but not every applicable row is filled/checked), "
             "`built-not-verified` (layer `verify` only: real hit rows exist -- the signal IS built and ran -- "
             "but no registered verifier covers them yet, so none has a decisive confirmed/refuted/stale "
             "verdict), `walled (...)` (the only source needs a CAPTCHA, login, payment or breaks terms: a "
             "human lane), `no source known`, `not applicable` (no applicable rows). Layer `verify` = hit rows "
             "without a decisive verdict -- never read `built-not-verified` as `sourced-not-built`'s "
             "\"nothing built\": this layer only runs on cells that already have real hits. Estimated rows for "
             "a feed that never ran = the state's median hit rate where it ran x the county's rows.\n")
    L.append("### By column (gap cells, rows affected)\n")
    by_col: dict[str, Counter] = defaultdict(Counter)
    for g in gaps:
        by_col[(g["column"], g["layer"])][re.sub(r" \(.*", "", g["gap_class"])] += g["est_rows_affected"]
    rr = []
    for (col, layer), cnt in sorted(by_col.items(), key=lambda kv: -sum(kv[1].values())):
        tot = sum(cnt.values())
        if tot == 0:
            continue
        rr.append([f"`{col}`", layer, f"{tot:,}"] + [f"{cnt.get(k, 0):,}" for k in
                                                     ("sourced-not-built", "built-but-low-yield", "walled",
                                                      "no source known")])
    L.append(_tbl(["column", "layer", "rows affected", "sourced-not-built", "built-but-low-yield", "walled",
                   "no source known"], rr[:60]))
    L.append("\n### The 60 biggest cells\n")
    L.append(_tbl(["county", "column", "layer", "applicable", "target %", "rows", "class", "next action"],
                  [[f"{g['county']} {g['state']}", f"`{g['column']}`", g["layer"], f"{g['applicable']:,}", g["pct"],
                    f"{g['est_rows_affected']:,}", g["gap_class"], g["next_action"].replace("|", "/")]
                   for g in gaps if g["gap_class"] != "not applicable"][:60]))
    # (d) correctness
    L.append("\n## (d) Data correctness (invariants on the board, counts)\n")
    inv = c["invariants"]
    L.append(_tbl(["invariant", "rows", "NC", "SC"],
                  [[k, f"{v['total']:,}", f"{v['by_state'].get('NC', 0):,}", f"{v['by_state'].get('SC', 0):,}"]
                   for k, v in sorted(inv.items(), key=lambda kv: -kv[1]["total"])]))
    pf = c["parcel_format"]
    dp = c["duplicate_parcels"]
    ph = c["phones"]
    L.append(f"\n- Parcel id format: {pf['off_pattern_rows']:,} rows fall outside the shapes that cover 95% of their "
             f"county's parcels. Worst: " + "; ".join(f"{k} {n:,} ({p}%, {sh} shapes)" for k, n, p, sh in pf["worst"][:10]) + ".")
    L.append(f"- Duplicate parcels (same state + county + normalized parcel on more than one row): {dp['groups']:,} "
             f"parcels on {dp['rows']:,} rows (of {dp['distinct_parcels']:,} distinct parcels).")
    L.append(f"- Phones: {ph['rows_with_phone']:,} rows, {ph['distinct_phones']:,} distinct numbers; "
             f"{ph['phones_shared_by_3plus_owner_names']:,} numbers sit on 3+ different owner names "
             f"({ph['rows_on_those_phones']:,} rows): likely an agent's, attorney's or office number, not the owner's. "
             f"By source: " + ", ".join(f"{k} {v:,}" for k, v in ph["by_source"].items()) + ".")
    L.append("- Rows with no county, by source (top): " + ", ".join(f"{k} {n:,}" for k, n in c["unknown_county_by_source"]) + ".")
    smp = s.get("source_samples") or {}
    if smp:
        L.append("\n### Sampled rows vs the live source page\n")
        L.append(smp.get("method", ""))
        L.append("")
        L.append(_tbl(["source", "rows sampled", "record opened", "walled", "field", "matched", "differs",
                       "not on page", "board empty"],
                      [[r["source"], r["sampled"], r["opened"], r["walled"], r["field"], r["matched"], r["differs"],
                        r["not_shown"], r.get("board_empty", 0)] for r in smp.get("rows", [])]))
        L.append("")
        for f in smp.get("findings", []):
            L.append(f"- {f}")
    # column definitions
    L.append("\n## How each column is computed\n")
    L.append("The 73 owner columns use the 2026-10-01 script's definitions exactly (recovered from that session), so "
             "`county_signal_coverage_" + doc["date"] + ".csv` compares with `county_signal_coverage_FINAL.csv` "
             "column for column. Differences in method: counties are grouped by canonical spelling (the board now holds "
             "lower-case county variants that the 10/1 grouping would have split into extra rows), and raw.comps comes "
             "from the lazy-detail sidecar (the 10/1 reader merged the same sidecar). Where the 10/1 definition is "
             "ambiguous it is said in the last column.\n")
    L.append(_tbl(["column", "computed as", "10/1 ambiguity"],
                  [[f"`{col}`", SPECS[col].doc.replace("|", "/"), SPECS[col].ambiguity.replace("|", "/")]
                   for col in ALL_COLUMNS]))
    L.append("\nGeneral 10/1 ambiguities: every percentage divides by ALL rows in the county, so a column that only "
             "applies to some rows (beds/baths on land, phone on government parcels, divorce on companies) can never "
             "reach 100%; listing-type columns are one-per-row categories, not checks; presence-only columns count "
             "any block a producer wrote, including low-confidence matches. The check-depth view fixes the "
             "denominator (applicable rows) and separates 'screened, nothing found' from 'never screened'.\n")
    L.append("## What this does not measure\n")
    L.append("- Whether a negative was checked, for roster-scope signals with no per-row negative record (jail "
             "rosters, condemned/vacant registries, probate, obituaries, heir scans): the county counts as screened "
             "when the roster produced at least one hit there; a roster that ran and found nothing is invisible.\n"
             "- 'Built in code' for a county is a grep of the producer files for the county's name; a module that "
             "loops over a config list elsewhere is missed, and names shared by both states (Union, Cherokee, Lee, "
             "Beaufort) count for both.\n"
             "- Sources outside the county records matrix (jail rosters, code enforcement, obituaries, damage layers) "
             "are 'unknown' unless a statewide source or a built producer exists.\n"
             "- Field correctness against the source is sampled (above), not measured board-wide.\n")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    raise SystemExit(main())
