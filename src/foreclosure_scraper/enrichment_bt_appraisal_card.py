"""BT TaxPayer Portal appraisal cards — heated sqft + recorded sale price, 14 NC counties.

WHY THIS EXISTS
    The sqft->ARV gap is the oldest open item in this project: single-family heated sqft
    sits at 13% coverage, ARV is capped to MEDIUM confidence without it, and ~38% of rows
    were waiting on a paid Zillow-FACTS enricher. These counties publish the assessor's
    full appraisal card as a free PDF, keyed on the parcel number.

    Verified live 2026-09-11, McDowell parcel 0668-00-82-0841:
        HEATED AREA              2,100
        TOTAL APPRAISED VALUE  261,870
        Bedrooms/Bathrooms       4/2/0
        SALES DATA   deed 01342/0402, 2021, WD, $229,000

    The sale price matters separately: `project_rod_document_images` records that the
    ASSESSOR has the sale price while the ROD index does not, and this is the assessor's
    own card.

EVERY TENANT CODE WAS VERIFIED AGAINST THE COUNTY IT CLAIMS TO BE
    The portal is multi-tenant: /ITSPublic<CODE>/. A source sweep proposed 19 counties.
    Fetching each landing page and reading the county name off it found:

        14 correct   -- the page names the expected county
         5 dead      -- Craven(CR), Graham(GR2), Jones(JN2), Surry(SU), Gates(GA)
                        return 142-1,244 byte stubs with no county name
         1 WRONG     -- ITSPublicMA was proposed for MARTIN; the page says PERSON COUNTY

    Wiring that last one would have filed Person County appraisals against Martin County
    parcels and nothing would have failed. It is the same shape as the code-enforcement
    endpoint that turned out to be the City of Yucaipa, California. Only verified codes
    are in TENANTS below; adding one means fetching its landing page and reading the
    county name off it first.

Free, public, no login. One request per parcel, so it is bounded and opt-in.
"""
from __future__ import annotations

import asyncio
import io
import os
import re
from typing import Iterable

import httpx
import structlog

from .models import Listing

log = structlog.get_logger()

BASE = "https://www.bttaxpayerportal.com"
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

#: county -> tenant code. EVERY ONE verified 2026-09-11 by fetching
#: /ITSPublic<CODE>/ and reading the county name printed on the page.
TENANTS: dict[str, str] = {
    "Alleghany": "AL", "Anson": "AN", "Carteret": "CE", "Caswell": "CS",
    "Clay": "CL", "Duplin": "DL", "Martin": "MT", "McDowell": "MD",
    "Moore": "MO", "Person": "PR", "Scotland": "SC", "Swain": "SW",
    "Warren": "WN", "Yadkin": "YK",
}

#: Proposed by the sweep and REJECTED, kept so nobody re-adds them without checking.
REJECTED_TENANTS = {
    "Craven": "CR — 142B stub, no county name",
    "Graham": "GR2 — 1,244B stub, no county name",
    "Jones": "JN2 — 1,244B stub, no county name",
    "Surry": "SU — 142B stub, no county name",
    "Gates": "GA — 1,244B stub, no county name",
    "Martin(MA)": "MA — the page says PERSON COUNTY, not Martin",
}

MAX_CARDS = int(os.getenv("BT_CARD_MAX", "300"))
_CONCURRENCY = int(os.getenv("BT_CARD_CONCURRENCY", "3"))

#: EACH COUNTY HAS ITS OWN REVAL YEAR and the card only exists under that year. The first
#: version hardcoded 2027 -- McDowell's year -- and a run over 301 eligible rows fetched
#: 298 and parsed only 39, with 259 "not_a_card". They were not errors: every non-McDowell
#: county returned HTTP 200 and a 735-byte HTML stub. Measured on Carteret parcel
#: 637512950298016: 2023/24/25/27/28 all return the 735-byte stub, 2026 returns a
#: 27,415-byte PDF.
#:
#: So the year is DISCOVERED per county on first use and remembered, rather than guessed.
_TAX_YEAR = os.getenv("BT_CARD_TAX_YEAR", "")          # override: pin one year for all
_YEAR_CANDIDATES = ("2027", "2026", "2025", "2028", "2024")
_YEAR_BY_COUNTY: dict[str, str] = {}

#: Distinct parcel shapes to try per county before giving up on it.
PROBE_PARCELS = int(os.getenv("BT_CARD_PROBES", "6"))

_HEATED_RE = re.compile(r"HEATED AREA:?\s*\n?\s*([\d,.]+)", re.I)
_APPRAISED_RE = re.compile(r"TOTAL APPRAISED VALUE[^\d]{0,40}([\d,]+)", re.I)
_BEDBATH_RE = re.compile(r"Bedrooms/Bathrooms[^\d]{0,40}(\d+)/(\d+)/(\d+)", re.I)
_YEAR_RE = re.compile(r"\bAYB\s+(\d{4})", re.I)

#: SECOND CARD TEMPLATE (2026-11-29, found via Yadkin's alt-id fallback above): this same
#: vendor serves a DIFFERENT card layout for at least Yadkin -- confirmed live, a real
#: DR Horton card with "Finished Area: 1,680.00", "3 Bedrooms"/"3 Bathrooms" on their own
#: lines, "Actual Year Built    : 2026", and "TOTAL VALUE\n329,141" instead of this
#: module's existing "HEATED AREA"/"TOTAL APPRAISED VALUE"/"Bedrooms/Bathrooms X/Y/Z"/
#: "AYB YYYY" phrasing. These patterns are ONLY ever tried as a FALLBACK, after the
#: primary regex above already failed to match -- never the other way around, so a
#: primary-format card (McDowell, Swain, ...) is parsed exactly as before.
_FINISHED_RE = re.compile(r"Finished Area:\s*([\d,.]+)", re.I)
_TOTAL_VALUE_RE = re.compile(r"\bTOTAL VALUE\s*\n?\s*([\d,]+)", re.I)
_BEDROOMS_ALT_RE = re.compile(r"(\d+)\s*Bedrooms\b", re.I)
_BATHROOMS_ALT_RE = re.compile(r"(\d+)\s*Bathrooms\b", re.I)
_YEAR_ALT_RE = re.compile(r"Actual Year Built\s*:\s*(\d{4})", re.I)

#: THIRD CARD TEMPLATE (2026-11-29, found extending the alt-id fallback to Moore County --
#: same vendor, a DIFFERENT county, a THIRD distinct layout, headed literally "Moore Co. NC
#: Property Card"): confirmed live against a real improved parcel (BURGESS, JOHN T, 1690
#: YOUNGS RD) -- "TOTAL SFLA:\n1,810" for square footage, "APPRAISED VALUE:\n1,410,000"
#: (bare, no "TOTAL" prefix -- leftmost .search() match lands on the real value, not the
#: "PRIOR APPRAISED VALUE:" line that always follows it in this layout), "Bedrooms\n1" and
#: "Baths Full/Half\n2 / 0" each on their own line/pair, "AYB/EYB\n1983 / " (the year is on
#: the line AFTER "AYB/EYB", not glued to "AYB" the way the primary template's "AYB YYYY"
#: is). Gate marker is this template's own literal banner text, unambiguous and never
#: confused with the primary or Yadkin-alt templates. Sales-table extraction stays out of
#: scope here too, same reasoning as the Yadkin alt template (a third, again-different
#: column layout, not built out this pass).
_MOORE_SFLA_RE = re.compile(r"TOTAL SFLA:\s*\n?\s*([\d,]+)", re.I)
_MOORE_APPRAISED_RE = re.compile(r"\bAPPRAISED VALUE:\s*\n?\s*([\d,]+)", re.I)
#: Colon made OPTIONAL 2026-11-30 (see _PRIMARY_FALLBACK_* below): Moore's own text has no
#: colon here, so this changes nothing for Moore; it's widened so the SAME regex can also
#: serve as a last-resort fallback for other primary-shaped counties whose labels carry a
#: colon (confirmed on Carteret: "BEDROOMS:\n2").
_MOORE_BEDROOMS_RE = re.compile(r"\bBedrooms:?\s*\n?\s*(\d+)", re.I)
_MOORE_BATHS_RE = re.compile(r"Baths Full/Half:?\s*\n?\s*(\d+)\s*/\s*(\d+)", re.I)
_MOORE_YEAR_RE = re.compile(r"AYB/EYB\s*\n?\s*(\d{4})", re.I)

#: LAST-RESORT FALLBACK (2026-11-30, found investigating Carteret via a workflow): Carteret's
#: card contains the literal substring "HEATED AREA" (so is_primary is already True -- no new
#: gate needed) but the label is colon-terminated ("HEATED AREA:\n1,184.51"), which the primary
#: _HEATED_RE above now also tolerates directly. Its appraised-value field is bare "APPRAISED
#: VALUE:" with no "TOTAL" prefix -- the EXACT same quirk Moore's own card has, so Carteret
#: reuses _MOORE_APPRAISED_RE/_MOORE_BEDROOMS_RE/_MOORE_BATHS_RE as a FINAL fallback, tried only
#: when the primary/alt/moore/caswell-specific attempts have ALL already failed (see the elif
#: chains in parse_card_text() below -- an already-working county's chain always terminates at
#: its own existing branch before ever reaching this one, so this is zero-risk for McDowell,
#: Swain, Yadkin, Moore and Caswell, confirmed by re-running their own regression samples).
#: year_built needed a genuinely new pattern: Carteret spells it "ACTUAL YR BLT:" (confirmed
#: live, two samples), distinct from both "AYB" (primary) and "Actual Year Built" (Yadkin alt).
_YEAR_YRBLT_RE = re.compile(r"ACTUAL YR BLT:?\s*\n?\s*(\d{4})", re.I)

#: FOURTH CARD TEMPLATE (2026-11-29, found testing Caswell County after Warren/Duplin
#: turned out to be genuine no_tax_year dead ends -- their cache_ids are just differently-
#: padded strings of the SAME number, not a distinct account-number format the way Moore's
#: and Yadkin's were; confirmed live, nothing resolves under any year for either county).
#: Caswell's own board parcel_id already finds a real tax year (2027) on the first probe --
#: no alt-id fallback involved -- but the card itself ("Caswell County North Carolina
#: Property Card" banner) is a THIRD distinct layout, a 2D building-characteristics FORM
#: GRID rather than the other three templates' linear "Label: Value" text. Confirmed live
#: on a real improved parcel (LIPSCOMB, DALE MICHAEL, 1141 DOLL BRANCH RD): "Market Value:
#: \n153,131" is a clean, safe label-value pair, same shape as the other templates' total-
#: value field. Heated sqft sits inside a multi-column "Area Calculation" table (the real
#: TOTAL-row value shares a line with several OTHER numbers, position-dependent, not a
#: simple label+value); BDRM/BATH/HBTH values are tangled in a dense form-grid dump where
#: "BATH" appears TWICE with no clear way to tell full-bath count from half-bath count by
#: label alone; AYB/EYB both land on "2026" in a position that does not reliably map to
#: either field. Given this board's zero-tolerance accuracy bar, ONLY appraised_value is
#: extracted for this template -- heated_sqft/bedrooms/bathrooms/year_built are deliberately
#: left unattempted rather than risk a wrong (not just missing) value. Revisit only with a
#: much larger verified sample and a real table-position parser, not a regex guess.
_CASWELL_MARKET_VALUE_RE = re.compile(r"Market Value:\s*\n?\s*([\d,]+)", re.I)

#: FIFTH CARD TEMPLATE (2026-11-30, found investigating Alleghany via a workflow): no literal
#: county-name banner ANYWHERE in the PDF (confirmed: 0 occurrences of "ALLEGHANY"), so this
#: template's own distinctive field phrase doubles as its gate, same approach already used for
#: Caswell/Moore. Confirmed live on a real improved parcel (BLANTON JUNE A, 24 BEAR PAW LN, a
#: multi-dwelling property with "CARD NO. 1 of 2"/"CARD NO. 2 of 2"): "BILLABLE LAND VALUE
#: \n113,000" / "BILLABLE IMPROVEMENT VALUE\n236000" / "TOTAL BILLABLE VALUE\n349,000" -- clean,
#: colon-free label-then-value pairs. Verified this is PARCEL-level, not building-level, before
#: trusting it: "TOTAL BILLABLE VALUE" appears TWICE in this 2-card PDF (once per sub-card) with
#: the IDENTICAL number (349,000) both times, so a plain .search() picking up either occurrence
#: is safe. heated_sqft/bedrooms/bathrooms/year_built are deliberately NOT attempted -- per the
#: same investigation, heated area has no single label (only a column-position-dependent "TRUE
#: GFA"/"TRUE TLA" pair), bedrooms/bathrooms sit in a DWELLING DATA header row whose value-row
#: length does not match the header count (misaligning everything after the first gap), and
#: AYB/EYB are themselves column headers with the SAME value-count mismatch. Only the field
#: confirmed safe is extracted, same discipline as Caswell.
_ALLEGHANY_TOTAL_RE = re.compile(r"TOTAL BILLABLE VALUE\s*\n?\s*([\d,]+)", re.I)

#: SALES DATA, as pypdf actually extracts it: every field on ITS OWN LINE, in the order
#: BOOK PAGE MO YR TYPE Q/U V/I PRICE. A single-line row regex matches stray
#: combinations instead -- it first returned $20,000/2008 for a card whose real sale is
#: $229,000/2021.
_SALE_ROW_RE = re.compile(
    r"(\d{4,6})\s*\n\s*(\d{3,5})\s*\n\s*(\d{1,2})\s*\n\s*(\d{4})\s*\n\s*"
    r"([A-Z]{2})\s*\n\s*([A-Z])\s*\n\s*([VI])\s*\n\s*([\d,]+)")


def _num(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return float(str(s).replace(",", ""))
    except ValueError:
        return None


#: Case-insensitive lookup. `"McDowell".title()` is `"Mcdowell"` -- Python lowercases
#: after the first letter -- so a .title() lookup silently missed McDowell, which is a
#: FOOTPRINT county and the one this was first tested against.
_TENANTS_CI = {k.lower(): v for k, v in TENANTS.items()}


def card_url(county: str, parcel_id: str, tax_year: str | None = None) -> str | None:
    """The card URL, or None when the county is not a verified tenant."""
    code = _TENANTS_CI.get((county or "").strip().lower())
    if not code:
        return None
    pid = re.sub(r"[^0-9A-Za-z]", "", parcel_id or "")
    if not pid:
        return None
    year = (tax_year or _TAX_YEAR
            or _YEAR_BY_COUNTY.get((county or "").strip().lower())
            or _YEAR_CANDIDATES[0])
    return f"{BASE}/ITSPublic{code}/AppraisalCard.aspx?id={pid}%2f{year}"


async def discover_tax_year(client, county: str, parcels: list[str]) -> str | None:
    """Find the year whose card exists for this county, and remember it.

    TWO THINGS VARY PER COUNTY, and both fail the same silent way -- HTTP 200 with a
    ~735-byte HTML stub, never an error:

      the REVAL YEAR   Carteret's card is under 2026; most others are 2027.
      the ID FORMAT    the portal keys on the county's own account id, and the board
                       often holds a different identifier for the same parcel.
                       Moore 855215723667 (12-digit GIS PIN) -> stub in every year.
                       Moore 00049504     (8-digit account)  -> 20,397-byte PDF, 2027.

    So a single probe parcel is not enough: one wrong-format value condemns the whole
    county. Earlier runs wrote off Moore, Anson, Caswell, Duplin, Person, Scotland,
    Warren and Yadkin on exactly that basis. Several distinct parcels are tried, and only
    a %PDF body counts as proof.
    """
    key = (county or "").strip().lower()
    if key in _YEAR_BY_COUNTY:
        return _YEAR_BY_COUNTY[key]
    tried = 0
    for parcel in parcels[:PROBE_PARCELS]:
        for year in _YEAR_CANDIDATES:
            url = card_url(county, parcel, tax_year=year)
            if not url:
                return None
            try:
                r = await client.get(url)
            except Exception:  # noqa: BLE001
                continue
            tried += 1
            if r.status_code == 200 and r.content[:4] == b"%PDF":
                _YEAR_BY_COUNTY[key] = year
                log.info("bt_card.tax_year_found", county=county, year=year,
                         parcel=parcel, bytes=len(r.content), probes=tried)
                return year
    log.warning("bt_card.no_tax_year", county=county, probes=tried,
                parcels_tried=parcels[:PROBE_PARCELS], years=list(_YEAR_CANDIDATES),
                note="every parcel x year combination returned a non-PDF stub; the id "
                     "format this portal expects may differ from what the board holds")
    return None


def parse_card(pdf_bytes: bytes) -> dict:
    """Fields off one appraisal-card PDF. Returns {} when it is not a real card."""
    if not pdf_bytes or pdf_bytes[:4] != b"%PDF":
        return {}
    try:
        from pypdf import PdfReader
        text = "\n".join((p.extract_text() or "")
                         for p in PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception:  # noqa: BLE001
        return {}
    return parse_card_text(text)


def parse_card_text(text: str) -> dict:
    t = re.sub(r"[ \t]+", " ", text or "")
    tu = t.upper()
    # Narrowed 2026-11-29 (adding the Moore template below): the FULL "TOTAL APPRAISED
    # VALUE" phrase, not bare "APPRAISED VALUE" -- Moore's own template contains "APPRAISED
    # VALUE:" (no "TOTAL") too, so the loose check wrongly classified Moore cards as
    # primary-format, which cost them nothing functionally (each field already tries its
    # own specific regex unconditionally before falling back) but was misleading. Verified
    # safe: McDowell's real, already-working card text contains the full "TOTAL APPRAISED
    # VALUE" phrase, so this narrowing changes nothing for the primary format.
    is_primary = "HEATED AREA" in tu or "TOTAL APPRAISED VALUE" in tu
    # Second template (see _FINISHED_RE's own comment): require BOTH markers, not just
    # one, so an unrelated document that happens to contain a single stray phrase doesn't
    # get treated as a real card.
    is_alt = "FINISHED AREA" in tu and "ACTUAL YEAR BUILT" in tu
    # Third template (see _MOORE_SFLA_RE's own comment): this template's own literal
    # banner text, unambiguous.
    is_moore = "MOORE CO. NC PROPERTY CARD" in tu
    # Fourth template (see _CASWELL_MARKET_VALUE_RE's own comment): this template's own
    # literal banner text, unambiguous.
    is_caswell = "CASWELL COUNTY NORTH CAROLINA PROPERTY CARD" in tu
    # Fifth template (see _ALLEGHANY_TOTAL_RE's own comment): no county-name banner exists for
    # this template, so its own distinctive field phrase is the gate -- "BILLABLE" does not
    # appear in any of the other four templates' real text.
    is_alleghany = "TOTAL BILLABLE VALUE" in tu
    if not is_primary and not is_alt and not is_moore and not is_caswell and not is_alleghany:
        return {}
    out: dict = {}
    m = _HEATED_RE.search(t)
    if m:
        out["heated_sqft"] = _num(m.group(1))
    elif is_alt:
        m = _FINISHED_RE.search(t)
        if m:
            out["heated_sqft"] = _num(m.group(1))
    elif is_moore:
        m = _MOORE_SFLA_RE.search(t)
        if m:
            out["heated_sqft"] = _num(m.group(1))
    m = _APPRAISED_RE.search(t)
    if m:
        out["appraised_value"] = _num(m.group(1))
    elif is_alt:
        m = _TOTAL_VALUE_RE.search(t)
        if m:
            out["appraised_value"] = _num(m.group(1))
    elif is_moore:
        m = _MOORE_APPRAISED_RE.search(t)
        if m:
            out["appraised_value"] = _num(m.group(1))
    elif is_caswell:
        m = _CASWELL_MARKET_VALUE_RE.search(t)
        if m:
            out["appraised_value"] = _num(m.group(1))
    elif is_alleghany:
        m = _ALLEGHANY_TOTAL_RE.search(t)
        if m:
            out["appraised_value"] = _num(m.group(1))
    elif is_primary:
        # Carteret-style fallback -- see _YEAR_YRBLT_RE's own comment. Only reached when
        # the strict primary/alt/moore/caswell attempts above all already failed.
        m = _MOORE_APPRAISED_RE.search(t)
        if m:
            out["appraised_value"] = _num(m.group(1))
    # heated_sqft/bedrooms/bathrooms/year_built are deliberately NOT attempted for
    # is_caswell or is_alleghany -- see their own regex comments.
    m = _BEDBATH_RE.search(t)
    if m:
        out["bedrooms"], out["bathrooms"], out["half_baths"] = (
            int(m.group(1)), int(m.group(2)), int(m.group(3)))
    elif is_alt:
        mb, mba = _BEDROOMS_ALT_RE.search(t), _BATHROOMS_ALT_RE.search(t)
        if mb and mba:
            out["bedrooms"], out["bathrooms"], out["half_baths"] = (
                int(mb.group(1)), int(mba.group(1)), 0)
    elif is_moore:
        mb, mba = _MOORE_BEDROOMS_RE.search(t), _MOORE_BATHS_RE.search(t)
        if mb and mba:
            out["bedrooms"], out["bathrooms"], out["half_baths"] = (
                int(mb.group(1)), int(mba.group(1)), int(mba.group(2)))
    elif is_primary:
        mb, mba = _MOORE_BEDROOMS_RE.search(t), _MOORE_BATHS_RE.search(t)
        if mb and mba:
            out["bedrooms"], out["bathrooms"], out["half_baths"] = (
                int(mb.group(1)), int(mba.group(1)), int(mba.group(2)))
    m = _YEAR_RE.search(t)
    if m:
        out["year_built"] = int(m.group(1))
    elif is_alt:
        m = _YEAR_ALT_RE.search(t)
        if m:
            out["year_built"] = int(m.group(1))
    elif is_moore:
        m = _MOORE_YEAR_RE.search(t)
        if m:
            out["year_built"] = int(m.group(1))
    elif is_primary:
        m = _YEAR_YRBLT_RE.search(t)
        if m:
            out["year_built"] = int(m.group(1))
    # Sales-history extraction (_SALE_ROW_RE below) stays primary-format-only for now --
    # the alt template's sales section has a different column layout (DEED BOOK/PAGE/
    # TYPE/full DATE/QUALIFIED-letter/PRICE, no month+year split, no V/I flag) that was
    # not built out this pass; the fields above are the real, tested value here.
    sales = []
    for bk, pg, mo, yr, typ, qu, vi, price in _SALE_ROW_RE.findall(text or ""):
        pr = _num(price)
        if not pr or pr < 100:          # $0 rows are family/estate transfers, not sales
            continue
        sales.append({"deed_book": bk, "deed_page": pg, "month": int(mo),
                      "year": int(yr), "instrument": typ,
                      "qu_code": qu.upper(), "improved": vi.upper() == "I",
                      "price": pr})
    if sales:
        sales.sort(key=lambda s: (s["year"], s["month"]), reverse=True)
        out["sales"] = sales
        # PICK THE MOST RECENT SALE OF AN IMPROVED PARCEL, not the most recent "Q".
        # Measured on McDowell 0668-00-82-0841: the 2021 sale of the house for $229,000
        # is flagged Q/U = "X", while the only "Q" row is a $20,000 transfer from 2008.
        # Preferring Q therefore picked a 13-year-old figure a tenth of the real value,
        # and that number would have gone straight into ARV. V/I is the reliable column:
        # I = improved (there is a house on it), V = vacant land.
        improved = [x for x in sales if x["improved"]]
        best = (improved or sales)[0]
        out["last_sale_price"] = best["price"]
        out["last_sale_year"] = best["year"]
        out["last_sale_improved"] = best["improved"]
        out["last_sale_qu_code"] = best["qu_code"]
    return {k: v for k, v in out.items() if v not in (None, "", [])}


async def enrich_bt_appraisal_card(listings: Iterable[Listing]) -> dict:
    """Fill heated sqft / appraised value / last sale on rows in the 14 tenant counties."""
    targets = [li for li in listings
               if li.parcel_id and card_url(li.county or "", li.parcel_id)
               and not li.living_sqft]
    stats = {"eligible": len(targets), "fetched": 0, "parsed": 0, "errors": 0,
             "filled_sqft": 0, "filled_sale": 0, "filled_value": 0, "not_a_card": 0,
             "alt_id_used": 0}
    if not targets:
        return stats
    targets = targets[:MAX_CARDS]
    sem = asyncio.Semaphore(_CONCURRENCY)

    async with httpx.AsyncClient(timeout=45.0, headers={"User-Agent": _UA},
                                 follow_redirects=True) as c:
        # Resolve each county's reval year ONCE, from its first eligible parcel.
        for county in sorted({(li.county or "").strip() for li in targets}):
            # Probe with a parcel that LOOKS like a parcel. The first attempt used
            # whichever row came first, and for Moore that was the junk value 'es' left
            # by a loose regex in the liensnc pool -- so every candidate year returned a
            # stub and the county was written off as having no card, when Moore parcel
            # 00049504 returns a 20,396-byte PDF under 2027.
            # Collect DISTINCT parcel shapes to probe with: the portal's id format is
            # county-specific and the board often holds a different identifier for the
            # same parcel, so variety matters more than count.
            seen_len: set[int] = set()
            probes: list[str] = []
            for li in targets:
                if (li.county or "").strip() != county:
                    continue
                pid = (li.parcel_id or "").strip()
                digits = len(re.sub(r"[^0-9]", "", pid))
                if digits < 4:
                    continue
                if digits in seen_len and len(probes) >= 2:
                    continue
                seen_len.add(digits)
                probes.append(pid)
                if len(probes) >= PROBE_PARCELS:
                    break
            if probes:
                await discover_tax_year(c, county, probes)
            else:
                log.warning("bt_card.no_probe_parcel", county=county,
                            note="no row here has a parcel with 4+ digits to probe with")
        stats["years"] = dict(_YEAR_BY_COUNTY)

        async def one(li: Listing) -> None:
            url = card_url(li.county or "", li.parcel_id)
            async with sem:
                try:
                    r = await c.get(url)
                    r.raise_for_status()
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    return
                await asyncio.sleep(0.4)
            stats["fetched"] += 1
            got = parse_card(r.content)
            used_url = url

            if not got:
                # FALLBACK (2026-11-29): the board's own parcel_id is sometimes the wrong
                # id SHAPE for this vendor -- the same root cause discover_tax_year()'s own
                # docstring already documents for Moore (a 12-digit GIS PIN fails every
                # year; an 8-digit account number works). enrichment_parcel_from_address.py
                # sometimes caches alternate short numeric ids for this SAME row as a side
                # effect, in raw['parcel_from_address']['cache_ids'] -- live-confirmed
                # 2026-11-29: 44/44 Yadkin rows carrying such a cached id resolve to a real
                # PDF via the cached id when the board's own parcel_id fails every time
                # (Person county's own cache_ids did NOT work; this is additive-only and
                # changes nothing for a row where the primary id already succeeds, so it
                # carries no regression risk to the 12 other TENANTS counties).
                raw0 = li.raw if isinstance(li.raw, dict) else {}
                pfa = raw0.get("parcel_from_address")
                cache_ids = pfa.get("cache_ids") if isinstance(pfa, dict) else None
                if cache_ids:
                    tried_norm = re.sub(r"[^0-9A-Za-z]", "", li.parcel_id or "")
                    candidates = sorted(
                        {re.sub(r"[^0-9A-Za-z]", "", str(x)) for x in cache_ids
                         if str(x).strip().isdigit()},
                        key=len)
                    candidates = [c2 for c2 in candidates if c2 and c2 != tried_norm][:3]
                    for alt in candidates:
                        alt_url = card_url(li.county or "", alt)
                        if not alt_url:
                            continue
                        async with sem:
                            try:
                                r2 = await c.get(alt_url)
                                r2.raise_for_status()
                            except Exception:  # noqa: BLE001
                                continue
                            await asyncio.sleep(0.4)
                        stats["fetched"] += 1
                        got2 = parse_card(r2.content)
                        if got2:
                            got = got2
                            used_url = alt_url
                            stats["alt_id_used"] += 1
                            break

            if not got:
                stats["not_a_card"] += 1
                # The portal answered, with no card: recorded (no card_url, so doc_inventory does not
                # count it) so the tail's 30-day recheck skips it instead of re-asking every run
                # (enrichment_tail_extras.bt_targets). A fetch error writes nothing: retried next run.
                if not isinstance(li.raw, dict):
                    li.raw = {}
                if not isinstance(li.raw.get("bt_appraisal_card"), dict) or \
                        not li.raw["bt_appraisal_card"].get("card_url"):
                    li.raw["bt_appraisal_card"] = {"status": "no_card"}
                return
            stats["parsed"] += 1
            if not isinstance(li.raw, dict):
                li.raw = {}
            li.raw["bt_appraisal_card"] = {**got, "card_url": used_url}
            if got.get("heated_sqft") and not li.living_sqft:
                li.living_sqft = got["heated_sqft"]
                stats["filled_sqft"] += 1
            if got.get("appraised_value") and not li.tax_value:
                li.tax_value = got["appraised_value"]
                stats["filled_value"] += 1
            if got.get("last_sale_price"):
                g = li.raw.setdefault("gis", {})
                ls = g.setdefault("last_sale", {})
                if not ls.get("amount"):
                    ls["amount"] = got["last_sale_price"]
                    ls["year"] = got.get("last_sale_year")
                    stats["filled_sale"] += 1

        await asyncio.gather(*(one(li) for li in targets))
    log.info("bt_card.done", **stats)
    return stats
