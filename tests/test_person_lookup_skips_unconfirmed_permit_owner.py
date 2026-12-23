"""A person lookup (prison, incarceration) skips a demolition-permit row unless its owner is
confirmed against a current parcel record (2026-12-23). The permit's owner is whoever owned
the property when the permit was pulled, often years ago."""
from __future__ import annotations

from pathlib import Path

from foreclosure_scraper import patch_identity as pi

PERMIT = "counties_nc.nc_metro_demolition_permits"
REPO = Path(__file__).resolve().parent.parent


def _rec(source, raw=None, owner="Harold Keith"):
    return {"state": "NC", "county": "Mecklenburg", "source": source, "owner_name": owner,
            "street_address": "6533 OLD STATESVILLE RD", "parcel_id": "03742110",
            "source_url": "https://x/1", "listing_type": "code_violation",
            "raw": {"owner_mailing": {"owner": owner}, **(raw or {})}}


def test_the_rule_is_by_source_family_and_owner_confirmation():
    skip = pi.owner_unconfirmed_for_person_lookup
    assert skip(_rec(PERMIT)) is True                                    # never confirmed
    assert skip(_rec("counties_generic.arcgis_distress.new_hanover_demolition_permits")) is True
    pro = {"parcel_record_owner": {"name": "KEITH HAROLD", "as_of": "2026-12-23"}}
    assert skip(_rec(PERMIT, pro)) is False                              # confirmed, no difference
    assert skip(_rec(PERMIT, {**pro, "owner_of_record_differs": {"class": "same_surname"}})) is False
    for cls in ("different_surname", "entity", "government"):
        assert skip(_rec(PERMIT, {**pro, "owner_of_record_differs": {"class": cls}})) is True
    assert skip(_rec(PERMIT, {"parcel_record_owner": {"name": ""}})) is True
    assert skip(_rec("counties_nc.mecklenburg_tax")) is False            # other sources: never


def test_both_selectors_leave_the_row_out_and_keep_the_rest():
    rows = [(1, "parcel:nc:mecklenburg:03742110", _rec(PERMIT)),
            (2, "parcel:nc:mecklenburg:1", {**_rec("counties_nc.mecklenburg_tax"), "parcel_id": "1"}),
            (3, "parcel:nc:mecklenburg:2", {**_rec(PERMIT, {"parcel_record_owner": {"name": "KEITH H"}}),
                                            "parcel_id": "2"})]
    by_id, before, key_of = pi.select_rows_by_id(
        rows, ("NC",), ("owner_mailing",), ("bop_federal",),
        skip=pi.owner_unconfirmed_for_person_lookup)
    assert sorted(by_id) == [2, 3] and sorted(before) == [2, 3] and sorted(key_of) == [2, 3]
    assert sorted(pi.select_rows_by_id(rows, ("NC",), ("owner_mailing",), ("bop_federal",))[0]) == [1, 2, 3]
    keyed, _, _ = pi.select_patchable([r for _, _, r in rows], ("NC",), ("owner_mailing",),
                                      ("bop_federal",), skip=pi.owner_unconfirmed_for_person_lookup)
    assert len(keyed) == 2
    assert len(pi.select_patchable([r for _, _, r in rows], ("NC",), ("owner_mailing",),
                                   ("bop_federal",))[0]) == 3


def test_both_person_backfills_pass_the_rule_on_both_routes():
    for name in ("backfill_bop_federal.py", "backfill_incarceration.py"):
        text = (REPO / "scripts" / name).read_text()
        assert text.count("skip=owner_unconfirmed_for_person_lookup") == 2, name
