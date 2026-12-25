"""Verifiers for the small open HOT/WARM groups (card t_356c00a9): Rocky Mount survey (non-condemned),
Buncombe HMGP buyout and landslide layers, Asheville Helene placards, York overage list.
Every verdict is exercised against the real ArcGIS / PDF response shapes via ReplayFetcher; an error
body, an empty or incomplete layer and an HTML 200 must never read as "claim gone"."""
from __future__ import annotations

import asyncio
import json

from foreclosure_scraper.verification.fetch import ReplayFetcher
from foreclosure_scraper.verification.registry import discover
from foreclosure_scraper.verification.verifiers import _arcgis_layer as agl
from foreclosure_scraper.verification.verifiers import (
    blight_survey_rocky_mount as rm, buyout_applicant_hmgp as hm, storm_damage_helene as he,
    storm_damage_landslide as ls, tax_sale_overage_york as yk)


def run(c):
    return asyncio.run(c)


def layer_fixture(layer, rows, *, out_fields, order_by, count=None, edit=None):
    meta = {"editingInfo": {"dataLastEditDate": edit}} if edit else {}
    return {
        agl.meta_url(layer): json.dumps(meta),
        agl.count_url(layer): json.dumps({"count": len(rows) if count is None else count}),
        agl.page_url(layer, out_fields=out_fields, order_by=order_by, offset=0, page=2000):
            json.dumps({"features": [{"attributes": r} for r in rows]}),
    }


def test_all_registered_with_contract():
    names = {v.name: v for v in discover()}
    for n in ("blight_survey_rocky_mount", "buyout_applicant_hmgp", "storm_damage_landslide",
              "storm_damage_helene", "tax_sale_overage_york"):
        v = names[n]
        assert v.ttl_days > 0 and v.signal


# ---------------------------------------------------------------- Rocky Mount
RM_URL = rm._LAYERS[("nash", "vacant_boarded")]


def rm_row(**kw):
    r = {"source": rm.ROW_SOURCE, "county": "Nash", "parcel_id": "027989",
         "street_address": "1 TEST ST", "first_seen": "2026-11-01T00:00:00",
         "raw": {"blight_survey": {"classes": ["vacant_boarded"]}}}
    r.update(kw)
    return r


def rm_ask(rows, row=None, edit=None, count=None):
    fx = layer_fixture(RM_URL, rows, out_fields=rm._FIELDS, order_by="PARNO", edit=edit, count=count)
    return run(rm.verify(row or rm_row(), ReplayFetcher(fx)))


def test_rm_applies_scope():
    assert rm.applies(rm_row())
    assert not rm.applies(rm_row(raw={"condemned": True, "blight_survey": {"classes": ["dilapidated"]}}))
    assert not rm.applies(rm_row(raw={"blight_survey": {"classes": ["dilapidated"]}}))
    assert not rm.applies(rm_row(county="Wake"))
    assert not rm.applies(rm_row(source="x"))
    import foreclosure_scraper.verification.verifiers.condemned_rocky_mount as cr
    for r in (rm_row(), rm_row(raw={"condemned": True, "blight_survey": {"classes": ["dilapidated", "vacant_boarded"]}})):
        assert not (rm.applies(r) and cr.applies(r))      # one verdict per row and signal


def test_rm_confirmed_by_parcel_and_by_address():
    on = [{"PARNO": "027989", "ALTPARNO": "x", "SITEADD": "1 Test St"}]
    assert rm_ask(on).verdict == "confirmed"
    off_pid = [{"PARNO": "999", "ALTPARNO": None, "SITEADD": "1 test st"}]
    assert rm_ask(off_pid).verdict == "confirmed"


def test_rm_dropped_only_stale_when_layer_republished_after_first_seen():
    other = [{"PARNO": "999", "ALTPARNO": None, "SITEADD": "9 OTHER ST"}]
    r = rm_ask(other, edit=1798000000000)           # 2026-12 edit, row first seen 2026-11-01
    assert r.verdict == "stale" and r.evidence["reason"] == "dropped_off_layer"
    r = rm_ask(other, edit=1700000000000)           # layer older than the row: not re-checkable
    assert r.verdict == "unconfirmed"
    assert rm_ask(other).verdict == "unconfirmed"   # no edit stamp at all


def test_rm_incomplete_layer_is_never_stale():
    other = [{"PARNO": "999", "ALTPARNO": None, "SITEADD": "9 OTHER ST"}]
    r = rm_ask(other, edit=1798000000000, count=5)
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "layer_incomplete"
    assert run(rm.verify(rm_row(), ReplayFetcher({}))).verdict == "unconfirmed"
    assert run(rm.verify(rm_row(parcel_id=None, street_address=None), ReplayFetcher({}))
               ).evidence["reason"] == "no_identity"


def test_rm_evidence_has_no_owner_or_mailing():
    ev = json.dumps(rm_ask([{"PARNO": "027989", "ALTPARNO": None, "SITEADD": "1 TEST ST"}]).evidence)
    assert "OWN" not in ev and "MAIL" not in ev and "owner" not in ev.lower()


# ------------------------------------------------------------------- HMGP
def hm_row(addr="12 Sample Rd, Asheville, North Carolina, 28801", **kw):
    r = {"source": hm.ROW_SOURCE, "street_address": "12 SAMPLE RD",
         "raw": {"arcgis_distress": {"layer": "buncombe_hmgp_buyout", "Match_addr": addr, "Status": "M"}}}
    r.update(kw)
    return r


def hm_ask(rows, row=None, count=None):
    fx = layer_fixture(hm.LAYER, rows, out_fields="ObjectID,Match_addr", order_by="ObjectID", count=count)
    return run(hm.verify(row or hm_row(), ReplayFetcher(fx)))


def test_hmgp_confirmed_stale_unconfirmed():
    on = [{"ObjectID": 1, "Match_addr": "12 Sample Rd, Asheville, North Carolina, 28801"}]
    off = [{"ObjectID": 2, "Match_addr": "99 Other Rd, Asheville, North Carolina, 28801"}]
    assert hm_ask(on).verdict == "confirmed"
    r = hm_ask(off)
    assert r.verdict == "stale" and r.evidence["reason"] == "address_not_on_layer"
    assert hm_ask(off, count=7).verdict == "unconfirmed"            # incomplete
    assert hm_ask([], count=0).verdict == "unconfirmed"             # empty layer is not "no applicants"
    assert run(hm.verify(hm_row(), ReplayFetcher({}))).verdict == "unconfirmed"
    r = run(hm.verify({"source": hm.ROW_SOURCE, "raw": {}}, ReplayFetcher({})))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "no_identity"


def test_hmgp_fields_and_identity_exclude_personal_columns():
    on = [{"ObjectID": 1, "Match_addr": "12 Sample Rd, Asheville, North Carolina, 28801"}]
    fetcher = ReplayFetcher(layer_fixture(hm.LAYER, on, out_fields="ObjectID,Match_addr", order_by="ObjectID"))
    run(hm.verify(hm_row(), fetcher))
    asked = " ".join(fetcher.asked)
    assert "Phone" not in asked and "USER_" not in asked and "Email" not in asked
    assert hm.case_identity(hm_row()) and hm.case_identity({"raw": {}}) is None
    assert "SAMPLE" not in json.dumps(hm_ask(on).evidence).upper()


# -------------------------------------------------------------- landslide
def ls_row(loc="L-100", layer="buncombe_landslide_damage"):
    return {"source": ls.ROW_SOURCE, "raw": {"arcgis_distress": {"layer": layer, "location_id": loc}}}


def ls_ask(rows, row=None, count=None):
    fx = layer_fixture(ls.LAYER, rows, out_fields="OBJECTID,location_id,DamageType", order_by="OBJECTID",
                       count=count)
    return run(ls.verify(row or ls_row(), ReplayFetcher(fx)))


def test_landslide_verdicts():
    on = [{"OBJECTID": 1, "location_id": "L-100", "DamageType": "Structure damage (landslide)"}]
    r = ls_ask(on)
    assert r.verdict == "confirmed" and r.evidence["damage_type"].startswith("Structure")
    other = [{"OBJECTID": 2, "location_id": "L-200", "DamageType": "x"}]
    assert ls_ask(other).verdict == "stale"
    assert ls_ask(other, count=9).verdict == "unconfirmed"
    assert ls_ask(on, row=ls_row(loc=None)).evidence["reason"] == "no_location_id"
    assert ls_ask(on, row=ls_row(layer="buncombe_hmgp_buyout")).verdict == "unconfirmed"   # merged block
    assert ls.case_identity(ls_row()) != ls.case_identity(ls_row("L-200"))


# ------------------------------------------------------------------ Helene
def he_row(oid=1234, day="2024-10-20"):
    return {"source": he.ROW_SOURCE,
            "source_url": f"{he.LAYER}/query?where=objectid%3D{oid}&outFields=*&f=html",
            "raw": {"helene": {"current_posting": "Unsafe", "inspect_date": day}}}


def he_ask(body, oid=1234, row=None):
    return run(he.verify(row or he_row(oid), ReplayFetcher({he.query_url(oid): body})))


def feat(posting, oid=1234, ms=1729382400000):      # 2024-10-20 UTC
    return json.dumps({"features": [{"attributes": {"objectid": oid, "current_posting": posting,
                                                    "inspect_date": ms}}]})


def test_helene_verdicts():
    assert he_ask(feat("Unsafe")).verdict == "confirmed"
    assert he_ask(feat("Restricted")).verdict == "confirmed"
    r = he_ask(feat("Inspected"))
    assert r.verdict == "stale" and r.evidence["posting"] == "Inspected"
    assert he_ask('{"features": []}').verdict == "refuted"
    assert he_ask(feat("Unsafe", oid=999)).verdict == "refuted"      # a different feature is no proof


def test_helene_reassigned_objectid_and_bad_bodies_unconfirmed():
    r = he_ask(feat("Unsafe", ms=1729382400000 + 86400000 * 30))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "objectid_points_at_different_inspection"
    for body in ('{"error": {"code": 400}}', '{"x": 1}', "<html>ok</html>"):
        assert he_ask(body).verdict == "unconfirmed"
    assert run(he.verify(he_row(), ReplayFetcher({}))).evidence["reason"] == "endpoint_unreachable"
    assert run(he.verify({"source": he.ROW_SOURCE, "source_url": "x", "raw": {}},
                         ReplayFetcher({}))).evidence["reason"] == "no_objectid"
    assert he.case_identity(he_row(1)) != he.case_identity(he_row(2))


# -------------------------------------------------------------------- York
def make_pdf(lines, footer="**UPDATED 12/04/26"):
    """A minimal one-page text PDF, one text line per entry (what the county list extracts as)."""
    content = ["BT /F1 9 Tf 12 TL 30 780 Td"]
    for ln in lines + [footer]:
        content.append("(%s) Tj T*" % ln.replace("(", "").replace(")", ""))
    content.append("ET")
    stream = "\n".join(content).encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for o in offs:
        out += b"%010d 00000 n \n" % o
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)


def claims(n=25):
    lines = ["Tax Sale 10/05/2023"]
    for i in range(n):
        lines += ["CLAIMANT %d" % i, "070-09-01-%03d" % i, "$%d,%03d.50" % (1 + i, 100 + i)]
    return lines


def yk_row(i=3, amount=None):
    amount = amount if amount is not None else float("%d%03d.50" % (1 + i, 100 + i))
    return {"source": yk.ROW_SOURCE, "parcel_id": "070-09-01-%03d" % i,
            "raw": {"tax_sale_overage": {"amount": amount, "tax_sale_date": "10/05/2023",
                                         "map_number": "070-09-01-%03d" % i}}}


def yk_ask(body, row=None):
    return run(yk.verify(row or yk_row(), ReplayFetcher({yk.PDF_URL: body})))


def test_york_list_parses_and_verdicts():
    pdf = make_pdf(claims())
    lst = yk.parse_list(pdf)
    assert lst and lst["count"] == 25 and lst["updated"] == "12/04/26"
    r = yk_ask(pdf)
    assert r.verdict == "confirmed" and r.evidence["amount_matches"] is True
    gone = yk_row(i=3)
    gone["raw"]["tax_sale_overage"]["map_number"] = gone["parcel_id"] = "070-09-01-999"
    r = yk_ask(pdf, gone)
    assert r.verdict == "stale" and r.evidence["reason"] == "parcel_not_on_list"
    r = yk_ask(pdf, yk_row(amount=1.0))
    assert r.verdict == "unconfirmed" and r.evidence["reason"] == "amount_changed"


def test_york_bad_list_is_never_claim_gone():
    html = b"<html><title>Just a moment</title></html>"
    assert yk_ask(html).verdict == "unconfirmed"
    assert yk_ask(make_pdf(claims(5))).verdict == "unconfirmed"               # too short to be the list
    assert yk_ask(make_pdf(claims(), footer="nothing")).verdict == "unconfirmed"   # no UPDATED stamp
    assert run(yk.verify(yk_row(), ReplayFetcher({}))).evidence["reason"] == "list_unavailable"
    assert run(yk.verify({"source": yk.ROW_SOURCE, "raw": {}}, ReplayFetcher({}))).evidence["reason"] == "no_parcel"


def test_york_evidence_has_no_claimant_and_list_is_fetched_once():
    pdf = make_pdf(claims())
    f = ReplayFetcher({yk.PDF_URL: pdf})

    async def go():
        return [await yk.verify(yk_row(i), f) for i in (1, 2, 3)]
    rs = run(go())
    assert [r.verdict for r in rs] == ["confirmed"] * 3
    assert f.asked.count(yk.PDF_URL) == 1
    assert "CLAIMANT" not in json.dumps([r.evidence for r in rs])
    assert yk.case_identity(yk_row(1)) != yk.case_identity(yk_row(2))
