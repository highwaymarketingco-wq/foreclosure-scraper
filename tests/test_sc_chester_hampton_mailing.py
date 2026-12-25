"""SC Chester / Hampton owner-mailing layers (t_d201c596). Offline: shapes only."""
from foreclosure_scraper import enrichment_owner_mailing as eom


def test_specs_registered_and_open_host():
    for key in ("SC:Chester", "SC:Hampton"):
        spec = eom.COUNTY_GIS[key]
        assert spec["url"].startswith("https://services8.arcgis.com/")
        assert "scdot" not in spec["url"]
        assert spec["mail"], "mailing fields required"
        out = eom._spec_out_fields(spec)
        assert spec["parcel"] in out
        for f in spec["mail"]:
            assert f in out


def test_dashed_variants_chester_and_hampton():
    assert eom._dashed_variants("0470000066000", (3, 2, 2, 3, 3)) == ["047-00-00-066-000"]
    assert eom._dashed_variants("0350000034", (3, 2, 2, 3)) == ["035-00-00-034"]


def test_dashed_variants_wrong_length_is_empty():
    assert eom._dashed_variants("12345", (3, 2, 2, 3)) == []
    assert eom._dashed_variants("", (3, 2, 2, 3)) == []


def test_dashed_candidate_confirms_exact_against_layer_value():
    cands = eom._dashed_variants("0350000034", (3, 2, 2, 3))
    assert eom._pid_exact(cands, "035-00-00-034.")      # Hampton layer trailing dot
    assert not eom._pid_exact(cands, "035-00-00-0345")  # substring is not a match
