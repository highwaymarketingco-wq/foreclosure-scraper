"""The VM side: attach raw['verification'] from the ledgers to the run's listings. No network.

main.py's run_enrich_tail() calls apply_verification(enriched) right before score_board, so
the nightly run and the enrich-only resume path (they share that tail) both get it, and the
scorer sees the verdicts on the same run. It never raises: a missing directory, an unreadable
ledger or a bad row is logged and the run carries on. VERIFICATION_APPLY=0 turns it off.

WHAT A ROW GETS. raw['verification'] is a list, one record per signal (the spec's schema,
VERIFICATION_PIPELINE_SPEC.md section 1), each the ledger entry's `latest` plus:
    expires_at   checked_at + TTL_DAYS of the verifier that produced it (the registry's
                 current value when that module still exists, else the TTL the entry stored)
    governs      the scorer signal names a refuted/stale verdict removes (same precedence; a
                 verifier's governs_for(record) can narrow it per record: a chronic late payer
                 keeps tax_lien_chronic, see registry.py)
Records for signals no ledger covers are left as they are. A row is matched to a ledger entry
on any of its row_keys() that exactly one entry claims (ledger.Ledger.find), never to an entry
holding a different parcel.

CASE-SCOPED SIGNALS (a verifier with IDENTITY = "case": bankruptcy_stay, jail_booking). The row
is looked up by its case id + property keys first (core.scoped_keys, the case id from the
module's case_identity(), computed here on the Listing), so a verdict about one case is never
attached to another case's row on the same parcel. Then by its plain property keys, which can
only find a property-keyed entry (e.g. one the human lane wrote to a shared ledger); a
property-keyed entry whose verdict came from the case-scoped verifier itself (written before
case scoping) names no case and is never attached.
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import structlog


from .core import (read_record, SUPPRESSING, expires_at, is_expired, records_of, row_keys, scoped_keys,
                   split_key, utc_now)
from .ledger import ledger_dir, load_all

log = structlog.get_logger()


def _verifier_meta() -> dict[str, Any]:
    try:
        from .registry import discover
        return {v.name: v for v in discover()}
    except Exception:  # noqa: BLE001 - the stored values are the fallback
        return {}


def _case_scoped(meta: dict) -> dict[str, list]:
    """{signal: [case-scoped Verifier, ...] by module name}."""
    out: dict[str, list] = {}
    for name in sorted(meta):
        v = meta[name]
        if getattr(v, "identity", "property") == "case":
            out.setdefault(v.signal, []).append(v)
    return out


def find_entry(led, li: Any, base: list[str], case_verifiers: Optional[list] = None
               ) -> tuple[Optional[str], Optional[dict]]:
    """The ledger entry for this row (see CASE-SCOPED SIGNALS in the module docstring). In an
    address-scoped ledger (ledger.ADDRESS_SCOPED_SIGNALS) an entry verified for a different
    house-numbered address of the same parcel / case is not this row's (Ledger.find)."""
    addr = getattr(li, "street_address", None) if not isinstance(li, dict) else li.get("street_address")
    if not case_verifiers:
        return led.find(base, address=addr)
    cid = next((c for c in (v.case_of(li) for v in case_verifiers) if c), None)
    ek, entry = led.find(scoped_keys(base, cid) + base if cid else base, address=addr)
    if entry is not None and split_key(ek)[0] is None and \
            (entry.get("latest") or {}).get("verifier") in {v.name for v in case_verifiers}:
        return None, None
    return ek, entry


def attachable(entry: dict, meta: Optional[dict] = None) -> Optional[dict]:
    """The record a row carries for this ledger entry, or None when the entry has none."""
    lat = entry.get("latest")
    if not isinstance(lat, dict) or not lat.get("verdict"):
        return None
    rec = dict(read_record(lat))        # an SC bill not late when read is no late year; no bill found is no answer
    v = (meta or {}).get(rec.get("verifier") or "")
    ttl = v.ttl_days if v is not None else entry.get("ttl_days")
    gov = list(v.governs_of(rec)) if v is not None else list(entry.get("governs") or [])
    rec["expires_at"] = expires_at(rec.get("checked_at"), ttl)
    rec["governs"] = gov
    return rec


def answers_row(li: Any, rec: dict, meta: Optional[dict] = None) -> bool:
    """False when the record is provably about something the row does not hold. Today: a comps
    verdict (evidence comp_set_id) on a row whose own comps are a DIFFERENT set (2026-12-24:
    the comps ledger is keyed by property, and 4,264 rows showed the verdict of another comp set,
    312 of them another row's). A row whose comps are not loaded here cannot be compared and
    keeps the record."""
    cs = (rec.get("evidence") or {}).get("comp_set_id") if isinstance(rec.get("evidence"), dict) else None
    mod = getattr((meta or {}).get(rec.get("verifier") or ""), "module", None)
    ident, comps_of = getattr(mod, "comp_set_id", None), getattr(mod, "comps_of", None)
    if not cs or not callable(ident) or not callable(comps_of):
        return True
    try:
        comps = comps_of(li)
        return not comps or ident(comps) == cs
    except Exception:  # noqa: BLE001 - an odd row keeps what it has
        return True


def apply_verification(listings: Iterable, directory: Optional[Path] = None,
                       now: Optional[datetime] = None) -> dict:
    d = Path(directory or ledger_dir())
    counts: dict[str, Any] = {"dir": str(d), "status": "ok", "signals": {}, "rows": 0,
                              "records": 0, "suppressing": 0, "unreadable": {}}
    try:
        if os.environ.get("VERIFICATION_APPLY") == "0":
            counts["status"] = "disabled"
            log.info("verification_apply.disabled")
            return counts
        ledgers, bad = load_all(d)
        counts["unreadable"] = bad
        for name, err in bad.items():
            log.warning("verification_apply.unreadable", file=name, error=err)
        if not ledgers:
            counts["status"] = "absent" if not d.is_dir() else "empty"
            log.info("verification_apply.nothing", dir=str(d), status=counts["status"])
            return counts
        meta = _verifier_meta()
        case_scoped = _case_scoped(meta)
        now = now or utc_now()
        listings = list(listings)
        active = [(sig, led) for sig, led in sorted(ledgers.items()) if led.rows]
        for sig, led in active:
            counts["signals"][sig] = {"entries": len(led.rows), "attached": 0}
            led.index()
        for li in listings:
            try:
                keys = None
                found: dict[str, dict] = {}
                for sig, led in active:
                    if keys is None:
                        keys = row_keys(li)
                    _, entry = find_entry(led, li, keys, case_scoped.get(sig))
                    if entry is None:
                        continue
                    rec = attachable(entry, meta)
                    if rec is not None and answers_row(li, rec, meta):
                        found[sig] = rec
                raw = li.raw if isinstance(getattr(li, "raw", None), dict) else None
                had = records_of(raw) if raw is not None else []
                # a county-list check (scripts/sc_tax_list_check.py, no ledger entry) newer than
                # the ledger's verdict stays on the row
                for r in had:
                    led_rec = found.get(r.get("signal"))
                    if led_rec is not None and str(r.get("verifier") or "").startswith("tax_list_") \
                            and r.get("verdict") != "unconfirmed" \
                            and str(r.get("checked_at") or "") > str(led_rec.get("checked_at") or ""):
                        del found[r.get("signal")]
                other = [r for r in had if r.get("signal") not in found and not answers_row(li, r, meta)]
                if other:                               # a stored verdict of another comp set
                    counts["dropped_other_comp_set"] = counts.get("dropped_other_comp_set", 0) + len(other)
                if not found and not other:
                    continue
                if raw is None:
                    li.raw = raw = {}
                keep = [r for r in had if r.get("signal") not in found and not any(r is o for o in other)]
                raw["verification"] = sorted(keep + list(found.values()),
                                             key=lambda r: str(r.get("signal")))
                counts["rows"] += 1
                for sig, rec in found.items():
                    s = counts["signals"][sig]
                    s["attached"] += 1
                    s[rec["verdict"]] = s.get(rec["verdict"], 0) + 1
                    counts["records"] += 1
                    if rec["verdict"] in SUPPRESSING and not is_expired(rec, now):
                        counts["suppressing"] += 1
            except Exception as exc:  # noqa: BLE001 - one bad row never stops the step
                counts["row_errors"] = counts.get("row_errors", 0) + 1
                if counts["row_errors"] <= 3:
                    log.warning("verification_apply.row_failed",
                                error=f"{type(exc).__name__}: {str(exc)[:160]}")
        # a row landed after its parcel was checked gets the parcel's cleared answer
        from ..tax_binding import share_parcel_verdicts
        counts["parcel_shared"] = share_parcel_verdicts(listings, now)
        log.info("verification_apply.applied", **{k: v for k, v in counts.items()
                                                    if k not in ("unreadable",)})
    except Exception as exc:  # noqa: BLE001 - this step must never fail the run
        counts["status"] = "error"
        counts["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        log.error("verification_apply.failed", error=counts["error"])
    return counts
