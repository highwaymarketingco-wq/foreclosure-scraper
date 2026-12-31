"""Owner record (R26) and open mortgage / lien screen / memorandum (R23) from HELD data.

Pure functions, no network, no writes. DPA_LEAD_RULES evidence rules 1, 3, 5, 6, 8:
a name-only match is never evidence, names are kept per source exactly as printed, the
mortgage field has three values, every fact carries source and date, and a lien search
is never shown as complete.
"""
from __future__ import annotations

import re
from datetime import date

from .name_normalize import classify_entity_type, core_tokens

CAND_CAP = 40  # rod_candidates lists are truncated at 40 instruments

#: raw blocks that name the owner of THIS parcel. (block, key, kind)
NAME_BLOCKS = (
    ("gis", "owner", "appraisal record"),
    ("lrcpwa", "owner", "appraisal record"),
    ("owner_mailing", "owner", "appraisal record"),
    ("qpaybill_roll", "owner", "tax roll"),
    ("nc_ptscloud_delinquent_tax", "owner", "tax roll"),
    ("nc_its_public_tax", "owner", "tax roll"),
    ("greenwood_corebtpay_delinquent_tax", "owner", "tax roll"),
    ("nc_county_pdf_delinquent_tax", "owner", "tax roll"),
    ("albemarle_observer_tax_list", "owner", "tax roll"),
    ("rutherford_tax", "taxpayer", "tax roll"),
    ("nc_tax_lien_ad", "owner", "tax roll"),
)

_JOINT = re.compile(r"\s(?:&|AND)\s|;|\sAND/OR\s", re.I)
_ESTATE = re.compile(r"\b(ESTATE OF|HEIRS|HEIR OF|DECD|DECEASED)\b|\(\s*EST\s*\)|\bEST OF\b", re.I)
_COURT_SOURCE = re.compile(r"court|ecourts|lis_pendens|bankruptcy|foreclos|trustee|law|divorce", re.I)

_MORT = re.compile(r"\b(DEED OF TRUST|MORTGAGE|D T|DT|DOT|HELOC)\b")
_SATIS = re.compile(r"(SATISF|RELEASE|CANCEL|REL OF)")
_MEMO = re.compile(r"\b(MEMORANDUM|MEMO|CONTRACT OF SALE|DEED CONTRACT|BOND OF SALE|OPTION)\b")
_MEMO_NOT = re.compile(r"\b(TRUST|LEASE|ACTION|CONTRACTOR|CONTRACTORS|TIMBER|RELEASE|CANCELL?ATION)\b")


def norm_parcel(p) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(p or "").upper())


def _d(v) -> str | None:
    s = str(v or "")[:10]
    return s if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s) else None


# ---------------------------------------------------------------- owner

def names_by_source(row: dict) -> list[dict]:
    raw = row.get("raw") or {}
    out, seen = [], set()

    def add(source, kind, name, as_of=None, note=None):
        name = str(name or "").strip()
        if not name or (source, name) in seen:
            return
        seen.add((source, name))
        e = {"source": source, "kind": kind, "name": name[:160], "as_of": as_of}
        if note:
            e["note"] = note
        out.append(e)

    add(row.get("source") or "listing", "listing", row.get("owner_name"),
        _d(raw.get("owner_name_as_of")) or _d(row.get("last_seen_at")))
    for block, key, kind in NAME_BLOCKS:
        b = raw.get(block)
        if isinstance(b, dict) and isinstance(b.get(key), str):
            # enrichment_gis_attrs mirrors the row's own owner into raw.gis: not a second source
            if block == "gis" and b.get("owner_match_strategy") == "gis_attrs_pip" \
                    and b[key] == row.get("owner_name"):
                continue
            add(block, kind, b[key], _d(b.get("fetched_at") or b.get("as_of")))
    parcel = norm_parcel(row.get("parcel_id"))
    for d in raw.get("rod_docs") or []:
        if not (isinstance(d, dict) and parcel and norm_parcel(d.get("parcel_id")) == parcel):
            continue
        t = str(d.get("doc_type") or "").upper()
        if "DEED" in t and "TRUST" not in t and not _SATIS.search(t) and not _MEMO.search(t):
            add("register_of_deeds", "vesting deed", d.get("grantee"), _d(d.get("recorded_date")))
    return out


def suit_names(row: dict) -> dict | None:
    """Defendant as the plaintiff named them. INTERNAL (publish_internal): possibly wrongly joined."""
    name = str(row.get("defendant") or "").strip()
    if not (name and _COURT_SOURCE.search(str(row.get("source") or ""))):
        return None
    return {"source": row.get("source"), "name": name[:160], "as_of": _d(row.get("last_seen_at")),
            "note": "named by plaintiff; possibly wrongly joined"}


def names_differ(entries: list[dict]) -> bool | None:
    """True when two parcel-tied sources share no name word. None with fewer than two."""
    sets = [s for s in ({t for t in core_tokens(e["name"]) if len(t) >= 3}
                        for e in entries) if s]
    if len(sets) < 2:
        return None
    return any(not (a & b) for i, a in enumerate(sets) for b in sets[i + 1:])


def owner_class(name: str | None) -> tuple[str, bool]:
    """(class, estate_named). class: individual|co-owners|entity|trust|estate|government|unknown."""
    cls = classify_entity_type(name)
    named = cls == "estate" or bool(_ESTATE.search(str(name or "")))
    if cls == "individual" and _JOINT.search(str(name)):
        cls = "co-owners"
    return cls, named


def owner_record(row: dict) -> dict | None:
    entries = names_by_source(row)
    if not entries:
        return None
    name = row.get("owner_name") or entries[0]["name"]
    cls, estate = owner_class(name)
    rec = {"class": cls, "estate_named": estate, "by_source": entries,
           "mismatch": names_differ(entries)}
    if estate:
        rec["estate_text"] = str(name)[:160]
    return rec


# ---------------------------------------------------------------- mortgage / liens

def _names(parties) -> list[frozenset]:
    """Each ';'-separated party as its words, initials dropped."""
    out = [frozenset(w for w in re.findall(r"[A-Z0-9]+", p.upper()) if len(w) > 1)
           for p in str(parties or "").split(";")]
    return [n for n in out if n]


def _passed_on_since(instruments: list[dict], vest_ref: tuple) -> bool:
    """A deed on or after the vesting deed by which a buyer on that deed conveys to someone else. The
    index gives no parcel number here, so this may be other property: then nothing is claimed."""
    vest = next(i for i in instruments if (str(i.get("book")), str(i.get("page"))) == vest_ref)
    buyers, since = _names(vest.get("grantee")), str(vest.get("date") or "")

    def among(n, parties):
        return any(len(n & m) >= min(2, len(n), len(m)) for m in parties)

    for i in instruments:
        t = str(i.get("type") or "").upper()
        if (i is vest or str(i.get("date") or "") < since or not re.search(r"DEED|DIST|^(WD|QCD)\b", t)
                or re.search(r"TRUST\b|MORTGAGE|SATIS|RELEASE|ASSIGN|EASE|TRUSTEE'?S? OF", t)):
            continue
        sellers, takers = _names(i.get("grantor")), _names(i.get("grantee"))
        if any(among(b, sellers) and not among(b, takers) for b in buyers):
            return True
    return False


def open_mortgage(row: dict) -> dict:
    """{state: unknown|searched_none_found|open, basis, searched_on?, date?, lender?}."""
    raw = row.get("raw") or {}
    parcel = norm_parcel(row.get("parcel_id"))
    cand = raw.get("rod_candidates") if isinstance(raw.get("rod_candidates"), dict) else None
    unc = raw.get("rod_unconfirmed") if isinstance(raw.get("rod_unconfirmed"), dict) else None
    docs = [d for d in raw.get("rod_docs") or [] if isinstance(d, dict)]
    if parcel:
        bm = [d for d in docs if norm_parcel(d.get("parcel_id")) == parcel
              and _MORT.search(str(d.get("doc_type") or "").upper())
              and not _SATIS.search(str(d.get("doc_type") or "").upper())]
        if bm:
            if any(_SATIS.search(str(d.get("doc_type") or "").upper()) for d in docs):
                return {"state": "unknown", "basis": "mortgage on this parcel but releases also listed",
                        "source": "register of deeds"}
            d = max(bm, key=lambda x: str(x.get("recorded_date") or ""))
            return {"state": "open", "basis": "parcel-bound mortgage, no release listed",
                    "date": _d(d.get("recorded_date")), "lender": d.get("grantee"),
                    "book": d.get("book"), "page": d.get("page"), "source": "register of deeds"}
    if cand:
        ref = raw.get("county_deed_ref") or {}
        bp = (str(ref.get("book")), str(ref.get("page")))
        ins = [i for i in cand.get("instruments") or [] if isinstance(i, dict)]
        capped = bool(cand.get("truncated")) or (cand.get("instrument_count") or len(ins)) >= CAND_CAP or len(ins) >= CAND_CAP
        vest = bool(ref) and any((str(i.get("book")), str(i.get("page"))) == bp for i in ins)
        on = _d(cand.get("fetched_at"))
        if cand.get("has_mortgage") or (cand.get("open_mortgages_est") or 0) > 0:
            return {"state": "unknown", "basis": "name-only mortgage candidate, not tied to parcel",
                    "searched_on": on, "source": "register of deeds name index"}
        if capped:
            return {"state": "unknown", "basis": "name search hit the result cap",
                    "searched_on": on, "source": "register of deeds name index"}
        if vest and cand.get("mortgage_count") == 0 and _passed_on_since(ins, bp):
            return {"state": "unknown", "basis": "owner name conveys property after the vesting deed",
                    "searched_on": on, "source": "register of deeds name index"}
        if vest and cand.get("mortgage_count") == 0:
            return {"state": "searched_none_found",
                    "basis": "owner name index shows the vesting deed and no mortgage",
                    "searched_on": on, "source": "register of deeds name index"}
        return {"state": "unknown", "basis": "name search not tied to this parcel's deed",
                "searched_on": on, "source": "register of deeds name index"}
    if unc:
        return {"state": "unknown", "basis": "name search not confirmed for this parcel",
                "source": "register of deeds name index"}
    return {"state": "unknown", "basis": "no deed office search on this row"}


def _plus_years(iso: str | None, years: int, today: date) -> bool | None:
    if not iso:
        return None
    y, m, d = map(int, iso.split("-"))
    return (y + years, m, min(d, 28)) < (today.year, today.month, today.day)


def government_liens(row: dict, today: date) -> list[dict]:
    """State/federal liens held on the row. Never dropped; 'possibly expired' from the
    10-year periods in DPA_LEAD_RULES section 5 (tolling can extend them)."""
    raw = row.get("raw") or {}
    out = []
    for k in ("sc_state_tax_lien", "sc_dor_tax_lien"):
        b = raw.get(k)
        if not isinstance(b, dict):
            continue
        filed = _d(b.get("date_filed"))
        if b.get("date_satisfied"):
            continue
        e = {"type": "state tax lien", "amount": b.get("balance"), "source": k, "date": filed,
             "possibly_expired": _plus_years(filed, 10, today)}
        if not any(o["amount"] == e["amount"] and e["amount"] is not None for o in out):
            out.append(e)
    for li in raw.get("liens") or []:
        if not isinstance(li, dict):
            continue
        t = str(li.get("type") or "").upper()
        if _SATIS.search(t) or "SATISFACTN" in t or t.endswith(" SAT"):
            continue
        if "FEDERAL" in t or t.startswith("FTX"):
            typ = "federal tax lien"
        elif t == "DEW_LIEN":
            typ = "state agency lien"
        else:
            continue
        out.append({"type": typ, "amount": li.get("amount"), "source": li.get("source"),
                    "date": _d(li.get("date")), "possibly_expired": _plus_years(_d(li.get("date")), 10, today)})
    return out


def lien_screen(row: dict, today: date) -> dict:
    """Adverse-lien search state. 'complete' is always False (rule 8)."""
    raw = row.get("raw") or {}
    sw = raw.get("rod_lien_sweep") if isinstance(raw.get("rod_lien_sweep"), dict) else None
    out = {"state": "unknown", "basis": "no lien sweep on this row", "complete": False}
    if sw:
        st = sw.get("status")
        if st == "none_found":
            out.update(state="searched_none_found", basis="county adverse-lien index, no party hit",
                       searched_on=_d(sw.get("checked_at")), source="register of deeds")
        elif st in ("found", "possible"):
            out.update(basis="name-only sweep hit, same person not confirmed",
                       searched_on=_d(sw.get("checked_at")), source="register of deeds")
    gov = government_liens(row, today)
    if gov:
        out["government"] = gov
        out["government_total"] = round(sum(float(g["amount"]) for g in gov
                                            if isinstance(g["amount"], (int, float))), 2)
        out["caution"] = "slow: government lien"
        out["same_person_confirmed"] = False
    return out


def recorded_interest(row: dict) -> dict | None:
    """Rule 90: a recorded memorandum of contract / option on THIS parcel."""
    parcel = norm_parcel(row.get("parcel_id"))
    if not parcel:
        return None
    hits = []
    for d in (row.get("raw") or {}).get("rod_docs") or []:
        if not (isinstance(d, dict) and norm_parcel(d.get("parcel_id")) == parcel):
            continue
        t = str(d.get("doc_type") or "").upper()
        if _MEMO.search(t) and not _MEMO_NOT.search(t):
            hits.append({"doc_type": t, "date": _d(d.get("recorded_date")),
                         "book": d.get("book"), "page": d.get("page")})
    if not hits:
        return None
    hits.sort(key=lambda h: h["date"] or "", reverse=True)
    return {"flag": "another buyer may be on file; read the instrument",
            "source": "register of deeds", "instruments": hits[:5]}
