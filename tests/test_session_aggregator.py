import datetime as dt
from pathlib import Path

from recap.autorecap.context import RecapContext
from recap.autorecap.session_aggregator import SessionAggregator
from tests.transcripts import tool_call, write_transcript


def _ctx(transcript, vault=Path("/tmp")):
    return RecapContext(sid8="aaaaaaaa", vault=vault, today_str=dt.date.today().isoformat(),
                        transcript_path=str(transcript) if transcript else None)


def test_aggregation_carries_signals(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl",
                         ["10:00 tool=Edit target=a.md", "10:01 tool=Bash target=git commit -m x"])
    agg = SessionAggregator(_ctx(t)).aggregate()
    assert agg is not None
    assert agg.durable_change is True
    assert agg.entry_count == 2
    assert agg.start_hhmm == "10:00"
    assert agg.end_hhmm == "10:01"
    assert agg.duration_min == 1
    assert agg.timeline[0].startswith("- 10:00")


def test_aggregation_none_without_a_transcript_or_tool_calls(tmp_path):
    assert SessionAggregator(_ctx(None)).aggregate() is None
    assert SessionAggregator(_ctx(tmp_path / "missing.jsonl")).aggregate() is None
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert SessionAggregator(_ctx(empty)).aggregate() is None


def test_timeline_after_cuts_at_a_timestamp(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl",
                         ["09:00 tool=Edit target=a.py", "09:30 tool=Edit target=b.py"])
    agg = SessionAggregator(_ctx(t)).aggregate()
    assert agg.timeline == ["- 09:00  Edit a.py", "- 09:30  Edit b.py"]
    cut = agg.entries[0]["ts"]
    assert agg.timeline_after(cut) == ["- 09:30  Edit b.py"]
    assert agg.entries_after(agg.entries[-1]["ts"]) == []


def test_read_inside_the_vault_becomes_a_referenced_note(tmp_path):
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    t = write_transcript(tmp_path / "t.jsonl",
                         ["09:00 tool=ReadNote target=notes/foo.md", "09:00 tool=ReadNote target=notes/foo.md",
                          "09:01 tool=Edit target=a.md"], vault)
    agg = SessionAggregator(_ctx(t, vault)).aggregate()
    assert agg.referenced_notes == ["notes/foo.md"]
    assert not any("ReadNote" in line for line in agg.timeline)


def test_only_files_written_new_inside_the_vault_are_created_notes(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    now = dt.datetime.now().astimezone()
    created, updated = "File created successfully at: x", "The file x has been updated successfully."

    def wrote(path, **kw):
        return tool_call("Write", {"file_path": str(path), "content": "x"}, now, **kw)

    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(sum([
        wrote(vault / "notes/new.md", content=created),
        wrote(vault / "notes/new.md", content=updated),
        wrote(vault / "notes/old.md", content=updated),
        wrote(vault / "notes/listed.md", content=[{"type": "text", "text": created}]),
        wrote(vault / "notes/denied.md", content=created, is_error=True),
        wrote(tmp_path / "outside.md", content=created),
    ], [])) + "\n")
    agg = SessionAggregator(_ctx(t, vault)).aggregate()
    assert agg.created_notes == ["notes/new.md", "notes/listed.md"]
    assert "Write notes/new.md ×2" in agg.timeline[0]


def test_note_printed_by_the_shell_is_consulted_but_not_a_daily_reference(tmp_path):
    vault = tmp_path / "vault"
    (vault / "notes").mkdir(parents=True)
    for name in ("a.md", "b.md"):
        (vault / "notes" / name).write_text("x")
    (tmp_path / "outside.md").write_text("x")
    now = dt.datetime.now().astimezone()
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(sum([
        tool_call("Bash", {"command": "cat notes/b.md ../outside.md"}, now, cwd=str(vault)),
        tool_call("Bash", {"command": "make && cat notes/a.md"}, now, cwd=str(vault)),
        tool_call("Read", {"file_path": str(vault / "notes/a.md")}, now),
    ], [])) + "\n")
    agg = SessionAggregator(_ctx(t, vault)).aggregate()
    assert agg.consulted_notes == ["notes/b.md", "notes/a.md"]
    assert agg.referenced_notes == ["notes/a.md"]
    assert len(agg.timeline) == 1 and "make" in agg.timeline[0] and "b.md" not in agg.timeline[0]


def test_aggregates_the_day_the_context_was_created_for(tmp_path):
    t = write_transcript(tmp_path / "t.jsonl", ["10:00 tool=Edit target=a.md"])
    yesterday = (dt.date.today() - dt.timedelta(days=1)).isoformat()
    ctx = RecapContext(sid8="aaaaaaaa", vault=Path("/tmp"), today_str=yesterday, transcript_path=str(t))
    assert SessionAggregator(ctx).aggregate() is None
