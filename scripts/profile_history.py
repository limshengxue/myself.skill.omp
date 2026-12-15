#!/usr/bin/env python3
"""Incrementally index OMP locally and select a bounded, diverse evidence digest."""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
import threading
import tempfile
import time
from typing import Callable

import extract_interactions as raw

VERSION = "omp-profile-v1"
LINE_LIMIT = 2 * 1024 * 1024
PROMPT_CHARS = 1200
REPLY_CHARS = 320
FEATURE_LIMIT = 64
NEIGHBORS_PER_BAND = 12
CORRECTION = re.compile(
    r"^\s*(no|not)\b|\b(actually|instead|wrong|correction|don't|do not|stop|never|you missed|i meant|not what|except|unless|exception|edge case)\b|"
    r"\bno[,!] |不对|不是|不要|别再|改成|纠正|错了|我说|应该|除非|例外", re.I)
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (
 id INTEGER PRIMARY KEY, path TEXT UNIQUE NOT NULL, signature TEXT NOT NULL,
 parser TEXT NOT NULL, seen INTEGER NOT NULL, status TEXT NOT NULL,
 offset INTEGER NOT NULL DEFAULT 0, line INTEGER NOT NULL DEFAULT 0,
 header TEXT, previous_id TEXT);
CREATE TABLE IF NOT EXISTS states (
 file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 entry_id TEXT NOT NULL, reply TEXT, turn INTEGER NOT NULL,
 PRIMARY KEY(file_id, entry_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS candidates (
 id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
 entry_id TEXT NOT NULL, fingerprint TEXT NOT NULL, features TEXT NOT NULL,
 prompt TEXT NOT NULL, reply TEXT, timestamp TEXT NOT NULL, project TEXT NOT NULL,
 session_id TEXT, kind TEXT NOT NULL, correction INTEGER NOT NULL,
 UNIQUE(file_id,entry_id));
CREATE INDEX IF NOT EXISTS candidate_fingerprint ON candidates(fingerprint,timestamp DESC);
CREATE INDEX IF NOT EXISTS candidate_file ON candidates(file_id);
CREATE TABLE IF NOT EXISTS groups (
 fingerprint TEXT PRIMARY KEY, candidate_id INTEGER NOT NULL, frequency INTEGER NOT NULL,
 first_ts TEXT NOT NULL, last_ts TEXT NOT NULL, cluster_id TEXT NOT NULL,
 project TEXT NOT NULL, month TEXT NOT NULL, correction INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS group_cluster ON groups(cluster_id);
CREATE TABLE IF NOT EXISTS strata (
 fingerprint TEXT NOT NULL, project TEXT NOT NULL, month TEXT NOT NULL,
 candidate_id INTEGER NOT NULL, PRIMARY KEY(fingerprint,project,month)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS clusters (id TEXT PRIMARY KEY, features TEXT NOT NULL, correction INTEGER NOT NULL, frequency INTEGER NOT NULL, variants INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS buckets (
 band INTEGER NOT NULL, signature TEXT NOT NULL, cluster_id TEXT NOT NULL,
 PRIMARY KEY(band,signature,cluster_id)) WITHOUT ROWID;
"""


def json_text(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest_hash(value: str) -> str:
    return hashlib.blake2b(value.encode("utf-8"), digest_size=16).hexdigest()


def excerpt(value: str, limit: int, correction=False) -> str:
    if len(value) <= limit:
        return value
    match = CORRECTION.search(value) if correction else None
    if match and match.start() > limit // 2:
        start = max(0, match.start() - limit // 4)
        return "[…] " + value[start:start + limit - 10] + " […]"
    return value[:limit - 5] + " […]"


def fingerprint_features(normalized: str) -> tuple[str, str]:
    # Hash full normalized text; cache only a bounded sample, never a full huge prompt.
    sample = normalized if len(normalized) <= 8192 else normalized[:3072] + normalized[len(normalized)//2:len(normalized)//2+2048] + normalized[-3072:]
    return digest_hash(normalized), summarize_features(sample)


@lru_cache(maxsize=256)
def summarize_features(sample: str) -> str:
    words = re.findall(r"[^\W_]+", sample)
    if len(words) >= 3:
        shingles = (" ".join(words[i:i+3]) for i in range(len(words)-2))
    else:
        shingles = (sample[i:i+3] for i in range(max(1, len(sample)-2)))
    # Bottom-k deterministic shingle hashes are reusable local candidate summaries.
    values = sorted({int.from_bytes(hashlib.blake2b(s.encode(), digest_size=8).digest(), "big") for s in shingles})[:FEATURE_LIMIT]
    if not values:
        values = [0]
    mask = (1 << 64) - 1
    seeds = (3, 13, 31, 73, 127, 251, 509, 1021)
    signature = [min(((value * seed + seed * 0x9e3779b97f4a7c15) & mask) for value in values) for seed in seeds]
    return json_text({"tokens": [f"{v:016x}" for v in values], "signature": [f"{v:016x}" for v in signature]})


class FileScanRace(Exception):
    """A verified mutation or missing transcript path; never a general I/O failure."""


class Progress:
    """A heartbeat thread stays alive during filesystem and SQLite work; no content/paths."""
    def __init__(self, quiet=False, interval=None, stream=None):
        self.stream = stream or sys.stderr
        self.quiet = quiet
        self.interval = interval if interval is not None else (5 if self.stream.isatty() else 30)
        self.started = time.monotonic()
        self.phase = "starting"
        self.counts = {k: 0 for k in ("seen", "processed", "reused", "changed", "opened", "resumed", "removed", "deferred", "entries", "candidates", "bad_lines", "oversized", "groups", "comparisons", "max_comparisons_per_group", "selected", "batches")}
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._heartbeat, daemon=True)

    def __enter__(self):
        if not self.quiet:
            self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop_event.set()
        if self.thread.is_alive():
            self.thread.join(timeout=1)

    def _heartbeat(self):
        while not self.stop_event.wait(self.interval):
            self.emit()

    def emit(self):
        if not self.quiet:
            c = self.counts.copy()
            self.stream.write(f"[distill] {self.phase}: seen={c['seen']} processed={c['processed']} reused={c['reused']} changed={c['changed']} opened={c['opened']} removed={c['removed']} deferred={c['deferred']} entries={c['entries']} candidates={c['candidates']} groups={c['groups']} selected={c['selected']} elapsed={time.monotonic()-self.started:.1f}s\n")
            self.stream.flush()

    def set_phase(self, phase):
        self.phase = phase
        self.emit()


def walk_jsonl(root: Path):
    """scandir iterators retain only directory depth, not the entire file inventory."""
    if not root.exists():
        return
    with os.scandir(root) as entries:
        for item in entries:
            if item.is_dir(follow_symlinks=False):
                yield from walk_jsonl(Path(item.path))
            elif item.is_file(follow_symlinks=False) and item.name.endswith(".jsonl"):
                yield Path(item.path)


def file_signature(stat) -> str:
    return json_text([stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns])


class Indexer:
    def __init__(self, connection, args, progress, on_commit: Callable | None = None):
        self.db, self.args, self.progress, self.on_commit = connection, args, progress, on_commit
        self.pending = 0
        self.run_id = int(self.db.execute("SELECT COALESCE(MAX(seen),0)+1 FROM files").fetchone()[0])
        self.parser = VERSION + ":context=" + str(args.include_context_prompts)

    def checkpoint(self, force=False):
        if self.pending >= self.args.batch_size or (force and self.pending):
            self.db.commit()
            self.pending = 0
            self.progress.counts["batches"] += 1
            if self.on_commit:
                self.on_commit(self)

    def delete_batches(self, table, where="1=1", params=()):
        keys = {"candidates": "id", "states": "file_id,entry_id", "groups": "fingerprint", "clusters": "id",
                "buckets": "band,signature,cluster_id", "strata": "fingerprint,project,month"}[table]
        while True:
            changed = self.db.execute("DELETE FROM " + table + " WHERE (" + keys + ") IN (SELECT " + keys + " FROM " + table + " WHERE " + where + " LIMIT ?)", [*params, self.args.batch_size]).rowcount
            if not changed:
                break
            self.pending += changed
            self.checkpoint()

    def clear_file(self, file_id):
        self.delete_batches("candidates", "file_id=?", (file_id,))
        self.delete_batches("states", "file_id=?", (file_id,))

    def defer_file(self, path, row=None):
        if row is None:
            row = self.db.execute("SELECT * FROM files WHERE path=?", (str(path.absolute()),)).fetchone()
        if row:
            file_id = row["id"]
            self.db.execute("UPDATE files SET status='deferred',signature='',parser=?,seen=?,offset=0,line=0,header=NULL,previous_id=NULL WHERE id=?", (self.parser, self.run_id, file_id))
        else:
            cursor = self.db.execute("INSERT INTO files(path,signature,parser,seen,status) VALUES(?,'',?,?,'deferred')", (str(path.absolute()), self.parser, self.run_id))
            file_id = cursor.lastrowid
        # Commit inactive status before cleanup so even a later interruption cannot
        # expose an old ready checkpoint or committed prefix from this file.
        self.progress.counts["deferred"] += 1
        self.pending += 1
        self.checkpoint(force=True)
        self.clear_file(file_id)
        self.checkpoint(force=True)

    def scan(self, root):
        self.progress.set_phase("scan")
        for path in walk_jsonl(root):
            self.progress.counts["seen"] += 1
            try:
                signature = file_signature(path.stat())
            except FileNotFoundError:
                self.defer_file(path)
                continue
            row = self.db.execute("SELECT * FROM files WHERE path=?", (str(path.absolute()),)).fetchone()
            if row and row["signature"] == signature and row["parser"] == self.parser:
                self.db.execute("UPDATE files SET seen=? WHERE id=?", (self.run_id, row["id"]))
                if row["status"] == "ready":
                    self.progress.counts["reused"] += 1
                    self.pending += 1
                    self.checkpoint()
                    continue
                self.progress.counts["resumed"] += int(row["offset"] > 0)
            else:
                if row:
                    self.progress.counts["changed"] += 1
                    # Hide stale evidence before deleting it, including across interruptions.
                    self.db.execute("UPDATE files SET signature=?,parser=?,seen=?,status='invalidating',offset=0,line=0,header=NULL,previous_id=NULL WHERE id=?", (signature, self.parser, self.run_id, row["id"]))
                    self.pending += 1
                    self.checkpoint(force=True)
                else:
                    self.db.execute("INSERT INTO files(path,signature,parser,seen,status) VALUES(?,?,?,?,'scanning')", (str(path.absolute()), signature, self.parser, self.run_id))
                row = self.db.execute("SELECT * FROM files WHERE path=?", (str(path.absolute()),)).fetchone()
            if row["status"] == "invalidating":
                self.clear_file(row["id"])
                self.db.execute("UPDATE files SET status='scanning' WHERE id=?", (row["id"],))
                self.pending += 1
            try:
                self.scan_file(path, row, signature)
            except FileScanRace:
                self.defer_file(path, row)
                continue
            self.progress.counts["processed"] += 1
        self.checkpoint(force=True)
        # Only reconcile vanished files once enumeration succeeds. Delete in bounded batches.
        while True:
            ids = [r[0] for r in self.db.execute("SELECT id FROM files WHERE seen<>? LIMIT ?", (self.run_id, self.args.batch_size))]
            if not ids:
                break
            for file_id in ids:
                self.db.execute("UPDATE files SET status='invalidating' WHERE id=?", (file_id,))
                self.pending += 1
                self.checkpoint(force=True)
                self.clear_file(file_id)
                self.db.execute("DELETE FROM files WHERE id=?", (file_id,))
            self.progress.counts["removed"] += len(ids)
            self.pending += len(ids)
            self.checkpoint(force=True)
        self.progress.set_phase("scan-complete")

    def scan_file(self, path, row, signature):
        file_id, offset, line = row["id"], row["offset"], row["line"]
        header = json.loads(row["header"]) if row["header"] else None
        previous_id = row["previous_id"]
        try:
            handle = path.open("rb")
        except FileNotFoundError as error:
            raise FileScanRace("transcript disappeared before open") from error
        with handle:
            self.progress.counts["opened"] += 1
            if file_signature(os.fstat(handle.fileno())) != signature:
                raise FileScanRace("transcript changed before read")
            handle.seek(offset)
            while True:
                data = handle.readline(LINE_LIMIT + 1)
                if not data:
                    break
                line += 1
                self.progress.counts["entries"] += 1
                oversized = len(data) > LINE_LIMIT
                while data and not data.endswith(b"\n") and oversized:
                    data = handle.readline(LINE_LIMIT + 1)
                if oversized:
                    self.progress.counts["oversized"] += 1
                    obj = None
                else:
                    try:
                        obj = json.loads(data)
                    except (ValueError, UnicodeDecodeError):
                        obj = None
                if not isinstance(obj, dict):
                    self.progress.counts["bad_lines"] += 1
                elif obj.get("type") == "session":
                    header = {k: obj[k] for k in ("id", "cwd", "version", "forkTrigger") if k in obj}
                    previous_id = None
                elif header and header.get("forkTrigger") != "task" and obj.get("type") != "title":
                    version = header.get("version", 1)
                    legacy = isinstance(version, int) and version < 2
                    entry_id = f"line-{line}" if legacy else obj.get("id")
                    parent_id = previous_id if legacy else obj.get("parentId")
                    if isinstance(entry_id, str) and entry_id != parent_id and (parent_id is None or isinstance(parent_id, str)):
                        self.parse_entry(file_id, entry_id, parent_id, header, obj)
                        previous_id = entry_id
                    else:
                        self.progress.counts["bad_lines"] += 1
                # Parser state and evidence are in the same transaction as the byte checkpoint.
                offset = handle.tell()
                self.db.execute("UPDATE files SET offset=?,line=?,header=?,previous_id=? WHERE id=?", (offset, line, json_text(header) if header else None, previous_id, file_id))
                self.pending += 1
                self.checkpoint()
            try:
                current_signature = file_signature(path.stat())
            except FileNotFoundError as error:
                raise FileScanRace("transcript disappeared during read") from error
            if file_signature(os.fstat(handle.fileno())) != signature or current_signature != signature:
                raise FileScanRace("transcript changed during read")
        self.delete_batches("states", "file_id=?", (file_id,))
        self.db.execute("UPDATE files SET status='ready' WHERE id=?", (file_id,))
        self.pending += 1
        self.checkpoint()

    def parse_entry(self, file_id, entry_id, parent_id, header, obj):
        prior = self.db.execute("SELECT reply,turn FROM states WHERE file_id=? AND entry_id=?", (file_id, parent_id)).fetchone()
        reply, turn = (prior[0], prior[1]) if prior else (None, 0)
        message = obj.get("message")
        if obj.get("type") == "reset_boundary":
            reply = None
        elif obj.get("type") == "custom_message" and obj.get("attribution") == "user":
            reply, turn = None, turn + 1
        elif obj.get("type") == "message" and isinstance(message, dict):
            role, text = message.get("role"), raw.omp_text(message.get("content"))
            if role == "assistant" and text:
                reply = excerpt((reply + "\n\n" if reply else "") + text, REPLY_CHARS)
            elif role == "custom" and message.get("attribution") == "user":
                reply, turn = None, turn + 1
            elif role == "user":
                turn += 1
                if text and not raw.looks_like_control_prompt(text) and (self.args.include_context_prompts or not raw.looks_like_context_prompt(text)):
                    normalized = re.sub(r"\s+", " ", text).strip().casefold()
                    fingerprint = digest_hash(normalized)
                    cached = self.db.execute("SELECT c.features FROM candidates c JOIN files f ON f.id=c.file_id WHERE c.fingerprint=? AND f.parser=? LIMIT 1", (fingerprint, self.parser)).fetchone()
                    features = cached[0] if cached else fingerprint_features(normalized)[1]
                    correction = int(bool(CORRECTION.search(text)))
                    timestamp = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else ""
                    parsed_timestamp = raw.parse_timestamp(timestamp)
                    timestamp = parsed_timestamp.astimezone(raw.timezone.utc).isoformat() if parsed_timestamp else ""
                    project = header.get("cwd") if isinstance(header.get("cwd"), str) else "unknown"
                    self.db.execute("INSERT OR IGNORE INTO candidates(file_id,entry_id,fingerprint,features,prompt,reply,timestamp,project,session_id,kind,correction) VALUES(?,?,?,?,?,?,?,?,?,?,?)", (
                        file_id, entry_id, fingerprint, features, excerpt(text, PROMPT_CHARS, bool(correction)), reply, timestamp,
                        excerpt(project, 256), header.get("id") if isinstance(header.get("id"), str) else None,
                        "first_prompt" if turn == 1 else ("followup" if reply else "prompt_without_reply"), correction))
                    self.progress.counts["candidates"] += 1
                reply = None
        self.db.execute("INSERT OR REPLACE INTO states VALUES(?,?,?,?)", (file_id, entry_id, reply, turn))

    def group(self):
        self.progress.set_phase("group")
        for table in ("groups", "clusters", "buckets", "strata"):
            self.delete_batches(table)
        self.db.commit()
        # SQLite spills sorting/grouping to disk; Python sees one exact group at a time.
        conditions, params = "f.status='ready'", []
        for value, operator in ((self.args.since, ">="), (self.args.until, "<")):
            if value:
                raw.date_bound(value)
                conditions += " AND c.timestamp" + operator + "?"
                params.append(value)
        cursor = self.db.execute("SELECT c.fingerprint,COUNT(*) AS frequency,MIN(c.timestamp) AS first_ts,MAX(c.timestamp) AS last_ts FROM candidates c JOIN files f ON f.id=c.file_id WHERE " + conditions + " GROUP BY c.fingerprint ORDER BY c.fingerprint", params)
        for exact in cursor:
            rep = self.db.execute("""SELECT c.* FROM candidates c JOIN files f ON f.id=c.file_id
                WHERE c.fingerprint=? AND """ + conditions + " ORDER BY c.correction DESC,c.timestamp DESC,c.id LIMIT 1", [exact["fingerprint"], *params]).fetchone()
            features = json.loads(rep["features"])
            neighbors = set()
            for band in range(4):
                bucket = ":".join(features["signature"][band*2:band*2+2])
                neighbors.update(r[0] for r in self.db.execute("SELECT cluster_id FROM buckets WHERE band=? AND signature=? ORDER BY cluster_id LIMIT ?", (band, bucket, NEIGHBORS_PER_BAND)))
            cluster = exact["fingerprint"]
            tokens = set(features["tokens"])
            best = 0.72
            comparisons = 0
            for neighbor in sorted(neighbors):
                other_row = self.db.execute("SELECT features,correction FROM clusters WHERE id=?", (neighbor,)).fetchone()
                if other_row["correction"] != rep["correction"]:
                    continue  # Keep explicit corrections independent of routine exemplars.
                other = set(json.loads(other_row["features"])["tokens"])
                similarity = len(tokens & other) / len(tokens | other)
                self.progress.counts["comparisons"] += 1
                comparisons += 1
                if similarity >= best:
                    cluster, best = neighbor, similarity
            self.progress.counts["max_comparisons_per_group"] = max(self.progress.counts["max_comparisons_per_group"], comparisons)
            if cluster == exact["fingerprint"]:
                self.db.execute("INSERT INTO clusters VALUES(?,?,?,?,?)", (cluster, rep["features"], rep["correction"], 0, 0))
                for band in range(4):
                    self.db.execute("INSERT INTO buckets VALUES(?,?,?)", (band, ":".join(features["signature"][band*2:band*2+2]), cluster))
            self.db.execute("UPDATE clusters SET frequency=frequency+?,variants=variants+1 WHERE id=?", (exact["frequency"], cluster))
            month = exact["last_ts"][:7] if raw.parse_timestamp(exact["last_ts"]) else "unknown"
            self.db.execute("INSERT INTO groups VALUES(?,?,?,?,?,?,?,?,?)", (exact["fingerprint"], rep["id"], exact["frequency"], exact["first_ts"], exact["last_ts"], cluster, rep["project"], month, rep["correction"]))
            self.progress.counts["groups"] += 1
            self.pending += 1
            self.checkpoint()
        self.checkpoint(force=True)
        # Alternate occurrences let the selector cover older months/projects without
        # repeating identical prompt text. This reads cached summaries only.
        strata = self.db.execute("SELECT c.fingerprint,c.project,CASE WHEN c.timestamp='' THEN 'unknown' ELSE substr(c.timestamp,1,7) END,MAX(c.id) FROM candidates c JOIN files f ON f.id=c.file_id WHERE " + conditions + " GROUP BY c.fingerprint,c.project,substr(c.timestamp,1,7)", params)
        for row in strata:
            self.db.execute("INSERT INTO strata VALUES(?,?,?,?)", tuple(row))
            self.pending += 1
            self.checkpoint()
        self.checkpoint(force=True)


def select_digest(db, args, progress):
    progress.set_phase("select")
    where, params = "1=1", []
    # Pool memory is bounded independently of corpus size. Queries cover complementary strata.
    pool = {}
    cap = args.max_records * 4
    def add_query(query, extra=()):
        for row in db.execute(query, [*params, *extra]):
            pool[(row["fingerprint"], row["project"], row["month"])] = dict(row)
    columns = "g.fingerprint,g.frequency,g.first_ts,g.last_ts,g.cluster_id,g.correction,s.project,s.month,c.prompt,c.reply,c.kind,c.entry_id,c.session_id,c.timestamp"
    joined = " FROM groups g JOIN strata s ON s.fingerprint=g.fingerprint JOIN candidates c ON c.id=s.candidate_id WHERE " + where
    add_query("SELECT " + columns + joined + " ORDER BY g.correction DESC,g.frequency,c.timestamp DESC,g.fingerprint LIMIT ?", (args.max_records,))
    add_query("SELECT " + columns + joined + " ORDER BY c.timestamp DESC,g.fingerprint LIMIT ?", (cap,))
    for stratum in ("s.project", "s.month", "g.cluster_id"):
        alternatives = min(args.max_records, 12 if stratum == "s.month" else 4)
        ordering = "stable_rank(g.fingerprint||s.month),c.timestamp DESC,g.fingerprint" if stratum == "s.month" else "c.timestamp DESC,g.fingerprint"
        add_query("SELECT * FROM (SELECT " + columns + ",ROW_NUMBER() OVER(PARTITION BY " + stratum + " ORDER BY " + ordering + ") AS n" + joined + ") WHERE n<=? ORDER BY n,timestamp DESC,fingerprint LIMIT ?", (alternatives, cap))
    total = db.execute("SELECT COUNT(*),COALESCE(SUM(frequency),0),COUNT(DISTINCT cluster_id) FROM groups").fetchone()
    population = db.execute("SELECT COUNT(DISTINCT project),COUNT(DISTINCT month) FROM strata").fetchone()
    result = {"format": VERSION, "status": "complete", "budget": {"max_records": args.max_records, "max_digest_chars": args.max_digest_chars, "proxy": "serialized Unicode characters; not a tokenizer"},
              "coverage": {"exact_groups": total[0], "observed_occurrences": total[1], "projects": population[0], "months": population[1], "approximate_clusters": total[2], "deferred_files": progress.counts["deferred"]},
              "evidence": [], "selected": {"records": 0, "projects": 0, "months": 0, "clusters": 0, "corrections": 0}}
    projects, months, clusters = set(), set(), set()
    selected_fingerprints = set()
    corrections = sorted((r for r in pool.values() if r["correction"]), key=lambda r: (r["frequency"], -timestamp_rank(r["last_ts"]), r["fingerprint"]))
    reserve = max(1, min(16, args.max_records // 4))
    budget_left = args.max_digest_chars - len(json_text(result)) - 128

    def take(row):
        nonlocal budget_left
        if row["fingerprint"] in selected_fingerprints:
            return False
        cluster_stats = db.execute("SELECT frequency,variants FROM clusters WHERE id=?", (row["cluster_id"],)).fetchone()
        evidence = {"cluster_observed_frequency": cluster_stats[0], "cluster_exact_variants": cluster_stats[1], "evidence_id": row["fingerprint"], "cluster": row["cluster_id"], "observed_frequency": row["frequency"],
                    "first_seen": row["first_ts"], "last_seen": row["last_ts"], "sample_timestamp": row["timestamp"], "project": row["project"], "month": row["month"],
                    "kind": row["kind"], "explicit_correction": bool(row["correction"]), "user_prompt": row["prompt"],
                    "previous_agent_reply": row["reply"], "session_id": row["session_id"], "message_id": row["entry_id"]}
        size = len(json_text(evidence)) + 1
        if size > budget_left:
            return False
        result["evidence"].append(evidence)
        budget_left -= size
        selected_fingerprints.add(row["fingerprint"])
        projects.add(row["project"])
        months.add(row["month"])
        clusters.add(row["cluster_id"])
        result["selected"]["corrections"] += int(bool(row["correction"]))
        return True

    for row in corrections:
        if result["selected"]["corrections"] >= reserve:
            break
        take(row)
    while len(result["evidence"]) < args.max_records:
        available = [r for r in pool.values() if r["fingerprint"] not in selected_fingerprints and
                     (r["project"] not in projects or r["month"] not in months or r["cluster_id"] not in clusters)]
        if not available:
            break
        def score(row):
            return (8 * (row["project"] not in projects) + 5 * (row["month"] not in months) + 4 * (row["cluster_id"] not in clusters)
                    + 1 / math.sqrt(row["frequency"]), timestamp_rank(row["timestamp"]), row["fingerprint"])
        row = max(available, key=score)
        if not take(row):
            del pool[(row["fingerprint"], row["project"], row["month"])]
    result["selected"].update(records=len(result["evidence"]), projects=len(projects), months=len(months), clusters=len(clusters))
    # The final serialized artifact, including metadata, is subject to the hard text budget.
    while len(json_text(result)) + 1 > args.max_digest_chars and result["evidence"]:
        result["evidence"].pop()
        recalculate_selected(result)
    progress.counts["selected"] = len(result["evidence"])
    return result


def recalculate_selected(result):
    rows = result["evidence"]
    result["selected"] = {"records": len(rows), "projects": len({r["project"] for r in rows}), "months": len({r["month"] for r in rows}),
                          "clusters": len({r["cluster"] for r in rows}), "corrections": sum(r["explicit_correction"] for r in rows)}


def timestamp_rank(value):
    parsed = raw.parse_timestamp(value)
    return parsed.timestamp() if parsed else 0


def atomic_json(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, prefix=".distill-", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(json_text(value) + "\n")
        os.replace(temporary, path)
    finally:
        if temporary and temporary.exists():
            temporary.unlink()


def peak_rss_kib():
    try:
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(value / 1024) if sys.platform == "darwin" else int(value)
    except ImportError:
        return None


def run_pipeline(args, on_commit=None, progress=None):
    started = time.monotonic()
    cache = Path(args.cache).expanduser()
    output = Path(args.output).expanduser()
    if cache.absolute() == output.absolute():
        raise ValueError("cache and output must differ")
    root = Path(args.omp_sessions_dir).expanduser() if args.omp_sessions_dir else (Path(args.omp_root).expanduser() / "sessions" if args.omp_root else raw.default_omp_sessions_dir())
    for destination in (cache, output):
        if destination.suffix == ".jsonl" and destination.absolute().is_relative_to(root.absolute()):
            raise ValueError("output/cache must not overwrite session inputs")
    cache.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(output, {"format": VERSION, "status": "refresh_incomplete", "evidence": []})
    with Progress(args.quiet, args.progress_interval) if progress is None else progress as reporter:
        db = sqlite3.connect(cache, timeout=1)
        os.chmod(cache, 0o600)
        db.row_factory = sqlite3.Row
        db.create_function("stable_rank", 1, digest_hash, deterministic=True)
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA cache_size=-8192")
            db.execute("PRAGMA temp_store=FILE")
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.executescript(SCHEMA)
            indexer = Indexer(db, args, reporter, on_commit)
            indexer.scan(root)
            indexer.group()
            result = select_digest(db, args, reporter)
            atomic_json(output, result)
            reporter.set_phase("complete")
            return {"status": "complete", **reporter.counts, "elapsed_seconds": round(time.monotonic()-started, 3),
                    "peak_rss_kib": peak_rss_kib(), "digest_chars": len(json_text(result))+1,
                    "coverage": result["coverage"], "selected_diversity": result["selected"]}
        finally:
            db.close()  # Roll back the uncommitted tail; checkpoints remain durable.


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("omp",), default="omp")
    parser.add_argument("--omp-root")
    parser.add_argument("--omp-sessions-dir")
    parser.add_argument("--cache", default=".ai-docs/distill-myself/cache.sqlite3")
    parser.add_argument("--output", default=".ai-docs/distill-myself/digest.json")
    parser.add_argument("--batch-size", type=int, default=250)
    parser.add_argument("--max-records", type=int, default=64)
    parser.add_argument("--max-digest-chars", type=int, default=48000)
    parser.add_argument("--since")
    parser.add_argument("--until")
    parser.add_argument("--include-context-prompts", action="store_true")
    parser.add_argument("--progress-interval", type=float, help="Heartbeat seconds (TTY default 5; non-TTY 30).")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    if args.batch_size < 1 or not 1 <= args.max_records <= 256 or args.max_digest_chars < 2048 or (args.progress_interval is not None and args.progress_interval <= 0):
        parser.error("batch size must be positive, records 1..256, digest budget >=2048, heartbeat positive")
    return args


def main():
    args = parse_args()
    previous_umask = os.umask(0o077)
    try:
        metrics = run_pipeline(args)
        print(json_text(metrics))
        return 0
    except KeyboardInterrupt:
        if not args.quiet:
            print("[distill] interrupted; committed batches saved; rerun to resume", file=sys.stderr)
        return 130
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        if not args.quiet:
            print("[distill] failed; no completed digest published; committed batches retained; check inputs and rerun", file=sys.stderr)
        return 1
    finally:
        os.umask(previous_umask)


if __name__ == "__main__":
    raise SystemExit(main())
