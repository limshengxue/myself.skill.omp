#!/usr/bin/env python3
"""Extract user prompts and preceding agent replies from OMP, Codex, and Claude logs."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


CONTEXT_PROMPT_MARKERS = (
    "# AGENTS.md instructions for ",
    "<environment_context>",
)


@dataclass
class ExtractedMessage:
    role: str
    text: str
    timestamp: str | None
    session_id: str | None
    cwd: str | None
    message_id: str | None


@dataclass
class ParseResult:
    records: list[dict[str, Any]]
    files_scanned: int
    files_with_records: int
    skipped_bad_lines: int


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Extract user prompts and previous agent replies from local OMP transcripts (Codex/Claude adapters are opt-in)."
    )
    parser.add_argument("--source", choices=("omp", "all", "codex", "claude"), default="omp",
                        help="History source; defaults to OMP only. 'all' explicitly enables all adapters.")
    parser.add_argument("--omp-root", help="OMP agent directory; reads its sessions/ subtree.")
    parser.add_argument("--omp-sessions-dir", help="Exact OMP sessions directory (overrides --omp-root and environment defaults).")
    parser.add_argument("--codex-root", default=str(Path.home() / ".codex"))
    parser.add_argument("--claude-root", default=str(Path.home() / ".claude"))
    parser.add_argument("--output", required=True, help="Output JSONL path.")
    parser.add_argument("--summary", help="Optional Markdown summary path.")
    parser.add_argument("--since", help="Include records at or after YYYY-MM-DD.")
    parser.add_argument("--until", help="Include records before YYYY-MM-DD.")
    parser.add_argument("--max-text-chars", type=int, default=0, help="Truncate prompt/reply text to N chars. 0 keeps full text.")
    parser.add_argument("--max-records", type=int, default=0, help="Limit records after timestamp sorting. 0 keeps all.")
    parser.add_argument("--include-context-prompts", action="store_true", help="Keep AGENTS/environment setup prompts.")
    return parser.parse_args()


def iter_jsonl(path: Path) -> Iterable[tuple[int, dict[str, Any] | None]]:
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line_number, line in enumerate(handle, 1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
                yield line_number, obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                yield line_number, None


def text_from_content(content: Any, text_keys: tuple[str, ...]) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
                continue
            if not isinstance(item, dict):
                continue
            if item.get("type") in {"tool_result", "tool_use"}:
                continue
            for key in text_keys:
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    parts.append(value)
                    break
        return "\n\n".join(parts)
    if isinstance(content, dict):
        for key in text_keys:
            value = content.get(key)
            if isinstance(value, str):
                return value
    return ""


def clean_text(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return text.strip()


def looks_like_context_prompt(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    has_marker = any(marker in stripped for marker in CONTEXT_PROMPT_MARKERS)
    if not has_marker:
        return False
    without_blocks = re.sub(r"<environment_context>.*?</environment_context>", "", stripped, flags=re.S)
    without_blocks = re.sub(r"<INSTRUCTIONS>.*?</INSTRUCTIONS>", "", without_blocks, flags=re.S)
    without_blocks = re.sub(r"# AGENTS\.md instructions for .+?(?=\n\S|\Z)", "", without_blocks, flags=re.S)
    return not without_blocks.strip()


def looks_like_control_prompt(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    if stripped.startswith("[Request interrupted by user for tool use]"):
        return True
    if stripped.startswith("<command-name>") and "<command-message>" in stripped:
        return True
    if stripped.startswith("<local-command-stdout>") or stripped.startswith("<local-command-stderr>"):
        return True
    return False


def truncate_text(text: str, max_chars: int) -> tuple[str, bool]:
    if max_chars <= 0 or len(text) <= max_chars:
        return text, False
    return text[:max_chars].rstrip() + "\n[TRUNCATED]", True


def parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def date_bound(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def default_omp_sessions_dir() -> Path:
    """Match OMP's profile/agent-dir and migrated XDG data locations, without reading config or credentials."""
    config_root = Path.home() / (os.environ.get("PI_CONFIG_DIR") or ".omp")
    profile = os.environ.get("OMP_PROFILE", os.environ.get("PI_PROFILE", "")).strip()
    if profile == "default":
        profile = ""
    if profile and (
        not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,63}", profile)
        or profile in {".", ".."} or profile.endswith(".")
        or re.match(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\.|$)", profile, re.I)
    ):
        raise ValueError("Invalid OMP profile; use --omp-sessions-dir to select a sessions directory explicitly.")
    if profile:
        config_root = config_root / "profiles" / profile
    default_agent = config_root / "agent"
    # A named profile owns its agent directory, just as in OMP.
    override = os.environ.get("PI_CODING_AGENT_DIR") if not profile else None
    agent_dir = Path(override).absolute() if override else default_agent
    if agent_dir == default_agent and sys.platform in {"linux", "darwin"}:
        xdg_data = os.environ.get("XDG_DATA_HOME")
        if xdg_data:
            xdg_root = Path(xdg_data) / "omp"
            if profile:
                xdg_root = xdg_root / "profiles" / profile
            if xdg_root.exists():
                return xdg_root / "sessions"
    return agent_dir / "sessions"


def discover_omp_files(sessions_dir: Path) -> list[Path]:
    if not sessions_dir.exists():
        return []
    return sorted(sessions_dir.rglob("*.jsonl"))


def omp_text(content: Any) -> str:
    """Only visible text blocks: never tool calls/results, thinking, or image data."""
    if isinstance(content, str):
        return clean_text(content)
    if not isinstance(content, list):
        return ""
    return clean_text("\n\n".join(
        block["text"] for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    ))


def omp_records(path: Path, include_context_prompts: bool, max_text_chars: int) -> tuple[list[dict[str, Any]], int]:
    """Extract every branch's turns once, inheriting reply state through parentId rather than file adjacency."""
    records: list[dict[str, Any]] = []
    bad_lines = 0
    header: dict[str, Any] | None = None
    # State is (visible assistant text since the preceding user turn, user turn count).
    states: dict[str, tuple[tuple[str, ...], int]] = {}
    previous_id: str | None = None
    for line_number, obj in iter_jsonl(path):
        if obj is None:
            bad_lines += 1
            continue
        if obj.get("type") == "title":
            continue
        if obj.get("type") == "session":
            header = obj
            # Task prompts are authored by an agent, not the user being profiled.
            if header.get("forkTrigger") == "task":
                return [], bad_lines
            states.clear()
            previous_id = None
            continue
        if header is None:
            continue
        version = header.get("version", 1)
        legacy = isinstance(version, int) and version < 2
        entry_id = f"line-{line_number}" if legacy else obj.get("id")
        parent_id = previous_id if legacy else obj.get("parentId")
        if (not isinstance(entry_id, str) or entry_id in states or entry_id == parent_id
                or (parent_id is not None and not isinstance(parent_id, str))):
            bad_lines += 1
            continue
        # Unknown parents start without a reply; never borrow from an adjacent sibling branch.
        replies, turn_index = states.get(parent_id, ((), 0))
        previous_id = entry_id
        entry_type = obj.get("type")
        message = obj.get("message")
        if entry_type == "reset_boundary":
            replies = ()
        elif entry_type == "custom_message" and obj.get("attribution") == "user":
            # Expanded skill bodies are instructions, not user-authored prose.
            replies, turn_index = (), turn_index + 1
        elif entry_type == "message" and isinstance(message, dict):
            role = message.get("role")
            text = omp_text(message.get("content"))
            if role == "assistant" and text:
                replies += (text,)
            elif role == "custom" and message.get("attribution") == "user":
                replies, turn_index = (), turn_index + 1
            elif role == "user":
                turn_index += 1
                if (text and replies and not looks_like_control_prompt(text)
                        and (include_context_prompts or not looks_like_context_prompt(text))):
                    timestamp = obj.get("timestamp")
                    if not isinstance(timestamp, str):
                        timestamp = None
                    extracted = ExtractedMessage(
                        role="user", text=text, timestamp=timestamp,
                        session_id=header.get("id") if isinstance(header.get("id"), str) else None,
                        cwd=header.get("cwd") if isinstance(header.get("cwd"), str) else None,
                        message_id=entry_id,
                    )
                    records.append(interaction_record("omp", path, extracted, "\n\n".join(replies), turn_index, max_text_chars))
                # Even image-only or filtered user turns consume the preceding reply.
                replies = ()
        states[entry_id] = replies, turn_index
    return records, bad_lines


def discover_codex_files(root: Path) -> list[Path]:
    candidates: list[Path] = []
    for relative in ("sessions", "archived_sessions"):
        base = root / relative
        if base.exists():
            candidates.extend(base.rglob("*.jsonl"))
    return sorted(set(candidates))


def discover_claude_files(root: Path) -> list[Path]:
    projects = root / "projects"
    if not projects.exists():
        return []
    return sorted(projects.rglob("*.jsonl"))


def codex_messages(path: Path, include_context_prompts: bool) -> tuple[list[ExtractedMessage], int]:
    messages: list[ExtractedMessage] = []
    bad_lines = 0
    session_id: str | None = None
    cwd: str | None = None
    for _, obj in iter_jsonl(path):
        if obj is None:
            bad_lines += 1
            continue
        if obj.get("type") == "session_meta":
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            session_id = payload.get("id") if isinstance(payload.get("id"), str) else session_id
            cwd = payload.get("cwd") if isinstance(payload.get("cwd"), str) else cwd
            continue
        if obj.get("type") != "response_item":
            continue
        payload = obj.get("payload")
        if not isinstance(payload, dict) or payload.get("type") != "message":
            continue
        role = payload.get("role")
        if role not in {"user", "assistant"}:
            continue
        text = text_from_content(payload.get("content"), ("text", "input_text", "output_text"))
        text = clean_text(text)
        if not text:
            continue
        if role == "user" and looks_like_control_prompt(text):
            continue
        if role == "user" and not include_context_prompts and looks_like_context_prompt(text):
            continue
        messages.append(
            ExtractedMessage(
                role=role,
                text=text,
                timestamp=obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None,
                session_id=session_id,
                cwd=cwd,
                message_id=None,
            )
        )
    return messages, bad_lines


def claude_messages(path: Path, include_context_prompts: bool) -> tuple[list[ExtractedMessage], int]:
    messages: list[ExtractedMessage] = []
    bad_lines = 0
    for _, obj in iter_jsonl(path):
        if obj is None:
            bad_lines += 1
            continue
        entry_type = obj.get("type")
        if entry_type not in {"user", "assistant"}:
            continue
        message = obj.get("message")
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role not in {"user", "assistant"}:
            continue
        if role == "user" and (obj.get("toolUseResult") is not None or obj.get("sourceToolAssistantUUID") is not None):
            continue
        content = message.get("content")
        if role == "user" and isinstance(content, list) and any(isinstance(item, dict) and item.get("type") == "tool_result" for item in content):
            continue
        text = text_from_content(content, ("text", "content"))
        text = clean_text(text)
        if not text:
            continue
        if role == "user" and looks_like_control_prompt(text):
            continue
        if role == "user" and not include_context_prompts and looks_like_context_prompt(text):
            continue
        messages.append(
            ExtractedMessage(
                role=role,
                text=text,
                timestamp=obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None,
                session_id=obj.get("sessionId") if isinstance(obj.get("sessionId"), str) else None,
                cwd=obj.get("cwd") if isinstance(obj.get("cwd"), str) else None,
                message_id=obj.get("uuid") if isinstance(obj.get("uuid"), str) else None,
            )
        )
    return messages, bad_lines


def interaction_record(source: str, path: Path, message: ExtractedMessage, previous_reply: str,
                       turn_index: int, max_text_chars: int) -> dict[str, Any]:
    user_prompt, user_truncated = truncate_text(message.text, max_text_chars)
    previous_reply, reply_truncated = truncate_text(clean_text(previous_reply), max_text_chars)
    return {
        "source": source,
        "session_file": str(path),
        "session_id": message.session_id,
        "cwd": message.cwd,
        "timestamp": message.timestamp,
        "turn_index": turn_index,
        "source_message_id": message.message_id,
        "previous_agent_reply": previous_reply,
        "user_prompt": user_prompt,
        "user_prompt_truncated": user_truncated,
        "previous_agent_reply_truncated": reply_truncated,
    }


def records_from_messages(source: str, path: Path, messages: list[ExtractedMessage], max_text_chars: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    assistant_buffer: list[str] = []
    human_prompt_index = 0
    for message in messages:
        if message.role == "assistant":
            assistant_buffer.append(message.text)
            continue
        human_prompt_index += 1
        if not assistant_buffer:
            continue
        records.append(interaction_record(source, path, message, "\n\n".join(assistant_buffer), human_prompt_index, max_text_chars))
        assistant_buffer = []
    return records


def filter_records(records: list[dict[str, Any]], since: datetime | None, until: datetime | None) -> list[dict[str, Any]]:
    filtered: list[dict[str, Any]] = []
    for record in records:
        timestamp = parse_timestamp(record.get("timestamp"))
        if since and timestamp and timestamp < since:
            continue
        if until and timestamp and timestamp >= until:
            continue
        filtered.append(record)
    return filtered


def parse_all(args: argparse.Namespace) -> ParseResult:
    files: list[tuple[str, Path]] = []
    if args.source in {"all", "omp"}:
        if args.omp_sessions_dir:
            sessions_dir = Path(args.omp_sessions_dir).expanduser()
        elif args.omp_root:
            sessions_dir = Path(args.omp_root).expanduser() / "sessions"
        else:
            sessions_dir = default_omp_sessions_dir()
        files.extend(("omp", path) for path in discover_omp_files(sessions_dir))
    if args.source in {"all", "codex"}:
        files.extend(("codex", path) for path in discover_codex_files(Path(args.codex_root).expanduser()))
    if args.source in {"all", "claude"}:
        files.extend(("claude", path) for path in discover_claude_files(Path(args.claude_root).expanduser()))

    records: list[dict[str, Any]] = []
    skipped_bad_lines = 0
    files_with_records = 0
    for source, path in files:
        if source == "omp":
            file_records, bad_lines = omp_records(path, args.include_context_prompts, args.max_text_chars)
        else:
            parser = codex_messages if source == "codex" else claude_messages
            messages, bad_lines = parser(path, args.include_context_prompts)
            file_records = records_from_messages(source, path, messages, args.max_text_chars)
        skipped_bad_lines += bad_lines
        if file_records:
            files_with_records += 1
            records.extend(file_records)

    records = filter_records(records, date_bound(args.since), date_bound(args.until))
    records.sort(key=lambda item: (item.get("timestamp") or "", item.get("source") or "", item.get("session_file") or ""))
    if args.max_records > 0:
        records = records[: args.max_records]
    return ParseResult(records=records, files_scanned=len(files), files_with_records=files_with_records, skipped_bad_lines=skipped_bad_lines)


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def write_summary(path: Path, result: ParseResult) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    cwd_counts: dict[str, int] = {}
    timestamps = [record.get("timestamp") for record in result.records if record.get("timestamp")]
    for record in result.records:
        counts[record["source"]] = counts.get(record["source"], 0) + 1
        cwd = record.get("cwd") or "unknown"
        cwd_counts[cwd] = cwd_counts.get(cwd, 0) + 1
    top_cwds = sorted(cwd_counts.items(), key=lambda item: item[1], reverse=True)[:20]
    lines = [
        "# Transcript Extraction Summary",
        "",
        f"- Files scanned: {result.files_scanned}",
        f"- Files with extracted records: {result.files_with_records}",
        f"- Extracted records: {len(result.records)}",
        f"- Bad JSONL lines skipped: {result.skipped_bad_lines}",
        f"- Timestamp range: {(min(timestamps) if timestamps else 'unknown')} to {(max(timestamps) if timestamps else 'unknown')}",
        "",
        "## Records By Source",
        "",
    ]
    if counts:
        lines.extend(f"- {source}: {count}" for source, count in sorted(counts.items()))
    else:
        lines.append("- none")
    lines.extend(["", "## Top Working Directories", ""])
    if top_cwds:
        lines.extend(f"- {cwd}: {count}" for cwd, count in top_cwds)
    else:
        lines.append("- none")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    args = parse_args()
    result = parse_all(args)
    write_jsonl(Path(args.output).expanduser(), result.records)
    if args.summary:
        write_summary(Path(args.summary).expanduser(), result)
    print(f"Extracted {len(result.records)} records from {result.files_scanned} files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
