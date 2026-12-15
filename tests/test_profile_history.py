"""Scalable profiling tests use generated OMP history only."""
import contextlib
import errno
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
import profile_history as profile


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="synthetic-omp-profile-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.cache = self.root / "cache.sqlite3"
        self.output = self.root / "digest.json"
        self.args = profile.parse_args(["--omp-sessions-dir", str(self.sessions), "--cache", str(self.cache),
                                       "--output", str(self.output), "--quiet", "--batch-size", "10"])

    def write_session(self, name, prompts, project="/synthetic/project", month="2026-01", version=3):
        path = self.sessions / f"{name}.jsonl"
        rows = [{"type": "title", "title": "Synthetic"}, {"type": "session", "id": name, "cwd": project, "version": version}]
        parent = None
        for i, prompt in enumerate(prompts):
            uid, aid = f"u{i}", f"a{i}"
            rows.append({"type": "message", "id": uid, "parentId": parent, "timestamp": month + "-15T12:00:00Z", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}})
            rows.append({"type": "message", "id": aid, "parentId": uid, "timestamp": month + "-15T12:00:01Z", "message": {"role": "assistant", "content": [{"type": "text", "text": f"Reply {i}"}]}})
            parent = aid
        path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        return path

    def run_profile(self, **kwargs):
        metrics = profile.run_pipeline(self.args, **kwargs)
        return metrics, json.loads(self.output.read_text())

    def test_first_prompts_and_single_turn_sessions_have_no_invented_reply(self):
        self.write_session("single", ["Build a firmware debugger for a sensor board."])
        self.write_session("two", ["Design a public park", "Actually, keep the native trees."])
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 3)
        first = [r for r in digest["evidence"] if r["kind"] == "first_prompt"]
        self.assertEqual(len(first), 2)
        self.assertTrue(all(r["previous_agent_reply"] is None for r in first))
        correction = next(r for r in digest["evidence"] if r["explicit_correction"])
        self.assertEqual(correction["previous_agent_reply"], "Reply 0")

    def test_committed_batches_resume_mid_file_without_duplicate_evidence(self):
        self.write_session("large", [f"Work signal {i}: design subsystem {i*i}" for i in range(80)])
        def interrupt(indexer):
            if indexer.progress.counts["batches"] == 3:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_profile(on_commit=interrupt)
        self.assertEqual(json.loads(self.output.read_text())["status"], "refresh_incomplete")
        with contextlib.closing(sqlite3.connect(self.cache)) as db:
            offset, status = db.execute("SELECT offset,status FROM files").fetchone()
            self.assertGreater(offset, 0)
            self.assertEqual(status, "scanning")
            self.assertGreater(db.execute("SELECT COUNT(*) FROM states").fetchone()[0], 0)
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["resumed"], 1)
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 80)
        self.assertEqual(digest["status"], "complete")
        with contextlib.closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM candidates").fetchone()[0], 80)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM states").fetchone()[0], 0)

    def test_v1_v2_v3_and_padded_title_profile_inputs(self):
        for version in (1, 2, 3):
            path = self.write_session(f"version-{version}", ["Establish a research hypothesis", "Review another experimental design"], version=version)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            if version == 1:
                for row in rows[2:]:
                    row.pop("id", None)
                    row.pop("parentId", None)
            slot = json.dumps({"type": "title", "title": "Synthetic padded title"}).ljust(255) + "\n"
            path.write_text(slot + "\n".join(json.dumps(row) for row in rows[1:]) + "\n")
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 6)
        self.assertEqual(metrics["coverage"]["exact_groups"], 2)
        self.assertTrue(any(row["previous_agent_reply"] is None for row in digest["evidence"]))
        self.assertTrue(any(row["previous_agent_reply"] == "Reply 0" for row in digest["evidence"]))

    def test_interrupted_changed_file_invalidation_cannot_revive_old_evidence(self):
        self.write_session("changing", [f"Old indexed request {i}" for i in range(30)])
        self.run_profile()
        self.write_session("changing", ["Only the new request is current"])
        def interrupt(indexer):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_profile(on_commit=interrupt)
        with contextlib.closing(sqlite3.connect(self.cache)) as db:
            self.assertEqual(db.execute("SELECT status FROM files").fetchone()[0], "invalidating")
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 1)
        self.assertEqual(digest["evidence"][0]["user_prompt"], "Only the new request is current")

    def test_unchanged_refresh_opens_zero_transcripts_and_reuses_features(self):
        for i in range(12):
            self.write_session(str(i), [f"Unique scientific task {i}: analyze sample {i*i}"])
        first, digest = self.run_profile()
        original_open = Path.open
        def guarded_open(path, *args, **kwargs):
            if path.suffix == ".jsonl":
                raise AssertionError("unchanged transcript reopened")
            return original_open(path, *args, **kwargs)
        with patch.object(Path, "open", guarded_open), patch.object(profile, "fingerprint_features", side_effect=AssertionError("recomputed features")):
            second, refreshed = self.run_profile()
        self.assertEqual(first["opened"], 12)
        self.assertEqual(second["opened"], 0)
        self.assertEqual(second["reused"], 12)
        self.assertEqual(digest, refreshed)

    def test_changed_and_vanished_files_do_not_serve_stale_evidence(self):
        changed = self.write_session("changed", ["Old evidence must disappear"])
        vanished = self.write_session("vanished", ["Vanished evidence must disappear"])
        self.write_session("stable", ["Stable evidence stays"])
        self.run_profile()
        self.write_session("changed", ["New replaced evidence for a different task"])
        vanished.unlink()
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["changed"], 1)
        self.assertEqual(metrics["removed"], 1)
        self.assertEqual(metrics["reused"], 1)
        self.assertEqual(metrics["opened"], 1)
        prompts = {r["user_prompt"] for r in digest["evidence"]}
        self.assertEqual(prompts, {"New replaced evidence for a different task", "Stable evidence stays"})

    def test_mutating_b_is_deferred_a_reused_c_indexed_and_next_run_retries_only_b(self):
        a = self.write_session("A", ["A cached astronomy task"])
        b = self.write_session("B", [f"Old B request {i}" for i in range(12)])
        self.run_profile()
        self.write_session("B", [f"New B request {i}" for i in range(12)])
        c = self.write_session("C", ["C new botanical survey"])
        mutated = False
        def mutate(indexer):
            nonlocal mutated
            if not mutated and indexer.progress.counts["entries"] >= 10:
                mutated = True
                with b.open("a") as handle:
                    handle.write('{"type":"custom","id":"added","parentId":null}\n')
        stream = io.StringIO()
        reporter = profile.Progress(stream=stream)
        with patch.object(profile, "walk_jsonl", return_value=iter((a, b, c))):
            metrics, digest = self.run_profile(on_commit=mutate, progress=reporter)
        self.assertTrue(mutated)
        self.assertEqual(metrics["deferred"], 1)
        self.assertEqual(metrics["reused"], 1)
        self.assertEqual(metrics["processed"], 1)
        self.assertEqual(metrics["opened"], 2)
        self.assertEqual(digest["status"], "complete")
        self.assertEqual(digest["coverage"]["deferred_files"], 1)
        self.assertEqual(digest["coverage"]["observed_occurrences"], 2)
        self.assertEqual({row["user_prompt"] for row in digest["evidence"]}, {"A cached astronomy task", "C new botanical survey"})
        self.assertIn("deferred=1", stream.getvalue())
        self.assertNotIn(str(self.root), stream.getvalue())
        self.assertNotIn("B request", stream.getvalue())
        with contextlib.closing(sqlite3.connect(self.cache)) as db:
            row = db.execute("SELECT id,status,offset,line,header,previous_id FROM files WHERE path=?", (str(b),)).fetchone()
            self.assertEqual(row[1:], ("deferred", 0, 0, None, None))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM candidates WHERE file_id=?", (row[0],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM states WHERE file_id=?", (row[0],)).fetchone()[0], 0)
        original_open = Path.open
        def guarded_open(candidate, *args, **kwargs):
            if candidate in (a, c):
                raise AssertionError("unchanged A or C transcript opened")
            return original_open(candidate, *args, **kwargs)
        with patch.object(Path, "open", guarded_open):
            refreshed, retry_digest = self.run_profile()
        self.assertEqual(refreshed["reused"], 2)
        self.assertEqual(refreshed["opened"], 1)
        self.assertEqual(refreshed["deferred"], 0)
        self.assertEqual(retry_digest["coverage"]["deferred_files"], 0)
        self.assertEqual(retry_digest["coverage"]["observed_occurrences"], 14)

    def test_disappearance_mid_read_is_deferred_and_following_file_completes(self):
        a = self.write_session("A", ["Stable telescope observation"])
        b = self.write_session("B", [f"Temporary B signal {i}" for i in range(12)])
        c = self.write_session("C", ["Following field geology task"])
        deleted = False
        def remove_during_read(indexer):
            nonlocal deleted
            if not deleted and indexer.progress.counts["entries"] >= 12:
                deleted = True
                b.unlink()
        with patch.object(profile, "walk_jsonl", return_value=iter((a, b, c))):
            metrics, digest = self.run_profile(on_commit=remove_during_read)
        self.assertTrue(deleted)
        self.assertEqual(metrics["deferred"], 1)
        self.assertEqual(metrics["processed"], 2)
        self.assertEqual(digest["coverage"]["observed_occurrences"], 2)
        self.assertEqual(digest["coverage"]["deferred_files"], 1)
        refreshed, _ = self.run_profile()
        self.assertEqual(refreshed["opened"], 0)
        self.assertEqual(refreshed["reused"], 2)
        self.assertEqual(refreshed["removed"], 1)
        self.assertEqual(refreshed["deferred"], 0)

    def test_missing_at_stat_defers_cached_evidence_and_keeps_scanning(self):
        a = self.write_session("A", ["Cached early task"])
        b = self.write_session("B", ["Stale B evidence"])
        self.run_profile()
        c = self.write_session("C", ["Late task must be indexed"])
        def ordered_inventory(root):
            yield a
            b.unlink()
            yield b
            yield c
        with patch.object(profile, "walk_jsonl", ordered_inventory):
            metrics, digest = self.run_profile()
        self.assertEqual(metrics["deferred"], 1)
        self.assertEqual(metrics["processed"], 1)
        self.assertEqual(digest["coverage"]["observed_occurrences"], 2)
        self.assertNotIn("Stale B evidence", json.dumps(digest))

    def test_missing_at_open_is_deferred_but_permission_and_disk_errors_abort(self):
        b = self.write_session("B", ["B task"])
        c = self.write_session("C", ["C task"])
        original_open = Path.open
        def disappear(candidate, *args, **kwargs):
            if candidate == b:
                raise FileNotFoundError(errno.ENOENT, "synthetic missing transcript")
            return original_open(candidate, *args, **kwargs)
        with patch.object(Path, "open", disappear), patch.object(profile, "walk_jsonl", return_value=iter((b, c))):
            metrics, digest = self.run_profile()
        self.assertEqual(metrics["deferred"], 1)
        self.assertEqual(digest["coverage"]["observed_occurrences"], 1)
        for error in (PermissionError(errno.EACCES, "synthetic permission error"), OSError(errno.EIO, "synthetic disk error")):
            with self.subTest(error=type(error).__name__):
                def fail(candidate, *args, **kwargs):
                    if candidate == b:
                        raise error
                    return original_open(candidate, *args, **kwargs)
                with patch.object(Path, "open", fail), self.assertRaises(type(error)):
                    self.run_profile()
                self.assertEqual(json.loads(self.output.read_text())["status"], "refresh_incomplete")

    def test_sqlite_failure_is_not_deferred(self):
        self.write_session("B", ["Synthetic database failure task"])
        with patch.object(profile.Indexer, "parse_entry", side_effect=sqlite3.OperationalError("synthetic SQLite failure")), self.assertRaises(sqlite3.OperationalError):
            self.run_profile()
        self.assertEqual(json.loads(self.output.read_text())["status"], "refresh_incomplete")

    def test_bounded_near_duplicates_frequency_and_rare_correction(self):
        base = "Implement the service deployment workflow with configuration validation automated regression testing database migration rollback support structured logging metrics health checks graceful shutdown resource limits release notes and operational documentation for the team request"
        for i in range(100):
            self.write_session(f"routine-{i}", [base + " " + str(i % 20)])
        correction = base + " 7. Actually, never upload customer records; use synthetic fixtures instead."
        self.write_session("correction", [correction])
        self.args.max_records = 8
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 101)
        self.assertEqual(metrics["coverage"]["exact_groups"], 21)
        self.assertLess(metrics["coverage"]["approximate_clusters"], 10)
        self.assertLessEqual(metrics["comparisons"], 48 * 21)
        self.assertLess(len(digest["evidence"]), 8)
        self.assertTrue(any(r["explicit_correction"] and "never upload" in r["user_prompt"] for r in digest["evidence"]))
        self.assertTrue(any(r["observed_frequency"] == 5 for r in digest["evidence"]))

    def test_hot_bucket_comparison_cap_and_correction_survives(self):
        base = "Develop reliable transactional scheduling with worker pools durable queues locking fairness retry handling recovery testing observability capacity planning and operational documentation"
        for i in range(240):
            self.write_session(f"hot-{i}", [base + f" variant {i}"])
        self.write_session("rare-hot-correction", [base + " variant 1. Actually, never silently discard a failed job; preserve its recovery evidence."])
        # Force deterministic signature collisions for dissimilar synthetic topics,
        # testing bucket saturation separately from normal near-duplicate quality.
        for i in range(80):
            self.write_session(f"collision-{i}", [" ".join(f"topic{i}token{j}" for j in range(20))])
        original_features = profile.summarize_features
        def collide(sample):
            features = json.loads(original_features(sample))
            features["signature"] = ["hot"] * 8
            return profile.json_text(features)
        self.args.max_records = 8
        with patch.object(profile, "summarize_features", collide):
            metrics, digest = self.run_profile()
        self.assertGreater(metrics["comparisons"], 100)
        self.assertLessEqual(metrics["max_comparisons_per_group"], 48)
        self.assertLessEqual(metrics["comparisons"], 48 * metrics["coverage"]["exact_groups"])
        self.assertGreater(metrics["coverage"]["approximate_clusters"], 50)
        self.assertTrue(any(row["explicit_correction"] for row in digest["evidence"]))

    def test_exact_duplicates_keep_time_strata_without_repeating_prompt_text(self):
        for month in range(1, 13):
            for topic in range(15):
                self.write_session(f"m{month}-t{topic}", [f"Study unique research domain {topic} with its validation protocol and boundary conditions"],
                                   month=f"2025-{month:02d}", project=f"/synthetic/project-{topic % 5}")
        self.args.max_records = 12
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["months"], 12)
        self.assertGreaterEqual(digest["selected"]["months"], 10)
        self.assertEqual(len({r["evidence_id"] for r in digest["evidence"]}), len(digest["evidence"]))

    def test_diverse_projects_months_topics_with_hard_output_budgets(self):
        topics = ["marine ecology coral restoration", "compiler register allocation", "urban park landscape architecture", "cardiac imaging segmentation", "orchestral score harmony", "solar battery charge controller"]
        for i in range(24):
            self.write_session(str(i), [f"Explore {topics[i % 6]} with scenario {i}; include its requirements and a validation plan."],
                               project=f"/synthetic/project-{i % 8}", month=f"2025-{i % 12+1:02d}")
        self.args.max_records = 12
        self.args.max_digest_chars = 11000
        metrics, digest = self.run_profile()
        self.assertLessEqual(len(digest["evidence"]), 12)
        self.assertLessEqual(len(self.output.read_text()), 11000)
        self.assertGreaterEqual(digest["selected"]["projects"], 6)
        self.assertGreaterEqual(digest["selected"]["months"], 6)
        self.assertGreaterEqual(digest["selected"]["clusters"], 4)

    def test_date_filter_applies_to_representative_not_just_group_span(self):
        self.write_session("old", ["Same normalized request"], month="2024-01")
        self.write_session("new", ["Same normalized request"], month="2026-01")
        self.args.until = "2025-01-01"
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["coverage"]["observed_occurrences"], 1)
        self.assertTrue(digest["evidence"][0]["last_seen"].startswith("2024-01"))

    def test_offset_dates_are_filtered_in_utc_and_exception_signals_retained(self):
        path = self.write_session("offset", ["No, retain the exceptional fallback instead."])
        content = path.read_text().replace("2026-01-15T12:00:00Z", "2026-01-01T00:30:00+02:00")
        path.write_text(content)
        self.args.until = "2026-01-01"
        _, digest = self.run_profile()
        self.assertEqual(len(digest["evidence"]), 1)
        self.assertTrue(digest["evidence"][0]["explicit_correction"])
        self.assertTrue(digest["evidence"][0]["sample_timestamp"].startswith("2025-12-31"))

    def test_progress_heartbeat_and_phases_have_counts_not_content_or_paths(self):
        self.write_session("private", ["PRIVATE CONTENT that must not appear in progress" for _ in range(15)], project="/PRIVATE/PATH")
        stream = io.StringIO()
        reporter = profile.Progress(interval=0.002, stream=stream)
        def slow_commit(indexer):
            time.sleep(0.008)
        self.run_profile(progress=reporter, on_commit=slow_commit)
        progress = stream.getvalue()
        for phase in ("scan", "scan-complete", "group", "select", "complete"):
            self.assertIn(phase + ":", progress)
        self.assertGreater(progress.count("[distill] scan:"), 2)
        for value in ("processed=", "reused=", "changed=", "elapsed="):
            self.assertIn(value, progress)
        self.assertNotIn("PRIVATE", progress)
        self.assertNotIn(str(self.root), progress)
        self.assertNotIn("ETA", progress)

    def test_cli_stdout_json_quiet_and_private_output_permissions(self):
        self.write_session("one", ["Private synthetic prompt"])
        home = self.root / "home"
        home.mkdir()
        command = [sys.executable, str(REPO / "scripts" / "profile_history.py"), "--omp-sessions-dir", str(self.sessions),
                   "--cache", str(self.cache), "--output", str(self.output)]
        env = {"HOME": str(home), "PATH": os.defpath}
        first = subprocess.run(command, env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["opened"], 1)
        self.assertLessEqual(len(first.stderr.splitlines()), 6)
        self.assertNotIn("Private", first.stdout + first.stderr)
        second = subprocess.run(command + ["--quiet"], env=env, capture_output=True, text=True, timeout=20)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(second.stderr, "")
        self.assertEqual(json.loads(second.stdout)["opened"], 0)
        self.assertEqual(self.cache.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.output.stat().st_mode & 0o777, 0o600)

    def test_branch_ancestry_and_tools_not_physical_siblings(self):
        path = self.write_session("tree", ["First task"])
        with path.open("a") as handle:
            for row in [
                {"type": "message", "id": "sibling", "parentId": "u0", "message": {"role": "assistant", "content": [{"type": "thinking", "text": "HIDDEN"}, {"type": "text", "text": "WRONG SIBLING"}]}},
                {"type": "message", "id": "tool", "parentId": "a0", "message": {"role": "toolResult", "content": "TOOL PSEUDOPROMPT"}},
                {"type": "message", "id": "followup", "parentId": "tool", "message": {"role": "user", "content": "Actually, adjust the first task."}},
            ]:
                handle.write(json.dumps(row) + "\n")
        _, digest = self.run_profile()
        self.assertEqual(len(digest["evidence"]), 2)
        correction = next(r for r in digest["evidence"] if r["explicit_correction"])
        self.assertEqual(correction["previous_agent_reply"], "Reply 0")
        self.assertNotIn("HIDDEN", json.dumps(digest))
        self.assertNotIn("TOOL PSEUDOPROMPT", json.dumps(digest))

    def test_empty_history_and_oversized_lines(self):
        path = self.write_session("empty", [])
        with path.open("a") as handle:
            handle.write("x" * (profile.LINE_LIMIT + 10) + "\n")
        metrics, digest = self.run_profile()
        self.assertEqual(metrics["oversized"], 1)
        self.assertEqual(digest["evidence"], [])


if __name__ == "__main__":
    unittest.main()
