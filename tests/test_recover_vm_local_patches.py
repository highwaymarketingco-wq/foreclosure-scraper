"""scripts/recover_vm_local_patches.py: the VM-local-enrichment recovery diff (2026-12-17).

Exercises build_patches() directly against two small, real board directories, streamed via
board_stream.iter_board_rows_with_detail() -- the exact same path the real tool uses (see that
module's own docstring for why: a full load_board()-based version of this script climbed past
40GB RSS on VM1's real ~935K-row board and forced an emergency kill; the streaming + scoped-
fields rewrite is what made a second attempt safe) -- rather than through the git-archive
wrapper (thin enough to trust once syntax-checked; see _export_baseline, a two-line subprocess
wrapper with nothing of its own to get wrong).

ENRICHMENT IS APPLIED VIA patch_existing_rows(), NOT write_artifact()'s raw= kwarg. Found live
while writing this test: write_artifact() -> _to_dict() -> _slim_raw() applies the RAW_KEEP
whitelist to every row's raw dict on every full-board write, silently dropping any raw
sub-key not registered there (by design -- "keep file small + privacy-OK"; see RAW_KEEP's own
comment trail, which documents this biting real scrapers repeatedly). VM1's actual wrappers
(backfill_gis_attrs_boardwide.py, backfill_deed_chain_v2.py, etc.) land their enrichment via
patch_existing_rows(), which merges raw verbatim with no whitelist at all -- confirmed by
reading both scripts directly. Building the "current" (enriched) fixture the same way makes
this test exercise the real mechanism instead of tripping over an unrelated whitelist.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

from foreclosure_scraper.models import Listing  # noqa: E402
from foreclosure_scraper.web_artifact import (  # noqa: E402
    board_lock, patch_existing_rows, write_artifact,
)

import recover_vm_local_patches as recover  # noqa: E402


def _listing(**kw) -> Listing:
    base = dict(source="counties_nc.meck_tax", source_url="https://example/1",
                state="NC", county="Mecklenburg", parcel_id="P-001")
    base.update(kw)
    return Listing(**base)


def _write_baseline(docs_dir: Path, listings: list[Listing]) -> None:
    docs_dir.mkdir(parents=True, exist_ok=True)
    with board_lock(docs_dir.parent, owner="test", wait=5.0):
        write_artifact(listings, {"total": len(listings), "run_time": "t"}, docs_dir=docs_dir)


def _enrich(docs_dir: Path, patches: dict) -> None:
    """Apply `patches` (dedupe_key -> field updates) the same way a VM wrapper's own
    patch_existing_rows() call would -- the real enrichment path, no RAW_KEEP filtering."""
    with board_lock(docs_dir.parent, owner="test", wait=5.0):
        patch_existing_rows(patches, {"run_time": "t2"}, docs_dir=docs_dir)


def _current_from_baseline(baseline_docs: Path, current_docs: Path, patches: dict) -> None:
    """current_docs = a copy of baseline_docs, then enriched -- so "baseline" (VM1's git HEAD)
    and "current" (VM1's live disk) are independent snapshots, exactly like the real tool's
    two inputs, with current strictly baseline-plus-patches."""
    shutil.copytree(baseline_docs, current_docs)
    _enrich(current_docs, patches)


def test_an_unenriched_field_and_a_new_raw_key_are_both_patched(tmp_path):
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    base_row = _listing(owner_name=None)
    _write_baseline(baseline_docs, [base_row])

    key = base_row.dedupe_key()
    _current_from_baseline(baseline_docs, current_docs, {
        key: {"owner_name": "Jane Doe", "raw": {"gis": {"land_use": "residential"}}},
    })

    patches, report = recover.build_patches(current_docs, baseline_docs)

    assert report["changed_rows"] == 1
    assert key in patches
    assert patches[key]["owner_name"] == "Jane Doe"
    assert patches[key]["raw"] == {"gis": {"land_use": "residential"}}
    # identity + provenance fields must never appear, even though last_seen legitimately
    # moves on the patch (patch_existing_rows() stamps it).
    assert "parcel_id" not in patches[key]
    assert "first_seen" not in patches[key]
    assert "last_seen" not in patches[key]


def test_an_identical_row_produces_no_patch(tmp_path):
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    row = _listing()
    _write_baseline(baseline_docs, [row])
    shutil.copytree(baseline_docs, current_docs)  # byte-identical copy, no enrichment at all

    patches, report = recover.build_patches(current_docs, baseline_docs)
    assert patches == {}
    assert report["changed_rows"] == 0


def test_an_existing_raw_key_overwritten_with_a_new_value_is_patched_not_merged_away(tmp_path):
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    row = _listing()
    _write_baseline(baseline_docs, [row])
    key = row.dedupe_key()
    _enrich(baseline_docs, {key: {"raw": {"gis": {"assessed": 100}}}})

    shutil.copytree(baseline_docs, current_docs)
    _enrich(current_docs, {key: {"raw": {"gis": {"assessed": 250}}}})

    patches, report = recover.build_patches(current_docs, baseline_docs)
    assert patches[key]["raw"] == {"gis": {"assessed": 250}}


def test_a_raw_key_removed_in_current_is_reported_but_not_patched(tmp_path):
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    row = _listing()
    _write_baseline(baseline_docs, [row])
    key = row.dedupe_key()
    _enrich(baseline_docs, {key: {"raw": {"calc": {"assessed": 100}, "deed_chain": {"x": 1}}}})

    # current never got deed_chain in the first place -- a fresh board (not a copy+surgery on
    # baseline's gz parts, which board_stream would just re-derive from the manifest anyway)
    # enriched with only `calc`, at the SAME value, so the only real difference is the missing key.
    _write_baseline(current_docs, [row])
    _enrich(current_docs, {key: {"raw": {"calc": {"assessed": 100}}}})

    patches, report = recover.build_patches(current_docs, baseline_docs)
    assert key not in patches  # calc unchanged, deed_chain gone -- merge can't express delete
    assert report["removed_raw_keys_not_patched"] == {"deed_chain": 1}


def test_an_out_of_scope_raw_key_is_never_patched_or_reported_removed(tmp_path):
    """The whole point of _SCOPED_RAW_KEYS: a raw key none of the 8 known wrappers write
    (e.g. "vision", a real LAZY_DETAIL_KEYS entry this recovery deliberately does not need --
    see MEMORY in the module docstring) must be invisible to this tool entirely, whether it
    changes, is added, or disappears. Catching it as a false "removed" key (it is untracked,
    not actually removed) would be exactly the bug _scoped() on BOTH sides exists to avoid."""
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    row = _listing()
    _write_baseline(baseline_docs, [row])
    key = row.dedupe_key()
    _enrich(baseline_docs, {key: {"raw": {"vision": {"note": "old"}}}})

    _write_baseline(current_docs, [row])  # current never got `vision` at all
    _enrich(current_docs, {key: {"raw": {"gis": {"owner": "Jane Doe"}}}})  # one real change

    patches, report = recover.build_patches(current_docs, baseline_docs)
    assert patches[key]["raw"] == {"gis": {"owner": "Jane Doe"}}  # only the scoped change
    assert "vision" not in patches[key].get("raw", {})
    assert report["removed_raw_keys_not_patched"] == {}  # NOT {"vision": 1} -- never tracked


def test_a_row_present_only_in_current_is_reported_as_new_not_folded_into_patches(tmp_path):
    baseline_docs = tmp_path / "baseline" / "docs"
    current_docs = tmp_path / "current" / "docs"
    row = _listing()
    _write_baseline(baseline_docs, [row])
    shutil.copytree(baseline_docs, current_docs)

    with board_lock(current_docs.parent, owner="test", wait=5.0):
        from foreclosure_scraper.web_artifact import append_new_rows
        append_new_rows([_listing(parcel_id="P-002", source_url="https://example/2")],
                         {"run_time": "t3"}, docs_dir=current_docs)

    patches, report = recover.build_patches(current_docs, baseline_docs)
    assert report["new_rows_not_patched"] == 1
    new_key = _listing(parcel_id="P-002").dedupe_key()
    assert new_key not in patches


def test_main_dry_run_reports_without_writing_an_export_file(tmp_path, capsys):
    repo = tmp_path / "repo"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    row = _listing()
    with board_lock(repo, owner="test", wait=5.0):
        write_artifact([row], {"total": 1, "run_time": "t"}, docs_dir=docs)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)

    _enrich(docs, {row.dedupe_key(): {"owner_name": "New Owner"}})

    export_dir = repo / "patch_export"
    old_argv = sys.argv
    try:
        sys.argv = ["recover_vm_local_patches.py", "--repo", str(repo),
                    "--export-dir", str(export_dir), "--dry-run"]
        rc = recover.main()
    finally:
        sys.argv = old_argv
    assert rc == 0
    assert not export_dir.exists() or not list(export_dir.glob("*.json"))
    out = capsys.readouterr().out
    assert "dry run" in out


def test_main_writes_an_export_file_sync_vm_patch_exports_can_pull(tmp_path):
    """End-to-end shape check: the written file matches apply_export()'s expectations in
    sync_vm_patch_exports.py (exported_at/host/docs_dir/summary/patches keys, patches valid
    for patch_existing_rows()) -- the whole point of writing to this exact shape."""
    repo = tmp_path / "repo"
    docs = repo / "docs"
    docs.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    row = _listing()
    with board_lock(repo, owner="test", wait=5.0):
        write_artifact([row], {"total": 1, "run_time": "t"}, docs_dir=docs)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "base"], cwd=repo, check=True)

    _enrich(docs, {row.dedupe_key(): {"owner_name": "New Owner"}})

    export_dir = repo / "patch_export"
    old_argv = sys.argv
    try:
        sys.argv = ["recover_vm_local_patches.py", "--repo", str(repo),
                    "--export-dir", str(export_dir)]
        rc = recover.main()
    finally:
        sys.argv = old_argv
    assert rc == 0

    files = list(export_dir.glob("*.json"))
    assert len(files) == 1
    import json
    payload = json.loads(files[0].read_text())
    assert set(payload) >= {"exported_at", "host", "docs_dir", "summary", "patches"}
    assert payload["patches"][row.dedupe_key()]["owner_name"] == "New Owner"
