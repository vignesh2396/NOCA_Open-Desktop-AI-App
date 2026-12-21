"""Export an OpenCode session tree from the local store into Markdown.

Reads the OpenCode SQLite database in read-only mode and writes one Markdown
file per session (the root session plus its subagent children). User and
assistant text are kept in full; tool calls are summarized and truncated;
provider-encrypted reasoning is never exported.

Usage:
    python scripts/export_session_transcript.py --out .reports/2026-12-21/transcripts
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

HOME = str(Path.home())
DEFAULT_DB = Path(HOME) / ".local" / "share" / "opencode" / "opencode.db"

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-[REDACTED]"),
    (re.compile(r"github_pat_[A-Za-z0-9_]{20,}"), "github_pat_[REDACTED]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "gh[REDACTED]"),
    (re.compile(r"(?i)(authorization:\s*bearer\s+)\S+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(x-oda-session-token[\"']?\s*[:=]\s*[\"']?)[A-Za-z0-9_\-\.]{8,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&]token=)[^&\s\"']+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:api[_-]?key|secret|password)[\"']?\s*[:=]\s*[\"']?)[^\s\"',]{8,}"), r"\1[REDACTED]"),
]


def redact(text: str) -> str:
    """Strip secrets and the local home directory before anything is written."""
    text = text.replace(HOME, "%USERPROFILE%").replace(HOME.replace("\\", "/"), "%USERPROFILE%")
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n… [truncated {len(text) - limit} chars]"


def _utc(ms: int | None) -> str:
    if not ms:
        return "?"
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


def _render_tool(data: dict, tool_chars: int) -> str:
    name = data.get("name") or "tool"
    state = data.get("state") or {}
    status = state.get("status") or "?"
    inputs = state.get("input") or {}
    input_text = json.dumps(inputs, ensure_ascii=False) if inputs else ""
    output_text = state.get("output") if isinstance(state.get("output"), str) else ""
    if not output_text:
        content = state.get("content") or []
        output_text = "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    lines = [f"**Tool `{name}`** [{status}]"]
    if input_text:
        lines.append(f"- input: `{_clip(input_text, tool_chars).replace('`', '\\`')}`")
    if output_text.strip():
        lines.append("- output:\n\n```text\n" + _clip(output_text, tool_chars) + "\n```")
    return "\n".join(lines)


def _export_session(
    con: sqlite3.Connection,
    row: sqlite3.Row,
    out_dir: Path,
    *,
    tool_chars: int,
) -> tuple[Path, dict]:
    cur = con.cursor()
    sid = row["id"]
    lines = [
        "---",
        f"session_id: {sid}",
        f"parent_id: {row['parent_id'] or ''}",
        f"title: {json.dumps(row['title'] or '')}",
        f"directory: {redact(row['directory'] or '')}",
        f"created_utc: {_utc(row['time_created'])}",
        f"exported_utc: {datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M:%SZ')}",
        "source: opencode.db (read-only)",
        "---",
        "",
        f"# {row['title'] or sid}",
        "",
    ]
    stats = {"messages": 0, "reasoning_omitted": 0, "tools": 0}
    messages = cur.execute(
        "select id, type, data, time_created from session_message where session_id=? order by seq", (sid,)
    ).fetchall()
    for msg in messages:
        stats["messages"] += 1
        lines.append(f"## {msg['type']} · {_utc(msg['time_created'])}")
        lines.append("")
        msg_data = json.loads(msg["data"])
        if msg["type"] == "user" and (msg_data.get("text") or "").strip():
            # User prompts live on the message itself; assistant content is in parts.
            lines.extend([redact(msg_data["text"]), ""])
        parts = cur.execute(
            "select type, data from session_part where message_id=? order by ordinal", (msg["id"],)
        ).fetchall()
        for part in parts:
            data = json.loads(part["data"])
            if part["type"] == "text":
                text = (data.get("text") or "").strip()
                if text:
                    lines.extend([redact(text), ""])
            elif part["type"] == "reasoning":
                if (data.get("text") or "").strip():
                    lines.extend(["> **Reasoning**", f"> {redact(data['text']).replace(chr(10), chr(10) + '> ')}", ""])
                else:
                    stats["reasoning_omitted"] += 1
            elif part["type"] == "tool":
                stats["tools"] += 1
                lines.extend([redact(_render_tool(data, tool_chars)), ""])
            else:
                lines.extend([f"_[{part['type']} part omitted]_", ""])
    path = out_dir / f"{sid}.md"
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    stats.update({"id": sid, "title": row["title"] or "", "path": path.name})
    return path, stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Export an OpenCode session tree to Markdown")
    parser.add_argument("--session", default=os.environ.get("OPENCODE_SESSION_ID"), help="Root session id")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="OpenCode SQLite database")
    parser.add_argument("--out", type=Path, required=True, help="Output directory")
    parser.add_argument("--tool-output-chars", type=int, default=600, help="Truncate tool input/output")
    args = parser.parse_args()
    if not args.session:
        parser.error("--session is required when OPENCODE_SESSION_ID is not set")

    con = sqlite3.connect(f"file:{args.db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row

    sessions: list[sqlite3.Row] = []
    frontier = [args.session]
    while frontier:
        sid = frontier.pop(0)
        row = con.execute("select * from session_v2 where id=?", (sid,)).fetchone()
        if row is None:
            continue
        sessions.append(row)
        frontier.extend(
            r["id"] for r in con.execute("select id from session_v2 where parent_id=? order by time_created", (sid,))
        )

    args.out.mkdir(parents=True, exist_ok=True)
    exported = []
    for row in sessions:
        _path, stats = _export_session(con, row, args.out, tool_chars=args.tool_output_chars)
        exported.append(stats)
    con.close()

    index = [
        "# Session Transcript Export",
        "",
        "Generated by `scripts/export_session_transcript.py` from the local OpenCode",
        f"database (`{redact(str(args.db))}`) in read-only mode.",
        "",
        "Rules:",
        "- Secrets and the local home directory are redacted.",
        "- Tool input/output is summarized and truncated; the raw traffic stays in the session store.",
        "- Provider reasoning is not exported: OpenCode stores it encrypted, with empty text.",
        "",
        "| Session | Parent | Title | Messages | Tool calls | Reasoning omitted |",
        "|---|---|---|---|---|---|",
    ]
    for s in exported:
        row = next(r for r in sessions if r["id"] == s["id"])
        index.append(
            f"| [{s['id']}]({s['path']}) | {row['parent_id'] or '-'} | {s['title'].replace('|', '/')} "
            f"| {s['messages']} | {s['tools']} | {s['reasoning_omitted']} |"
        )
    index.append("")
    (args.out / "README.md").write_text("\n".join(index), encoding="utf-8")

    for s in exported:
        print(f"{s['path']}: {s['messages']} messages, {s['tools']} tool calls, {s['reasoning_omitted']} reasoning parts omitted")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
