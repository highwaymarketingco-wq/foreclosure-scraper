"""NC public notices, county-scoped (ncnotices.com — NC Press Association).

WHY THIS EXISTS ALONGSIDE ``public_notices.ncnotices``
------------------------------------------------------
The older module keyword-searches ncnotices.com STATEWIDE and then tries to
recover the county by regexing "<Name> County" out of the ~300-char preview.
Verified 2026-07-31 against the live grid: on a statewide search the platform
returns each row's ``County:`` metadata field EMPTY (50/50 rows blank), so that
recovery mostly fails and the footprint yield collapses — a full run logged
"foreclosure sale" -> 2 rows, "substitute trustee" -> 1, "tax foreclosure" -> 0,
against a result set of 20 pages x 50 rows.

The unlock is the advanced-search sidebar's COUNTY CHECKBOX LIST. Ticking
counties server-side (a) restricts the result set to our footprint instead of
all 100 NC counties, and (b) makes the platform populate each row's ``County:``
metadata. With all 11 footprint counties ticked, a 30-day "foreclosure" search
returns 5 pages x 50 rows that are already in-footprint.

Mechanism (verified live 2026-07-31)
------------------------------------
ASP.NET WebForms, cookieless session path ``/(S(id))/``. The sidebar filter
groups are collapsed accordions, so the county checkboxes are present but
``display:none`` — Playwright's ``check()`` refuses them. Expand the group by
clicking ``label.header`` first; where the element is still not clickable, fall
back to the site's OWN ``onclick`` handler via ``element.click()`` in page JS
(that handler is what fires ``__doPostBack``). Do NOT pre-set ``.checked``: the
subsequent click would toggle it straight back off.

Each ticked county is one full postback, so the 11 ticks happen ONCE and all
queries then run inside that same page session. Per query: fill ``txtSearch``,
click ``btnGo``, bump ``ddlPerPage`` to its max (50), then walk ``btnNext``
until the page cap. Match mode (``rdoType``: All Words / Any Words / Exact
Phrase) is also a postback, so queries are ordered to toggle it exactly once.

WALL — mostly not fetched; the mechanism was mis-described, now corrected
---------------------------------------------------------------------------
The 2026-07-31 version of this note said ``Details.aspx`` is "gated behind
an 'I Agree' interstitial plus reCAPTCHA (the detail HTML contains
g-recaptcha)" and that we never fetch it. That technical citation was
WRONG: ``g-recaptcha`` never appears anywhere on the page. The real widget
is Cloudflare Turnstile (``class="cf-turnstile"``, confusingly
``id="recaptcha"`` in the vendor's own markup).

Live-reverified 2026-10-13 (docs/source_completeness_audit_2026-10-13.md)
against real notice IDs this scraper captured that same day, across
probate, foreclosure, tax-foreclosure and title/heirs rows: the "I Agree,
View Notice" button is a Terms-of-Use click-through, not a CAPTCHA solve,
and Turnstile frequently auto-verifies invisibly (no checkbox, no
challenge UI) within a few seconds. BUT even with a resolved Turnstile
token in hand *before* the click, the server-side postback that is
supposed to populate the real notice body (``lblContentText``) came back
with a generic, visibly-rendered server error ("Sorry, there was a problem
loading the search results page.") in every one of 14 live attempts that
day, spread across all four categories tested -- no category-based
difference observed. So the old docstring's PRACTICAL conclusion (don't
expect the full body) still holds; the reasoning it gave was just wrong.

``fetch_notice_detail()`` below is the shared, bounded, best-effort helper
(also reused by the sibling ``ncpublicnotices.py``) that attempts this
anyway: it costs one extra request, never raises, and always degrades
cleanly to preview-only fields when it can't get real content -- there is
no category for which attempting it is riskier than skipping it. It is
wired into ``fetch()`` as a bounded backfill
(``NCNOTICES_COUNTY_MAX_DETAIL_FETCH``, default 25) only for rows still
missing ``street_address`` after the preview parse (probate rows are
exempt -- an estate notice legitimately names no property). The ~300-char
grid preview remains the PRIMARY source for every row; the detail fetch
only ever adds fields the preview lacked, on the fraction of rows where the
postback happens to succeed. Consequence, stated plainly: the preview
reliably carries the notice caption, the case number, the subject county
and the party name, but the property ADDRESS, PARCEL/PIN and SALE DATE
nearly always sit past the truncation point and now get one bounded,
best-effort shot at recovery per run.

Seasonality note: the NCGS 105-369 tax-lien advertisements ("ADVERTISEMENT OF
TAX LIENS ON REAL PROPERTY") are an annual filing published ~March-June, so the
tax-lien query legitimately returns 0 outside that window. It is kept year-round
because the ad is cheap to check and misses nothing when absent.
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Iterable

import structlog
from tenacity import AsyncRetrying, retry_if_exception_type, stop_after_attempt, wait_exponential_jitter

from ...base_scraper import BaseScraper
from ...config import NC_COUNTIES as _FLIP_FOOTPRINT_NC
from ...models import Listing, ListingType, PropertyKind
from . import _press_assoc as pa

log = structlog.get_logger()

_BASE = "https://www.ncnotices.com/Search.aspx"
_DETAIL_URL = "https://www.ncnotices.com/Details.aspx?ID={}"

# Advanced-search element ids, confirmed against the live DOM (2026-07-31).
_DIV_COUNTY = "#ctl00_ContentPlaceHolder1_as1_divCounty"
_DIV_DATE = "#ctl00_ContentPlaceHolder1_as1_divDateRange"
_LST_COUNTY = "ctl00_ContentPlaceHolder1_as1_lstCounty"
_TXT_DAYS = "#ctl00_ContentPlaceHolder1_as1_txtLastNumDays"
_TXT_SEARCH = "#ctl00_ContentPlaceHolder1_as1_txtSearch"
_BTN_GO = "#ctl00_ContentPlaceHolder1_as1_btnGo"
_DDL_PER_PAGE = "select[id$='_ddlPerPage']"
_BTN_NEXT = "input[id$='_btnNext']"
_PER_PAGE_MAX = "50"          # ddlPerPage tops out at 50 (no 100 option)
_RDO_TYPE = {"AND": "ctl00_ContentPlaceHolder1_as1_rdoType_0",   # All Words
             "OR": "ctl00_ContentPlaceHolder1_as1_rdoType_1",    # Any Words
             "EXACT": "ctl00_ContentPlaceHolder1_as1_rdoType_2"}  # Exact Phrase
_RENDER_TIMEOUT_MS = 600_000

#: The 20 NC footprint counties (12 WNC core + 8 coastal added 2026-08-12),
#: in the platform's own label spelling.
FOOTPRINT: tuple[str, ...] = (
    "Buncombe", "Henderson", "Gaston", "Cleveland", "Rutherford", "Burke",
    "Lincoln", "McDowell", "Polk", "Transylvania", "Mitchell",
    # Haywood (added 2026-09-30, see docs/HANDOFF.md item 16 / gap_ledger.md):
    # its own tax_delinquent roll is a genuine dead end (newspaper-only
    # publication, webtaxpay.com Turnstile-CAPTCHA-walled, ArcGIS tax fields
    # frozen at 2019/2020). The NCGS 105-369 tax-lien EXACT query specifically
    # returns 0 live hits for Haywood over the full 365-day lookback (live
    # httpx probe 2026-09-30, controlled against Buncombe which returned a
    # real hit on the identical query — this is a confirmed site-side zero,
    # not a broken request) so that gap stays OPEN. But the OTHER two queries
    # this scraper already runs are genuinely productive for Haywood: live
    # probe returned 6 real, dated, case-numbered FORECLOSURE_SALE notices
    # ("foreclosure", 30-day window) and 10 real NOTICE TO CREDITORS /
    # PROBATE_NOTICE rows across 3 pages ("notice to creditors" EXACT,
    # 30-day window) — both with county_meta=Haywood. Added for that real,
    # confirmed coverage; the tax-lien lane is kept running same as the other
    # 19 counties (cheap, "misses nothing when absent") in case the ad
    # eventually publishes.
    "Haywood",
    # Coastal NC (brought into scope 2026-08-12):
    "Currituck", "Dare", "Hyde", "Carteret", "Onslow", "Pender",
    "New Hanover", "Brunswick",
    # 2026-12-08 (task t_4ad40627): the Tyler portal-nc AWS-WAF wall killed the
    # probate lane for these 9 counties; ncnotices.com lists each as a real
    # tickable county checkbox (live-verified), so the estate / notice-to-
    # creditors query reaches them without the portal. Probate / lis-pendens
    # rows are not flip-scoped; FORECLOSURE_SALE for these is remapped below.
    "Wake", "Columbus", "Union", "Randolph", "Harnett", "Bertie", "Wilson",
    "Halifax", "Moore",
    # 2026-12-16: same wall, same fix, the rest of the gap_matrix-flagged Tyler
    # portal-nc AWS-WAF casualties for atty_heir_candidates/atty_probate_case/
    # lt_estate_lead/probate (42 counties walled there tonight, minus the 6
    # already covered above -- Currituck/Haywood/Hyde/Mitchell/Pender/Bertie --
    # leaves 36 candidates). Live-verified each against ncnotices.com's own
    # advanced-search county checkbox list (the real <label> set rendered by
    # #ctl00_ContentPlaceHolder1_as1_lstCounty, not assumed): 35 of 36 are
    # genuine, tickable checkboxes there, added below. The 36th, Camden, is
    # NOT on ncnotices.com's list at all (confirmed absent from the live,
    # fully-enumerated 97-county label set) -- left out deliberately, not
    # forgotten; Camden's probate gap stays genuinely open on this source.
    # (Side note, not acted on here: Currituck and Hyde -- already in
    # FOOTPRINT since 2026-08-12 -- are ALSO now absent from that same live
    # 97-label set, so their own county-checkbox ticks are presumably
    # silently failing every run via this file's own _tick_county() "county
    # not found" path. Worth a follow-up check; out of scope for this task.)
    "Alexander", "Alleghany", "Ashe", "Beaufort", "Cherokee", "Chowan", "Clay",
    "Davidson", "Davie", "Duplin", "Edgecombe", "Gates", "Graham", "Granville",
    "Greene", "Hoke", "Jackson", "Jones", "Lenoir", "Macon", "Martin",
    "Northampton", "Orange", "Pamlico", "Perquimans", "Person", "Stokes",
    "Surry", "Swain", "Tyrrell", "Vance", "Washington", "Watauga", "Wilkes",
    "Yancey",
)
_FOOTPRINT_LOWER = {c.lower(): c for c in FOOTPRINT}
#: The subset of FOOTPRINT that is ALSO in the 18-county WNC+Upstate-SC flip
#: footprint (config.NC_COUNTIES) -- 11 of the 20 FOOTPRINT entries. The other
#: 9 (Haywood + the 8 coastal counties) were deliberately added for real,
#: confirmed coverage (see the module docstring and FOOTPRINT's own comments)
#: but are NOT flip-scoped; see _to_listing()'s FORECLOSURE_SALE remap below.
_FLIP_FOOTPRINT_NAMES = frozenset(c.name for c in _FLIP_FOOTPRINT_NC)

# Publication window and per-query page cap. The platform's "current search"
# index only reaches back 12 months; older notices need its Archive Search.
_DAYS = os.environ.get("NCNOTICES_COUNTY_DAYS", "30")
_MAX_PAGES = int(os.environ.get("NCNOTICES_COUNTY_MAX_PAGES", "6"))
_YEAR_DAYS = "365"

# Bounded, best-effort Details.aspx backfill for rows still missing a
# street_address after the preview parse -- see fetch_notice_detail() and
# the module docstring's WALL section. Set NCNOTICES_COUNTY_DETAIL_FETCH=0
# to disable entirely.
_DETAIL_FETCH_ENABLED = os.environ.get("NCNOTICES_COUNTY_DETAIL_FETCH", "1") == "1"
_MAX_DETAIL_FETCH = int(os.environ.get("NCNOTICES_COUNTY_MAX_DETAIL_FETCH", "25"))

_FORECLOSURE_MAX_PAGES = int(os.environ.get("NCNOTICES_COUNTY_FORECLOSURE_MAX_PAGES", "16"))

# (keyword, match mode, page cap, lookback days). AND-mode queries run first so
# the match-mode radio (itself a postback) is toggled exactly once for the
# EXACT block.
#
# The lookback varies by cadence, which matters: recurring court notices are
# fresh weekly and a 30-day window keeps them current, but the NCGS 105-369
# tax-lien advertisement is an ANNUAL filing published ~March-June. On a 30-day
# window it returns 0 for ten months of the year; over 12 months it returns the
# handful that exist (7 across the footprint, 2026-07-31). It is cheap — one
# page — so it gets the full year and lands whenever the run happens.
_QUERIES: tuple[tuple[str, str, int, str], ...] = (
    # Catches substitute-trustee sales, upset bids, notices of default AND the
    # county-as-plaintiff tax-foreclosure suits (NCGS 105-374), which all carry
    # the word "foreclosure" in the caption.
    #
    # Page cap is _FORECLOSURE_MAX_PAGES, not _MAX_PAGES: measured live
    # 2026-12-19, this query returns 618 rows (13 pages of 50) over 30 days across
    # the 62 ticked counties. The old 6-page cap kept 300 and dropped 318 rows, i.e.
    # 256 of 505 parseable listings (51%). Every candidate keyword tried that day
    # (substitute trustee, notice of foreclosure sale, upset bid, claim of lien...)
    # was a subset of this population, so the gap was the cap, not a missing keyword.
    ("foreclosure", "AND", _FORECLOSURE_MAX_PAGES, _DAYS),
    ("delinquent taxes", "AND", 3, _YEAR_DAYS),
    # 2026-10-07 title-clearing lanes (docs/new_sources_2026-10-07_liens_courts.md,
    # NC-NOTICES-TITLE): partition proceedings, quiet-title suits and the service-by-
    # publication notices that name a record owner's unknown heirs. These are other
    # people's title-clearing work, published; until now no query asked for them.
    ("partition", "AND", 3, _DAYS),
    # NCGS 105-369 annual tax-lien advertisement — exact caption, few hits.
    ("advertisement of tax liens", "EXACT", 2, _YEAR_DAYS),
    # NCGS 28A-14-1 estate notice — exact caption keeps out generic "creditors".
    ("notice to creditors", "EXACT", _MAX_PAGES, _DAYS),
    ("quiet title", "EXACT", 3, _DAYS),
    ("unknown heirs", "EXACT", 3, _DAYS),
    ("heirs at law", "EXACT", 3, _DAYS),
)

# ---- classification -------------------------------------------------------
# A county/municipality suing as plaintiff IS the NC in-rem tax-foreclosure
# caption ("COUNTY OF BUNCOMBE, a Body Politic and Corporate, Plaintiff").
# The word "tax" itself usually sits past the preview truncation, so the
# caption is the signal.
_TAX_AD_RE = re.compile(r"advertisement of tax liens|tax liens on real property|"
                        r"105[-\s]?369|unpaid\s+(?:20\d{2}\s+)?taxes are a lien", re.I)
_TAX_PLAINTIFF_RE = re.compile(
    r"(?:county|city|town|village) of\s+[A-Z][A-Za-z .'-]{2,25}?,?\s*"
    r"(?:a body politic[^,]*,?\s*)?plaintiff", re.I)
_TAX_WORDS_RE = re.compile(r"\b(?:delinquent tax|unpaid tax|tax lien|tax foreclosure|"
                           r"in rem|105-374)\b", re.I)
_PROBATE_RE = re.compile(
    r"notice to creditors|having qualified as (?:the )?"
    r"(?:limited )?(?:executor|executrix|administrator|administratrix|"
    r"collector|personal representative)|estate of[^,]{2,60},?\s*deceased", re.I)
_SALE_RE = re.compile(
    r"notice of (?:default and )?(?:substitute trustee'?s? )?foreclosure sale|"
    r"foreclosure sale of real property|notice of sale of real estate|"
    r"power of sale|will be (?:offered for sale|sold)|public auction|upset bid", re.I)
_FORECLOSURE_RE = re.compile(
    r"foreclosure|substitute trustee|deed of trust", re.I)
_PUBLICATION_SERVICE_RE = re.compile(
    r"notice of service of process by publication|service by publication|"
    r"summons|notice of hearing", re.I)

# ---- field extraction -----------------------------------------------------
# NC case numbers: 26SP000128-440, 22CVD003028-100, 26CV003253-100, 26E001083-100
# plus the older spaced form "24 SP 123".
_CASE_RE = re.compile(r"\b(\d{2}(?:SP|CVD|CVS|CV|E|M)\d{3,9}(?:-\d{2,4})?)\b")
_CASE_SPACED_RE = re.compile(r"\b(\d{2}\s+(?:SP|CVD|CVS|CV|E)\s+\d{3,6})\b", re.I)
_PARCEL_RE = re.compile(
    r"\b(?:PIN|Parcel(?:\s+(?:ID|Number|No\.?))?|Tax\s+Map)\s*[:#]?\s*"
    r"([0-9][0-9A-Za-z.\-]{4,24})", re.I)
# Word-boundaried street suffixes so "St" inside "Estate" can't match.
_ADDR_RE = re.compile(
    r"\b(\d{1,6}\s+[A-Z0-9][\w .'\-]{2,40}?\b(?:Road|Rd|Street|St|Drive|Dr|Lane|Ln|"
    r"Avenue|Ave|Highway|Hwy|Boulevard|Blvd|Circle|Cir|Court|Ct|Way|Place|Pl|"
    r"Trail|Trl|Parkway|Pkwy)\b\.?)", re.I)
# On a notice with no real "commonly known as <address>" clause in the scraped
# preview text (common — the grid-preview snippet is a truncated excerpt, not
# the full notice), _ADDR_RE can still fire on a coincidental case-number-looking
# digit run followed, well past it, by a suffix word that's part of ordinary
# legal boilerplate rather than a street name (confirmed live 2026-09-28: 36 of
# 407 board rows for this source carry a "street_address" that is actually a
# fragment of "NOTICE OF FORECLOSURE SALE ... Deed of Trust ..." text). A real
# match from this regex is always short (the middle group is capped at 40 chars,
# plus the digit/space/suffix-word overhead), so anything long, or containing an
# unmistakable legal-notice phrase, is never a street address — reject it rather
# than accept a confidently wrong one (this repo's rule throughout: a wrong
# result is worse than no result).
_ADDR_MAX_LEN = 60
_ADDR_BOILERPLATE_RE = re.compile(
    r"\b(?:NOTICE\s+OF|DEED\s+OF\s+TRUST|POWER\s+OF\s+SALE|UNDER\s+AND\s+BY\s+VIRTUE|"
    r"SUBSTITUTE\s+TRUSTEE|FORECLOSURE|EXECUTED\s+BY|IN\s+THE\s+MATTER\s+OF|"
    r"NORTH\s+CAROLINA\s+GENERAL\s+STATUTES?)\b", re.I)


def _plausible_address(candidate: str) -> bool:
    return bool(candidate) and len(candidate) <= _ADDR_MAX_LEN and not _ADDR_BOILERPLATE_RE.search(candidate)
_MONTHS = (r"January|February|March|April|May|June|July|August|September|"
           r"October|November|December")
_SALE_DATE_RE = re.compile(
    rf"(?:will be (?:offered for sale|sold)|sale (?:will be held|is scheduled)|"
    rf"public auction|auction)\b[^.]{{0,140}}?\b((?:{_MONTHS})\s+\d{{1,2}},?\s+\d{{4}})",
    re.I)
_BOOK_PAGE_RE = re.compile(r"Book\s+(?:No\.\s*)?([0-9A-Za-z]{1,8}),?\s+(?:at\s+)?"
                           r"Page\s+([0-9A-Za-z]{1,8})", re.I)
# Grantor of the foreclosed Deed of Trust = the current record owner.
_GRANTOR_RE = re.compile(
    r"(?:deed of trust\s+)?(?:executed(?:\s+and\s+delivered)?|made|given)\s+by\s+"
    r"([A-Z][A-Za-z.'\- ]{2,70}?)(?:\s*\(|,?\s+(?:dated|to\s+[A-Z]|and recorded|"
    r"in favor of|as grantor|Trustee))", re.I)
_RECORD_OWNER_RE = re.compile(
    r"PRESENT RECORD OWNER\(?S?\)?\s*:?\s*([A-Z][A-Za-z.'\- ]{2,70}?)(?:\)|,|\s+to\s+|$)", re.I)
_VS_RE = re.compile(
    r"\bv[s.]{1,3}\.?\s+([A-Z][A-Za-z.'\- ]{2,70}?)"
    r"(?:\s*,|;|\s+et\.?\s*al|\s+defendant|\s+TO\s*:|$)", re.I)
_ESTATE_RE = re.compile(
    r"(?:the\s+)?estate of\s+([A-Z][A-Za-z.'\- ]{2,70}?)"
    r"(?:,|\s+aka\b|\s+a/?k/?a\b|\s+deceased|\s*\()", re.I)
# Plaintiff, deliberately narrow: only the GOVERNMENT entity that brings a tax
# action. A permissive "anything before the word Plaintiff" pattern swallows the
# caption boilerplate that precedes it — "STATE OF NORTH CAROLINA COUNTY OF
# RUTHERFORD RUTHERFORD COUNTY, Plaintiff" came back whole. Matching the entity
# shape instead lets the engine skip the boilerplate and land on the party.
# Private plaintiffs (a bank on a power-of-sale) are simply left None: on this
# source they are rare and the trustee/grantor is the useful name anyway.
_PLAINTIFF_RE = re.compile(
    r"\b((?:CITY|TOWN|VILLAGE|COUNTY) OF [A-Z][A-Za-z]+"
    r"(?:\s+and\s+[A-Z][A-Za-z]+\s+COUNTY)?"
    r"|[A-Z][A-Za-z]+\s+COUNTY)\s*,?\s*"
    r"(?:a body politic[^,]{0,40},?\s*)?Plaintiffs?\b", re.I)
# Subject county named in the notice body, e.g. "HENDERSON COUNTY" / "County of Buncombe".
_BODY_COUNTY_RE = re.compile(
    r"\b(" + "|".join(FOOTPRINT) + r")\s+COUNTY\b", re.I)
_COUNTY_OF_RE = re.compile(
    r"\bCOUNTY OF\s+(" + "|".join(FOOTPRINT) + r")\b", re.I)


# Title-clearing language (2026-10-07). Checked on EVERY row, not only the rows the
# title queries bring in: an NC tax-foreclosure summons by publication routinely names
# "the unknown heirs of" the record owner, and that fact is worth keeping on the row
# whichever branch classifies it.
_QUIET_TITLE_RE = re.compile(r"\bquiet(?:ing)?\s+(?:tax\s+)?title\b", re.I)
_PARTITION_RE = re.compile(r"\bpartition(?:ing)?\b(?!\s+wall)", re.I)
_UNKNOWN_HEIRS_RE = re.compile(
    r"\bunknown\s+heirs\b|\bheirs[-\s]+at[-\s]+law\b|\ball\s+persons\s+claiming\b", re.I)
_HEIRS_OF_RE = re.compile(
    r"\bheirs(?:[-\s]+at[-\s]+law)?(?:\s*,?\s*(?:and\s+)?(?:devisees|assigns|spouses)"
    r"(?:\s*,?\s*(?:and\s+)?(?:devisees|assigns|spouses))*)?\s+of\s+"
    r"([A-Z][A-Za-z.'\- ]{2,60}?)(?:\s*,|;|\s+deceased|\s+and\b|\s+who\b|\s*\(|$)", re.I)


def title_action(text: str) -> dict | None:
    """Which title-clearing proceeding the notice is, or None.

    Returns {"kind": quiet_title | partition | heirs, "unknown_heirs": bool,
    "decedent": <record owner whose heirs are named> or None}."""
    if _QUIET_TITLE_RE.search(text):
        kind = "quiet_title"
    elif _PARTITION_RE.search(text):
        kind = "partition"
    elif _UNKNOWN_HEIRS_RE.search(text):
        kind = "heirs"
    else:
        return None
    m = _HEIRS_OF_RE.search(text)
    decedent = _tidy_name(m.group(1)) if m else None
    if decedent and re.match(r"(?i)^(?:the|said|all|any|each)\b", decedent):
        decedent = None
    return {"kind": kind, "unknown_heirs": bool(_UNKNOWN_HEIRS_RE.search(text)),
            "decedent": decedent}


def _tidy_name(value: str | None) -> str | None:
    """Trim a captured party name of trailing connectives and stray punctuation."""
    if not value:
        return None
    s = pa.clean_text(value).strip(" ,.;:-")
    s = re.sub(r"\s+(?:and|to|dated|of)$", "", s, flags=re.I).strip(" ,.;:-")
    if len(s) < 3 or len(s) > 80:
        return None
    if not re.search(r"[A-Za-z]{2}", s):
        return None
    return s


def _subject_county(text: str, county_meta: str) -> str | None:
    """Resolve the county the notice is ABOUT.

    The grid's ``County:`` field is the publishing paper's county, which is
    routinely wrong for the notice: a Buncombe paper (Beacon Tribune) carries
    Henderson County foreclosure sales. So read the body first and only fall
    back to the publication county.
    """
    m = _BODY_COUNTY_RE.search(text) or _COUNTY_OF_RE.search(text)
    if m:
        return _FOOTPRINT_LOWER.get(m.group(1).lower())
    return _FOOTPRINT_LOWER.get((county_meta or "").strip().lower())


def _classify(text: str) -> tuple[ListingType, str] | None:
    """Map a notice preview to (ListingType, kind). None = not a lead we want.

    Order matters: the annual tax-lien ad and the county-as-plaintiff tax suits
    must be caught before the generic foreclosure branch, because they also
    carry sale/foreclosure language.
    """
    if _TAX_AD_RE.search(text):
        return ListingType.TAX_LIEN, "tax_lien_ad"
    if _TAX_PLAINTIFF_RE.search(text) or _TAX_WORDS_RE.search(text):
        # A tax action: a scheduled sale is a TAX_SALE, a summons/publication
        # notice is the suit being filed (pre-sale) — that's a lis pendens.
        if _SALE_RE.search(text):
            return ListingType.TAX_SALE, "tax_foreclosure"
        if _PUBLICATION_SERVICE_RE.search(text):
            return ListingType.LIS_PENDENS, "tax_foreclosure"
        return ListingType.TAX_LIEN, "tax_foreclosure"
    if _PROBATE_RE.search(text):
        return ListingType.PROBATE_NOTICE, "estate"
    if _FORECLOSURE_RE.search(text):
        if _SALE_RE.search(text):
            return ListingType.FORECLOSURE_SALE, "foreclosure"
        return ListingType.LIS_PENDENS, "foreclosure"
    # 2026-10-07: a partition proceeding, a quiet-title suit or an unknown-heirs
    # publication is a pending action against the title -- the lis pendens lane.
    ta = title_action(text)
    if ta:
        return ListingType.LIS_PENDENS, ta["kind"]
    return None


def _party(text: str, kind: str) -> str | None:
    """The property owner named in the notice, or None.

    Every branch of this source names the owner, just under a different label:
    an estate notice names the decedent, a power-of-sale notice names the
    grantor of the foreclosed Deed of Trust, and a tax/civil action names the
    defendant. Preference runs most-authoritative first — an explicit
    "PRESENT RECORD OWNER(S)" beats the grantor, which beats the defendant
    caption (which can pick up a co-defendant).
    """
    if kind == "estate":
        m = _ESTATE_RE.search(text)
        return _tidy_name(m.group(1)) if m else None
    if kind in ("quiet_title", "partition", "heirs"):
        ta = title_action(text)
        if ta and ta.get("decedent"):
            return ta["decedent"]   # the record owner whose heirs the suit names
    for pattern in (_RECORD_OWNER_RE, _GRANTOR_RE, _VS_RE):
        m = pattern.search(text)
        if m:
            name = _tidy_name(m.group(1))
            if name:
                return name
    return None


def _sale_date(text: str) -> datetime | None:
    """Best-effort sale date. Usually None — the date sits past the preview cut."""
    m = _SALE_DATE_RE.search(text)
    if not m:
        return None
    month, day, year = re.split(r"[,\s]+", m.group(1).strip())[:3]
    return pa.parse_date(f"{month} {day}, {year}")


def _to_listing(notice: dict, slug: str) -> Listing | None:
    """Turn one parsed grid row into a Listing, or None if out of scope."""
    text = notice.get("text") or ""
    if not text:
        return None
    classified = _classify(text)
    if not classified:
        return None
    listing_type, kind = classified
    county = _subject_county(text, notice.get("county_meta", ""))
    if not county:
        return None

    # FOUND 2026-10-04 (HERMES extraction-completeness audit, public_notices
    # batch): FOOTPRINT deliberately spans the 11 real 18-county-footprint NC
    # counties PLUS 9 counties added for distress-signal coverage only
    # (Haywood + the 8 coastal counties -- see FOOTPRINT's own comments).
    # ListingType.FORECLOSURE_SALE is a "flip" type (main._FLIP_LISTING_TYPES)
    # gated to the narrow 18-county footprint by main._flip_outside_footprint()
    # -- checked before every other admission path, with no exception, and
    # this source is not in main.COASTAL_COUNTY_BYPASS_SOURCES (which excludes
    # flip-type rows from its bypass regardless). Confirmed directly via
    # main._in_scope(): a real-shaped Brunswick County substitute-trustee
    # "will offer for sale ... at public auction" notice -- exactly the
    # caption shape this scraper's own _SALE_RE/_FORECLOSURE_RE match --
    # classifies FORECLOSURE_SALE and comes back False, meaning every
    # genuinely-scheduled sale notice for one of these 9 counties has been
    # silently dropped at the board gate since each was added to FOOTPRINT
    # (Haywood 2026-09-30, coastal 2026-08-12). The 11 true footprint
    # counties are unaffected (confirmed they ARE in config.NC_COUNTIES) and
    # deliberately keep the flip classification. Only the 9 non-flip-scoped
    # counties are remapped, so FORECLOSURE_SALE's narrower flip semantics
    # are preserved everywhere they still apply.
    if listing_type == ListingType.FORECLOSURE_SALE and county not in _FLIP_FOOTPRINT_NAMES:
        listing_type = ListingType.LIS_PENDENS

    owner = _party(text, kind)
    case_m = _CASE_RE.search(text) or _CASE_SPACED_RE.search(text)
    parcel_m = _PARCEL_RE.search(text)
    addr_m = None if kind == "estate" else _ADDR_RE.search(text)
    street_address = pa.clean_text(addr_m.group(1)) if addr_m else None
    if street_address and not _plausible_address(street_address):
        street_address = None
    book_m = _BOOK_PAGE_RE.search(text)
    plaintiff_m = _PLAINTIFF_RE.search(text)
    published = notice.get("published_at")

    raw: dict = {
        "public_notice": {
            "site": "ncnotices.com",
            "notice_id": notice.get("notice_id"),
            "publication": notice.get("publication") or None,
            "publication_county": notice.get("county_meta") or None,
            "publication_date": notice.get("date_text") or None,
            # Machine-readable copy of the same date, for downstream recency.
            "published_at": published.isoformat() if published else None,
            "kind": kind,
            "preview_text": text[:4000],
            "preview_truncated": True,
        }
    }
    ta = title_action(text)
    if ta:
        raw["public_notice"]["title_action"] = ta
        if ta["kind"] == "partition":
            raw["relationship_signal"] = {
                "kind": "partition", "keyword": "partition_notice",
                "tagged_at": datetime.utcnow().isoformat() + "Z"}
    if book_m:
        # Deed-of-Trust book/page — the join key for a ROD document pull.
        raw["public_notice"]["deed_of_trust"] = {
            "book": book_m.group(1), "page": book_m.group(2)}
    if kind == "estate":
        raw["relationship_signal"] = {
            "kind": "probate", "keyword": "notice_to_creditors",
            "tagged_at": datetime.utcnow().isoformat() + "Z"}
        raw["probate"] = {"decedent": owner, "es_case_number":
                          case_m.group(1) if case_m else None}

    return Listing(
        source=slug,
        source_url=_DETAIL_URL.format(notice.get("notice_id")),
        listing_type=listing_type,
        property_kind=PropertyKind.UNKNOWN,
        state="NC",
        county=county,
        city=(notice.get("city_meta") or "").strip().title() or None,
        street_address=street_address,
        parcel_id=(parcel_m.group(1) if parcel_m else None),
        sale_date=_sale_date(text) if kind != "estate" else None,
        foreclosure_process=("tax" if kind in ("tax_lien_ad", "tax_foreclosure")
                             else "power_of_sale" if kind == "foreclosure" else None),
        plaintiff=(_tidy_name(plaintiff_m.group(1)) if plaintiff_m else None),
        defendant=owner,
        owner_name=owner,
        case_number=(case_m.group(1) if case_m else None),
        # 200 -> 400. The site's preview is ~300 chars and the SALE DATE often sits
        # past char 200: only 45 of 310 notices kept a parseable "Date of Sale" cue
        # at 200, and a foreclosure with no sale date is not actionable — it cannot
        # be sorted by urgency and never reaches the future-dated call list. The
        # preview is all we get (the full body is behind a reCAPTCHA gate), so
        # throwing away a third of it was pure loss.
        description=text[:400],
        # first_seen tracks when WE saw the row (sibling-scraper convention);
        # the notice's own publication date rides along in raw.
        first_seen=datetime.utcnow(),
        last_seen=datetime.utcnow(),
        raw=raw,
    )


# ---- detail-page fetch (shared with the sibling ncpublicnotices.py) ------
# See the module docstring's WALL section for the live-verification history.
# Both failure modes observed 2026-10-13 are checked and treated the same
# way (return None, no retry, no bypass attempt):
#   - the Cloudflare Turnstile challenge is still visibly unresolved, or
#   - the challenge resolved but the server's own postback still errored
#     ("Sorry, there was a problem loading...") and the notice-body span
#     rendered empty regardless of category.
_DETAIL_GATE_TOKENS: tuple[str, ...] = (
    "complete the captcha",
    "complete the recaptcha",
    "must complete the",
    "i agree, view notice",
    "sorry, there was a problem loading",
)


async def fetch_notice_detail(detail_url: str) -> str | None:
    """Best-effort, NON-FATAL fetch of one Details.aspx page's revealed body.

    Category-agnostic: clicks the "I Agree, View Notice" Terms-of-Use
    button that gates EVERY notice on this site regardless of what kind it
    is, gives an invisible Cloudflare Turnstile check a few seconds to
    auto-verify client-side before submitting (clicking too early races it
    and reliably produces the server-side postback error below), then
    returns the plain-text page body for the caller to grep for whatever
    fields it wants -- or None when the gate is still up, the postback
    errored, or the fetch failed outright. Never raises. Never solves a
    CAPTCHA/challenge; it only waits for one that may resolve on its own.
    """
    try:
        from scrapling.fetchers import StealthyFetcher
        from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
    except ImportError:
        log.warning("nc_notices_counties.scrapling_missing")
        return None

    revealed: dict[str, str] = {"html": ""}

    async def reveal(page) -> None:
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        for _ in range(8):
            try:
                pending = await page.evaluate(
                    "() => { const el = document.querySelector("
                    "\"[id^='cf-chl-widget'][id$='_response']\"); "
                    "return !(el && el.value && el.value.length > 0); }"
                )
            except Exception:
                break
            if not pending:
                break
            try:
                await page.wait_for_timeout(1000)
            except Exception:
                break
        for sel in (
            "#ctl00_ContentPlaceHolder1_PublicNoticeDetailsBody1_btnViewNotice",
            "input[id$='btnViewNotice']",
        ):
            try:
                await page.click(sel, timeout=5000)
                break
            except Exception:
                continue
        try:
            await page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        try:
            await page.wait_for_timeout(1200)
        except Exception:
            pass
        try:
            revealed["html"] = await page.content()
        except Exception:
            revealed["html"] = ""

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                await StealthyFetcher.async_fetch(
                    detail_url, headless=True, network_idle=True, timeout=60000,
                    page_action=reveal,
                )
    except Exception as exc:
        log.debug("nc_notices_counties.detail_fetch_fail",
                  url=detail_url[:120], error=str(exc)[:160])
        return None

    html = revealed["html"]
    if not html:
        return None
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()
    low = text.lower()
    if any(tok in low for tok in _DETAIL_GATE_TOKENS):
        return None
    return text


async def _enrich_missing_addresses(listings: list[Listing]) -> None:
    """Bounded backfill: for listings still missing street_address after
    the preview parse (excluding probate, where no address is expected --
    see the module docstring), fetch the real Details.aspx body and
    re-apply this module's own field regexes against it. Bounded by
    _MAX_DETAIL_FETCH so a big run can't blow the timeout; every per-row
    failure is swallowed -- this only ever adds fields, never removes or
    breaks anything. Mutates listings in place."""
    fetched = 0
    for li in listings:
        if fetched >= _MAX_DETAIL_FETCH:
            break
        if li.street_address or li.listing_type == ListingType.PROBATE_NOTICE:
            continue
        if not li.source_url or "Details.aspx" not in li.source_url:
            continue
        fetched += 1
        text = await fetch_notice_detail(li.source_url)
        if not text:
            continue
        addr_m = _ADDR_RE.search(text)
        if addr_m:
            candidate = pa.clean_text(addr_m.group(1))
            if _plausible_address(candidate):
                li.street_address = candidate
        if not li.parcel_id:
            parcel_m = _PARCEL_RE.search(text)
            if parcel_m:
                li.parcel_id = parcel_m.group(1)
        if not li.sale_date:
            sale_dt = _sale_date(text)
            if sale_dt:
                li.sale_date = sale_dt
        if not li.case_number:
            case_m = _CASE_RE.search(text) or _CASE_SPACED_RE.search(text)
            if case_m:
                li.case_number = case_m.group(1)
        raw = li.raw if isinstance(li.raw, dict) else {}
        pn = dict(raw.get("public_notice") or {})
        pn["detail_body_fetched"] = True
        raw["public_notice"] = pn
        li.raw = raw
    if fetched:
        log.info("nc_notices_counties.detail_backfill_done", attempted=fetched)


async def _render_queries() -> list[str]:
    """Drive the advanced search once and return every captured results page.

    One browser session: expand the County accordion, tick the 11 footprint
    counties (one postback each), set the publication window, then run each
    query and page through it. Every step is non-fatal — a broken step returns
    whatever was captured so far rather than losing the run.
    """
    try:
        from scrapling.fetchers import StealthyFetcher
        from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
    except ImportError:
        log.warning("nc_notices_counties.scrapling_missing")
        return []

    pages: list[str] = []
    stats: dict[str, int] = {}

    async def _settle(page, ms: int = 1500) -> None:
        try:
            await page.wait_for_load_state("networkidle", timeout=25000)
        except Exception:
            pass
        try:
            await page.wait_for_timeout(ms)
        except Exception:
            pass

    async def _ensure_expanded(page, container: str, probe: str) -> None:
        """Open a sidebar filter group if it is closed.

        The groups are accordions whose inputs are ``display:none`` while
        collapsed, and clicking the header TOGGLES — so this checks a known
        child first and is safe to call repeatedly. It has to be: every btnGo
        is a full postback that re-renders the sidebar collapsed again.
        """
        try:
            if await page.is_visible(probe):
                return
        except Exception:
            pass
        try:
            await page.click(f"{container} label.header", timeout=8000)
            await page.wait_for_timeout(600)
        except Exception:
            pass

    async def _tick_county(page, name: str) -> bool:
        cid = await page.evaluate(
            """(args) => {
                const ul = document.getElementById(args.list);
                if (!ul) return null;
                for (const lb of ul.querySelectorAll('label')) {
                    if ((lb.textContent || '').trim().toLowerCase() === args.name.toLowerCase())
                        return lb.getAttribute('for');
                }
                return null;
            }""",
            {"list": _LST_COUNTY, "name": name},
        )
        if not cid:
            log.warning("nc_notices_counties.county_missing", county=name)
            return False
        # Each tick is a postback that re-collapses the group, so re-open it
        # before the next one — otherwise every check() burns its full timeout
        # against a display:none input before falling through to the JS path.
        await _ensure_expanded(page, _DIV_COUNTY, f"#{cid}")
        try:
            await page.check(f"#{cid}", timeout=6000)
        except Exception:
            # The site's own onclick fires __doPostBack. click() alone both
            # ticks the box and posts back — pre-setting .checked would make
            # this click untick it.
            try:
                await page.evaluate(f"() => document.getElementById({cid!r}).click()")
            except Exception:
                return False
        await _settle(page)
        try:
            return bool(await page.evaluate(
                f"() => {{const e = document.getElementById({cid!r}); return e && e.checked;}}"))
        except Exception:
            return False

    async def _run_query(page, keyword: str, cap: int, days: str) -> int:
        try:
            # The window is form state, so it is re-applied per query — btnGo
            # re-runs the whole search with whatever is in the box. The previous
            # query's postback re-collapsed the group, hence the re-expand.
            await _ensure_expanded(page, _DIV_DATE, _TXT_DAYS)
            await page.fill(_TXT_DAYS, str(days), timeout=6000)
        except Exception as exc:
            log.warning("nc_notices_counties.date_window_fail",
                        keyword=keyword, error=str(exc)[:120])
        try:
            await page.fill(_TXT_SEARCH, keyword, timeout=8000)
            await page.click(_BTN_GO, timeout=10000)
        except Exception as exc:
            log.warning("nc_notices_counties.query_submit_fail",
                        keyword=keyword, error=str(exc)[:160])
            return 0
        await _settle(page, 2500)
        try:
            await page.select_option(_DDL_PER_PAGE, _PER_PAGE_MAX, timeout=8000)
            await _settle(page, 2000)
        except Exception:
            pass  # grid may be unpaged (few results) — page 1 is still valid

        captured = 0
        for _ in range(max(1, cap)):
            try:
                html = await page.content()
            except Exception:
                break
            pages.append(html)
            captured += 1
            total = pa.total_pages(html)
            current = pa.current_page(html)
            if total is not None and current is not None and current >= total:
                break
            try:
                btn = await page.query_selector(_BTN_NEXT)
                if not btn or not await btn.is_enabled():
                    break
                await btn.click(timeout=8000)
            except Exception:
                break
            await _settle(page, 2000)
            try:
                if pa.current_page(await page.content()) == current:
                    break   # pager stuck — stop rather than re-capture page N
            except Exception:
                break
        return captured

    async def page_action(page):
        await _settle(page, 1000)
        await _ensure_expanded(page, _DIV_COUNTY, f"#{_LST_COUNTY}")
        ticked = [c for c in FOOTPRINT if await _tick_county(page, c)]
        stats["counties_ticked"] = len(ticked)
        log.info("nc_notices_counties.counties_selected",
                 ticked=len(ticked), of=len(FOOTPRINT))
        if not ticked:
            # Without the county filter this is the old statewide scrape, whose
            # rows carry no county metadata — bail rather than emit junk.
            log.warning("nc_notices_counties.no_county_filter")
            return

        mode = "AND"   # the form's default (All Words)
        for keyword, want_mode, cap, days in _QUERIES:
            if want_mode != mode:
                try:
                    await page.evaluate(
                        f"() => document.getElementById({_RDO_TYPE[want_mode]!r}).click()")
                    await _settle(page)
                    mode = want_mode
                except Exception as exc:
                    log.warning("nc_notices_counties.mode_switch_fail",
                                mode=want_mode, error=str(exc)[:120])
            captured = await _run_query(page, keyword, cap, days)
            stats[f"pages:{keyword}"] = captured
            log.info("nc_notices_counties.query_done",
                     keyword=keyword, mode=want_mode, days=days, pages=captured)

    try:
        async for attempt in AsyncRetrying(
            stop=stop_after_attempt(3),
            wait=wait_exponential_jitter(initial=1, max=8),
            retry=retry_if_exception_type((PlaywrightError, PlaywrightTimeoutError, TimeoutError)),
            reraise=True,
        ):
            with attempt:
                await StealthyFetcher.async_fetch(
                    _BASE, headless=True, network_idle=True,
                    timeout=_RENDER_TIMEOUT_MS, page_action=page_action,
                )
    except Exception as exc:
        log.warning("nc_notices_counties.fetch_fail", error=str(exc)[:200])
    log.info("nc_notices_counties.render_done", pages=len(pages), **stats)
    return pages


class NCNoticesCounties(BaseScraper):
    slug = "public_notices.nc_notices_counties"
    name = "NC Public Notices, county-scoped (ncnotices.com — foreclosure/tax/estate)"
    category = "public_notices"
    expected_min_count = 0
    # 20 county postbacks + 8 queries (4 added 2026-10-07 at up to 3 pages each),
    # all in one session.
    timeout_s = 900.0

    async def fetch(self) -> Iterable[Listing]:
        pages = await _render_queries()
        out: list[Listing] = []
        seen: set[str] = set()
        for html in pages:
            for notice in pa.parse_grid(html):
                nid = notice.get("notice_id") or ""
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                try:
                    listing = _to_listing(notice, self.slug)
                except Exception as exc:   # one malformed row must not kill the run
                    log.warning("nc_notices_counties.row_fail",
                                notice_id=nid, error=str(exc)[:160])
                    continue
                if listing:
                    out.append(listing)
        if _DETAIL_FETCH_ENABLED and out:
            try:
                await _enrich_missing_addresses(out)
            except Exception as exc:   # best-effort backfill must not kill the run
                log.warning("nc_notices_counties.detail_backfill_fail",
                            error=str(exc)[:160])
        log.info("nc_notices_counties.done",
                 pages=len(pages), notices=len(seen), leads=len(out))
        return out
