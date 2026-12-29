#!/usr/bin/env python3
"""Fleet scorecard: what did each running job actually produce in the last N hours?

    python3 scripts/fleet_scorecard.py [--hours 24] [--json]

Looks at this machine and every VM listed in ~/.config/pull_hosts.env:

    VM1=user@host
    VM2=user@host
    SSH_KEY=/path/to/key      # optional

Read-only everywhere. Remote machines run this same file over ssh on stdin
(nothing is copied or written there). The board is only queried by key or id
range in SQLite read-only mode, never loaded. No county or court site is
contacted. Row keys are compared in memory and never printed.
"""
import argparse
import calendar
import glob
import gzip
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HOSTS_FILE = "~/.config/pull_hosts.env"
REPO_DIRS = ("~/foreclosure-scraper-db", "~/foreclosure-scraper", "~/gapfill")
TAIL_BYTES = 16 * 1024 * 1024
SIGNALS_KEY_LIMIT = 60000
APPEND_ID_SPAN = 30000
STALE_LINES = 200     # busy output this long after the last stamp = unstamped
UNSTAMPED_TAIL = 3000
BEGIN, END = "@@SCORECARD-BEGIN@@", "@@SCORECARD-END@@"

# --------------------------------------------------------------------------
# log parsing (pure)

_STAMP = re.compile(r"^(?:=== |\[)?(\d{4}-\d\d-\d\d)[ T](\d\d:\d\d:\d\d)(Z)?")
_STAMP_JSON = re.compile(r'^\{"ts": ?"(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)Z')
_STAMP_DATE_CMD = re.compile(r"^(?:\w{3} )(\w{3}) +(\d+) (\d\d:\d\d:\d\d) [A-Z]{3,4} (\d{4})")
_THIS_RUN = re.compile(r"this run (\{[^{}]*\})")
_APPLIED = re.compile(r"board_db\.(?:patched|patched_by_id)\b.*?\bapplied=(\d+)")
_ADDED = re.compile(r"board_db\.appended\b.*?\badded=(\d+)")
_STAGED = re.compile(r"patches staged[^:]*: ([\d,]+)(?:.*?collisions: ([\d,]+))?")
_ROWS_SAVED = re.compile(r"'rows saved': (\d+)|total_new_or_changed=(\d+)")
_ITEM = re.compile(r"^\s+\w+\s+(?:confirmed|refuted|stale|unconfirmed)\s+(\S+:\S+)")
_PASS = re.compile(
    r"this run \{|=== RESULTS|enrich stats:|patches staged|^result: \{|done: store_size|"
    r"^rows changed|=== totals ===|no changes to write|nothing to patch")
_PROGRESS = re.compile(r"^\d\d:\d\d (\d+)/(\d+) rows, (\d+) filled")
_DROPPED = re.compile(r"collisions dropped: (\d+)")
_REFUSAL = re.compile(
    r"source_refusing|HTTP 40[13]\b|HTTP 429|\bBLOCKED\b|obituary_reader\.walled|"
    r"not_solved|refusing this machine")
_ERROR = re.compile(r"^Traceback|Traceback \(most recent|\[error *\]|^\S*Error: |\bKilled\b")
_REST = re.compile(r"^(?:\S+ )?resting\b|present, not running|sleeping \d+s|skipping$")
_ANSWER_KEYS = ("confirmed", "refuted", "stale", "unconfirmed")


def parse_stamp(line):
    """Epoch seconds for a line that starts with a timestamp, else None.
    'Z' and JSON stamps are UTC; bare stamps are this machine's local time."""
    m = _STAMP_JSON.match(line)
    utc = bool(m)
    if not m:
        m = _STAMP.match(line)
        utc = bool(m and m.group(3))
    try:
        if m:
            t = time.strptime(m.group(1) + " " + m.group(2), "%Y-%m-%d %H:%M:%S")
            return calendar.timegm(t) if utc else time.mktime(t)
        m = _STAMP_DATE_CMD.match(line)
        if m:
            t = time.strptime(" ".join(m.groups()), "%b %d %H:%M:%S %Y")
            return time.mktime(t)
    except ValueError:
        return None
    return None


def window_lines(lines, cutoff, now):
    """Lines inside the window. A line without a stamp takes the last one seen.
    Returns (lines, stamped): a log with no stamps at all is returned whole with
    stamped=False so the caller can say its window is unknown."""
    out, current, stamped, unstamped_busy = [], None, False, 0
    for line in lines:
        ts = parse_stamp(line)
        if ts is not None and ts <= now + 300:
            current, stamped, unstamped_busy = ts, True, 0
        elif not _REST.search(line.strip()):
            unstamped_busy += 1
        if current is not None and current >= cutoff:
            out.append(line)
    if not stamped:
        return list(lines)[-UNSTAMPED_TAIL:], False
    if current < cutoff and unstamped_busy > STALE_LINES:
        # an old stamp, then a lot of output without any: the window is unknown
        return list(lines)[-UNSTAMPED_TAIL:], False
    return out, True


def _num(text):
    return int(str(text).replace(",", ""))


def _signature(line):
    """A pass summary with clocks and durations removed."""
    line = re.sub(r"^(?:=== )?\d{4}-\d\d-\d\d[ T][\d:]{8}Z?", "", line)
    line = re.sub(r"\bin \d+s\b|duration\S*=\S+|\b\d+s\b", "", line)
    return line.split(" -> /")[0].strip()


def parse_log(lines):
    s = dict(passes=0, answers=0, checked=0, saved=0, staged=0, collisions=0,
             errors=0, refusals=0, item_lines=0, item_keys=0, same_tail=0,
             resting_now=False, progress="")
    keys, sigs = set(), []
    for raw in lines:
        line = raw.rstrip("\n")
        if _PASS.search(line):
            s["passes"] += 1
        m = _THIS_RUN.search(line)
        if m:
            counts = dict((k, int(v)) for k, v in re.findall(r"'(\w+)': (\d+)", m.group(1)))
            s["answers"] += sum(counts.get(k, 0) for k in _ANSWER_KEYS)
            s["checked"] += counts.get("checked", 0)
            sigs.append(_signature(line))
        elif line.startswith(("=== RESULTS ===", "enrich stats:", "result: {", "patches staged")):
            sigs.append(_signature(line))
        if "=== RESULTS === {" in line:
            m = re.search(r"'searched': (\d+)", line)
            e = re.search(r"'errors': (\d+)", line)
            s["answers"] += int(m.group(1)) if m else 0
            s["errors"] += int(e.group(1)) if e else 0
        for rx in (_APPLIED, _ADDED):
            m = rx.search(line)
            if m:
                s["saved"] += int(m.group(1))
        m = _ROWS_SAVED.search(line)
        if m:
            s["saved"] += int(m.group(1) or m.group(2))
        m = _STAGED.search(line)
        if m:
            s["staged"] += _num(m.group(1))
            s["collisions"] += _num(m.group(2) or 0)
        m = _DROPPED.search(line)
        if m:
            s["collisions"] += int(m.group(1))
        m = _PROGRESS.match(line)
        if m:
            s["progress"] = "%s of %s looked up, %s filled (in a results file, not the board)" % m.groups()
            s["answers"] = int(m.group(1))
        m = _ITEM.match(line)
        if m:
            s["item_lines"] += 1
            keys.add(m.group(1))
        if _ERROR.search(line):
            s["errors"] += 1
        if _REFUSAL.search(line):
            s["refusals"] += 1
    s["item_keys"] = len(keys)
    if not s["answers"]:
        s["answers"] = len(keys)
    for sig in reversed(sigs):
        if sig != sigs[-1]:
            break
        s["same_tail"] += 1
    tail = [x for x in lines[-5:] if x.strip()]
    s["resting_now"] = bool(tail) and bool(_REST.search(tail[-1].strip()))
    return s


def job_name(path):
    stem = re.sub(r"\.(log|out)$", "", os.path.basename(path))
    stem = re.sub(r"[_-]?20\d{6}(T?\d{6})?Z?", "", stem)
    stem = re.sub(r"_(continuous|loop|last|run|relaunch|supervisor|cron|launchd|out)\b", "", stem)
    stem = re.sub(r"_(continuous|loop|last|run|relaunch)$", "", stem)
    stem = re.sub(r"^(manual|vm\d)_|^backfill_", "", stem)
    stem = re.sub(r"^backfill_", "", stem)
    if os.path.basename(path) == "run.log":
        stem = os.path.basename(os.path.dirname(path)) + "_run"
    return stem


def _tokens(text):
    return text.replace("mecklenburg", "meck").replace("code_enforcement", "codeenf")


def process_matches(job, logs, cmdline):
    """Is this command line the job that writes these logs?"""
    cmd = _tokens(cmdline)
    if job.startswith("fill_") and "fill.py work " + job[5:] in cmdline:
        return True
    if any(os.path.basename(p) in cmdline for p in logs):
        return True
    name = _tokens(job)
    return len(name) >= 5 and name in cmd


# --------------------------------------------------------------------------
# flags (pure)

def job_flags(job, hours):
    """Plain-word flags for one job record."""
    f = []
    out = job["saved"] + job["answers"]
    if job["passes"] >= 3 and out == 0:
        f.append("NEAR-ZERO YIELD: %d passes, nothing answered or saved" % job["passes"])
    elif job["passes"] >= 3 and job["saved"] == 0 and (job["staged"] or job["collisions"]):
        f.append("SAVES NOTHING: %d staged, %d dropped as collisions, 0 applied"
                 % (job["staged"], job["collisions"]))
    elif job["checked"] >= 100 and job["answers"] < 0.05 * job["checked"]:
        f.append("NEAR-ZERO YIELD: %d answers from %d checked" % (job["answers"], job["checked"]))
    if job["collisions"] > 1000 and job["collisions"] > 5 * max(job["saved"], 1):
        f.append("DISCARDING: %d patches dropped as key collisions" % job["collisions"])
    if job["same_tail"] >= 5:
        f.append("REPEATING: last %d pass summaries identical" % job["same_tail"])
    if job["item_lines"] >= 100 and job["item_keys"] < 0.25 * job["item_lines"]:
        f.append("REPEATING: %d result lines cover only %d rows" % (job["item_lines"], job["item_keys"]))
    if job["errors"] >= 10 and job["errors"] > 0.1 * max(out, 1):
        f.append("ERRORS: %d" % job["errors"])
    if job["refusals"] >= 20 and job["refusals"] > out:
        f.append("REFUSED: %d refusal lines, more than answers+saves" % job["refusals"])
    silent = job.get("silent_h")
    if (not job.get("live") and not job["resting_now"] and silent is not None
            and silent >= min(6, hours) and job["passes"] > 0 and not job.get("finished")):
        f.append("NO PROCESS: log silent %.0fh" % silent)
    return f


def host_flags(host):
    f = []
    if host.get("disk_pct", 0) >= 90 or host.get("disk_free_gb", 999) < 5:
        f.append("LOW DISK: %s%% used, %.1f GB free" % (host.get("disk_pct"), host.get("disk_free_gb", 0)))
    if host.get("mem_free_gb") is not None and host["mem_free_gb"] < 2:
        f.append("LOW MEMORY: %.1f GB available" % host["mem_free_gb"])
    if host.get("mem_free_pct") is not None and host["mem_free_pct"] < 10:
        f.append("LOW MEMORY: %d%% free" % host["mem_free_pct"])
    if host.get("oom_kills"):
        f.append("OOM KILLS: %d in window" % host["oom_kills"])
    if host.get("export_pending", 0) >= 40 or host.get("export_oldest_h", 0) >= 12:
        f.append("NOT REACHING MAC: %d export files waiting, oldest %.0fh"
                 % (host["export_pending"], host.get("export_oldest_h", 0)))
    if not host.get("jobs_live"):
        f.append("IDLE: no job process running")
    return f


# --------------------------------------------------------------------------
# collection (runs on each machine; stdlib only, read-only)

def _run(cmd, timeout=60):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=timeout)
        return p.returncode, p.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def _tail(path):
    with open(path, "rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        data = fh.read()
    lines = data.decode("utf-8", "replace").splitlines()
    return (lines[1:], True) if size > TAIL_BYTES else (lines, False)


def _processes():
    _, out = _run(["ps", "-eo", "pid=,args="])
    procs = []
    for line in out.splitlines():
        pid, _, args = line.strip().partition(" ")
        if "fleet_scorecard" in args or not re.search(r"scripts/[\w./]+\.(py|sh)\b", args):
            continue
        if re.match(r"\s*(ssh|caffeinate|grep|tail)\b|.*shell-snapshots", args):
            continue
        procs.append(args)
    return procs


def _roots(repos):
    return [os.path.expanduser(r) for r in repos if os.path.isdir(os.path.expanduser(r))]


def collect_jobs(roots, procs, hours, now):
    cutoff = now - hours * 3600
    logs = {}
    for root in roots:
        for pat in ("logs/*.log", "logs/*.out", "work/*.log", "data/*/run.log", "data/*/*/run.log"):
            for path in glob.glob(os.path.join(root, pat)):
                base = os.path.basename(path).lower()
                if base.startswith(("supervisor", "job_events")) or "supervisor" in base:
                    continue
                path = os.path.realpath(path)
                # a log can vanish or be a dead link between listing and reading
        if os.path.exists(path) and os.path.getmtime(path) >= cutoff:
                    paths = logs.setdefault(job_name(path), [])
                    if path not in paths:
                        paths.append(path)
    jobs, claimed = [], set()
    for name, paths in sorted(logs.items()):
        lines, stamped, cut = [], False, False
        for path in sorted(paths, key=os.path.getmtime):
            tail, truncated = _tail(path)
            if truncated and tail:
                first = next((t for t in (parse_stamp(x) for x in tail) if t), None)
                cut = cut or bool(first and first > cutoff)
            got, has = window_lines(tail, cutoff, now)
            stamped = stamped or has
            lines.extend(got)
        rec = parse_log(lines)
        live = [p for p in procs if process_matches(name, paths, p)]
        claimed.update(live)
        rec.update(name=name, live=len(live), stamped=stamped, truncated=cut,
                   silent_h=(now - max(os.path.getmtime(p) for p in paths)) / 3600.0,
                   finished=any("expired" in x or "exiting" in x for x in lines[-3:]))
        jobs.append(rec)
    loose = []
    for p in procs:
        if p not in claimed:
            m = re.findall(r"scripts/([\w./]+\.(?:py|sh))", p)
            if m and m[-1] not in loose:
                loose.append(m[-1])
    return jobs, loose


def collect_events(roots, cutoff):
    out = {}
    for root in roots:
        path = os.path.join(root, "logs", "job_events.jsonl")
        if not os.path.exists(path):
            continue
        for line in _tail(path)[0]:
            ts = parse_stamp(line)
            if ts is None or ts < cutoff:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("kind") != "job":
                continue
            rec = out.setdefault(d.get("job", "?"), {"runs": {}, "rows_changed": 0})
            o = d.get("outcome", "?")
            rec["runs"][o] = rec["runs"].get(o, 0) + 1
            rec["rows_changed"] += d.get("rows_changed") or 0
    return out


def ledger_answers(root, cutoff):
    """{(signal, key): checked_at} for ledger answers stamped inside the window."""
    out = {}
    base = os.path.join(root, "docs", "handoff", "verification")
    floor = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(cutoff))
    for path in glob.glob(os.path.join(base, "*", "[0-9]*.json")):
        if os.path.getmtime(path) < cutoff:
            continue
        signal = os.path.basename(os.path.dirname(path))
        try:
            with open(path) as fh:
                rows = json.load(fh).get("rows") or {}
        except (ValueError, OSError):
            continue
        for key, row in rows.items():
            at = (row.get("last_attempt") or row.get("latest") or {}).get("checked_at") or ""
            if at >= floor:
                out[(signal, key)] = at
    return out


def recent_appends(db, cutoff):
    """Keys of rows near the top of the id range written inside the window."""
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=20)
    try:
        top = con.execute("select max(id) from listings").fetchone()[0] or 0
        cur = con.execute(
            "select dedupe_key from listings where id > ? and updated_at >= ?",
            (top - APPEND_ID_SPAN, cutoff))
        return [r[0] for r in cur if r[0]]
    finally:
        con.close()


def gapfill_keys(root, cutoff):
    answered, filled = 0, []
    for path in glob.glob(os.path.join(root, "work", "results_*.jsonl")):
        if os.path.getmtime(path) < cutoff:
            continue
        with open(path, errors="replace") as fh:
            for line in fh:
                answered += 1
                if '"patch": null' not in line:
                    try:
                        filled.append(json.loads(line)["key"])
                    except (ValueError, KeyError):
                        pass
    return answered, filled


def collect_health(hours, now):
    h = {}
    st = os.statvfs(os.path.expanduser("~"))
    h["disk_free_gb"] = st.f_bavail * st.f_frsize / 1e9
    h["disk_pct"] = int(round(100 * (1 - float(st.f_bavail) / st.f_blocks)))
    if os.path.exists("/proc/meminfo"):
        with open("/proc/meminfo") as fh:
            m = re.search(r"MemAvailable:\s+(\d+)", fh.read())
        h["mem_free_gb"] = int(m.group(1)) / 1e6 if m else None
        rc, out = _run(["journalctl", "-k", "-q", "--no-pager", "--since",
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - hours * 3600))])
        h["oom_kills"] = len(re.findall(r"Out of memory: Killed", out)) if rc == 0 else None
    else:
        _, out = _run(["memory_pressure", "-Q"])
        m = re.search(r"free percentage: (\d+)", out)
        h["mem_free_pct"] = int(m.group(1)) if m else None
        h["oom_kills"] = sum(
            1 for p in glob.glob("/Library/Logs/DiagnosticReports/JetsamEvent*")
            if os.path.getmtime(p) >= now - hours * 3600)
    return h


def collect(hours, repos=REPO_DIRS, reach=True):
    now = time.time()
    cutoff = now - hours * 3600
    roots, procs = _roots(repos), _processes()
    host = collect_health(hours, now)
    jobs, loose = collect_jobs(roots, procs, hours, now)
    host.update(jobs=jobs, loose=loose, jobs_live=len(procs),
                events=collect_events(roots, cutoff), notes=[])
    pending = set(os.path.realpath(p) for r in roots
                  for p in glob.glob(os.path.join(r, "patch_export", "[0-9]*.json")))
    host["export_pending"] = len(pending)
    host["export_oldest_h"] = (now - min(map(os.path.getmtime, pending))) / 3600.0 if pending else 0
    if not reach:
        return host
    ledger, answered, filled, appended = {}, 0, [], []
    for root in roots:
        try:
            for k, v in ledger_answers(root, cutoff).items():
                ledger[k] = max(v, ledger.get(k, ""))
            a, f = gapfill_keys(root, cutoff)
            answered, filled = answered + a, filled + f
        except (OSError, ValueError) as exc:
            host["notes"].append("reach data unread: %s" % type(exc).__name__)
    db = os.path.expanduser("~/board.db")
    if os.path.exists(db):
        try:
            appended = recent_appends(db, cutoff)
        except sqlite3.Error as exc:
            host["notes"].append("board query failed: %s" % type(exc).__name__)
    items = sorted(ledger.items(), key=lambda kv: kv[1], reverse=True)[:SIGNALS_KEY_LIMIT]
    host["reach"] = {"ledger": [[s, k, at] for (s, k), at in items],
                     "gapfill_answered": answered, "gapfill_filled": filled,
                     "appended": appended}
    return host


# --------------------------------------------------------------------------
# this machine: reach comparison, ssh, report

def check_reach(reach, mac_ledger, con):
    """Counts of VM output that is missing on this machine."""
    out = {}
    rows = reach.get("ledger") or []
    if rows:
        missing = {}
        for signal, key, at in rows:
            if mac_ledger.get((signal, key), "") < at:
                missing[signal] = missing.get(signal, 0) + 1
        out["ledger_checked"] = len(rows)
        out["ledger_missing"] = missing
    if con is None:
        return out
    keys = reach.get("appended") or []
    if keys:
        q = "select 1 from listings where dedupe_key=? limit 1"
        out["appended_checked"] = len(keys)
        out["appended_missing"] = sum(1 for k in keys if not con.execute(q, (k,)).fetchone())
    filled = reach.get("gapfill_filled") or []
    if reach.get("gapfill_answered"):
        step = max(1, len(filled) // 300)
        sample = filled[::step]
        q = "select 1 from listings where dedupe_key=? and instr(doc, '\"gapfill\"') > 0 limit 1"
        out["gapfill"] = (reach["gapfill_answered"], len(filled), len(sample),
                          sum(1 for k in sample if con.execute(q, (k,)).fetchone()))
    return out


def reach_flags(r):
    f = []
    miss = sum((r.get("ledger_missing") or {}).values())
    if miss and miss > max(20, 0.02 * r.get("ledger_checked", 0)):
        f.append("NOT REACHING MAC: %d of %d verification answers %s"
                 % (miss, r["ledger_checked"], r["ledger_missing"]))
    if r.get("appended_missing", 0) > 100:
        f.append("NOT REACHING MAC: %d of %d recently appended rows absent from the Mac board"
                 % (r["appended_missing"], r["appended_checked"]))
    if "gapfill" in r:
        answered, filled, sampled, present = r["gapfill"]
        if filled and present < 0.5 * sampled:
            f.append("NOT REACHING MAC: gap fill %d answered, %d filled, %d of %d sampled are on the Mac"
                     % (answered, filled, present, sampled))
    return f


def read_hosts(path=HOSTS_FILE):
    hosts, key = {}, None
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return hosts, key
    with open(path) as fh:
        for line in fh:
            name, sep, value = line.strip().partition("=")
            if not sep or name.startswith("#"):
                continue
            value = value.strip().strip("\"'")
            if re.match(r"VM\w+$", name) and value:
                hosts[name] = value
            elif name == "SSH_KEY":
                key = os.path.expanduser(value)
    return hosts, key


def collect_remote(target, key, hours, timeout=240):
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15",
           "-o", "ServerAliveInterval=15"]
    if key:
        cmd += ["-i", key]
    cmd += [target, "nice python3 - --collect --hours %d" % hours]
    with open(os.path.abspath(__file__), "rb") as fh:
        source = fh.read()
    try:
        p = subprocess.run(cmd, input=source, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"error": "UNREACHABLE: no answer in %ds" % timeout}
    except OSError as exc:
        return {"error": "UNREACHABLE: %s" % type(exc).__name__}
    return decode(p.stdout, p.returncode)


def encode(obj):
    import base64
    return BEGIN + base64.b64encode(gzip.compress(json.dumps(obj).encode())).decode() + END


def decode(blob, returncode=0):
    import base64
    text = blob.decode("ascii", "replace")
    if BEGIN not in text or END not in text:
        return {"error": "UNREACHABLE or collector failed (ssh exit %s)" % returncode}
    body = text.split(BEGIN, 1)[1].split(END, 1)[0]
    return json.loads(gzip.decompress(base64.b64decode(body)).decode())


def render(name, host, hours, reach=None):
    if "error" in host:
        return ["== %s: %s" % (name, host["error"])]
    mem = ("%.1f GB avail" % host["mem_free_gb"]) if host.get("mem_free_gb") is not None \
        else "%s%% free" % host.get("mem_free_pct")
    oom = "unknown" if host.get("oom_kills") is None else host["oom_kills"]
    out = ["== %s: disk %s%% (%.0f GB free), memory %s, OOM %s, %d job processes"
           % (name, host["disk_pct"], host["disk_free_gb"], mem, oom, host["jobs_live"])]
    for f in host_flags(host) + (reach_flags(reach) if reach else []):
        out.append("  !! " + f)
    out.append("  %-34s %4s %6s %8s %8s %6s %7s  %s"
               % ("job", "proc", "passes", "answers", "saved", "errors", "refused", "state"))
    for j in host["jobs"]:
        flags = job_flags(j, hours)
        active = j["passes"] or j["saved"] or j["answers"] or j["errors"] or j["refusals"]
        if not (active or j["live"] or flags or j["resting_now"]):
            continue
        state = "resting" if j["resting_now"] else ("" if active else "no result lines recognized")
        if not j["stamped"]:
            state += " (log has no timestamps: counts are its tail, not the window)"
        if j.get("progress"):
            state += " " + j["progress"]
        if j["truncated"]:
            state += " (log larger than read limit: counts are partial)"
        out.append("  %-34s %4d %6d %8d %8d %6d %7d  %s" % (
            j["name"][:34], j["live"], j["passes"], j["answers"], j["saved"],
            j["errors"], j["refusals"], state.strip()))
        out.extend("      !! " + f for f in flags)
    for name_, ev in sorted(host.get("events", {}).items()):
        bad = ev["runs"].get("failed", 0) + ev["runs"].get("push_failed", 0)
        mark = "!! " if bad and bad >= ev["runs"].get("ok", 0) else ""
        out.append("  %sevent %-28s %s rows_changed=%d" % (mark, name_[:28], ev["runs"], ev["rows_changed"]))
    if host.get("loose"):
        out.append("  running with no log in the window (output not captured here): "
                   + ", ".join(host["loose"][:12]))
    if reach:
        if "ledger_checked" in reach:
            out.append("  reach: verification answers %d, missing on Mac %d"
                       % (reach["ledger_checked"], sum(reach["ledger_missing"].values())))
        if "appended_checked" in reach:
            out.append("  reach: recently appended rows %d, missing on Mac %d"
                       % (reach["appended_checked"], reach["appended_missing"]))
        if "gapfill" in reach:
            out.append("  reach: gap fill answered %d, filled %d, sampled %d, on Mac %d" % reach["gapfill"])
        if host.get("export_pending"):
            out.append("  reach: %d export files waiting, oldest %.1fh"
                       % (host["export_pending"], host["export_oldest_h"]))
    out.extend("  note: " + n for n in host.get("notes", []))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hours", type=int, default=24)
    ap.add_argument("--json", action="store_true", help="counts and flags as JSON, no row keys")
    ap.add_argument("--collect", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.collect:
        print(encode(collect(args.hours)))
        return 0

    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hosts, key = read_hosts()
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        futures = dict((n, pool.submit(collect_remote, t, key, args.hours))
                       for n, t in sorted(hosts.items()))
        mac = collect(args.hours, repos=(repo,), reach=False)
        remote = dict((n, f.result()) for n, f in futures.items())

    mac_ledger = ledger_answers(repo, time.time() - (args.hours + 2) * 3600)
    db = os.path.join(repo, "board.db")
    con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=60) if os.path.exists(db) else None
    results = [("Mac", mac, None)]
    for name, host in sorted(remote.items()):
        reach = None
        if "reach" in host:
            try:
                reach = check_reach(host.pop("reach"), mac_ledger, con)
            except sqlite3.Error as exc:
                host["notes"].append("reach check failed: %s" % type(exc).__name__)
        results.append((name, host, reach))
    if con is not None:
        con.close()

    if args.json:
        doc = {}
        for name, host, reach in results:
            if "error" not in host:
                host["flags"] = host_flags(host) + (reach_flags(reach) if reach else [])
                host["reach"] = reach
                for j in host["jobs"]:
                    j["flags"] = job_flags(j, args.hours)
            doc[name] = host
        print(json.dumps(doc, indent=1))
        return 0
    print("Fleet scorecard, last %dh, generated %s" % (args.hours, time.strftime("%Y-%m-%d %H:%M %Z")))
    if not hosts:
        print("!! no VMs configured: add VM1=user@host lines to " + HOSTS_FILE)
    for name, host, reach in results:
        print("\n".join(render(name, host, args.hours, reach)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
