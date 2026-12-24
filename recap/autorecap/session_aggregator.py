from __future__ import annotations

import dataclasses
import datetime as _dt
import pathlib

from ..shared.timeline import durable_change, duration_minutes, render_timeline
from ..shared.tool_calls import READ_NOTE_TOOL, read_tool_calls, session_cwd
from .context import RecapContext


@dataclasses.dataclass(frozen=True)
class Aggregation:
    start_hhmm: str
    end_hhmm: str
    durable_change: bool
    entry_count: int
    duration_min: int
    timeline: list[str]
    referenced_notes: list[str]
    created_notes: list[str]
    consulted_notes: list[str]  # referenced_notes plus those a shell command printed
    entries: list[dict]
    cwd: str  # where the session was opened, `~` for the home directory

    def entries_after(self, ts: float) -> list[dict]:
        return [e for e in self.entries if e["ts"] > ts]

    def timeline_after(self, ts: float) -> list[str]:
        return render_timeline(self.entries_after(ts))


def aggregate_transcript(transcript_path: str | pathlib.Path | None, date: _dt.date,
                         vault: pathlib.Path | None) -> Aggregation | None:
    """Whole-session view of `date` from the transcript; None when it holds no material tool call."""
    entries = read_tool_calls(transcript_path, date, vault)
    if not entries:
        return None
    start, end = entries[0]["hhmm"], entries[-1]["hhmm"]
    referenced = dict.fromkeys(e["target"] for e in entries if e["tool"] == READ_NOTE_TOOL and e["target"])
    consulted = [rel for e in entries
                 for rel in ([e["target"]] if e["tool"] == READ_NOTE_TOOL else []) + e.get("shell_notes", []) if rel]
    return Aggregation(
        start_hhmm=start,
        end_hhmm=end,
        durable_change=durable_change(entries),
        entry_count=len(entries),
        duration_min=duration_minutes(start, end),
        timeline=render_timeline(entries),
        referenced_notes=list(referenced),
        created_notes=list(dict.fromkeys(e["created_note"] for e in entries if "created_note" in e)),
        consulted_notes=list(dict.fromkeys(consulted)),
        entries=entries,
        cwd=session_cwd(transcript_path),
    )


class SessionAggregator:
    def __init__(self, ctx: RecapContext) -> None:
        self._ctx = ctx

    def aggregate(self) -> Aggregation | None:
        day = _dt.date.fromisoformat(self._ctx.today_str)  # the day the note was resolved for, not a later clock read
        return aggregate_transcript(self._ctx.transcript_path, day, self._ctx.vault)
