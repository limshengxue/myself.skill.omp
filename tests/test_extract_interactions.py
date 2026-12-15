"""Synthetic fixtures only. No test reads the invoking user's history or credentials."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "extract_interactions.py"
spec = importlib.util.spec_from_file_location("extract_interactions", SCRIPT)
extractor = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = extractor
spec.loader.exec_module(extractor)


def header(version=3, **extra):
    return {"type": "session", "version": version, "id": "synthetic-session", "cwd": "/synthetic/project", **extra}


def entry(entry_id, parent_id, role, content, day="02"):
    return {
        "type": "message", "id": entry_id, "parentId": parent_id,
        "timestamp": f"2026-01-{day}T12:00:00Z",
        "message": {"role": role, "content": content},
    }


def text(value):
    return [{"type": "text", "text": value}]


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="distill-myself-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.project = self.root / "project"
        self.home.mkdir()
        self.project.mkdir()
        # An allowlist, never a copy of the caller's provider keys or agent settings.
        self.env = {
            "HOME": str(self.home), "PATH": os.defpath, "LANG": "C.UTF-8",
            "TMPDIR": str(self.root), "NO_COLOR": "1", "TERM": "dumb",
        }

    def write(self, path, rows):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
        return path

    def fixture(self, rows=None, base=None):
        return self.write((base or self.home / ".omp" / "agent" / "sessions") / "--synthetic--" / "session.jsonl", rows or [
            header(), entry("u1", None, "user", "First prompt"),
            entry("a1", "u1", "assistant", text("A visible reply")),
            entry("u2", "a1", "user", text("Keep it concise, please.")),
        ])

    def run_cli(self, *args, script=SCRIPT):
        result = subprocess.run(
            [sys.executable, str(script), "--output", "interactions.jsonl", "--summary", "summary.md", *args],
            cwd=self.project, env=self.env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [json.loads(line) for line in (self.project / "interactions.jsonl").read_text().splitlines()]
        return rows, (self.project / "summary.md").read_text(), result.stdout

    def test_documented_entry_point_in_clean_omp_only_home(self):
        installed = self.home / ".omp" / "agent" / "skills" / "distill-myself"
        shutil.copytree(REPO / "scripts", installed / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
        self.fixture()
        rows, summary, output = self.run_cli("--source", "omp", script=installed / "scripts" / SCRIPT.name)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source"], "omp")
        self.assertEqual(rows[0]["session_id"], "synthetic-session")
        self.assertEqual(rows[0]["source_message_id"], "u2")
        self.assertEqual(rows[0]["cwd"], "/synthetic/project")
        self.assertEqual(rows[0]["turn_index"], 2)
        self.assertIn("Files scanned: 1", summary)
        self.assertIn("Extracted 1 records from 1 files.", output)
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".claude").exists())

    def compatibility_fixtures(self):
        self.write(self.home / ".codex" / "sessions" / "synthetic.jsonl", [
            {"type": "session_meta", "payload": {"id": "synthetic-codex", "cwd": "/synthetic/codex"}},
            *[{"type": "response_item", "timestamp": "2026-01-02T12:00:00Z", "payload": {
                "type": "message", "role": role, "content": [{"type": "text", "text": value}],
            }} for role, value in [("user", "First"), ("assistant", "Codex reply"), ("user", "Codex follow-up")]],
        ])
        self.write(self.home / ".claude" / "projects" / "synthetic.jsonl", [
            {"type": role, "sessionId": "synthetic-claude", "timestamp": "2026-01-02T12:00:00Z",
             "message": {"role": role, "content": text(value)}}
            for role, value in [("user", "First"), ("assistant", "Claude reply"), ("user", "Claude follow-up")]
        ])

    def test_default_and_explicit_omp_never_scan_compatibility_sources(self):
        self.fixture()
        self.compatibility_fixtures()
        for args in [(), ("--source", "omp")]:
            with self.subTest(args=args):
                rows, summary, _ = self.run_cli(*args)
                self.assertEqual([r["source"] for r in rows], ["omp"])
                self.assertIn("Files scanned: 1", summary)
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", [str(SCRIPT), "--output", "unused"]):
            args = extractor.parse_args()
            with patch.object(extractor, "discover_codex_files", side_effect=AssertionError("Codex scanned")), \
                 patch.object(extractor, "discover_claude_files", side_effect=AssertionError("Claude scanned")):
                self.assertEqual(len(extractor.parse_all(args).records), 1)

    def test_opt_in_compatibility_adapters_and_all(self):
        self.fixture()
        self.compatibility_fixtures()
        for source in ["codex", "claude", "all"]:
            with self.subTest(source=source):
                rows, summary, _ = self.run_cli("--source", source)
                expected = {"omp", "codex", "claude"} if source == "all" else {source}
                self.assertEqual({r["source"] for r in rows}, expected)
                self.assertEqual(len(rows), len(expected))
                self.assertIn(f"Files scanned: {len(expected)}", summary)

    def test_tree_pairing_uses_parents_not_physical_adjacency(self):
        path = self.fixture([
            {"type": "title", "title": "Synthetic title slot"}, header(),
            entry("u1", None, "user", "First"),
            entry("a1", "u1", "assistant", text("First branch reply")),
            entry("left", "a1", "user", "Left follow-up"),
            entry("left-answer", "left", "assistant", text("Left answer")),
            {"type": "compaction", "id": "compact", "parentId": "a1", "summary": "NOT USER PROSE"},
            entry("right", "compact", "user", "Right follow-up"),
            entry("new-root", None, "user", "New branch first prompt"),
            entry("orphan", "missing", "user", "No parent reply"),
            entry("left-next", "left-answer", "user", "Left next turn"),
            {"type": "reset_boundary", "id": "clear", "parentId": "left-answer"},
            entry("after-clear", "clear", "user", "New context, no preceding reply"),
        ])
        rows, bad = extractor.omp_records(path, False, 0)
        self.assertEqual(bad, 0)
        self.assertEqual([(r["user_prompt"], r["previous_agent_reply"], r["turn_index"]) for r in rows], [
            ("Left follow-up", "First branch reply", 2),
            ("Right follow-up", "First branch reply", 2),
            ("Left next turn", "Left answer", 3),
        ])

    def test_v2_v3_padded_title_and_legacy_header_first_layouts(self):
        for version in [2, 3]:
            for padded in [False, True]:
                with self.subTest(version=version, padded=padded):
                    path = self.fixture([header(version), entry("u1", None, "user", "First"),
                        entry("a1", "u1", "assistant", text("Expected ancestor")),
                        entry("sibling", "u1", "assistant", text("Unrelated sibling")),
                        entry("u2", "a1", "user", text("Follow-up")),
                    ])
                    if padded:
                        title = json.dumps({"type": "title", "title": "Synthetic title"})
                        slot = title.ljust(255) + "\n"
                        self.assertEqual(len(slot.encode("utf-8")), 256)
                        path.write_text(slot + path.read_text())
                    rows, bad = extractor.omp_records(path, False, 0)
                    self.assertEqual(bad, 0)
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0]["previous_agent_reply"], "Expected ancestor")

    def test_only_visible_text_and_real_user_prompts(self):
        path = self.fixture([
            header(), entry("u1", None, "user", "First"),
            entry("a1", "u1", "assistant", [*text("Visible"),
                {"type": "thinking", "thinking": "PRIVATE THOUGHT", "text": "DO NOT EXTRACT"},
                {"type": "toolCall", "name": "bash", "text": "TOOL CALL"}]),
            entry("tool", "a1", "toolResult", text("TOOL RESULT")),
            entry("a2", "tool", "assistant", text("Done")),
            entry("u2", "a2", "user", [*text("Real prompt"), {"type": "image", "data": "IMAGE"}]),
            entry("u3", "u2", "user", "Consecutive prompt"),
            entry("a3", "u3", "assistant", text("Another reply")),
            {"type": "custom_message", "id": "skill", "parentId": "a3", "attribution": "user",
             "customType": "skill-prompt", "content": "EXPANDED SKILL BODY"},
            entry("u4", "skill", "user", "No reply to skill yet"),
            entry("a4", "u4", "assistant", text("Before context")),
            entry("ctx", "a4", "user", "<environment_context>injected</environment_context>"),
            entry("u5", "ctx", "user", "Do not reuse old reply"),
            entry("a5", "u5", "assistant", text("Before legacy custom prompt")),
            {"type": "message", "id": "legacy-custom", "parentId": "a5", "message": {
                "role": "custom", "attribution": "user", "customType": "skill-prompt", "content": "EXPANDED LEGACY SKILL"}},
            entry("u6", "legacy-custom", "user", "No reply to legacy skill yet"),
        ])
        rows, _ = extractor.omp_records(path, False, 0)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["user_prompt"], "Real prompt")
        self.assertEqual(rows[0]["previous_agent_reply"], "Visible\n\nDone")
        included, _ = extractor.omp_records(path, True, 0)
        self.assertEqual(len(included), 2)

    def test_v1_linear_sessions_and_malformed_lines(self):
        path = self.fixture([header(version=1),
            {"type": "message", "message": {"role": "user", "content": "First"}},
            {"type": "message", "message": {"role": "assistant", "content": "Legacy reply"}},
            {"type": "message", "timestamp": "2026-01-02T12:00:00Z", "message": {"role": "user", "content": "Legacy follow-up"}},
        ])
        with path.open("a") as handle:
            handle.write('not-json\n[]\n42\nnull\n')
        rows, bad = extractor.omp_records(path, False, 0)
        self.assertEqual(bad, 4)
        self.assertEqual(rows[0]["previous_agent_reply"], "Legacy reply")
        self.assertEqual(rows[0]["turn_index"], 2)

    def test_image_only_user_turn_consumes_reply(self):
        path = self.fixture([header(), entry("a", None, "assistant", "Old reply"),
            entry("image", "a", "user", [{"type": "image", "data": "SYNTHETIC"}]),
            entry("u", "image", "user", "Consecutive prompt")])
        self.assertEqual(extractor.omp_records(path, False, 0)[0], [])

    def test_task_sessions_and_foreign_jsonl_are_not_user_history(self):
        self.fixture([header(forkTrigger="task"), entry("a", None, "assistant", "Agent reply"),
                      entry("u", "a", "user", "Agent-authored task")])
        self.write(self.home / ".omp" / "agent" / "sessions" / "foreign.jsonl", [
            entry("a", None, "assistant", "Foreign"), entry("u", "a", "user", "Not an OMP session")])
        rows, _, _ = self.run_cli()
        self.assertEqual(rows, [])

    def test_filters_limits_and_summary(self):
        self.fixture([header(), entry("a", None, "assistant", "A long reply", "01"),
            entry("u1", "a", "user", "Older follow-up", "01"),
            entry("a2", "u1", "assistant", "Another long reply", "02"),
            entry("u2", "a2", "user", "Newest follow-up", "02"),
            entry("a3", "u2", "assistant", "Last reply", "03"),
            entry("u3", "a3", "user", "Excluded follow-up", "03")])
        rows, summary, _ = self.run_cli("--since", "2026-01-02", "--until", "2026-01-03", "--max-text-chars", "7", "--max-records", "1")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_message_id"], "u2")
        self.assertTrue(rows[0]["user_prompt_truncated"])
        self.assertTrue(rows[0]["previous_agent_reply_truncated"])
        self.assertIn("- omp: 1", summary)

    def test_explicit_roots_and_custom_session_dir_precedence(self):
        self.fixture(base=self.root / "custom-agent" / "sessions")
        rows, _, _ = self.run_cli("--omp-root", str(self.root / "custom-agent"))
        self.assertEqual(len(rows), 1)
        rows, _, _ = self.run_cli("--omp-root", str(self.root / "absent"), "--omp-sessions-dir", str(self.root / "custom-agent" / "sessions"))
        self.assertEqual(len(rows), 1)

    def test_agent_directory_and_profile_environment(self):
        for extra, base in [
            ({"PI_CODING_AGENT_DIR": str(self.root / "agent")}, self.root / "agent" / "sessions"),
            ({"PI_CONFIG_DIR": ".custom-omp"}, self.home / ".custom-omp" / "agent" / "sessions"),
            ({"OMP_PROFILE": "work", "PI_CODING_AGENT_DIR": str(self.root / "ignored")}, self.home / ".omp" / "profiles" / "work" / "agent" / "sessions"),
            ({"PI_PROFILE": "legacy"}, self.home / ".omp" / "profiles" / "legacy" / "agent" / "sessions"),
        ]:
            with self.subTest(extra=extra), patch.dict(os.environ, {**self.env, **extra}, clear=True):
                self.assertEqual(extractor.default_omp_sessions_dir(), base)

    @unittest.skipUnless(sys.platform in {"linux", "darwin"}, "OMP XDG support on Linux/macOS")
    def test_migrated_xdg_and_explicit_agent_precedence(self):
        xdg = self.root / "data"
        (xdg / "omp").mkdir(parents=True)
        self.env["XDG_DATA_HOME"] = str(xdg)
        self.fixture(base=xdg / "omp" / "sessions")
        rows, _, _ = self.run_cli()
        self.assertEqual(len(rows), 1)
        with patch.dict(os.environ, {**self.env, "PI_CODING_AGENT_DIR": str(self.root / "custom")}, clear=True):
            self.assertEqual(extractor.default_omp_sessions_dir(), self.root / "custom" / "sessions")
        with patch.dict(os.environ, {**self.env, "OMP_PROFILE": "work"}, clear=True):
            self.assertEqual(extractor.default_omp_sessions_dir(), self.home / ".omp" / "profiles" / "work" / "agent" / "sessions")
            (xdg / "omp" / "profiles" / "work").mkdir(parents=True)
            self.assertEqual(extractor.default_omp_sessions_dir(), xdg / "omp" / "profiles" / "work" / "sessions")

    def test_empty_home_creates_empty_outputs(self):
        rows, summary, output = self.run_cli()
        self.assertEqual(rows, [])
        self.assertIn("Files scanned: 0", summary)
        self.assertIn("Extracted 0 records", output)

    @unittest.skipUnless(os.environ.get("OMP_BINARY"), "set OMP_BINARY to check actual native discovery")
    def test_actual_omp_native_discovery_and_documented_script(self):
        binary = str(Path(os.environ["OMP_BINARY"]).resolve())
        for scope in ["user", "project"]:
            with self.subTest(scope=scope):
                installed = ((self.home / ".omp" / "agent") if scope == "user" else (self.project / ".omp")) / "skills" / "distill-myself"
                installed.mkdir(parents=True)
                shutil.copy2(REPO / "SKILL.md", installed / "SKILL.md")
                shutil.copytree(REPO / "scripts", installed / "scripts", ignore=shutil.ignore_patterns("__pycache__"))
                shutil.copytree(REPO / "references", installed / "references")
                # Deliberately omit agents/openai.yaml and all Codex/Claude directories.
                listed = subprocess.run([binary, "skill", "list", "--json"], cwd=self.project, env=self.env,
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(listed.returncode, 0, listed.stderr)
                data = json.loads(listed.stdout)
                self.assertEqual(data["warnings"], [])
                skill = next(s for s in data["skills"] if s["name"] == "distill-myself")
                self.assertEqual(Path(skill["baseDir"]), installed)
                self.assertFalse(skill["hide"])
                read = subprocess.run([binary, "read", "skill://distill-myself"], cwd=self.project, env=self.env,
                                      capture_output=True, text=True, timeout=30)
                self.assertEqual(read.returncode, 0, read.stderr)
                self.assertIn("--source omp", read.stdout)
                schema = subprocess.run([binary, "read", "skill://distill-myself/references/soul_schema.md"],
                                        cwd=self.project, env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(schema.returncode, 0, schema.stderr)
                self.assertIn("SOUL", schema.stdout)
                self.fixture()
                rows, _, _ = self.run_cli("--source", "omp", script=Path(skill["baseDir"]) / "scripts" / SCRIPT.name)
                self.assertEqual(len(rows), 1)
                # The default skill now uses the scalable profile entry point.
                command = [sys.executable, str(Path(skill["baseDir"]) / "scripts" / "profile_history.py"),
                           "--source", "omp", "--output", "digest.json", "--cache", f"{scope}-cache.sqlite3"]
                profiled = subprocess.run(command, cwd=self.project, env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(profiled.returncode, 0, profiled.stderr)
                self.assertEqual(json.loads(profiled.stdout)["opened"], 1)
                digest = json.loads((self.project / "digest.json").read_text())
                self.assertEqual(digest["status"], "complete")
                self.assertEqual(digest["coverage"]["observed_occurrences"], 2)
                self.assertTrue(any(r["previous_agent_reply"] is None for r in digest["evidence"]))
                refreshed = subprocess.run(command, cwd=self.project, env=self.env, capture_output=True, text=True, timeout=30)
                self.assertEqual(refreshed.returncode, 0, refreshed.stderr)
                self.assertEqual(json.loads(refreshed.stdout)["opened"], 0)
                self.assertFalse((self.home / ".codex").exists())
                self.assertFalse((self.home / ".claude").exists())
                shutil.rmtree(installed)


    @unittest.skipUnless(os.environ.get("OMP_BINARY"), "set OMP_BINARY to check actual slash invocation")
    def test_actual_omp_slash_invocation_with_keyless_loopback_stub(self):
        """Verify CLI slash expansion; the stub is not a model or a profile-quality test."""
        installed = self.home / ".omp" / "agent" / "skills" / "distill-myself"
        installed.mkdir(parents=True)
        shutil.copy2(REPO / "SKILL.md", installed / "SKILL.md")
        captured = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                captured.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for delta, finish in [({"role": "assistant", "content": "SYNTHETIC_INVOCATION_OK"}, None), ({}, "stop")]:
                    chunk = {"id": "synthetic", "object": "chat.completion.chunk", "created": 0, "model": "fixture",
                             "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                    self.wfile.write(("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        agent_dir = self.home / ".omp" / "agent"
        (agent_dir / "models.yml").write_text(f"""providers:
  local-fixture:
    baseUrl: http://127.0.0.1:{server.server_port}/v1
    api: openai-completions
    auth: none
    models:
      - id: fixture
        name: Synthetic fixture
        reasoning: false
        input: [text]
        contextWindow: 128000
        maxTokens: 64
""")
        binary = str(Path(os.environ["OMP_BINARY"]).resolve())
        result = subprocess.run([
            binary, "--model", "local-fixture/fixture", "--thinking", "off", "--no-session", "--no-tools",
            "--no-extensions", "--no-context-files", "--no-rules", "--offline", "--no-title", "-p",
            "/skill:distill-myself Synthetic invocation argument",
        ], cwd=self.project, env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("SYNTHETIC_INVOCATION_OK", result.stdout)
        self.assertTrue(captured, "OMP never reached the loopback fixture")
        sent = json.dumps(captured[0]["messages"])
        self.assertIn("--source omp", sent)
        self.assertIn("profile_history.py", sent)
        self.assertIn("digest.json", sent)
        self.assertIn(str(installed), sent)
        self.assertIn("Synthetic invocation argument", sent)
        self.assertNotIn("name: distill-myself", sent)  # Frontmatter was stripped by OMP.
        self.assertFalse((self.home / ".codex").exists())
        self.assertFalse((self.home / ".claude").exists())


if __name__ == "__main__":
    unittest.main()
