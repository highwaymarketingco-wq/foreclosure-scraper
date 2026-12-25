"""Static config: counties, source toggles, run knobs."""
from __future__ import annotations

import os
from dataclasses import dataclass

from .validation import (
    NC_COUNTIES as _ALL_NC_COUNTIES,
    SC_COUNTIES as _ALL_SC_COUNTIES,
    normalize_county as _normalize_county_name,
)


@dataclass(frozen=True)
class County:
    name: str
    state: str
    fips: str
    seat: str
    aliases: tuple[str, ...] = ()


SC_COUNTIES: tuple[County, ...] = (
    # Upstate SC corridor.
    # Iteration history:
    #   2026-05-07a — pruned Greenville
    #   2026-05-07c — re-added Greenville
    #   2026-05-14  — pruned Greenville again per user direction
    County("Spartanburg", "SC", "45083", "Spartanburg"),
    County("Anderson", "SC", "45007", "Anderson"),
    County("Pickens", "SC", "45077", "Pickens"),
    County("Oconee", "SC", "45073", "Walhalla"),
    County("Cherokee", "SC", "45021", "Gaffney"),
    County("Union", "SC", "45087", "Union"),
    County("Laurens", "SC", "45059", "Laurens"),
)

NC_COUNTIES: tuple[County, ...] = (
    # WNC mountains + foothills only. Scope is strictly upstate-SC / WNC
    # corridor west of Charlotte.
    # Iteration history:
    #   2026-05-07a — pruned 11 eastern-NC counties (Wake/Forsyth/
    #     Guilford/Durham/Cumberland/Alamance/Iredell/Cabarrus/Union/
    #     Pitt/Johnston). Too far east of WNC.
    #   2026-05-07b — pruned 3 more (Mecklenburg, Madison, Yancey).
    #   2026-05-15  — pruned New Hanover / Brunswick / Onslow per user
    #     direction "anything east of Charlotte should be removed".
    County("Rutherford", "NC", "37161", "Rutherfordton"),
    County("Cleveland", "NC", "37045", "Shelby"),
    County("Henderson", "NC", "37089", "Hendersonville"),
    County("Polk", "NC", "37149", "Columbus"),
    County("Gaston", "NC", "37071", "Gastonia"),
    County("Buncombe", "NC", "37021", "Asheville"),
    County("Transylvania", "NC", "37175", "Brevard"),
    County("McDowell", "NC", "37111", "Marion"),
    County("Lincoln", "NC", "37109", "Lincolnton"),
    County("Mitchell", "NC", "37121", "Bakersville"),
    County("Burke", "NC", "37023", "Morganton"),
)

ALL_COUNTIES: tuple[County, ...] = SC_COUNTIES + NC_COUNTIES

COUNTY_BY_KEY: dict[str, County] = {
    f"{c.state}-{c.name.lower()}": c for c in ALL_COUNTIES
}


def in_scope(county_name: str | None, state: str | None) -> bool:
    """Return True if a (county, state) pair is one we track.

    Deny set takes precedence over the allow list AND the zip-prefix
    fallback (in main._in_scope) — listings in these counties never
    appear regardless of how they were attributed.
    """
    if not county_name or not state:
        return False
    norm = county_name.lower().replace(" county", "").strip()
    state_u = state.upper()
    if (norm.title(), state_u) in SCOPE_DENY_COUNTIES_NORMALIZED:
        return False
    key = f"{state_u}-{norm}"
    return key in COUNTY_BY_KEY


def in_scope_distressed(county_name: str | None, state: str | None) -> bool:
    """Return True if a (county, state) pair is any real NC or SC county.

    Added 2026-09-15. `in_scope()` above encodes an 18-county "flip"
    footprint from a 2026-05 decision (Upstate SC / WNC corridor only) --
    but the standing mission scope, confirmed directly with the user this
    same day, is narrower than that only for FLIP-type leads (an actual
    scheduled foreclosure/sheriff/HOA sale or REO -- something you could
    go bid on or buy today): "if its a flip, its only in the counties we
    talked about. if its a distressed property its anywhere in nc and
    sc." Every other listing type (tax delinquency, liens, probate,
    divorce, bankruptcy, elderly/disabled exemption, tax-sale overage,
    the generic DISTRESSED type itself, etc.) is a LEAD, not an
    immediate transaction, and should be admissible in any of the 146
    real NC+SC counties -- which is the majority of what this project has
    actually been building for weeks (Greenville, Dillon, Jasper,
    Berkeley, Wake, Edgecombe, and dozens more, none of them in the
    18-county footprint `in_scope()` still encodes).

    Deliberately does NOT apply SCOPE_DENY_COUNTIES: those entries encode
    reasons like "Mecklenburg — out of user's flip target" and "Horry
    excluded per user direction" that were about the FLIP scope
    specifically (or predate the distressed-anywhere direction); the
    user's own words above ("anywhere in nc and sc") carry no carve-outs,
    so none are applied here. See main.py's `_in_scope()` for how this is
    actually wired in per-listing-type -- this function only answers "is
    this a real county name," not which lane a given listing takes.
    """
    if not county_name or not state:
        return False
    state_u = state.upper()
    if state_u not in ("NC", "SC"):
        return False
    # "Statewide" is a deliberate placeholder some sources use when a lead
    # genuinely isn't tied to one county (e.g. counties_sc.sc_des_brownfields,
    # which doesn't extract per-site county detail) -- not a data error, and
    # not a specific place that could be out-of-scope. Treat it the same way
    # main._in_scope() already treats a genuinely empty county for
    # SCOPE_BYPASS_SOURCES: admitted, since the state itself is one we track.
    if county_name.strip().lower() == "statewide":
        return True
    norm = _normalize_county_name(county_name)
    if state_u == "NC":
        return norm in _ALL_NC_COUNTIES
    return norm in _ALL_SC_COUNTIES


# Counties where listings should NEVER appear, even when they came from
# a SCOPE_BYPASS source (CourtListener bankruptcy/civil/adversary) or
# matched on SCOPE_ZIP_PREFIXES (e.g. 287xx covers Haywood NC, 296xx
# covers Abbeville SC). User direction 2026-05-07: explicitly drop
# these even though they'd otherwise sneak in via the zip fallback.
SCOPE_DENY_COUNTIES: tuple[tuple[str, str], ...] = (
    # 2026-05-07b — Charlotte + adjacent WNC pruning
    ("Mecklenburg", "NC"),  # Charlotte — out of user's flip target
    ("Madison", "NC"),
    ("Yancey", "NC"),
    ("Haywood", "NC"),
    ("Abbeville", "SC"),
    # 2026-05-07d — eastern NC counties pruned in rollback A but
    # leaking back in via SCOPE_BYPASS_SOURCES (CourtListener
    # bankruptcy/civil/adversary, which skip county checks). Run #16
    # forensics found 20 Cabarrus + 19 Union NC + 4 Rowan + 3 Iredell
    # + 1 Swain BK listings showing on the dashboard despite their
    # counties not being in NC_COUNTIES. Explicit deny plugs that.
    ("Wake", "NC"),
    ("Forsyth", "NC"),
    ("Guilford", "NC"),
    ("Durham", "NC"),
    ("Cumberland", "NC"),
    ("Alamance", "NC"),
    ("Iredell", "NC"),
    ("Cabarrus", "NC"),
    ("Union", "NC"),
    ("Pitt", "NC"),
    ("Johnston", "NC"),
    ("Rowan", "NC"),
    ("Swain", "NC"),
    # 2026-06-19 QA audit — far-western NC (287xx/288xx) + piedmont (280/281)
    # counties leaking in via the zip-prefix fallback. Fannie HomePath alone
    # shipped ~200 rows in Macon/Jackson/Graham. None are in the 18-county scope.
    ("Macon", "NC"),
    ("Jackson", "NC"),
    ("Graham", "NC"),
    ("Clay", "NC"),
    ("Cherokee", "NC"),   # NC Cherokee — distinct from in-scope Cherokee, SC
    ("Stanly", "NC"),
    ("Davidson", "NC"),
    ("Anson", "NC"),
    # SC counties south of Newberry / around Augusta — never were in
    # SC_COUNTIES but BK / lis pendens leak via the 296 zip prefix.
    ("Newberry", "SC"),
    ("Greenwood", "SC"),
    # 2026-05-14 — Greenville SC re-pruned per user direction. The 296xx
    # zip prefix covers Greenville too, so without explicit deny the
    # zip-fallback would re-let it in.
    ("Greenville", "SC"),
    # Horry SC (Myrtle Beach) was denied here from 2026-08-12 to 2026-12-24. The owner
    # put it back in the foreclosure lane on 2026-12-24 ("you can include horry"): it is a
    # coastal county again (main.OCEANFRONT_COASTAL_COUNTIES), so a foreclosure there is
    # admitted by the beach-drive rule like Georgetown's. Distress leads were never
    # limited by this list: every NC and SC county counts.
    # 2026-05-15 — coastal NC pruned per user direction ("anything east
    # of Charlotte should be removed"). New Hanover / Brunswick / Onslow
    # were previously in NC_COUNTIES; explicit deny ensures the 284 zip
    # prefix can't sneak them back in via the zip fallback.
    ("New Hanover", "NC"),
    ("Brunswick", "NC"),
    ("Onslow", "NC"),
    # Other coastal/eastern NC counties the 284 prefix might catch.
    ("Pender", "NC"),
    ("Sampson", "NC"),
    # 2026-08-18 — remaining out-of-footprint counties found on board audit.
    # Hyde (eastern NC), Georgetown/Charleston/Beaufort (coastal SC), and
    # other eastern NC coastal counties that leak via CourtListener or
    # zip-prefix fallback. None are in the 18-county WNC+Upstate scope.
    ("Hyde", "NC"),
    ("Dare", "NC"),
    ("Carteret", "NC"),
    ("Currituck", "NC"),
    ("Beaufort", "SC"),
    ("Georgetown", "SC"),
    ("Charleston", "SC"),
)
# Pre-normalized for fast lookup in in_scope() + main._in_scope.
SCOPE_DENY_COUNTIES_NORMALIZED: frozenset[tuple[str, str]] = frozenset(
    (c, s) for c, s in SCOPE_DENY_COUNTIES
)


# ZIP code prefixes commonly inside our scope. Used as a fallback
# when a listing has no explicit county field but does have a ZIP.
SCOPE_ZIP_PREFIXES: tuple[str, ...] = (
    # SC upstate proper (296xx is Greenville+Spartanburg+Anderson+Pickens+Oconee+
    # Laurens+Union+Cherokee). 298xx covers the south-of-Newberry strip we
    # explicitly excluded — kept off scope so we don't pull stale southern data.
    "293",  # Cherokee SC (Gaffney area)
    "296",  # Greenville+Spartanburg+Anderson+Pickens+Oconee+Laurens+Union
    # NC western piedmont + WNC mountains: Asheville/Hendersonville/Charlotte
    # corridor + Gaston/Cleveland/Rutherford/Polk
    # 2026-06-19: "282" removed — it is pure Charlotte/Mecklenburg (a DENIED
    # county); it was admitting ~99 empty-county Charlotte rows via the fallback.
    "280", "281", "287", "288",
    # 2026-05-15: 284 (Wilmington/Brunswick/Pender/Sampson) removed per
    # user direction — anything east of Charlotte is out of scope.
)


@dataclass(frozen=True)
class RuntimeConfig:
    sheet_id: str
    google_service_account_json: str
    gmail_sender: str
    gmail_app_password: str
    email_recipients: tuple[str, ...]
    user_agent: str = (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
        "Version/17.5 Safari/605.1.15 ForeclosureScraper/0.1"
    )
    request_timeout_s: float = 30.0
    request_retries: int = 3
    parallel_scrapers: int = 24
    link_check_workers: int = 24
    sale_horizon_days: int = 120  # only keep listings with a sale date within this many days

    @classmethod
    def from_env(cls) -> "RuntimeConfig":
        recipients = tuple(
            r.strip()
            for r in os.environ.get(
                "EMAIL_RECIPIENTS",
                "greghhigh@gmail.com,cashrandolphhigh@gmail.com",
            ).split(",")
            if r.strip()
        )
        return cls(
            sheet_id=os.environ.get("SHEET_ID", ""),
            google_service_account_json=os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", ""),
            gmail_sender=os.environ.get("GMAIL_SENDER", "highwaymarketingco@gmail.com"),
            gmail_app_password=os.environ.get("GMAIL_APP_PASSWORD", ""),
            email_recipients=recipients,
            parallel_scrapers=int(os.environ.get("PARALLEL_SCRAPERS", "24")),
            link_check_workers=int(os.environ.get("LINK_CHECK_WORKERS", "24")),
        )
