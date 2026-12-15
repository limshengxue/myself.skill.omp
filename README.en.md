<div align="center">

# myself.skill.omp

与其放纵AI，不如蒸馏自己！

</div>

`myself.skill.omp` runs natively in [Oh My Pi (OMP)](https://github.com/can1357/oh-my-pi). It extracts user prompts and preceding assistant replies from local OMP history, then guides OMP to write a practical `SOUL.md` profile: profession signals, work habits, communication style, technical strengths, collaboration preferences, and guardrails. Codex and Claude Code are optional history adapters, not dependencies.

This repository contains only the skill implementation, synthetic tests, and the profile schema. It contains no personal transcripts or generated profiles.

## Installation in OMP

Requirements: OMP and Python 3.10+ (standard library only). Install in OMP's native user skills directory:

```bash
mkdir -p ~/.omp/agent/skills
git clone https://github.com/limshengxue/myself.skill.omp.git ~/.omp/agent/skills/distill-myself
```

Or install for one project by cloning into `.omp/skills/distill-myself`. If already cloned elsewhere, copy the repository into either location, keeping `SKILL.md`, `scripts/`, and `references/` together. For a named OMP profile or a custom agent directory, use that profile/agent directory's `skills/distill-myself` instead.

Start a new OMP session after installation. With skill commands enabled (the default), invoke:

```text
/skill:distill-myself Analyze my local OMP history and write SOUL.md in the current directory.
```

You can also ask OMP to use the `distill-myself` skill in ordinary language. OMP discovers the root `SKILL.md`; it does not need the optional Codex metadata in `agents/openai.yaml`.

## Scalable profiling (default)

The skill resolves its script relative to the installed skill directory. Run the same entry point yourself:

```bash
python3 ~/.omp/agent/skills/distill-myself/scripts/profile_history.py \
  --source omp \
  --cache .ai-docs/distill-myself/cache.sqlite3 \
  --output .ai-docs/distill-myself/digest.json
```

The first run streams all eligible OMP files into SQLite in small transaction batches. It includes genuine first prompts and one-turn sessions, with `previous_agent_reply: null` when no reply exists. Interrupted runs resume committed per-file byte checkpoints. Refreshes stat the full inventory, reuse persistent fingerprints/excerpts for unchanged files without opening their transcripts, and invalidate changed/vanished evidence. Verified mutation/disappearance races defer only that file, exclude its evidence and report `coverage.deferred_files`; other files finish. The next run retries it from the beginning if present, or removes it if still absent. Permission, disk and SQLite failures remain fatal. Keep the cache between runs; one process should use a cache at a time.

OMP analyzes **only the bounded digest**, not the raw history or database. Defaults are at most **64 records and 48,000 serialized Unicode characters**, including metadata. Normalized exact dedup keeps occurrence frequency separately; bounded MinHash buckets suppress near duplicates. Project/month alternatives, recency, and reserved explicit corrections preserve diverse work signals. Selection is approximate and cannot represent every project or exception under a fixed budget.

Progress goes to stderr: clear phases, processed/reused/changed/deferred counts and elapsed time; heartbeats default to 5 seconds in a TTY or 30 seconds when redirected. No transcript content, private paths, invented total or ETA appears there. Stdout is one JSON metrics object. Use `--quiet` to suppress progress or `--progress-interval SECONDS` to set the heartbeat. OMP should relay meaningful updates if its tool buffers output.

Useful options:

- Default history: `~/.omp/agent/sessions/**/*.jsonl`; OMP profile, agent-dir and migrated XDG defaults are honored without reading config/credential files.
- `--omp-root /path/to/agent` selects an agent directory; `--omp-sessions-dir /path/to/sessions` overrides defaults (use the latter for OMP's custom `--session-dir`).
- `--batch-size 250` controls transaction work units; `--cache` chooses the durable local index.
- `--max-records 64` (maximum 256) and `--max-digest-chars 48000` bound model-facing evidence. Characters are a text-budget proxy, not exact model tokens.
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD` select cached evidence with an inclusive start and exclusive end; they do not shorten the initial full inventory.
- `--include-context-prompts` keeps normally excluded AGENTS/environment prompts and invalidates previous parser checkpoints.

Branch-aware OMP v1/v2/v3 parsing excludes tool results, thinking, images, expanded skill bodies and task sessions. Inline text only; lines over 2 MiB are skipped and counted, and cold archives/blob references are not expanded. Metadata reuse is a fast path, not byte-identity verification. SQLite batching recovers committed work after interruption; it is not an independent power-loss guarantee. See [algorithm, bounds and benchmark](references/scalable_extraction.md).

## Optional compatibility adapters

The original `scripts/extract_interactions.py` raw exporter remains an explicit compatibility path. Its paired-turn contract still skips first prompts. Codex and Claude Code adapters remain opt-in:

```bash
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source codex --output interactions.jsonl
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source claude --output interactions.jsonl
```

Codex reads `~/.codex/sessions/` and `~/.codex/archived_sessions/`; Claude Code reads `~/.claude/projects/`. Override with `--codex-root` / `--claude-root`. `--source all` explicitly enables all three adapters. This changes the original upstream extractor's default from all sources to OMP only.

To invoke the skill from Codex, install the same directory under `~/.codex/skills/distill-myself` and use `$distill-myself`, naming the requested history source. For Claude Code, use `~/.claude/skills/distill-myself` and `/distill-myself`. These installations are independent of OMP.

## Output and privacy

`digest.json` contains coverage, budgets, selected counts and local evidence excerpts; it is the input for OMP's analysis using the unchanged `references/soul_schema.md`. Read it only after a successful command and `status: complete`. During a refresh the output is an empty `refresh_incomplete` marker so failed/interrupted updates do not leave stale evidence marked current. `SOUL.md` is written by OMP, not by the extractor.

The SQLite cache contains private local excerpts, identifiers, working directories and fingerprints. The default cache, digest and intermediate files live under ignored `.ai-docs/`; custom paths must also be kept private and out of version control. New cache/output files use owner-only permissions on POSIX. Remove the cache when you want to discard indexed history; a fresh cache path forces a new scan. Extraction requires no network or model credentials. Analysis runs in your configured OMP model session.

Observed frequency counts entries, including copied fork histories; it does not establish independent confirmations. No selected evidence means insufficient history, not permission to invent a profile.

## Verification

Tests use generated fixtures only: original source isolation/compatibility, batched resume, zero-read refresh, updates/removals, branch pairing, first prompts, temporal diversity, hot-bucket comparison caps, rare corrections, budgets, and progress privacy:

```bash
python3 -m unittest discover -s tests -v
```

Optionally supply an installed OMP binary. Separate checks verify native discovery/skill URIs, execute the documented extractor, and exercise `/skill:distill-myself` through the real CLI against a keyless loopback stub. The stub checks invocation wiring, not model analysis or profile quality:

```bash
OMP_BINARY=/absolute/path/to/omp python3 -m unittest discover -s tests -v
```

A reproducible synthetic 100,000-session benchmark runs the same profile CLI twice:

```bash
python3 scripts/benchmark_profile.py --sessions 100000
```

It reports subprocess wall time, child peak RSS, opened/reused counts and selected project/month/topic diversity. See [measurement details and limitations](references/scalable_extraction.md).

Session and skill formats were checked against OMP v19.4.8 docs; native smoke checks passed with OMP v19.6.1. Format references: [OMP skills](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/skills.md), [OMP sessions](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/session.md), and [OMP path resolution](https://github.com/can1357/oh-my-pi/blob/main/packages/utils/src/dirs.ts).

中文说明：[README.md](README.md)
