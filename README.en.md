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

## Extraction

The skill resolves its script relative to the skill directory. For the default user installation, you can run the same extraction yourself:

```bash
python3 ~/.omp/agent/skills/distill-myself/scripts/extract_interactions.py \
  --source omp \
  --output .ai-docs/distill-myself/interactions.jsonl \
  --summary .ai-docs/distill-myself/summary.md
```

Omitting `--source` also selects **OMP only**. The OMP workflow never automatically scans Codex or Claude Code history.

- Default history: `~/.omp/agent/sessions/**/*.jsonl`.
- `PI_CONFIG_DIR`, `PI_CODING_AGENT_DIR`, `OMP_PROFILE` (or legacy `PI_PROFILE`), and migrated `XDG_DATA_HOME/omp` locations on Linux/macOS are honored without reading config or credential files.
- `--omp-root /path/to/agent` selects an agent directory containing `sessions/`.
- `--omp-sessions-dir /path/to/sessions` overrides both root and environment defaults. Use it with OMP's custom `--session-dir`.
- `--since YYYY-MM-DD` / `--until YYYY-MM-DD` select an inclusive start and exclusive end.
- `--max-text-chars N` truncates large prompt/reply fields; `--max-records N` limits the sorted output.
- `--include-context-prompts` keeps AGENTS/environment setup prompts, which are normally excluded.

The parser supports OMP v1 linear sessions and v2/v3 tree sessions. It pairs turns through `parentId` across all branches, skips first-turn and unanswered/consecutive user prompts, and excludes thinking, images, tool calls/results, internal messages, expanded skill bodies, and sessions marked `forkTrigger: task`. It reads inline text only: cold archives and blob references are not expanded, and copied fork histories are not deduplicated across files.

## Optional compatibility adapters

Existing Codex and Claude Code extraction remains available by explicit request:

```bash
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source codex --output interactions.jsonl
python3 /path/to/distill-myself/scripts/extract_interactions.py \
  --source claude --output interactions.jsonl
```

Codex reads `~/.codex/sessions/` and `~/.codex/archived_sessions/`; Claude Code reads `~/.claude/projects/`. Override with `--codex-root` / `--claude-root`. `--source all` explicitly enables all three adapters. This changes the original upstream extractor's default from all sources to OMP only.

To invoke the skill from Codex, install the same directory under `~/.codex/skills/distill-myself` and use `$distill-myself`, naming the requested history source. For Claude Code, use `~/.claude/skills/distill-myself` and `/distill-myself`. These installations are independent of OMP.

## Output and privacy

The extractor writes `interactions.jsonl` (source, session path/id, timestamp, branch turn index, preceding reply, user prompt) and optional `summary.md` (counts, timestamp range, working directories). OMP then reads `references/soul_schema.md` and writes `SOUL.md`. Extraction itself requires no model credentials or network access; profile analysis runs in your configured OMP model session. If no paired turns exist, the skill reports insufficient history.

Keep personal outputs local. `.ai-docs/`, `interactions.jsonl`, `summary.md`, and `SOUL.md` are ignored by Git. Review them before sharing; do not upload raw history without explicit permission.

## Verification

Tests use only generated fixtures in temporary homes, including an OMP-only home and synthetic Codex/Claude histories to verify source isolation and compatibility:

```bash
python3 -m unittest discover -s tests -v
```

Optionally supply an installed OMP binary. Separate checks verify native discovery/skill URIs, execute the documented extractor, and exercise `/skill:distill-myself` through the real CLI against a keyless loopback stub. The stub checks invocation wiring, not model analysis or profile quality:

```bash
OMP_BINARY=/absolute/path/to/omp python3 -m unittest discover -s tests -v
```

Session and skill formats were checked against OMP v19.4.8 docs; native smoke checks passed with OMP v19.6.1. Format references: [OMP skills](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/skills.md), [OMP sessions](https://github.com/can1357/oh-my-pi/blob/v19.4.8/docs/session.md), and [OMP path resolution](https://github.com/can1357/oh-my-pi/blob/main/packages/utils/src/dirs.ts).

中文说明：[README.md](README.md)
