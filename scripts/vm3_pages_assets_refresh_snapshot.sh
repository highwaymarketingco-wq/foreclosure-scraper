#!/bin/bash
# Snapshots the subset of foreclosure-scraper/docs/ that GitHub Pages can no longer afford to
# publish (the board's big generated payloads) into a fresh timestamped directory, then
# atomically re-points the "current" symlink Caddy serves from. Adapted from VM1's
# dashboard/refresh_docs_snapshot.sh (same atomic-swap, same disk-safety trap), scoped to
# exactly the files docs/_config.yml will eventually exclude from the Pages build:
# listings_part_*.json.gz, detail_shards/, listings_slim.json.gz, listings_detail.json.gz,
# parcel_photos/. This box (VM3) serves ONLY these -- it is not a second copy of the site;
# index.html/dashboard.js stay on GitHub Pages.
set -euo pipefail

LIVE_DOCS="/home/opc/foreclosure-scraper/docs"
SNAP_ROOT="/home/opc/pages-assets/snapshots"
CURRENT_LINK="/home/opc/pages-assets/assets_current"
TS="$(date +%Y%m%d_%H%M%S)"
NEW_SNAP="$SNAP_ROOT/assets_$TS"

mkdir -p "$SNAP_ROOT"

# Same safety net as VM1's script: keep only the 2 newest snapshots no matter how this run
# exits, so a failure partway through (e.g. disk pressure mid-rsync) never leaves an unpruned
# partial snapshot sitting around.
#
# FIXED 2026-12-21: this used to sort by mtime (`ls -1dt`), on the theory that a half-written
# newest snapshot still counts as one of the "newest 2" and is kept. That broke in practice:
# `rsync -a` preserves the SOURCE's mtime onto directories it creates, and $LIVE_DOCS's own
# top-level mtime only changes when a top-level entry is added or removed there directly --
# not by writes deep inside detail_shards/ or parcel_photos/, which is nearly all of what
# changes between runs. So most snapshots in a row inherited the exact same stale mtime from
# $LIVE_DOCS, down to the nanosecond. Once several snapshot directories tie on mtime, `ls -t`'s
# tie-break is filesystem/inode order, not creation order -- so `tail -n +3` pruned an
# effectively arbitrary 2 of the tied set, and more than once that included the directory
# assets_current was still pointing at, 404ing every payload behind it.
#
# Fix: sort by the directory's own name instead of mtime. TS above is
# `date +%Y%m%d_%H%M%S`, fixed-width and zero-padded, so a plain reverse sort on the name is
# exactly reverse-chronological and immune to mtime ties or clock jumps. Belt-and-suspenders:
# whatever assets_current currently resolves to is never a deletion candidate regardless of
# where it falls in that sort, so a dangling symlink from this cause is now impossible even if
# some other mtime-driven assumption elsewhere also turns out to be wrong.
cleanup_old_snapshots() {
  cd "$SNAP_ROOT" 2>/dev/null || return 0
  local keep=""
  if [ -L "$CURRENT_LINK" ]; then
    keep="$(basename "$(readlink "$CURRENT_LINK" 2>/dev/null)" 2>/dev/null || true)"
  fi
  ls -1d assets_* 2>/dev/null | sort -r | tail -n +3 | while IFS= read -r d; do
    [ -n "$keep" ] && [ "$d" = "$keep" ] && continue
    rm -rf -- "$d"
  done
}
trap cleanup_old_snapshots EXIT

# Scoped include list -- only the 5 payload classes being moved off Pages. Unlike VM1's
# docs-mirror script this explicitly DOES include jpg/jpeg (parcel_photos is one of the
# things actually moving here; VM1's script deliberately excludes photos because its own
# dashboard serves them from the live checkout directly via a /photos/ route instead).
for attempt in 1 2 3 4 5; do
  if rsync -a --delete \
    --include='listings_part_*.json.gz' \
    --include='listings_slim.json.gz' \
    --include='listings_detail.json.gz' \
    --include='detail_shards/' --include='detail_shards/**' \
    --include='parcel_photos/' --include='parcel_photos/**' \
    --exclude='*' \
    "$LIVE_DOCS/" "$NEW_SNAP/"; then
    break
  fi
  rc=$?
  if [ "$rc" -ne 24 ] || [ "$attempt" -eq 5 ]; then
    echo "rsync failed (exit $rc) after $attempt attempt(s)" >&2
    exit "$rc"
  fi
  echo "rsync hit a concurrent write (attempt $attempt), retrying..." >&2
  sleep 5
done

# Consistency check, adapted for this narrower file set: this box does not carry
# run_meta.json or board.manifest.json (those stay with the board data on GitHub, not
# duplicated here), so read the SOURCE's run_meta.json as ground truth and verify the new
# snapshot's detail_shards count matches it, and that nothing copied as a zero-byte file
# (the signature of a torn mid-write read).
python3 - "$LIVE_DOCS" "$NEW_SNAP" <<'PYEOF'
import json, sys, pathlib
live_docs, snap = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
meta = json.loads((live_docs / "run_meta.json").read_text())
expected_shards = ((meta.get("board") or {}).get("detail_shards") or {}).get("count")
shard_dir = snap / "detail_shards"
actual_shards = len(list(shard_dir.glob("*.json.gz"))) if shard_dir.is_dir() else 0
if expected_shards and actual_shards != expected_shards:
    raise SystemExit(f"detail_shards count mismatch: run_meta says {expected_shards}, "
                      f"snapshot has {actual_shards}")
zero_byte = [p for p in snap.rglob("*")
             if p.is_file() and p.stat().st_size == 0 and p.name != ".gitkeep"]
if zero_byte:
    raise SystemExit(f"{len(zero_byte)} zero-byte file(s) in new snapshot, e.g. {zero_byte[0]}")
print(f"snapshot OK: {actual_shards} detail shards, 0 zero-byte files")
PYEOF

ln -sfn "$NEW_SNAP" "$CURRENT_LINK"

cleanup_old_snapshots

echo "promoted $NEW_SNAP"
