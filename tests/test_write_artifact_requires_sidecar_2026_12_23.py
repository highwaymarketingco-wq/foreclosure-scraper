"""A full publish refuses a folder that has the board but not its detail sidecar (2026-12-23)."""
import pytest

from foreclosure_scraper import web_artifact as wa


def _board(tmp_path, sidecar, sealed=True):
    (tmp_path / "listings.json").write_text("[]")
    if sealed:
        (tmp_path / wa.MANIFEST_NAME).write_text("{}")
    if sidecar:
        (tmp_path / "listings_detail.json").write_text("[]")
    return tmp_path


def test_board_without_sidecar_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv("BOARD_ALLOW_MISSING_SIDECAR", raising=False)
    with pytest.raises(wa.BoardSidecarMissing):
        wa._require_prior_sidecar(_board(tmp_path, sidecar=False))


def test_board_with_sidecar_or_gz_twin_or_empty_folder_is_allowed(tmp_path, monkeypatch):
    monkeypatch.delenv("BOARD_ALLOW_MISSING_SIDECAR", raising=False)
    wa._require_prior_sidecar(tmp_path)                      # fresh folder: no board at all
    wa._require_prior_sidecar(_board(tmp_path / "x", sidecar=False, sealed=False) if (tmp_path / "x").mkdir() is None else None)
    d = _board(tmp_path, sidecar=False)
    (d / "listings_detail.json.gz").write_bytes(b"\x1f\x8b")  # the gz twin counts
    wa._require_prior_sidecar(d)


def test_override_publishes_anyway(tmp_path, monkeypatch):
    monkeypatch.setenv("BOARD_ALLOW_MISSING_SIDECAR", "1")
    wa._require_prior_sidecar(_board(tmp_path, sidecar=False))
