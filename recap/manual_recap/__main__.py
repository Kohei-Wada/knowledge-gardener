#!/usr/bin/env python3
"""Manual recap CLI — drive the kg-recap-sid block from garden-recap.

Unlike the Stop hook (recap.autorecap), this is invoked interactively by the
garden-recap skill, so there is no headless claude call. It reads the same
transcript and reuses the same aggregator, block surgery, daily-note writer
and pass marker as auto-recap, so manual and auto recaps converge on one block.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import os
import pathlib
import sys
import time

from ..autorecap.block import extract_timeline_bullets, upsert_session_block
from ..autorecap.daily_note_resolver import DailyTarget, cached_discovery, resolve_session_template, resolve_template
from ..autorecap.session_aggregator import aggregate_transcript
from ..autorecap.session_file import SessionFile, resolve_session_path
from ..autorecap.writer import render_session, write_recap
from ..shared.pass_state import mark_covered


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Update the per-session recap block (manual garden-recap path)."
    )
    p.add_argument("--sid", default="", help="Session id (or its first 8 characters) to recap. Default: $CLAUDE_CODE_SESSION_ID, the session running this command.")
    p.add_argument("--transcript", default="", help="Path to the session's transcript. Default: found by session id under the Claude Code projects directory.")
    p.add_argument("--daily-path", required=True, help="Absolute path to today's daily note (resolved by the skill).")
    p.add_argument("--timeline-file", default="", help="File with the assistant-authored ### Timeline section. Omitted -> deterministic filtered timeline.")
    p.add_argument("--insert-before", default="", help="Heading to insert a NEW block before (default: append at EOF).")
    p.add_argument("--dry-run", action="store_true", help="Print the diff of the file that gets the Timeline and exit without writing.")
    p.add_argument("--no-commit", action="store_true", help="Write the file but skip git commit/push.")
    return p.parse_args(argv)


def find_transcript(session: str) -> pathlib.Path | None:
    """Newest `<projects>/*/<session>*.jsonl`; `session` may be a full id or its sid8."""
    config = pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser()
    found = sorted((config / "projects").glob(f"*/{session}*.jsonl"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])

    vault = os.environ.get("KG_VAULT")
    if not vault:
        sys.stderr.write("KG_VAULT unset\n")
        return 2

    session = args.sid or os.environ.get("CLAUDE_CODE_SESSION_ID") or ""
    if not session:
        sys.stderr.write("no --sid and CLAUDE_CODE_SESSION_ID unset — cannot tell which session to recap\n")
        return 2
    sid8 = session[:8]
    transcript = pathlib.Path(args.transcript) if args.transcript else find_transcript(session)
    if transcript is None or not transcript.is_file():
        sys.stderr.write(f"no transcript for session {session} — nothing to recap\n")
        return 3
    started = time.time()
    agg = aggregate_transcript(transcript, _dt.date.today(), pathlib.Path(vault))
    if agg is None:
        sys.stderr.write("session has no material tool calls today — nothing to recap\n")
        return 3

    start, end = agg.start_hhmm, agg.end_hhmm
    timeline = agg.timeline
    if args.timeline_file:
        try:
            authored = pathlib.Path(args.timeline_file).read_text(encoding="utf-8")
        except OSError as e:
            sys.stderr.write(f"cannot read --timeline-file: {e}\n")
            return 2
        bullets = extract_timeline_bullets(authored)
        if bullets:
            timeline = bullets
    daily_path = pathlib.Path(args.daily_path)
    vault_path = pathlib.Path(vault)
    date = _dt.date.today().isoformat()
    cached = cached_discovery(vault_path) or {}
    target = DailyTarget(
        path=daily_path, insert_before=args.insert_before,
        template=resolve_template(vault_path, cached.get("template")),
        session_file=cached.get("session_file", ""), session_references=cached.get("session_references", ""),
        session_created=cached.get("session_created", ""),
        session_links_skip=cached.get("session_links_skip", ""),
        session_index=cached.get("session_index", ""),
        session_template=resolve_session_template(vault_path, cached.get("session_template")),
    )

    if args.dry_run:
        path = resolve_session_path(vault_path, target.session_file, date=date, start_hhmm=start, sid8=sid8)
        if target.session_index and path is not None:
            shown = path
            existing = path.read_text(encoding="utf-8") if path.is_file() else ""
            new = render_session(SessionFile(vault_path, path), target, date=date, sid8=sid8, cwd=agg.cwd,
                                 start_hhmm=start, end_hhmm=end, timeline_bullets=timeline, created_rels=agg.created_notes,
                                 consulted_rels=agg.consulted_notes)
        else:
            shown = daily_path
            existing = daily_path.read_text(encoding="utf-8") if daily_path.is_file() else ""
            new = upsert_session_block(
                existing, sid8, start_hhmm=start, end_hhmm=end,
                timeline_bullets=timeline, insert_before=args.insert_before,
            )
        diff = difflib.unified_diff(
            existing.splitlines(keepends=True), new.splitlines(keepends=True),
            fromfile=str(shown), tofile=f"{shown} (new)",
        )
        sys.stdout.write("".join(diff))
        return 0

    if not write_recap(
        vault_path, target, date=date, sid8=sid8,
        start_hhmm=start, end_hhmm=end, timeline_bullets=timeline,
        note_rels=agg.referenced_notes, created_rels=agg.created_notes,
        consulted_rels=agg.consulted_notes, cwd=agg.cwd, commit=not args.no_commit,
    ):
        sys.stderr.write("the vault's hooks rejected the recap; it was taken back out (see auto-recap.log)\n")
        return 1
    mark_covered(sid8, started)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
