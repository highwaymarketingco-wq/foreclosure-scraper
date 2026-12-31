"""The board as a SQLite database instead of one giant JSON file.

WHY. Every patch_existing_rows()/append_new_rows() call on the file board streams and rewrites
ALL rows (1M+), backs the whole board up, and re-gzips every part -- under one global lock that
every machine queues on. Changing 1,000 rows costs the same as changing 1,000,000. Here a patch
is an indexed UPDATE of just those rows: measured 0.3 s for 1,000 rows on the 637,669-row board
at ~120 MB RSS.

HOW IT IS SWITCHED ON. Set BOARD_DB to a database path, then run `scripts/board_db.py import`
once. The database remembers which docs/ directory it was imported from; only calls aimed at
THAT directory are routed here, so scratch boards in temp dirs (tests, dry runs) keep using
files exactly as before. With BOARD_DB unset nothing in this module runs.

WHAT IS ROUTED (see web_artifact.py, each marked "board_db route"):
  * append_new_rows() / patch_existing_rows() -> this module's versions. Same arguments, same
    return dict, same matching rules (dedupe_key() for patches, the full _append_*_sigs union
    for appends, the url-key safety refusal). They do NOT need the board lock: each call is
    one short database transaction, so several machines/processes can write at once.
  * _iter_board_records() (and so read_board_records() and load_board()) and
    board_stream.iter_board_rows*() -> read from the database.
  * write_artifact() still writes files (it is the full-rescrape path); afterwards the
    database is re-synced from what it wrote. Converting those scripts is the next step.

PUBLISHING. The dashboard still reads docs/listings_part_*.json.gz. `scripts/board_db.py export`
regenerates them from the database (one streamed pass) -- run it on a schedule, not per patch.

STORAGE. One row per listing: the exact published record as JSON (lazy-detail keys included),
plus indexed copies of the identity fields. raw.fema_disaster is stored once per distinct value
in shared_blobs (175 distinct values were ~29% of all board bytes) and re-attached on read.
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

import structlog

from . import junk_values
log = structlog.get_logger()

ENV = "BOARD_DB"
SCHEMA_VERSION = "1"
SHARED_RAW_KEYS = ("fema_disaster",)
# How long a writer waits for another writer's transaction (the old lock's --wait 1800).
BUSY_SECONDS = int(os.environ.get("BOARD_DB_BUSY_SECONDS", "1800"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS listings (
  id          INTEGER PRIMARY KEY,      -- board order
  dedupe_key  TEXT,                     -- Listing.dedupe_key() of the identity fields
  state       TEXT,
  county      TEXT,
  source      TEXT,
  parcel_id   TEXT,
  shared_refs TEXT,                     -- {"fema_disaster": "<ref>"} or NULL
  doc         TEXT NOT NULL,            -- the published record, JSON
  updated_at  REAL
);
CREATE INDEX IF NOT EXISTS ix_listings_key    ON listings(dedupe_key);
CREATE INDEX IF NOT EXISTS ix_listings_county ON listings(state, county);
CREATE INDEX IF NOT EXISTS ix_listings_source ON listings(source);
CREATE TABLE IF NOT EXISTS sigs (       -- same-property signatures, for append dedupe
  sig        INTEGER NOT NULL,          -- 64-bit hash of one signature tuple
  listing_id INTEGER NOT NULL,
  PRIMARY KEY (sig, listing_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_sigs_listing ON sigs(listing_id);
CREATE TABLE IF NOT EXISTS shared_blobs (ref TEXT PRIMARY KEY, body TEXT NOT NULL);
"""

_ENC = json.JSONEncoder(ensure_ascii=False, default=str, separators=(",", ":"))


# ---------------------------------------------------------------------------------------------
# switching
# ---------------------------------------------------------------------------------------------

def db_path() -> Path | None:
    v = os.environ.get(ENV, "").strip()
    if not v:
        v = _marker_path()
    return Path(v).expanduser() if v else None


# A machine whose board lives in the database writes the database path into this untracked file
# at the checkout root. Every process started from that checkout is then routed, whether or not
# its launcher exported BOARD_DB. Without it, one job started without the variable (a cron line,
# a loop, another agent's shell) keeps writing docs/ after the import and the two copies diverge.
MARKER_NAME = ".board_db_path"


def _marker_path() -> str:
    if os.environ.get("BOARD_DB_NO_MARKER"):  # tests, and any job that must see the file board
        return ""
    try:
        m = Path(__file__).resolve().parents[2] / MARKER_NAME
        return m.read_text(encoding="utf-8").strip() if m.is_file() else ""
    except OSError:
        return ""


def enabled() -> bool:
    p = db_path()
    return p is not None and p.exists()


def _norm_docs(docs: Path | str) -> str:
    return str(Path(docs).expanduser().resolve())


_BOUND_CACHE: dict[str, str | None] = {}


def bound_docs() -> str | None:
    """The docs/ directory the configured database was imported from, or None."""
    p = db_path()
    if p is None or not p.exists():
        return None
    k = str(p)
    if k not in _BOUND_CACHE:
        with closing(connect(p)) as c:
            _BOUND_CACHE[k] = get_meta(c, "docs_dir")
    return _BOUND_CACHE[k]


def routes(docs: Path | str) -> bool:
    """True when calls aimed at `docs` must go to the database instead of the files."""
    b = bound_docs()
    return b is not None and b == _norm_docs(docs)


def routes_path(path: Path | str) -> bool:
    """routes() for a caller that names a board FILE (docs/listings.json(.gz)) not its dir."""
    p = Path(path)
    return routes(p if p.is_dir() else p.parent)


# ---------------------------------------------------------------------------------------------
# connection + helpers
# ---------------------------------------------------------------------------------------------

@contextmanager
def closing(conn: sqlite3.Connection):
    try:
        yield conn
    finally:
        conn.close()


def connect(path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(path) if path is not None else db_path()
    if p is None:
        raise RuntimeError(f"{ENV} is not set")
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=BUSY_SECONDS, isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(f"PRAGMA busy_timeout={BUSY_SECONDS * 1000}")
    conn.executescript(_SCHEMA)
    return conn


@contextmanager
def write_txn(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE: take the write lock up front so a check-then-insert (append dedupe) is
    atomic against other writers. Other processes wait (busy_timeout), they do not fail."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def get_meta(conn, key: str) -> str | None:
    r = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else None


def set_meta(conn, key: str, value) -> None:
    conn.execute("INSERT INTO meta(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


class BoardDbChangedSinceLoad(RuntimeError):
    pass


class IdsNotRouted(RuntimeError):
    """patch_rows_by_id() was called against a docs/ that is not database-routed. Row ids only
    exist in the database -- there is no file-board equivalent to fall back to."""

    def __init__(self, fn: str):
        what = fn if " " in fn else f"{fn}()"
        super().__init__(
            f"{what} needs a database-routed board (row ids are a database-only concept): "
            f"BOARD_DB is not set, or this docs/ is not bound to it.")


class NotRoutedYet(RuntimeError):
    """A file-board writer that has no database version yet was aimed at the routed docs/.
    Running it on the files would be silently overwritten by the next export."""

    def __init__(self, fn: str):
        what = fn if " " in fn else f"{fn}()"
        super().__init__(
            f"{what} is not supported on the board database yet: the next export would erase "
            f"it. To run it: export the database to docs/ (scripts/board_db.py export), run it "
            f"with {ENV} unset, then re-import (scripts/board_db.py setup --force).")


class BoardFilesChangedOutsideDb(RuntimeError):
    """docs/ was rewritten by something that did not go through the database (a job run
    without BOARD_DB set). Exporting would erase that write."""


# Board-file writes are allowed for docs/ the database owns only inside these: the export
# and write_artifact()'s full rewrite. Anything else (a script calling write_parts() or
# write_manifest() itself) would be erased by the next export, so it refuses.
_FILE_WRITERS = 0


@contextmanager
def files_writer():
    global _FILE_WRITERS
    _FILE_WRITERS += 1
    try:
        yield
    finally:
        _FILE_WRITERS -= 1


_FILES_LOCK_DIRNAME = ".board.lock.files"
_FILES_LOCK_POLL_S = 0.2


@contextmanager
def files_lock(docs: Path | str, wait: float = 120.0):
    """Cross-process mutex around the one race board_lock()'s new shared/exclusive split does
    NOT cover: export_to_docs()'s file-write step reads under a DEFERRED (not BEGIN IMMEDIATE)
    transaction so it never blocks, or is blocked by, concurrent SQLite writers -- correct for
    letting ordinary routed patches proceed, but it means two file-writers (export vs. export,
    export vs. full_rewrite's own file-write step) could interleave their actual writes to
    docs/ and corrupt them. Both call sites take this, narrowly, around just that step; nothing
    else needs it, since SQLite's own write_txn already serialises everything that touches only
    the database. Stale-safe (a dead holder's lock is broken), no heartbeat -- both holders'
    writes are one bounded streamed pass, never a multi-hour job."""
    d = Path(docs).parent / "logs" / _FILES_LOCK_DIRNAME
    d.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + max(0.0, wait)
    pid_file = d / "pid"
    while True:
        try:
            d.mkdir()
            pid_file.write_text(f"{os.getpid()}\n{time.time()}\n")
            break
        except FileExistsError:
            pass
        holder_pid = None
        try:
            lines = pid_file.read_text().splitlines()
            holder_pid = int(lines[0]) if lines else None
        except (OSError, ValueError, IndexError):
            pass
        alive = True
        if holder_pid is not None:
            try:
                os.kill(holder_pid, 0)
            except ProcessLookupError:
                alive = False
            except PermissionError:
                alive = True
            except OSError:
                alive = True
        if not alive:
            victim = d.with_name(f"{d.name}.stale.{os.getpid()}")
            try:
                os.rename(d, victim)
            except OSError:
                pass
            else:
                import shutil as _shutil
                _shutil.rmtree(victim, ignore_errors=True)
            continue
        if time.monotonic() >= deadline:
            raise TimeoutError(f"files_lock {d} held by pid {holder_pid}; timed out after {wait}s")
        time.sleep(_FILES_LOCK_POLL_S)
    try:
        yield
    finally:
        import shutil as _shutil
        _shutil.rmtree(d, ignore_errors=True)


def guard_file_write(docs: Path | str, what: str) -> None:
    if _FILE_WRITERS == 0 and routes(docs):
        raise NotRoutedYet(what)


def _manifest_sha(docs: Path) -> str | None:
    """Fingerprint of the published files: every write rewrites the manifest."""
    m = Path(docs) / "board.manifest.json"
    try:
        return hashlib.sha256(m.read_bytes()).hexdigest()
    except OSError:
        return None


# write_seq this process saw when it last read the whole board, per database file. Mirrors
# web_artifact._LOAD_STAMPS: a full rewrite must not silently revert writes it never saw.
_SEEN_SEQ: dict[str, int] = {}


def _seq(conn) -> int:
    return int(get_meta(conn, "write_seq") or 0)


def _bump(conn) -> None:
    before = _seq(conn)
    set_meta(conn, "write_seq", before + 1)
    set_meta(conn, "last_write", time.time())
    # A process's OWN write must not count as "changed since you loaded".
    key = str(db_path())
    if _SEEN_SEQ.get(key) == before:
        _SEEN_SEQ[key] = before + 1


def _mark_files_current(conn, seq: int) -> None:
    """Record that docs/ now holds the board as of write `seq` (after an import or export)."""
    set_meta(conn, "files_seq", seq)
    set_meta(conn, "files_at", time.time())


def files_lag(conn=None) -> dict:
    """How far the published files in docs/ are behind the database.

    unexported_writes: database writes since the files were last imported or exported (0 means
    the files are current). files_at: when that was (epoch seconds, None if unknown). A
    database made before this was tracked reports every write as unexported until its next
    export, so the first check after upgrading errs toward exporting."""
    own = conn is None
    conn = conn or connect()
    try:
        seq = _seq(conn)
        files_seq = get_meta(conn, "files_seq")
        files_at = get_meta(conn, "files_at")
        last = get_meta(conn, "last_write")
    finally:
        if own:
            conn.close()
    return {"write_seq": seq,
            "unexported_writes": seq - int(files_seq) if files_seq is not None else seq,
            "files_at": float(files_at) if files_at is not None else None,
            "last_write": float(last) if last is not None else None}


def _sig_hash(sig) -> int:
    b = hashlib.blake2b(_ENC.encode(sig).encode("utf-8"), digest_size=8).digest()
    return int.from_bytes(b, "big", signed=True)


def _light_key(rec: dict) -> str | None:
    from .models import Listing
    from .web_artifact import _APPEND_SIG_FIELDS
    try:
        return Listing.model_construct(**{k: rec.get(k) for k in _APPEND_SIG_FIELDS}).dedupe_key()
    except Exception:  # noqa: BLE001 - too malformed to key is simply unmatched (as on files)
        return None


def _row_sig_hashes(rec: dict) -> set[int]:
    from .web_artifact import _append_skip_dict_sigs
    try:
        return {_sig_hash(s) for s in _append_skip_dict_sigs(rec)}
    except Exception:  # noqa: BLE001
        return set()


class _Shared:
    """raw.fema_disaster (and any other SHARED_RAW_KEYS) stored once per distinct value."""

    def __init__(self, conn):
        self.conn = conn
        self.cache: dict[str, object] = {}
        self.known: set[str] = set()

    def split(self, rec: dict) -> str | None:
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            return None
        refs = {}
        for k in SHARED_RAW_KEYS:
            if k in raw and raw[k] is not None:
                body = json.dumps(raw.pop(k), sort_keys=True, ensure_ascii=False,
                                  default=str, separators=(",", ":"))
                ref = hashlib.sha1(body.encode("utf-8")).hexdigest()[:20]
                if ref not in self.known:
                    self.conn.execute("INSERT OR IGNORE INTO shared_blobs VALUES (?,?)",
                                      (ref, body))
                    self.known.add(ref)
                refs[k] = ref
        return _ENC.encode(refs) if refs else None

    def inflate(self, rec: dict, shared_refs: str | None) -> dict:
        if not shared_refs:
            return rec
        raw = rec.get("raw")
        if not isinstance(raw, dict):
            raw = {}
            rec["raw"] = raw
        for k, ref in json.loads(shared_refs).items():
            if ref not in self.cache:
                row = self.conn.execute("SELECT body FROM shared_blobs WHERE ref=?",
                                        (ref,)).fetchone()
                self.cache[ref] = json.loads(row[0]) if row else None
            raw[k] = json.loads(_ENC.encode(self.cache[ref]))  # a fresh copy per row
        return rec


ROW_COLUMNS = ("dedupe_key", "state", "county", "source", "parcel_id", "shared_refs", "doc",
               "updated_at")


def _write_row(conn, lid: int, rec: dict, shared: _Shared) -> None:
    sigs = _row_sig_hashes(rec)
    conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?, parcel_id=?,"
                 " shared_refs=?, doc=?, updated_at=? WHERE id=?",
                 (*_row_values(rec, shared), lid))
    conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
    conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                     [(s, lid) for s in sigs])


def merge_copies_by_id(plan, *, before_commit) -> dict:
    """Fold copies of one listing into one row and delete the others, inside ONE write
    transaction. `plan(conn, shared)` returns [{"keep": id, "record": merged record,
    "remove": [ids]}]. `before_commit(entries)` gets, per group, every touched row as it is now
    (full records) plus the survivor as it will be, and must have stored it (the undo file)
    before it returns: nothing is changed until then. A group whose survivor would move onto a
    key another row holds is left alone and counted."""
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            groups = plan(conn, shared)

            def _read(lid):
                key, refs, doc = conn.execute(
                    "SELECT dedupe_key, shared_refs, doc FROM listings WHERE id=?", (lid,)).fetchone()
                return {"id": lid, "key": key, "record": shared.inflate(json.loads(doc), refs)}

            entries, taken, collisions, seen_ids = [], set(), [], set()
            for g in groups:
                ids = [g["keep"], *g["remove"]]
                if len(set(ids)) != len(ids) or seen_ids & set(ids):
                    raise ValueError(f"merge_copies_by_id: a row is named twice ({ids})")
                seen_ids |= set(ids)
                after = json.loads(_ENC.encode(g["record"]))
                new_key = _light_key(after)
                holders = [r[0] for r in conn.execute(
                    "SELECT id FROM listings WHERE dedupe_key=?", (new_key,)).fetchall()]
                before = [_read(lid) for lid in ids]
                moved = new_key != before[0]["key"]
                if moved and (new_key in taken or set(holders) - set(ids)):
                    collisions.append(g["keep"])
                    continue
                taken.add(new_key)
                entries.append({"keep": before[0], "removed": before[1:], "after": after})
            if entries:
                before_commit(entries)
                for e in entries:
                    _write_row(conn, e["keep"]["id"], json.loads(_ENC.encode(e["after"])), shared)
                    for r in e["removed"]:
                        conn.execute("DELETE FROM listings WHERE id=?", (r["id"],))
                        conn.execute("DELETE FROM sigs WHERE listing_id=?", (r["id"],))
                _bump(conn)
    return {"groups": len(entries), "removed": sum(len(e["removed"]) for e in entries),
            "collisions": len(collisions), "collision_ids": collisions}


def restore_merged_copies(entries: list, *, dry_run: bool = False) -> dict:
    """Put back what merge_copies_by_id() changed, from its before_commit entries. Removed rows
    always come back (once: a row already on the board exactly as it was is not added again),
    under their old id unless a newer row has taken it. The survivor gets its old record only
    while it is still exactly as the merge left it; changed since, it keeps what it has and is
    counted."""
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            survivors = changed = rows = already = renumbered = 0

            def _record(lid):
                got = conn.execute("SELECT shared_refs, doc FROM listings WHERE id=?",
                                   (lid,)).fetchone()
                return shared.inflate(json.loads(got[1]), got[0]) if got else None

            #: one row on the board stands for at most one removed row (copies can be identical)
            claimed = {e["keep"]["id"] for e in entries}

            def _present(r):
                """The id of an unclaimed row that IS this removed row: exactly as it was
                under its key, or put back earlier under its id and patched since."""
                for (i,) in conn.execute("SELECT id FROM listings WHERE dedupe_key=?",
                                         (r["key"],)).fetchall():
                    if i not in claimed and _record(i) == r["record"]:
                        return i
                now = None if r["id"] in claimed else _record(r["id"])
                if now is not None and all(now.get(f) == r["record"].get(f)
                                           for f in ("source", "source_url", "first_seen")):
                    return r["id"]
                return None

            for e in entries:
                lid = e["keep"]["id"]
                now = _record(lid)
                restore = now == e["after"]
                survivors += restore
                changed += not restore and now != e["keep"]["record"]
                for r in e["removed"]:
                    found = _present(r)
                    if found is not None:
                        claimed.add(found)
                        already += 1
                        continue
                    used = _record(r["id"]) is not None
                    renumbered += used
                    rows += 1
                    if dry_run:
                        continue
                    rec = json.loads(_ENC.encode(r["record"]))
                    if used:
                        claimed.add(_insert(conn, rec, shared))
                        continue
                    sigs = _row_sig_hashes(rec)
                    conn.execute("INSERT INTO listings(id,dedupe_key,state,county,source,parcel_id,"
                                 "shared_refs,doc,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                                 (r["id"], *_row_values(rec, shared)))
                    conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                     [(s, r["id"]) for s in sigs])
                    claimed.add(r["id"])
                if restore and not dry_run:
                    _write_row(conn, lid, json.loads(_ENC.encode(e["keep"]["record"])), shared)
            if (rows or survivors) and not dry_run:
                _bump(conn)
    return {"survivors_restored": survivors, "survivors_changed_since": changed,
            "rows_put_back": rows, "rows_already_there": already, "new_ids": renumbered}


def _row_values(rec: dict, shared: _Shared) -> tuple:
    """Columns for one record. Computes identity BEFORE moving shared keys out of raw."""
    key = _light_key(rec)
    refs = shared.split(rec)
    return (key, rec.get("state"), rec.get("county"), rec.get("source"),
            rec.get("parcel_id"), refs, _ENC.encode(rec), time.time())


def _insert(conn, rec: dict, shared: _Shared) -> int:
    sigs = _row_sig_hashes(rec)
    cur = conn.execute(
        "INSERT INTO listings(dedupe_key,state,county,source,parcel_id,shared_refs,doc,updated_at)"
        " VALUES (?,?,?,?,?,?,?,?)", _row_values(rec, shared))
    lid = cur.lastrowid
    conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                     [(s, lid) for s in sigs])
    return lid


# ---------------------------------------------------------------------------------------------
# import / read
# ---------------------------------------------------------------------------------------------

class InternalValuesNotPlaced(RuntimeError):
    """A re-import from the files cannot tell which row some database-only values belong to."""


#: what tells two rows apart when their dedupe_key does not
_IDENT_FIELDS = ("source", "source_url", "listing_type", "state", "county", "parcel_id",
                 "street_address", "city", "zip_code", "case_number", "defendant", "owner_name",
                 "sale_date", "legal_description")


def _digest(value) -> bytes:
    return hashlib.blake2b(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                      default=str).encode("utf-8"), digest_size=16).digest()


def _match_marks(rec: dict) -> tuple:
    """(published content, identity fields, dedupe_key) of a full record. The first is the same
    for a database row and its unchanged exported copy."""
    from .publish_internal import mask_names, scrub_raw
    raw = rec.get("raw")
    public = scrub_raw(raw, internal=True)[0] if isinstance(raw, dict) else {}
    key = _light_key(rec)
    return (_digest(mask_names({**rec, "raw": public or {}})),
            _digest([rec.get(f) for f in _IDENT_FIELDS]),
            _digest(key) if key else None)


class _Internal:
    """The values the published files do not carry, read from the database before it is
    emptied, and matched to the rows read back from the files.

    Rows may share a dedupe_key, so a value is placed, in this order: (1) on the rows whose
    published content is identical to its row's; (2) on the one row with the same identity
    fields; (3) on the one row with the same dedupe_key. "One" means one in the database AND
    one in the files. Anything else is unplaced."""

    def __init__(self, conn):
        from .publish_internal import scrub_raw
        shared = _Shared(conn)

        def rows():
            for doc, refs in conn.execute("SELECT doc, shared_refs FROM listings ORDER BY id"):
                yield shared.inflate(json.loads(doc), refs)

        self.entries: list[tuple[tuple, dict]] = []
        for rec in rows():
            raw = rec.get("raw")
            kept = scrub_raw(raw, internal=True)[1] if isinstance(raw, dict) else {}
            if kept:
                self.entries.append((_match_marks(rec), kept))
        self.wanted = [{m[i] for m, _ in self.entries if m[i]} for i in range(3)]
        # database rows (with or without values) carrying each wanted mark
        self.db_count = [collections.Counter() for _ in range(3)]
        if self.entries:
            for rec in rows():
                for i, mark in enumerate(_match_marks(rec)):
                    if mark in self.wanted[i]:
                        self.db_count[i][mark] += 1
        self.found: list[dict] = [collections.defaultdict(list) for _ in range(3)]

    @classmethod
    def from_private_copy(cls, docs: Path):
        """For the first import of a file board into an empty database: the values
        write_artifact stripped from the files (web_artifact.private_internal_path)."""
        from .web_artifact import read_private_internal
        self = cls.__new__(cls)
        self.entries = [((bytes.fromhex(fp), bytes.fromhex(ident), None), kept)
                        for ident, fp, kept in read_private_internal(docs)]
        self.wanted = [{m[i] for m, _ in self.entries if m[i]} for i in range(3)]
        self.db_count = [collections.Counter(m[i] for m, _ in self.entries) for i in range(3)]
        self.found = [collections.defaultdict(list) for _ in range(3)]
        return self

    def see(self, marks: tuple, row_id: int) -> None:
        """Note a row just inserted from the files (marks taken before anything was restored)."""
        for i, mark in enumerate(marks):
            if mark in self.wanted[i]:
                self.found[i][mark].append(row_id)

    def place(self) -> tuple[dict, int]:
        """({new row id: (kept, ...)}, number of database rows whose values have no place)."""
        placed: dict[int, dict] = {}
        same_content: dict[bytes, list[dict]] = collections.defaultdict(list)
        for marks, kept in self.entries:
            same_content[marks[0]].append(kept)
        left = []
        for marks, kept in self.entries:
            fp = marks[0]
            group, targets = same_content[fp], self.found[0].get(fp)
            # identical published rows are interchangeable only if they all keep the same
            if (targets and len(group) == self.db_count[0][fp]
                    and all(other == kept for other in group)):
                for row_id in targets:
                    placed[row_id] = kept
            else:
                left.append((marks, kept))
        unplaced = 0
        for marks, kept in left:
            for i in (1, 2):
                mark = marks[i]
                targets = self.found[i].get(mark) if mark else None
                if (targets and len(targets) == 1 and self.db_count[i][mark] == 1
                        and targets[0] not in placed):
                    placed[targets[0]] = kept
                    break
            else:
                unplaced += 1
        return placed, unplaced


def _restore_internal(rec: dict, kept: dict) -> set[str]:
    """Put internal values back on a record read from the files, where the file's block is still
    just the published view of the kept one. Returns the keys that could not be put back (the
    file's block changed and brings no internal values of its own)."""
    from .publish_internal import scrub_raw
    raw = rec.get("raw")
    if not isinstance(raw, dict):
        raw = rec["raw"] = {}
    public = scrub_raw(kept, internal=True)[0]
    lost = set()
    for k, v in kept.items():
        if raw.get(k) == public.get(k):
            raw[k] = v
        elif raw.get(k) != v and not (k in raw and scrub_raw({k: raw[k]}, internal=True)[1]):
            lost.add(k)
    return lost


def _restore_placed(conn, internal: _Internal, shared: _Shared, *, drop_unplaced: bool) -> None:
    placed, unplaced = internal.place()
    changed_block = 0
    for row_id, kept in placed.items():
        doc, refs = conn.execute("SELECT doc, shared_refs FROM listings WHERE id=?",
                                 (row_id,)).fetchone()
        rec = shared.inflate(json.loads(doc), refs)
        changed_block += bool(_restore_internal(rec, kept))
        new_refs = shared.split(rec)
        conn.execute("UPDATE listings SET shared_refs=?, doc=? WHERE id=?",
                     (new_refs, _ENC.encode(rec), row_id))
    if not (unplaced or changed_block):
        return
    if drop_unplaced:
        log.warning("board_db.internal_values_dropped", unplaced_rows=unplaced,
                    changed_block_rows=changed_block)
        return
    raise InternalValuesNotPlaced(
        f"re-import refused, database unchanged: internal values of {unplaced:,} rows match no "
        f"single row in the files, and {changed_block:,} rows have a block the files changed. "
        f"Export the database first, or pass --drop-unplaced-internal to discard those values.")


def _replace_from_docs(conn, docs: Path, *, progress=None, overlay: dict | None = None,
                       drop_unplaced: bool = False) -> int:
    """Delete everything and load the file board in `docs`. Caller owns the transaction.

    The files do not carry the internal raw blocks (publish_internal). `overlay` is the writer's
    {row position: {raw key: value}} for them; without it they are matched back from the old
    rows (_Internal), and InternalValuesNotPlaced is raised (roll the transaction back) if any
    cannot be, unless `drop_unplaced`."""
    from . import web_artifact as wa
    t0 = time.time()
    internal, private = None, False
    if overlay is None:
        private = conn.execute("SELECT 1 FROM listings LIMIT 1").fetchone() is None
        internal = _Internal.from_private_copy(docs) if private else _Internal(conn)
        if not internal.entries:
            internal = None
    shared = _Shared(conn)
    conn.execute("DELETE FROM sigs")
    conn.execute("DELETE FROM listings")
    conn.execute("DELETE FROM shared_blobs")
    n = 0
    for rec in wa._iter_board_records(docs, files_only=True):
        if not isinstance(rec, dict):
            continue
        marks = None
        if overlay is not None:
            if n in overlay:
                raw = rec.get("raw")
                if not isinstance(raw, dict):
                    raw = rec["raw"] = {}
                raw.update(overlay[n])
        elif internal is not None:
            marks = _match_marks(rec)          # before _insert moves the shared keys out
        row_id = _insert(conn, rec, shared)
        if marks is not None:
            internal.see(marks, row_id)
        n += 1
        if progress and n % 20000 == 0:
            progress(n, time.time() - t0)
    if internal is not None:
        # unmatched private-copy entries stay in that file, so they only warn
        _restore_placed(conn, internal, shared, drop_unplaced=drop_unplaced or private)
    set_meta(conn, "docs_dir", _norm_docs(docs))
    set_meta(conn, "schema_version", SCHEMA_VERSION)
    set_meta(conn, "imported_at", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    set_meta(conn, "imported_rows", n)
    set_meta(conn, "files_sha", _manifest_sha(docs))
    _bump(conn)
    _mark_files_current(conn, _seq(conn))
    return n


def import_from_docs(docs: Path | str, path: Path | str | None = None, *, progress=None,
                     drop_unplaced_internal: bool = False) -> dict:
    """Replace the database contents with the file board in `docs` (lazy detail merged in),
    and bind the database to that docs/ directory. One transaction: readers keep seeing the
    old contents until it commits, and a failure leaves the database as it was."""
    docs = Path(docs)
    t0 = time.time()
    conn = connect(path)
    with closing(conn):
        with write_txn(conn):
            n = _replace_from_docs(conn, docs, progress=progress,
                                   drop_unplaced=drop_unplaced_internal)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    _BOUND_CACHE.clear()
    stats = {"rows": n, "seconds": round(time.time() - t0, 1),
             "db_bytes": Path(path or db_path()).stat().st_size}
    log.info("board_db.imported", **stats)
    return stats


@contextmanager
def full_rewrite(docs: Path | str):
    """For web_artifact.write_artifact() aimed at the routed docs/: hold the database write
    lock for the whole rewrite, refuse if the database changed since this process read it
    (BoardDbChangedSinceLoad, before any file is written), and afterwards replace the database
    contents with what was written. Other writers wait (BUSY_SECONDS) rather than interleave."""
    conn = connect()
    with closing(conn):
        with write_txn(conn):
            seen = _SEEN_SEQ.get(str(db_path()))
            now = _seq(conn)
            if seen is not None and seen != now:
                raise BoardDbChangedSinceLoad(
                    f"write_artifact refused: the board database changed since this process "
                    f"read it (write_seq {seen} -> {now}). Writing now would silently revert "
                    f"those writes. Re-run from a fresh load.")
            overlay: dict = {}
            with files_writer(), files_lock(docs):
                yield overlay
            _replace_from_docs(conn, Path(docs), overlay=overlay)
            _SEEN_SEQ[str(db_path())] = _seq(conn)


def count(conn=None) -> int:
    if conn is None:
        with closing(connect()) as c:
            return count(c)
    return conn.execute("SELECT count(*) FROM listings").fetchone()[0]


def iter_records(path: Path | str | None = None, *, chunk: int = 2000,
                 drop_detail: bool = False, keep_detail: Iterable[str] = (),
                 conn: sqlite3.Connection | None = None) -> Iterator[dict]:
    """Every board row in board order, as the full published dict (what _iter_board_records()
    yields for a file board). drop_detail=True strips the lazy-detail keys except keep_detail
    (what board_stream.iter_board_rows*() yield). Reads in id-ordered chunks, so memory is flat
    and a long reader never blocks writers."""
    from .web_artifact import LAZY_DETAIL_KEYS
    strip = tuple(k for k in LAZY_DETAIL_KEYS if k not in set(keep_detail)) if drop_detail else ()
    if conn is not None:  # caller's connection (e.g. inside its read snapshot)
        yield from _iter_on(conn, chunk, strip)
        return
    conn = connect(path)
    with closing(conn):
        if path is None:
            _SEEN_SEQ[str(db_path())] = _seq(conn)
        yield from _iter_on(conn, chunk, strip)


def iter_records_with_ids(*, chunk: int = 2000) -> Iterator[tuple[int, str, dict]]:
    """(row id, stored dedupe_key, full row dict) for every board row, in id order. For a
    writer that must save each row's own result by id (patch_rows_by_id needs the id and the
    key read beside it). Chunked like iter_records(): flat memory, never blocks writers."""
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        last = 0
        while True:
            rows = conn.execute("SELECT id, dedupe_key, doc, shared_refs FROM listings "
                                "WHERE id>? ORDER BY id LIMIT ?", (last, chunk)).fetchall()
            if not rows:
                return
            for lid, key, doc, refs in rows:
                yield lid, key, shared.inflate(json.loads(doc), refs)
            last = rows[-1][0]


def key_counts(keys) -> dict[str, int]:
    """How many board rows carry each of `keys` (indexed lookups; a missing key is 0)."""
    conn = connect()
    with closing(conn):
        return {k: conn.execute("SELECT count(*) FROM listings WHERE dedupe_key=?",
                                (k,)).fetchone()[0] for k in set(keys)}


def _iter_on(conn, chunk: int, strip: tuple) -> Iterator[dict]:
    shared = _Shared(conn)
    last = 0
    while True:
        rows = conn.execute("SELECT id, doc, shared_refs FROM listings WHERE id>? "
                            "ORDER BY id LIMIT ?", (last, chunk)).fetchall()
        if not rows:
            return
        for lid, doc, refs in rows:
            rec = shared.inflate(json.loads(doc), refs)
            if strip and isinstance(rec.get("raw"), dict):
                for k in strip:
                    rec["raw"].pop(k, None)
            yield rec
        last = rows[-1][0]


# ---------------------------------------------------------------------------------------------
# writes: same contracts as web_artifact.append_new_rows / patch_existing_rows
# ---------------------------------------------------------------------------------------------

def append_new_rows(new_listings: list, summary: dict, *, sig_fn=None,
                    sig_fields: tuple[str, ...] | None = None) -> dict:
    """web_artifact.append_new_rows() against the database. Same dedupe (a candidate matching
    an existing row by any _append_skip_row_sigs() signature is skipped), same return dict.

    sig_fn / sig_fields: the caller's own signature function, as on files. The stored
    signature index only holds the default signatures, so a custom sig_fn is checked by
    scanning every row (a minute or two on the full board, and no write lock held for it).

    DEAD ON ARRIVAL (DPA audit 2026-12-22, generalizing the zacchaeus_grid_corrector.py
    one-off fix to every caller of this function). A candidate that matches NO existing row
    is, by definition, a parcel this function has never closed before -- it has no board row
    to patch, so if its own auction_status already reads as terminal (models.
    TERMINAL_AUCTION_STATUSES), it was already dead the first time anything here ever saw it:
    not a new lead, a stale read of a case that is over. Counted and reported
    (`skipped_dead_on_arrival[_by_source]`), never inserted. This is the one place a general
    fix belongs: any scraper whose per-row parser now tags a terminal status instead of
    dropping the row (zacchaeus.py, buncombe_tax.py, nc_ecourts_lis_pendens.py, and any
    scraper fixed the same way later) gets this guard for free, without each one needing its
    own board-aware check -- a bare parsing function has no board state to check against
    (see zacchaeus_grid_corrector.py's own module docstring on exactly that gap)."""
    from .models import TERMINAL_AUCTION_STATUSES
    from .web_artifact import _APPEND_SIG_FIELDS, _append_skip_row_sigs, _to_dict
    for li in new_listings:
        junk_values.scrub_listing(li)      # before the dedupe signatures are computed
    if not new_listings:
        return {"existing": None, "candidates": 0, "added": 0, "already_on_board": 0,
                "added_by_source": {}, "skipped_by_source": {}, "written": False,
                "total_after": None, "skipped_dead_on_arrival": 0,
                "skipped_dead_on_arrival_by_source": {}}
    if sig_fn is not None:
        return _append_custom_sigs(new_listings, sig_fn, sig_fields or _APPEND_SIG_FIELDS)
    from .dedupe import OverlapLog, overlap_conflict
    olog = OverlapLog()
    cand = [(li, [(s, _sig_hash(s)) for s in _append_skip_row_sigs(li)]) for li in new_listings]
    added_by_source: collections.Counter = collections.Counter()
    skipped_by_source: collections.Counter = collections.Counter()
    dead_on_arrival_by_source: collections.Counter = collections.Counter()
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            existing = count(conn)
            fresh = []
            for li, sigs in cand:
                hit = False
                was_released = False
                for sig, s in sigs:
                    # only the rows a candidate actually shares a signature with are read
                    for (lid,) in conn.execute("SELECT listing_id FROM sigs WHERE sig=? LIMIT 50",
                                               (s,)).fetchall():
                        got = conn.execute("SELECT doc FROM listings WHERE id=?", (lid,)).fetchone()
                        row = json.loads(got[0]) if got else {}
                        if overlap_conflict(li, row, sig):
                            was_released = True      # two different house numbers: not this row
                            continue
                        hit = True
                        olog.matched(li, row, sig, row_id=lid)
                        break
                    if hit:
                        break
                if was_released and not hit:
                    olog.released += 1
                if hit:
                    skipped_by_source[li.source] += 1
                    continue
                if (li.auction_status or "").lower() in TERMINAL_AUCTION_STATUSES:
                    dead_on_arrival_by_source[li.source] += 1
                    continue
                added_by_source[li.source] += 1
                fresh.append(li)
            # Insert AFTER checking every candidate: like the file version, candidates are
            # checked against the existing board only, never against each other.
            for li in fresh:
                _insert(conn, _to_dict(li), shared)
            total = existing + len(fresh)
            if fresh:
                _bump(conn)
    dead_on_arrival = sum(dead_on_arrival_by_source.values())
    stats = {"existing": existing, "candidates": len(new_listings), "added": len(fresh),
             "already_on_board": len(new_listings) - len(fresh) - dead_on_arrival,
             "written": bool(fresh),
             "skipped_dead_on_arrival": dead_on_arrival,
             "skipped_dead_on_arrival_by_source": dict(dead_on_arrival_by_source),
             "added_by_source": dict(added_by_source),
             "skipped_by_source": dict(skipped_by_source), "total_after": total}
    olog.into(stats)
    if olog.cross_county:
        log.warning("board.append_cross_county_match", n=olog.cross_county,
                    by_county=stats["skipped_by_matched_county"])
    log.info("board_db.appended", existing=existing, added=len(fresh), total=total,
             skipped_dead_on_arrival=dead_on_arrival,
             skipped_by_matched_county=stats["skipped_by_matched_county"],
             attach_needed=olog.attach_total, released_by_house_number=olog.released)
    return stats


def backfill_feature_sigs(*, apply: bool = False) -> dict:
    """Add the missing source feature signatures (dedupe.source_feature_sig) to the signature
    index for rows stored before that identity existed. Only ever INSERTs index entries for
    rows of the registered sources: no listing row is changed, merged or removed. apply=False
    (the default) only counts. Returns per-source {rows, with_id, missing} and `inserted`."""
    from .dedupe import _FEATURE_ID_FIELDS, _SOURCE_PREFIX, source_feature_sig
    out: dict = {"by_source": {}, "inserted": 0, "applied": bool(apply)}
    conn = connect()
    with closing(conn):
        todo: list[tuple[int, int]] = []
        for layer in sorted(_FEATURE_ID_FIELDS):
            src = _SOURCE_PREFIX + layer
            st = {"rows": 0, "with_id": 0, "missing": 0}
            for lid, doc in conn.execute("SELECT id, doc FROM listings WHERE source=?", (src,)):
                st["rows"] += 1
                try:
                    rec = json.loads(doc)
                    fid = source_feature_sig(rec.get("source"), rec.get("raw"))
                except Exception:  # noqa: BLE001
                    fid = None
                if not fid:
                    continue
                st["with_id"] += 1
                h = _sig_hash(fid)
                if not conn.execute("SELECT 1 FROM sigs WHERE sig=? AND listing_id=?",
                                    (h, lid)).fetchone():
                    st["missing"] += 1
                    todo.append((h, lid))
            out["by_source"][src] = st
        if apply and todo:
            with write_txn(conn):
                conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)", todo)
            out["inserted"] = len(todo)
    return out


def _append_custom_sigs(new_listings: list, sig_fn, sig_fields: tuple[str, ...]) -> dict:
    """append_new_rows() with a caller-supplied signature function: same matching as the file
    version (each existing row as a thin Listing built from sig_fields, signed by sig_fn)."""
    from .models import Listing
    from .web_artifact import _to_dict
    cand_sigs: dict = collections.defaultdict(list)
    for i, li in enumerate(new_listings):
        for sig in sig_fn(li):
            cand_sigs[sig].append(i)
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            existing = count(conn)
            hit: set[int] = set()
            for rec in _iter_on(conn, 2000, ()):
                light = Listing.model_construct(**{k: rec.get(k) for k in sig_fields})
                for sig in sig_fn(light):
                    hit.update(cand_sigs.get(sig, ()))
            added_by_source: collections.Counter = collections.Counter()
            skipped_by_source: collections.Counter = collections.Counter()
            fresh = []
            for i, li in enumerate(new_listings):
                (skipped_by_source if i in hit else added_by_source)[li.source] += 1
                if i not in hit:
                    fresh.append(li)
            for li in fresh:
                _insert(conn, _to_dict(li), shared)
            total = existing + len(fresh)
            if fresh:
                _bump(conn)
    log.info("board_db.appended", existing=existing, added=len(fresh), total=total,
             custom_sigs=True)
    return {"existing": existing, "candidates": len(new_listings), "added": len(fresh),
            "already_on_board": len(new_listings) - len(fresh), "written": bool(fresh),
            "added_by_source": dict(added_by_source),
            "skipped_by_source": dict(skipped_by_source), "total_after": total}


def patch_existing_rows(patches: dict[str, dict], summary: dict, *,
                        allow_wide_keys: frozenset | set = frozenset()) -> dict:
    """web_artifact.patch_existing_rows() against the database. `patches` maps a row's
    dedupe_key() to its field updates; `raw` is merged (dict.update), other fields are set.
    A weak-identity key (url:, county-wide addr:, digits-only case:) matching more than one
    row is refused (unsafe_identity_skipped), exactly as on files. A patch that changes identity fields re-keys the row and its signatures."""
    empty = {"existing": None, "patches": 0, "matched": 0, "applied": 0, "not_found": 0,
             "duplicate_key_matches": 0, "written": False, "total_after": None,
             "unsafe_identity_skipped": []}
    if not patches:
        return empty
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            from .web_artifact import PATCH_MAX_ROWS_PER_KEY, _is_weak_identity_key

            def _rows(k):
                return conn.execute("SELECT count(*) FROM listings WHERE dedupe_key=?",
                                    (k,)).fetchone()[0]
            # a weak key naming 2+ rows, or a key of ANY form naming more rows than the cap
            # (a placeholder case number with letters), is refused: same rule as the files
            unsafe = sorted(
                k for k in patches
                if (_is_weak_identity_key(k) and _rows(k) > 1)
                or (k not in allow_wide_keys and _rows(k) > PATCH_MAX_ROWS_PER_KEY))
            pending = {k: v for k, v in patches.items() if k not in unsafe}
            if not pending:
                return {**empty, "unsafe_identity_skipped": unsafe}
            existing = count(conn)
            matched, dups, applied = set(), set(), 0
            for key, update in pending.items():
                rows = conn.execute("SELECT id, doc, shared_refs FROM listings "
                                    "WHERE dedupe_key=? ORDER BY id", (key,)).fetchall()
                if not rows:
                    continue
                matched.add(key)
                if len(rows) > 1:
                    dups.add(key)
                for lid, doc, refs in rows:
                    rec = shared.inflate(json.loads(doc), refs)
                    update = junk_values.filter_patch(pending[key], rec)
                    raw_update = update.get("raw")
                    if isinstance(raw_update, dict):
                        raw = rec.get("raw")
                        if not isinstance(raw, dict):
                            raw = {}
                            rec["raw"] = raw
                        raw.update(raw_update)
                    for field, value in update.items():
                        if field != "raw":
                            rec[field] = value
                    rec = json.loads(_ENC.encode(rec))  # same JSON round-trip as the files
                    sigs = _row_sig_hashes(rec)
                    vals = _row_values(rec, shared)
                    conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?,"
                                 " parcel_id=?, shared_refs=?, doc=?, updated_at=? WHERE id=?",
                                 (*vals, lid))
                    conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
                    conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                     [(s, lid) for s in sigs])
                    applied += 1
            if applied:
                _bump(conn)
    stats = {"existing": existing, "patches": len(pending), "matched": len(matched),
             "applied": applied, "not_found": len(pending) - len(matched),
             "duplicate_key_matches": len(dups), "written": applied > 0,
             "total_after": existing, "unsafe_identity_skipped": unsafe}
    log.info("board_db.patched", existing=existing, applied=applied,
             not_found=stats["not_found"])
    return stats


# Identity fields feeding Listing.dedupe_key() (models.py): a by-id patch refuses to change
# any of these (see patch_rows_by_id's docstring for why).
IDENTITY_FIELDS = frozenset({
    "state", "county", "parcel_id", "street_address", "zip_code", "case_number", "source_url",
})

# Sentinel: in a patch_rows_by_id() "raw" update, a value equal to this means "remove this
# key from raw" rather than "set it to this value" -- raw has no JSON null-means-delete
# convention (a patch's raw update is dict.update()'d, not replaced), so the one way to
# express "clear a key" needs its own marker. Identity (`is`), not equality: never equal to
# any real patch value.
DELETE_RAW_FIELD = object()


def patch_rows_by_id(patches: dict[int, dict], summary: dict) -> dict:
    """patch_existing_rows(), keyed by database row id instead of dedupe_key.

    WHY. patch_existing_rows() refuses a weak-identity key (url:, county-wide addr:, digits-
    only case:) that matches more than one row (unsafe_identity_skipped) -- correct, since it
    cannot tell which of several same-keyed rows the caller meant. About 3% of
    scripts/score_board_streaming.py's rows share a key with rows on OTHER parcels for exactly
    that reason (see docs/ or the shared notes file followup_write_by_row_id_2026-12-22.md),
    and are left unscored every pass. A caller that already has one specific row in hand --
    it read this row's own id directly off the board, not just its key -- can name that row
    precisely by id, where patch_existing_rows() cannot.

    `patches` maps a row's database id to its field updates, same shape as
    patch_existing_rows()'s per-key update dict (raw merged via dict.update, a raw value of
    DELETE_RAW_FIELD removes that raw key instead, other fields set directly), PLUS one
    required key: "_expect_key", the dedupe_key the caller read alongside this row. Ids are
    board order and survive ordinary patches, but a full rewrite or re-import renumbers them;
    comparing the row's CURRENT dedupe_key against what the caller expected catches a stale id
    before anything is written (counted in `stale`, never applied).

    Unlike patch_existing_rows(), identity fields (IDENTITY_FIELDS -- the fields feeding
    Listing.dedupe_key()) are refused outright, not re-keyed: the caller found this id BY its
    current key, specifically because that key is unsafe to patch by; changing the key out
    from under a by-id caller would make every later _expect_key check for that id meaningless
    (ValueError before any row is touched, exactly like the unknown-field guard below).

    No file-board equivalent -- ids are a database-only concept -- so this refuses
    (IdsNotRouted) when docs/ is not database-routed, rather than silently diverging. The
    caller is responsible for the same board_lock() a patch_existing_rows() call takes (a
    cheap SHARED hold when routed, since this is already one short SQLite transaction,
    serialised by the database itself -- see board_lock()'s own docstring); this function does
    not take or require it itself, same as patch_existing_rows()'s database route.

    Returns {patches, applied, stale, not_found, written}. `stale` is the _expect_key
    mismatches; `not_found` is an id with no row at all (already deleted, or never existed).
    """
    empty = {"patches": 0, "applied": 0, "stale": 0, "not_found": 0, "written": False}
    if not patches:
        return empty

    from .models import Listing  # lazy: avoid a hard import-time cycle, same as patch_existing_rows

    _unknown_fields = {k for upd in patches.values() if isinstance(upd, dict)
                        for k in upd if k not in ("raw", "_expect_key")
                        and k not in Listing.model_fields}
    if _unknown_fields:
        raise ValueError(
            f"patch_rows_by_id: unknown top-level field(s) {sorted(_unknown_fields)} -- "
            f"not a Listing field and not \"raw\" or \"_expect_key\". If you meant to update "
            f"`raw`, wrap it: {{\"raw\": {{...}}}} instead of putting the key directly in the "
            f"patch.")
    _identity_fields = {k for upd in patches.values() if isinstance(upd, dict)
                         for k in upd if k in IDENTITY_FIELDS}
    if _identity_fields:
        raise ValueError(
            f"patch_rows_by_id: refuses to change identity field(s) {sorted(_identity_fields)} "
            f"-- a by-id patch never re-keys a row (see this function's docstring). Use "
            f"patch_existing_rows() if the row's identity itself needs to change.")

    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            applied = stale = not_found = 0
            for lid, update in patches.items():
                expect_key = update.get("_expect_key")
                row = conn.execute(
                    "SELECT dedupe_key, doc, shared_refs FROM listings WHERE id=?",
                    (lid,)).fetchone()
                if row is None:
                    not_found += 1
                    continue
                cur_key, doc, refs = row
                if cur_key != expect_key:
                    stale += 1
                    continue
                rec = shared.inflate(json.loads(doc), refs)
                update = junk_values.filter_patch(update, rec)
                raw_update = update.get("raw")
                if isinstance(raw_update, dict):
                    raw = rec.get("raw")
                    if not isinstance(raw, dict):
                        raw = {}
                        rec["raw"] = raw
                    for field, value in raw_update.items():
                        if value is DELETE_RAW_FIELD:
                            raw.pop(field, None)
                        else:
                            raw[field] = value
                for field, value in update.items():
                    if field not in ("raw", "_expect_key"):
                        rec[field] = value
                rec = json.loads(_ENC.encode(rec))  # same JSON round-trip as the files
                sigs = _row_sig_hashes(rec)
                vals = _row_values(rec, shared)
                conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?,"
                             " parcel_id=?, shared_refs=?, doc=?, updated_at=? WHERE id=?",
                             (*vals, lid))
                conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
                conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                 [(s, lid) for s in sigs])
                applied += 1
            if applied:
                _bump(conn)
    stats = {"patches": len(patches), "applied": applied, "stale": stale,
             "not_found": not_found, "written": applied > 0}
    log.info("board_db.patched_by_id", **stats)
    return stats


def connect_ro(path: Path | str | None = None) -> sqlite3.Connection:
    """A connection that cannot write (no schema script, no journal change): for dry runs."""
    p = Path(path) if path is not None else db_path()
    if p is None:
        raise RuntimeError(f"{ENV} is not set")
    return sqlite3.connect(f"{p.resolve().as_uri()}?mode=ro", uri=True, timeout=BUSY_SECONDS,
                           isolation_level=None)


def rows_for_key(conn, key: str, shared: _Shared, *, max_rows: int) -> list | None:
    """[(id, record)] stored under `key`; None when more than `max_rows` share it."""
    found = conn.execute("SELECT id, doc, shared_refs FROM listings WHERE dedupe_key=? "
                         "ORDER BY id LIMIT ?", (key, max_rows + 1)).fetchall()
    if len(found) > max_rows:
        return None
    return [(lid, shared.inflate(json.loads(doc), refs)) for lid, doc, refs in found]


def transform_rows(plan, *, before_commit=None) -> int:
    """Read, decide and write rows inside ONE write transaction, so no other writer can change
    a row between the read and the write. `plan(conn, shared)` returns {row id: new record};
    `before_commit(records)` runs before anything is written (an undo file). A change to any
    IDENTITY_FIELDS is refused: nothing here re-keys a row. Returns the rows written."""
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            changes = plan(conn, shared)
            if not changes:
                return 0
            for lid, rec in changes.items():
                doc, refs = conn.execute("SELECT doc, shared_refs FROM listings WHERE id=?",
                                         (lid,)).fetchone()
                old = shared.inflate(json.loads(doc), refs)
                moved = [f for f in IDENTITY_FIELDS if old.get(f) != rec.get(f)]
                if moved:
                    raise ValueError(f"transform_rows: row {lid} changes identity {sorted(moved)}")
            if before_commit is not None:
                before_commit(changes)
            for lid, rec in changes.items():
                rec = json.loads(_ENC.encode(rec))
                sigs = _row_sig_hashes(rec)
                vals = _row_values(rec, shared)
                conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?,"
                             " parcel_id=?, shared_refs=?, doc=?, updated_at=? WHERE id=?",
                             (*vals, lid))
                conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
                conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                 [(s, lid) for s in sigs])
            _bump(conn)
    return len(changes)


def rekey_rows_by_id(changes: dict[int, dict], summary: dict, *,
                     allow_same_key: bool = False) -> dict:
    """Change a row's IDENTITY fields (IDENTITY_FIELDS) by database row id, re-keying it.

    The one job neither patcher does. patch_existing_rows() can re-key, but only by key, so it
    cannot reach one row of several that share a key (and now refuses a shared weak or wide
    key outright). patch_rows_by_id() reaches one row, but refuses identity fields. A row
    that sits on a shared key BECAUSE its identity field is wrong (a placeholder case number
    on 2,000 rows, a roll's page address as every record's link) needs both at once.

    `changes` maps a row id to {"_expect_key": <its current dedupe_key>, <identity field>:
    <new value>, ..., optional "raw": {...}}. At least one identity field is required, and
    only identity fields and "raw" are accepted (use patch_rows_by_id for anything else).

    Nothing is ever merged or deleted. A change is REFUSED, and counted, when:
      stale       the row's current key is not _expect_key (the id was renumbered)
      not_found   no row has that id
      unchanged   the new fields give the same key the row already has (unless
                  allow_same_key=True: then the field change IS written and the row is
                  counted in applied_same_key. For giving every record of a shared page
                  its own link id, where most rows key on a parcel or address and only
                  their source_url changes.)
      collisions  the new key already belongs to ANOTHER row, or to an earlier change in this
                  call. Moving a row onto an occupied key would create exactly the shared key
                  this function exists to remove; whether those rows are one property is a
                  merge decision, not a re-key.
    Returns {changes, applied, stale, not_found, unchanged, collisions, collision_ids,
    written}. The caller holds board_lock() as for patch_rows_by_id(). Database only.
    """
    empty = {"changes": 0, "applied": 0, "applied_same_key": 0, "stale": 0, "not_found": 0,
             "unchanged": 0, "collisions": 0, "collision_ids": [], "written": False}
    if not changes:
        return empty
    for lid, upd in changes.items():
        fields = set(upd) - {"raw", "_expect_key"}
        if not fields or not fields <= IDENTITY_FIELDS:
            raise ValueError(
                f"rekey_rows_by_id: row {lid} must change at least one identity field and "
                f"nothing else but raw (got {sorted(fields)}); identity fields are "
                f"{sorted(IDENTITY_FIELDS)}")
        if not upd.get("_expect_key"):
            raise ValueError(f"rekey_rows_by_id: row {lid} has no _expect_key")
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        with write_txn(conn):
            applied = same_key = stale = not_found = unchanged = 0
            collision_ids: list[int] = []
            for lid, update in changes.items():
                row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings "
                                   "WHERE id=?", (lid,)).fetchone()
                if row is None:
                    not_found += 1
                    continue
                cur_key, doc, refs = row
                if cur_key != update["_expect_key"]:
                    stale += 1
                    continue
                rec = shared.inflate(json.loads(doc), refs)
                raw_update = update.get("raw")
                if isinstance(raw_update, dict):
                    raw = rec.get("raw")
                    if not isinstance(raw, dict):
                        raw = {}
                        rec["raw"] = raw
                    for field, value in raw_update.items():
                        if value is DELETE_RAW_FIELD:
                            raw.pop(field, None)
                        else:
                            raw[field] = value
                for field, value in update.items():
                    if field not in ("raw", "_expect_key"):
                        rec[field] = value
                rec = json.loads(_ENC.encode(rec))  # same JSON round-trip as the files
                sigs = _row_sig_hashes(rec)
                vals = _row_values(rec, shared)
                new_key = vals[0]
                if new_key == cur_key and not (
                        allow_same_key and json.dumps(rec, sort_keys=True, default=str)
                        != json.dumps(json.loads(_ENC.encode(shared.inflate(
                            json.loads(doc), refs))), sort_keys=True, default=str)):
                    unchanged += 1
                    continue
                # rows re-keyed earlier in this call are already updated, so this one check
                # covers both an occupied key and two changes landing on one key
                if new_key != cur_key and conn.execute(
                        "SELECT 1 FROM listings WHERE dedupe_key=? AND id<>? LIMIT 1",
                        (new_key, lid)).fetchone():
                    collision_ids.append(lid)
                    continue
                same_key += new_key == cur_key
                conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?,"
                             " parcel_id=?, shared_refs=?, doc=?, updated_at=? WHERE id=?",
                             (*vals, lid))
                conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
                conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                 [(s, lid) for s in sigs])
                applied += 1
            if applied:
                _bump(conn)
    stats = {"changes": len(changes), "applied": applied, "applied_same_key": same_key,
             "stale": stale, "not_found": not_found, "unchanged": unchanged,
             "collisions": len(collision_ids), "collision_ids": collision_ids,
             "written": applied > 0}
    log.info("board_db.rekeyed_by_id", **{k: v for k, v in stats.items() if k != "collision_ids"})
    return stats


def refresh_key_by_id(expect: dict[int, str], summary: dict, *, dry_run: bool = False) -> dict:
    """Recompute the STORED dedupe_key (and signatures) of the named rows from their own
    fields, changing no field. For after a change to how Listing.dedupe_key() computes a key:
    until a row's stored key is refreshed, a writer that computes the key from the row and
    patches by key gets not_found for it (2026-12-23: 12,212 rows, SC SoS backfill jammed).

    `expect` maps a row id to the dedupe_key the caller read for it (its current stored key).
    Per row, exactly one outcome, and nothing is ever merged or deleted:
      refreshed    the stored key now equals the computed key
      unchanged    it already did
      stale        the stored key is not the expected one (id renumbered, or already done)
      not_found    no row has that id
      shared_url   the computed key is a weak key (url:, road-name addr:, digits-only case:)
                   that another row already holds: the known shared-page case. Left on its
                   OLD key, so no new shared key is created; fix the source's record ids
                   (models.record_url) and use rekey_rows_by_id instead.
      collisions   the computed key is a strong key another row already holds. Left on its
                   old key; whether the two are one property is a merge decision.
    Returns the counts plus `shared_url_ids`, `collision_ids` and `new_keys` ({id: key} for
    the refreshed rows, which is also what an undo needs alongside `expect`). With
    dry_run=True nothing is written and the same counts are returned. Database only; the
    caller holds board_lock() as for patch_rows_by_id().
    """
    from .models import Listing
    from .web_artifact import _is_weak_identity_key
    out = {"rows": len(expect), "refreshed": 0, "unchanged": 0, "stale": 0, "not_found": 0,
           "shared_url": 0, "collisions": 0, "shared_url_ids": [], "collision_ids": [],
           "new_keys": {}, "written": False, "dry_run": dry_run}
    if not expect:
        return out
    conn = connect()
    with closing(conn):
        shared = _Shared(conn)
        taken: set[str] = set()      # keys given out earlier in this call (matters in a dry run)
        freed: set[str] = set()      # old keys this call moved a row off

        def _held(key: str, lid: int) -> bool:
            if key in taken:
                return True
            n = conn.execute("SELECT count(*) FROM listings WHERE dedupe_key=? AND id<>?",
                             (key, lid)).fetchone()[0]
            return n > 0

        def _work():
            for lid, expect_key in expect.items():
                row = conn.execute("SELECT dedupe_key, doc, shared_refs FROM listings "
                                   "WHERE id=?", (lid,)).fetchone()
                if row is None:
                    out["not_found"] += 1
                    continue
                cur_key, doc, refs = row
                if cur_key != expect_key:
                    out["stale"] += 1
                    continue
                rec = json.loads(_ENC.encode(shared.inflate(json.loads(doc), refs)))
                new_key = Listing.model_construct(
                    **{f: rec.get(f) for f in IDENTITY_FIELDS}).dedupe_key()
                if new_key == cur_key:
                    out["unchanged"] += 1
                    continue
                if _held(new_key, lid):
                    which = "shared_url" if _is_weak_identity_key(new_key) else "collisions"
                    out[which] += 1
                    out["shared_url_ids" if which == "shared_url" else "collision_ids"].append(lid)
                    continue
                taken.add(new_key)
                freed.add(cur_key)
                out["refreshed"] += 1
                out["new_keys"][lid] = new_key
                if dry_run:
                    continue
                sigs = _row_sig_hashes(rec)
                vals = _row_values(rec, shared)
                conn.execute("UPDATE listings SET dedupe_key=?, state=?, county=?, source=?,"
                             " parcel_id=?, shared_refs=?, doc=?, updated_at=? WHERE id=?",
                             (*vals, lid))
                conn.execute("DELETE FROM sigs WHERE listing_id=?", (lid,))
                conn.executemany("INSERT OR IGNORE INTO sigs(sig,listing_id) VALUES (?,?)",
                                 [(s, lid) for s in sigs])
            if not dry_run and out["refreshed"]:
                _bump(conn)

        if dry_run:
            _work()
        else:
            with write_txn(conn):
                _work()
    out["written"] = (not dry_run) and out["refreshed"] > 0
    log.info("board_db.keys_refreshed", **{k: v for k, v in out.items()
                                           if not isinstance(v, (list, dict))})
    return out


# ---------------------------------------------------------------------------------------------
# publish: database -> docs/ files the dashboard reads
# ---------------------------------------------------------------------------------------------

def _parcel_groups(conn: sqlite3.Connection) -> frozenset:
    """parcel_view.groupable_keys over the database, reading documents only for rows whose
    parcel id column repeats (the lead view's one-row-per-parcel keys)."""
    from . import parcel_view
    from .models import _normalize_parcel

    def loose(state, county, pid):
        return (str(state or "").upper(), str(county or "").strip().lower(),
                _normalize_parcel(str(pid or "").strip()))

    seen: dict = {}
    for lid, state, county, pid in conn.execute(
            "SELECT id, state, county, parcel_id FROM listings"):
        k = loose(state, county, pid)
        if k[2]:
            seen.setdefault(k, []).append(lid)
    ids = sorted(i for v in seen.values() if len(v) > 1 for i in v)
    del seen

    def pairs():
        for at in range(0, len(ids), 900):
            chunk = ids[at:at + 900]
            for state, county, pid, doc in conn.execute(
                    "SELECT state, county, parcel_id, doc FROM listings WHERE id IN "
                    f"({','.join('?' * len(chunk))})", chunk):
                rec = json.loads(doc)
                street = rec.get("street_address")
                yield parcel_view.key_for(state, county, pid, street, rec.get("raw")), street

    return parcel_view.groupable_keys(pairs())


def export_to_docs(docs: Path | str, summary: dict | None = None, *,
                   force: bool = False) -> dict:
    """Rewrite the published board files in `docs` from the database, in one streamed pass
    (web_artifact.write_board_stream). Needs the board lock, like any file-board write.

    Refuses (BoardFilesChangedOutsideDb) when the files changed since the database last
    imported or exported them: some job wrote docs/ without BOARD_DB, and exporting would erase
    that write. force=True overwrites anyway."""
    from . import web_artifact as wa
    docs = Path(docs)
    conn = connect()
    with closing(conn):
        expected = get_meta(conn, "files_sha")
        current = _manifest_sha(docs)
        if expected and current and current != expected and not force:
            raise BoardFilesChangedOutsideDb(
                f"{docs} was rewritten outside the board database since its last import or "
                f"export (manifest written_at "
                f"{_manifest_written_at(docs)}). Some job wrote the files with {ENV} unset; "
                f"exporting now would erase that write. Find that job and give it {ENV}. Then "
                f"either re-import if the files are right and the database has nothing newer "
                f"(scripts/board_db.py setup --force), or export with --force to discard it.")
        conn.execute("BEGIN")  # one read snapshot (WAL): writers carry on, export stays consistent
        try:
            snap_seq = _seq(conn)  # first read: the snapshot the export streams from
            n = count(conn)
            groups = _parcel_groups(conn)
            with files_writer(), files_lock(docs):
                stats = wa.write_board_stream(docs, iter_records(conn=conn),
                                              summary or {"notes": "board_db export"},
                                              count=n, event="board_db.exported",
                                              parcel_groups=groups)
        finally:
            conn.execute("COMMIT")
        with write_txn(conn):
            set_meta(conn, "files_sha", _manifest_sha(docs))
            _mark_files_current(conn, snap_seq)
    return stats


def _manifest_written_at(docs: Path) -> str | None:
    try:
        return json.loads((docs / "board.manifest.json").read_text()).get("written_at")
    except (OSError, ValueError, AttributeError):
        return None
