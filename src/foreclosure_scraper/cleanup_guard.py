"""Keep a full run from undoing a cleanup that was applied to the board by hand.

merge_prior_board() gives a re-scraped row its FRESH top-level fields and backfills the rest of
raw from the prior copy. So the note a cleanup left on a row survives a full run, but what the note
is about can come back: the fresh scrape types the row again, an enricher fills a field again.
main.run() calls reassert_cleanup() twice: right after the merge (before the enrichers read the
rows) and again just before scoring (after every enricher has run). Each rule reads the note and
puts the row back the way the cleanup left it. Never raises. FULLRUN_CLEANUP_GUARD=0 turns it off.

RULES (each with the cleanup that wrote the note):
  1. raw['tax_claim_withdrawn'] (scripts/withdraw_unsupported_tax_claims.py, 2026-12-24): a
     county-roll shell row or registry filing with no tax record behind it is typed 'unknown'.
     The producer still types the fresh row a tax type; the type goes back to 'unknown' and
     raw['tax_label'] goes. Restoring one is that script's --restore, which removes the note.
  2. lien-agent registry rows (source liensnc; scripts/relabel_lien_agent_registry.py, owner
     decision 2026-12-24): never typed tax lien unless the row carries a county tax record
     (keep_reason). Both directions, so a row that kept the tax type does not lose it to the
     producer's 'unknown' either.
  3. raw['tax_owed_removed'] (enrichment_tax_owed, 2026-12-24): a carried balance with nothing on
     the row stating it was removed. When the same figure is back and is not a county-site
     balance, the keys the note lists go again.

NOT here, because other code already holds them (listed so nobody adds a second copy):
  * WARM approval stamps raw['tax_two_year_warm'] / ['tax_two_year_excluded']: raw notes, carried by
    the merge; the rule is in distress_score; RAW_KEEP keeps them at publish.
  * wrong check results (raw['tax_check_cleared'], raw['check_cleared']): verdicts reach a row only
    from the ledgers (verification.apply), where the wrong answers are superseded and answers are
    kept per address / per comp set.
  * the heir-estate hold: distress_score.score_board (KEEP_SCORE_SOURCES).
  * names in ledgers: Ledger.save scrubs on every save.
"""
from __future__ import annotations

import os
from collections import Counter
from datetime import date
from typing import Any, Iterable

WITHDRAWN = "tax_claim_withdrawn"
UNBACKED = "tax_owed_removed"
TAX_TYPES = frozenset({"tax_lien", "tax_sale", "tax_delinquent", "tax_one_year_late", "tax_deed"})
NOTE = "lien_agent_registry"
COUNTY_BLOCKS = ("dare_delinquent_tax", "alamance_tax_bills", "watauga_delinquent_tax", "davie_delinquent_tax",
                 "multi_year_delinquent_tax", "rutherford_tax", "nc_tax_lien_ad", "nc_columbus_tax",
                 "nc_its_public_tax", "nc_ptscloud_delinquent_tax", "nc_county_pdf_delinquent_tax",
                 "rowan_delinquent_tax", "guilford_tax_foreclosure", "tax_sale_status", "ustaxdata_delinquent_tax")
NOT_A_RECORD = {"no_record", "name_search_unconfirmed", "not_found", "no_match", "error", "current", "paid"}
_SHOWS = ("bills", "years_unpaid", "balance", "total_due", "years", "unpaid_bill_years", "delinquent_years",
          "amount_due", "total_owed", "by_year", "years_delinquent")


def _shows_unpaid(block) -> bool:
    if not isinstance(block, dict) or not block:
        return False
    if str(block.get("status") or "").lower() in NOT_A_RECORD:
        return False
    return any(block.get(k) not in (None, "", [], {}, 0, 0.0) for k in _SHOWS) or \
        str(block.get("status") or "").lower() in ("delinquent", "unpaid", "in_tax_foreclosure")


def _latest_tax_check(raw: dict) -> str:
    recs = raw.get("verification")
    recs = list(recs.values()) if isinstance(recs, dict) else (recs or [])
    tax = [r for r in recs if isinstance(r, dict) and r.get("signal") == "tax_lien" and r.get("verdict")]
    if tax:
        return str(max(tax, key=lambda r: str(r.get("checked_at") or "")).get("verdict"))
    tc = raw.get("tax_county_check")
    return str(tc.get("verdict") or "") if isinstance(tc, dict) else ""


def keep_reason(raw: dict):
    """Why the row keeps the tax lien type, or None."""
    for k in COUNTY_BLOCKS:
        if _shows_unpaid(raw.get(k)):
            return "county tax block"
    if (isinstance(raw.get("guilford_tax_foreclosure"), dict) and raw["guilford_tax_foreclosure"]) \
            or (isinstance(raw.get("tax_sale_status"), str) and raw["tax_sale_status"].strip()):
        return "county tax foreclosure record"
    ty = raw.get("two_year_delinquent")
    if isinstance(ty, dict) and (ty.get("years") or ty.get("is_two_year_plus") or ty.get("oldest_year")):
        return "county tax block"
    ta = raw.get("tax_aging_surfaced")
    if isinstance(ta, dict) and str(ta.get("status") or "").lower() == "delinquent":
        return "county tax block"
    check = _latest_tax_check(raw)
    if check == "confirmed":
        return "county check confirmed"
    to = raw.get("tax_owed")
    if isinstance(to, dict) and to.get("balance"):
        if check in ("stale", "refuted"):
            return None                          # the county says paid, or never owed
        return "tax balance on the row"
    return None


def _type(li: Any) -> str:
    v = li.get("listing_type") if isinstance(li, dict) else getattr(li, "listing_type", None)
    return str(getattr(v, "value", v) or "")


def _set_type(li: Any, value: str) -> None:
    if isinstance(li, dict):
        li["listing_type"] = value
        return
    cur = getattr(li, "listing_type", None)
    try:
        li.listing_type = type(cur)(value) if cur is not None and not isinstance(cur, str) else value
    except Exception:  # noqa: BLE001
        li.listing_type = value


def _raw(li: Any):
    raw = li.get("raw") if isinstance(li, dict) else getattr(li, "raw", None)
    return raw if isinstance(raw, dict) else None


def _source(li: Any) -> str:
    return str((li.get("source") if isinstance(li, dict) else getattr(li, "source", "")) or "")


def reassert_one(li: Any, today: str = "") -> list[str]:
    """Put one row back as its cleanup notes say; returns what was changed."""
    raw = _raw(li)
    if raw is None:
        return []
    did: list[str] = []
    lt = _type(li)
    if isinstance(raw.get(WITHDRAWN), dict) and lt != "unknown":
        _set_type(li, "unknown")
        raw.pop("tax_label", None)
        did.append("withdrawn_tax_claim_retyped")
        lt = "unknown"
    if _source(li).endswith("liensnc") and WITHDRAWN not in raw and lt in ("tax_lien", "unknown"):
        keep = keep_reason(raw)
        if lt == "tax_lien" and not keep:
            _set_type(li, "unknown")
            raw.pop("tax_label", None)
            raw.setdefault(NOTE, {"relabelled": today or date.today().isoformat(), "was_type": "tax_lien",
                                  "decision": "owner 2026-12-24",
                                  "why": "an appointment-of-lien-agent filing is not a tax record; "
                                         "the row holds no county tax record"})
            did.append("registry_row_retyped")
        elif lt == "unknown" and keep:
            _set_type(li, "tax_lien")          # a county tax record: the owner's limit keeps the tax type
            raw.pop(NOTE, None)
            did.append("registry_row_with_tax_record_kept_tax_lien")
    note = raw.get(UNBACKED)
    to = raw.get("tax_owed")
    if isinstance(note, dict) and isinstance(to, dict) and to.get("basis") != "county_site_verified":
        try:
            same = abs(float(to.get("balance")) - float(note.get("removed_balance"))) < 0.005
        except (TypeError, ValueError):
            same = False
        if same:
            for k in note.get("keys") or ("tax_owed",):
                if k != UNBACKED:
                    raw.pop(k, None)
            did.append("unbacked_balance_removed_again")
    return did


def reassert_cleanup(listings: Iterable[Any]) -> dict:
    """Run reassert_one over the rows; counts by change. Never raises."""
    counts: Counter = Counter()
    if os.environ.get("FULLRUN_CLEANUP_GUARD", "1") == "0":
        return {"status": "disabled"}
    today = date.today().isoformat()
    for li in listings:
        try:
            for what in reassert_one(li, today):
                counts[what] += 1
        except Exception:  # noqa: BLE001 - one odd row never stops the run
            counts["row_errors"] += 1
    return dict(counts)
