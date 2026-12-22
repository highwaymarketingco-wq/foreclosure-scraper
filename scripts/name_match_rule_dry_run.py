#!/usr/bin/env python3
"""DRY RUN, read only: what stricter rules for name-matched prison, jail and divorce signals
would change board-wide. Nothing is written to the board and no scoring code is changed.

TODAY'S RULES (distress_score): a state or federal prison match scores 8 points for as long as
the block is on the row, whatever its confidence (35,873 of 36,517 are "name_only_low": first
and last name, nothing else). A county-jail match scores while the booking is in custody. A
divorce scores only when a middle name or initial agrees and the newest filing is within 7 years.

RULES TRIED HERE
  P1  a prison or jail match scores only with a second agreeing field of its own. The only
      second field the stored blocks hold is the middle name (confidence middle_corroborated*).
      The state and federal blocks store no age, birth year, county of conviction or (state)
      release date, and rows hold no owner birth year, so those variants cannot be counted from
      the board: the lookups would have to be re-run keeping those fields. A row whose prison
      match is name-only keeps "incarceration" only while a jail booking that agrees on middle
      name (or the row's own booking record) is still in custody.
  P2  a federal match that is released scores nothing (already true today); counted apart, with
      the release year against the acquisition date.
  D0  the filing date is taken from the case whose party agrees on middle name. Today the
      scorer asks "does any case agree" and then uses the newest date of ANY case on the row,
      so another person's recent divorce can score for an owner with a common name.
  D1  filed AFTER the owner acquired the property (newest recorded sale or deed date).
  D2  and within a window of N years (2, 3, 5; today's outer window is 7).

"No other signal" is the real scorer's answer for the row scored alone, minus the signal under
test. --sample N prints N rows that would KEEP a signal, for a hand check (names shown: do not
paste the output anywhere public).
"""
from __future__ import annotations

import argparse
import random
import sys
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

from foreclosure_scraper.board_stream import iter_board_rows  # noqa: E402
from foreclosure_scraper.distress_score import _divorce_signal, _score_group  # noqa: E402
from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.name_normalize import party_middle_verdict  # noqa: E402
from foreclosure_scraper.signal_freshness import custody_ended, incarceration_active, is_prison_sourced  # noqa: E402

BLOCKS = ("incarceration", "bop_federal", "jail_booking", "jail_booking_new", "divorce")


def _d(v) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, (int, float)) and v > 10_000_000_000:
        try:
            return datetime.fromtimestamp(v / 1000, tz=timezone.utc).date()
        except (ValueError, OverflowError, OSError):
            return None
    s = str(v).strip()
    for fmt, n in (("%Y-%m-%d", 10), ("%m/%d/%Y", 10)):
        try:
            return datetime.strptime(s[:n], fmt).date()
        except ValueError:
            continue
    return None


def acquired(rec: dict) -> date | None:
    """The newest recorded sale or deed date on the row: when the present owner took title."""
    raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
    cands = [((raw.get("gis") or {}).get("last_sale") or {}).get("date") if isinstance(raw.get("gis"), dict) else None,
             (raw.get("county_deed_ref") or {}).get("date") if isinstance(raw.get("county_deed_ref"), dict) else None,
             (raw.get("arcgis_distress") or {}).get("DEEDDATE") if isinstance(raw.get("arcgis_distress"), dict) else None]
    dc = raw.get("deed_chain")
    if isinstance(dc, dict):
        cands += [t.get("date") for t in dc.get("transfers") or [] if isinstance(t, dict)]
    got = [x for x in (_d(c) for c in cands) if x]
    return max(got) if got else None


def corroborated(block) -> bool:
    return isinstance(block, dict) and str(block.get("confidence") or "").startswith("middle_corroborated")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--sample", type=int, default=0)
    ap.add_argument("--as-of", default="")
    args = ap.parse_args(argv)
    today = date.fromisoformat(args.as_of) if args.as_of else date.today()
    c: Counter = Counter()
    rnd = random.Random(20261222)
    keep_p: list = []
    keep_d: list = []
    seen = {"p": 0, "d": 0}
    for rec in iter_board_rows(REPO / "docs" / "listings.json.gz"):
        raw = rec.get("raw") if isinstance(rec.get("raw"), dict) else {}
        if not any(raw.get(b) for b in BLOCKS):
            continue
        inc, bop, jb, jn, dv = (raw.get(b) for b in BLOCKS)
        scores_prison = incarceration_active(inc, jb, today)
        dsig = _divorce_signal(raw, today, rec.get("owner_name") or rec.get("defendant")) if isinstance(dv, dict) else None
        if isinstance(dv, dict) and dv.get("case_count"):
            c[f"divorce case on row | stored match label {dv.get('match')}"] += 1
        if not (scores_prison or dsig or (isinstance(bop, dict) and bop) or jn):
            continue
        others: set = set()
        try:
            ds = _score_group([Listing.model_validate(rec)], {}, today)
            others = set(ds.get("signals") or []) - {"incarceration", "divorce"}
        except Exception:  # noqa: BLE001
            c["rows the scorer could not read"] += 1
        acq = acquired(rec)

        # ---- prison / jail
        if isinstance(bop, dict) and bop:
            g = "federal, in custody" if bop.get("in_custody") else "federal, released"
            c[f"{g}: rows"] += 1
            if not bop.get("in_custody"):
                c["federal, released: no other signal on the row"] += not (others or scores_prison or dsig)
                rel = _d(bop.get("actual_release_date"))
                if rel and acq and rel < acq:
                    c["federal, released: released before the owner acquired the property"] += 1
                if rel:
                    yrs = (today - rel).days / 365.25
                    c[f"federal, released: {'over 10' if yrs > 10 else 'over 5' if yrs > 5 else 'within 5'} years ago"] += 1
        if scores_prison:
            prison = is_prison_sourced(inc)
            src = ("state prison" if prison and inc.get("state") in ("NC", "SC") else
                   "federal prison" if prison else "county jail")
            is_booking_row = isinstance(jb, dict) and bool(jb.get("vendor"))
            jail_live = isinstance(jb, dict) and bool(jb) and not custody_ended(jb, today)
            if corroborated(inc):
                conf = "middle name agrees"
            elif not prison and corroborated(jb):
                conf = "middle name agrees"
            elif prison and is_booking_row:
                conf = "prison match name only; the row is itself a jail booking record"
            elif prison and corroborated(jb):
                conf = "prison match name only; a jail booking on the row agrees on middle name"
            else:
                conf = "name only"
            c[f"scores today | {src} | {conf}"] += 1
            if not others:
                c[f"scores today | {src} | {conf} | no other signal"] += 1
            # P1: the match needs its own second field. A name-only prison match does not score;
            # the row keeps "incarceration" only where a corroborated (or the row's own) jail
            # booking is still in custody.
            keeps = conf == "middle name agrees" or (conf != "name only" and jail_live)
            if keeps:
                c["P1: keeps the prison/jail signal"] += 1
                c[f"P1: keeps | {src} | {conf}"] += 1
                seen["p"] += 1
                item = (src, conf, rec.get("county"), rec.get("owner_name"), inc, jb)
                if len(keep_p) < args.sample:
                    keep_p.append(item)
                elif args.sample and rnd.randrange(seen["p"]) < args.sample:
                    keep_p[rnd.randrange(args.sample)] = item
            else:
                c["P1: loses the prison/jail signal"] += 1
                c["P1: loses it and has no other signal"] += not others

        # ---- divorce
        if dsig:
            owner = rec.get("owner_name") or rec.get("defendant")
            c["divorce scores today (middle agrees on some case, newest filing of ANY case within 7 years)"] += 1
            c["divorce scores today | no other signal"] += not (others - {"divorce"})
            per_case = [(_d(x.get("filed_date")), party_middle_verdict(owner, [x.get("parties")]), x.get("parties"))
                        for x in dv.get("cases") or [] if isinstance(x, dict)]
            agree_dates = [d for d, v, _ in per_case if d and v == "agrees"]
            filed = max(agree_dates) if agree_dates else None
            yrs = (today - filed).days / 365.25 if filed else 99
            # D0: the date must come from the case that matched, not from another person's case
            c["D0 (date from the agreeing case only, 7 years): keeps" if yrs <= 7 else
              "D0 (date from the agreeing case only, 7 years): loses"] += 1
            if acq is None:
                c["D1: no acquisition date on the row (cannot apply; kept)"] += 1
                after = None
            else:
                after = bool(filed and filed >= acq)
                c["D0+D1: filed after acquisition, keeps" if (after and yrs <= 7) else "D0+D1: loses"] += 1
            for n in (2, 3, 5):
                ok = yrs <= n and after is not False
                c[f"D0+D1+D2 window {n} years: keeps" if ok else f"D0+D1+D2 window {n} years: loses"] += 1
            if after is not False and yrs <= 3:
                seen["d"] += 1
                item = (rec.get("county"), owner, str(acq), [(str(d), v, pt) for d, v, pt in per_case][:8])
                if len(keep_d) < args.sample:
                    keep_d.append(item)
                elif args.sample and rnd.randrange(seen["d"]) < args.sample:
                    keep_d[rnd.randrange(args.sample)] = item
    print(f"as of {today}. DRY RUN, read only.")
    for k in sorted(c):
        print(f"  {k}: {c[k]:,}")
    for label, items in (("prison/jail rows that would KEEP the signal", keep_p), ("divorce rows that would KEEP the signal", keep_d)):
        if items:
            print(f"--- {label} (hand check; contains names) ---")
            for it in items:
                print("  " + str(it)[:700])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
