#!/usr/bin/env python3
"""Reproducible synthetic-only benchmark; runs the public profile CLI twice."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

TOPICS = [
    "compiler register allocation and intermediate representation",
    "marine ecology coral reef restoration and water quality",
    "solar battery charging firmware and embedded controllers",
    "orchestral composition harmony and score notation",
    "landscape architecture accessible public parks and native trees",
    "medical image segmentation evaluation on synthetic phantoms",
    "database query planning indexes and transaction isolation",
    "robotics path planning obstacle avoidance and simulation",
    "ceramic materials thermal conductivity and laboratory analysis",
    "distributed systems message delivery retries and observability",
    "language learning phonetics listening and vocabulary",
    "climate modelling rainfall seasonal trends and uncertainty",
    "satellite telemetry antenna orientation and signal processing",
    "museum exhibition historical research and public education",
    "mechanical CAD tolerances fixtures and manufacturing",
    "game design level progression accessibility and play testing",
    "statistical inference Bayesian priors and posterior calibration",
    "network routing congestion control and packet diagnostics",
    "agricultural irrigation soil moisture and crop experiments",
    "document editing publication layout references and typography",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sessions", type=int, default=100000)
    parser.add_argument("--workspace", help="Explicit new/empty synthetic workspace; otherwise temporary.")
    args = parser.parse_args()
    if args.sessions < 1:
        parser.error("sessions must be positive")
    temp = tempfile.TemporaryDirectory(prefix="omp-profile-benchmark-") if not args.workspace else None
    root = Path(args.workspace).absolute() if args.workspace else Path(temp.name)
    root.mkdir(parents=True, exist_ok=True)
    if any(root.iterdir()):
        parser.error("benchmark workspace must be empty")
    sessions, home = root / "sessions", root / "home"
    sessions.mkdir()
    home.mkdir()
    generated = time.perf_counter()
    for i in range(args.sessions):
        bucket = sessions / f"bucket-{i // 1000:03d}"
        bucket.mkdir(exist_ok=True)
        project, month, topic = i % 20, (i // 20) % 12 + 1, i % len(TOPICS)
        # 4 request variants/topic, 12 months, repeated projects; 10 independent corrections.
        prompt = f"Please investigate {TOPICS[topic]} and produce requirements, implementation notes, test cases, and a concise review checklist for scenario {(i // 240) % 4}."
        if i % 10000 == 9999:
            prompt += f" Actually, stop repeating the previous assumption; preserve the rare exception number {i // 10000} and never upload raw records."
        stamp = f"2025-{month:02d}-15T12:00:00Z"
        rows = [{"type": "session", "version": 3, "id": f"synthetic-{i}", "cwd": f"/synthetic/project-{project}"},
                {"type": "message", "id": "u", "parentId": None, "timestamp": stamp, "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}]
        (bucket / f"{i:06d}.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    generation_seconds = time.perf_counter() - generated
    command = [sys.executable, str(Path(__file__).with_name("profile_history.py")), "--source", "omp", "--omp-sessions-dir", str(sessions),
               "--cache", str(root / "cache.sqlite3"), "--output", str(root / "digest.json")]
    env = {"HOME": str(home), "PATH": os.defpath, "LANG": "C.UTF-8"}
    reports = []
    for label in ("first", "refresh"):
        start = time.perf_counter()
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=1800)
        # Only safe phase/counter progress is relayed, never fixture paths or contents.
        sys.stderr.write(result.stderr)
        if result.returncode:
            raise RuntimeError("synthetic benchmark CLI failed")
        metrics = json.loads(result.stdout)
        reports.append({"run": label, "wall_seconds": round(time.perf_counter()-start, 3), **metrics})
    digest = json.loads((root / "digest.json").read_text())
    selected_topics = len({next((i for i, topic in enumerate(TOPICS) if topic in row["user_prompt"]), -1) for row in digest["evidence"]})
    report = {"sessions": args.sessions, "generation_seconds": round(generation_seconds, 3),
              "measurement": "Fresh CLI subprocess per run; wall=perf_counter around subprocess.run; peak RSS=resource.getrusage(RUSAGE_SELF).ru_maxrss in child, KiB on Linux; no page-cache flush.",
              "runs": reports, "selected_synthetic_topics": selected_topics}
    print(json.dumps(report, indent=2))
    if temp:
        temp.cleanup()


if __name__ == "__main__":
    main()
