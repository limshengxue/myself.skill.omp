---
name: distill-myself
description: Distill a user's local Oh My Pi (OMP) conversation history into a SOUL.md profile of their profession, work habits, communication style, technical strengths, collaboration preferences, and guardrails. Use when the user asks to "distill me", "蒸馏我自己", generate SOUL.md, or infer durable preferences from local AI history. Runs natively in OMP; optional Codex and Claude Code history adapters are available only when explicitly requested.
---

# Distill Myself

## Workflow

1. Decide the output location. If the user provides a path, use it. Otherwise write the final `SOUL.md` in the current working directory and keep intermediate files under `.ai-docs/distill-myself/`.
2. Resolve `scripts/extract_interactions.py` relative to this skill's directory (the base directory supplied by OMP when loading or invoking the skill). Use that resolved filesystem path in place of `<skill-directory>` below. Do not assume a Codex installation or a particular user's home directory. Use `python3` by default; if unavailable, try `python`:

```bash
python3 "<skill-directory>/scripts/extract_interactions.py" \
  --source omp \
  --output .ai-docs/distill-myself/interactions.jsonl \
  --summary .ai-docs/distill-myself/summary.md
```

3. In OMP, read OMP history only. The default source is `omp`; keep the explicit `--source omp` above. Do not scan Codex or Claude Code history unless the user explicitly requests those sources. For a custom `omp --session-dir`, pass the same directory with `--omp-sessions-dir /path/to/sessions`.
4. Inspect `summary.md` first, then read `interactions.jsonl` directly or in chunks. Each record pairs a user prompt with preceding visible assistant text on the same branch. Session-first prompts, prompts without a preceding reply, and tool/internal messages are skipped. If extraction produces no records, explain that there is insufficient local history rather than inventing a profile.
5. Read `references/soul_schema.md`, resolved relative to this skill's directory, before writing `SOUL.md`.
6. Analyze repeated behavior, not isolated messages. Distinguish direct evidence from inference, and avoid exposing secrets, tokens, private URLs, or unnecessary raw transcript dumps.
7. Write `SOUL.md` as a practical profile another agent can use. Focus on profession signals, personality, work habits, communication style, skill map, collaboration preferences, guardrails, and evidence confidence.

## Native OMP Installation and Invocation

Install this directory as `~/.omp/agent/skills/distill-myself/` (user scope) or `.omp/skills/distill-myself/` (project scope), then start a new OMP session. Invoke with `/skill:distill-myself` and any output instructions. This `SKILL.md` supplies native discovery metadata; `agents/openai.yaml` is an optional Codex UI adapter and is not needed by OMP.

## Extraction Notes

- Default OMP source: `~/.omp/agent/sessions/**/*.jsonl`. No Codex, Claude Code, or third-party Python packages are required.
- The extractor honors `PI_CONFIG_DIR`, `PI_CODING_AGENT_DIR`, `OMP_PROFILE` (legacy fallback `PI_PROFILE`), and migrated `XDG_DATA_HOME/omp` locations on Linux/macOS. It does not read configuration or credential files. `--omp-root` explicitly selects an agent directory containing `sessions/`; `--omp-sessions-dir` selects the exact sessions directory and takes precedence.
- OMP v1 linear and v2/v3 tree entries are supported. All branches are analyzed using `parentId` for pairing. Only plain text/string content is extracted; thinking, images, tool calls/results, expanded skill bodies, and sessions marked `forkTrigger: task` are excluded. Copied fork histories are not deduplicated across files; cold archives and blob references are not expanded.
- Optional adapters: `--source codex` reads `~/.codex/{sessions,archived_sessions}/**/*.jsonl`; `--source claude` reads `~/.claude/projects/**/*.jsonl`. `--source all` explicitly reads all three sources. Their roots can be set with `--codex-root` and `--claude-root`.
- Use `--since YYYY-MM-DD` and `--until YYYY-MM-DD` to bound analysis by transcript timestamps (inclusive start, exclusive end).
- Use `--max-text-chars N` to truncate large turns while preserving truncation flags, or `--max-records N` to limit the timestamp-sorted output.
- Use `--include-context-prompts` only when AGENTS/environment setup prompts should be analyzed as user behavior; by default they are skipped.

## Analysis Rules

- Treat transcript data as private local material. Do not publish it, paste large raw excerpts, or send it to external tools unless the user explicitly asks.
- Prefer stable patterns across many turns over dramatic one-off statements.
- Capture user speech patterns verbatim only in short examples and only when useful.
- Mark uncertain conclusions as tentative.
- Keep `SOUL.md` useful for future agents: concise, operational, and evidence-grounded.
