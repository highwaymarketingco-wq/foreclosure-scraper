"""Publish privacy (2026-12-30). All names and numbers are made up."""
import json

from foreclosure_scraper import publish_internal as pi
from foreclosure_scraper import stealth_handoff_store as store

NEW_BOARD_ONLY = ("landed_enrich", "location_fill", "resolver_conflict_undone", "name_check",
                  "tax_claim_withdrawn", "tax_owed_removed", "junk_removed")


def lead():
    return {"owner_name": "000-00-0000EXAMPLE PAT", "parcel_id": "000-00-0000",
            "raw": {"roll": {"owner": "000-00-0000EXAMPLE PAT", "parcel_id": "000-00-0000",
                             "last_payment_date": "2026-01-01"},
                    "payment_history": {"series": [{"paid_on": "2026-01-01"}]},
                    "owner_cluster": {"parcel_ids": ["000-00-0000"]}, "kept": 1}}


def test_new_blocks_are_board_only():
    for k in NEW_BOARD_ONLY:
        clean, kept = pi.scrub_raw({k: {"x": 1}, "kept": 1}, internal=True)
        assert clean == {"kept": 1} and kept == {k: {"x": 1}}


def test_published_record_masks_ssn_in_names_only():
    rec = lead()
    pi.scrub_record(rec, internal=True)
    assert rec["owner_name"] == "***-**-****EXAMPLE PAT"
    assert rec["raw"]["roll"]["owner"] == "***-**-****EXAMPLE PAT"
    assert rec["parcel_id"] == rec["raw"]["roll"]["parcel_id"] == "000-00-0000"
    assert rec["raw"]["owner_cluster"]["parcel_ids"] == ["000-00-0000"]
    assert pi.mask_names({"owner_name": "EXAMPLE 000000000"})["owner_name"] == "EXAMPLE 000000000"


def test_handoff_shard_is_written_scrubbed(tmp_path):
    line = json.dumps(lead())
    store.write_sharded(tmp_path, {"generated_at": "x"}, {"s": [line]})
    text = (tmp_path / store.DIR_NAME / "s.000.jsonl").read_text()
    for gone in ("paid_on", "payment_history", "last_payment_date", "0000EXAMPLE"):
        assert gone not in text
    assert json.loads(text)["raw"]["kept"] == 1


def test_clean_line_is_left_as_it_was():
    line = '{"owner_name": "EXAMPLE PAT",  "raw": {"a": 1}}'
    assert store.scrub_line(line) == line


def test_new_internal_blocks_survive_a_full_rewrite():
    from foreclosure_scraper.web_artifact import RAW_KEEP, _slim_raw
    for k in NEW_BOARD_ONLY:
        assert k in RAW_KEEP and _slim_raw({k: {"x": 1}}) == {k: {"x": 1}}
