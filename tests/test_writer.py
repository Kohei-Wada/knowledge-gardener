from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from recap.autorecap import daily_note, daily_note_resolver
from recap.autorecap.daily_note_resolver import DailyTarget, parse_discovery
from recap.autorecap.session_file import resolve_session_path
from recap.autorecap.writer import write_recap, written_timeline
from recap.manual_recap.__main__ import main as manual_main
from tests.transcripts import write_transcript

DATE = "2026-01-02"
PATTERN = "sessions/{date}/{start}-{host}-{sid}.md"
SESSION_FILE = f"sessions/{DATE}/0913-box-aaaa1111.md"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def vault(tmp_path, monkeypatch) -> Path:
    monkeypatch.setenv("KG_RECAP_HOST", "box")
    monkeypatch.setenv("KG_AUTO_RECAP_NO_PUSH", "1")
    vault = tmp_path / "vault"
    for d in ("daily", "sessions", "notes"):
        (vault / d).mkdir(parents=True)
    (vault / "README.md").write_text("# Vault\n")
    (vault / "notes" / "howto.md").write_text("x\n")
    (vault / "daily" / f"{DATE}.md").write_text("# Day\n\nhand-written\n")
    git(vault, "init", "-q")
    git(vault, "config", "user.name", "t")
    git(vault, "config", "user.email", "t@example.com")
    git(vault, "add", "-A")
    git(vault, "commit", "-qm", "init")
    return vault


def target(vault: Path, **kw) -> DailyTarget:
    values = {"path": vault / "daily" / f"{DATE}.md", "insert_before": "", "template": None,
              "references_section": "## Consulted", "session_file": PATTERN,
              "session_references": "### Consulted", "session_created": "### Created",
              "session_links_skip": "", **kw}
    return DailyTarget(**values)


def write(vault: Path, t: DailyTarget | None = None, **kw) -> bool:
    kw.setdefault("consulted_rels", kw.get("note_rels", ["notes/howto.md"]))
    values = {"date": DATE, "sid8": "aaaa1111", "start_hhmm": "09:13", "end_hhmm": "09:40",
              "timeline_bullets": ["- 09:13 did it"], "note_rels": ["notes/howto.md"],
              "created_rels": [], **kw}
    return write_recap(vault, t or target(vault), **values)


def reject_when(vault: Path, path_glob: str, text: str) -> None:
    hook = vault / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\nfor f in $(git diff --cached --name-only); do\n"
                    f"  case $f in {path_glob}) git show \":$f\" | grep -qF '{text}' && exit 1;; esac\ndone\nexit 0\n")
    hook.chmod(0o755)


def test_writes_both_the_daily_block_and_the_session_file(vault):
    assert write(vault)
    assert (vault / SESSION_FILE).read_text() == (
        "\n## Session 09:13〜09:40  @box\n\n### Timeline\n\n- 09:13 did it\n"
        "\n### Consulted\n\n- [howto](../../notes/howto.md)\n"
    )
    daily = (vault / "daily" / f"{DATE}.md").read_text()
    assert "kg-recap-sid:aaaa1111" in daily and "- [howto](../notes/howto.md)" in daily
    assert git(vault, "status", "--porcelain") == ""
    assert git(vault, "log", "-2", "--format=%s").splitlines() == [
        f"water: {DATE} daily auto-recap (aaaa1111)", f"water: {DATE} session recap (aaaa1111)"]


def test_vault_without_a_session_file_convention_is_unchanged(vault):
    assert write(vault, target(vault, session_file="", session_references=""))
    assert list((vault / "sessions").iterdir()) == []


def test_later_pass_updates_the_same_file_even_if_the_start_moved(vault):
    write(vault)
    write(vault, start_hhmm="09:10", end_hhmm="10:00", timeline_bullets=["- 09:10 did more"])
    assert [p.name for p in (vault / "sessions" / DATE).iterdir()] == ["0913-box-aaaa1111.md"]
    assert "09:10〜10:00" in (vault / SESSION_FILE).read_text()


def test_consulted_note_that_is_gone_is_not_linked(vault):
    write(vault, note_rels=["notes/gone.md"])
    assert "Consulted" not in (vault / SESSION_FILE).read_text()


def test_created_notes_are_linked_above_the_consulted_ones_and_only_once(vault):
    (vault / "notes" / "new.md").write_text("x\n")
    write(vault, note_rels=["notes/new.md", "notes/howto.md"], created_rels=["notes/new.md", "notes/renamed.md"])
    assert (vault / SESSION_FILE).read_text().endswith(
        "\n### Created\n\n- [new](../../notes/new.md)\n\n### Consulted\n\n- [howto](../../notes/howto.md)\n")


def test_without_a_created_heading_a_created_note_stays_a_consulted_one(vault):
    write(vault, target(vault, session_created=""), created_rels=["notes/howto.md"])
    text = (vault / SESSION_FILE).read_text()
    assert "Created" not in text and "### Consulted\n\n- [howto]" in text


def test_session_file_links_what_the_shell_read_and_the_daily_note_does_not(vault):
    write(vault, note_rels=[], consulted_rels=["notes/howto.md"])
    assert "- [howto]" in (vault / SESSION_FILE).read_text()
    assert "howto" not in (vault / "daily" / f"{DATE}.md").read_text()


def test_folders_the_vault_opts_out_are_not_linked_from_a_session_file(vault):
    (vault / "notes-old").mkdir()
    (vault / "notes-old" / "x.md").write_text("x\n")
    write(vault, target(vault, session_links_skip="daily, notes/"),
          consulted_rels=[f"daily/{DATE}.md", "notes/howto.md", "notes-old/x.md"], created_rels=["notes/howto.md"])
    text = (vault / SESSION_FILE).read_text()
    assert "](../../notes-old/x.md)" in text and "howto" not in text and "daily" not in text


def test_rejected_references_are_dropped_and_the_block_still_lands(vault):
    reject_when(vault, "daily/*", "](2026")
    assert write(vault, note_rels=[f"daily/{DATE}.md"])
    daily = (vault / "daily" / f"{DATE}.md").read_text()
    assert "kg-recap-sid:aaaa1111" in daily and "## Consulted" not in daily
    assert git(vault, "status", "--porcelain") == ""


def test_rejected_daily_note_is_restored_and_the_session_file_still_lands(vault):
    reject_when(vault, "daily/*", "did it")
    assert not write(vault)
    assert (vault / "daily" / f"{DATE}.md").read_text() == "# Day\n\nhand-written\n"
    assert git(vault, "status", "--porcelain") == ""
    assert (vault / SESSION_FILE).exists()


def test_rollback_keeps_uncommitted_hand_edits(vault):
    note = vault / "daily" / f"{DATE}.md"
    note.write_text("# Day\n\nhand-written, not committed yet\n")
    reject_when(vault, "daily/*", "did it")
    write(vault)
    assert note.read_text() == "# Day\n\nhand-written, not committed yet\n"


def test_rollback_leaves_a_file_someone_edited_since(vault):
    note = vault / "daily" / f"{DATE}.md"
    note.write_text("block\nedited meanwhile\n")
    assert not daily_note.roll_back(vault, note, "block\n", "before\n")
    assert note.read_text() == "block\nedited meanwhile\n"


def test_rejected_new_session_file_is_removed(vault):
    reject_when(vault, "sessions/*", "did it")
    assert write(vault)
    assert not (vault / SESSION_FILE).exists()
    assert git(vault, "status", "--porcelain") == ""


def test_rejected_new_daily_note_is_removed(vault):
    reject_when(vault, "daily/*", "did it")
    assert not write(vault, target(vault, path=vault / "daily" / "2026-01-03.md"))
    assert not (vault / "daily" / "2026-01-03.md").exists()
    assert git(vault, "status", "--porcelain") == ""


@pytest.mark.parametrize("pattern", ["", "/abs/{date}/{sid}.md", "../{date}/{sid}.md",
                                     "sessions/{date}/{host}.md", "sessions/{sid}.md", "nowhere/{date}/{sid}.md"])
def test_unusable_pattern_writes_no_session_file(vault, pattern):
    assert resolve_session_path(vault, pattern, date=DATE, start_hhmm="09:13", sid8="aaaa1111") is None


def test_two_machines_push_their_session_files_without_a_conflict(tmp_path, vault, monkeypatch):
    monkeypatch.delenv("KG_AUTO_RECAP_NO_PUSH")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(vault, "remote", "add", "origin", str(bare))
    git(vault, "push", "-qu", "origin", "HEAD")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(other)], check=True)
    git(other, "config", "user.name", "o")
    git(other, "config", "user.email", "o@example.com")
    (other / "sessions" / DATE).mkdir(parents=True)
    (other / "sessions" / DATE / "0900-far-bbbb2222.md").write_text("theirs\n")
    git(other, "add", "-A")
    git(other, "commit", "-qm", "theirs")
    git(other, "push", "-q")

    write(vault)
    git(other, "pull", "-q")
    assert sorted(p.name for p in (other / "sessions" / DATE).iterdir()) == [
        "0900-far-bbbb2222.md", "0913-box-aaaa1111.md"]


def test_pull_that_never_started_a_rebase_is_not_retried(tmp_path, monkeypatch):
    calls = []

    def fake_git(args, cwd):
        calls.append(args[0])
        return (0, ".git/none", "") if args[0] == "rev-parse" else (1, "", "unmerged files")

    monkeypatch.setattr(daily_note, "run_git", fake_git)
    daily_note._push_with_rebase(tmp_path, lambda *a: None)
    assert calls.count("push") == 1


def test_discovery_keys_round_trip_through_the_cache(tmp_path):
    out = parse_discovery("<!-- kg-discovery -->\nfolder: daily\nfilename_pattern: {date}.md\n"
                          f"session_file: {PATTERN}\nsession_references: ### Consulted\n"
                          "session_created: ### Created\n"
                          "session_index: ## Sessions\nsession_links_skip: daily, templates\n<!-- /kg-discovery -->")
    daily_note_resolver.write_discovery_cache("a" * 64, out)
    got = daily_note_resolver.read_discovery_cache("a" * 64)
    assert got["session_links_skip"] == "daily, templates"
    assert got["session_index"] == "## Sessions"
    assert (got["session_file"], got["session_references"], got["session_created"]) == (
        PATTERN, "### Consulted", "### Created")


def test_manual_recap_writes_the_session_file_from_the_cached_convention(tmp_path, vault, monkeypatch):
    monkeypatch.setenv("KG_VAULT", str(vault))
    daily_note_resolver.write_discovery_cache(
        daily_note_resolver.compute_readme_hash(vault),
        {"folder": "daily", "filename_pattern": "{date}.md", "session_file": PATTERN})
    transcript = write_transcript(tmp_path / "t.jsonl", ["09:00 tool=Edit target=a.md"])
    assert manual_main(["--sid", "cccc3333", "--transcript", str(transcript),
                        "--daily-path", str(vault / "daily" / f"{DATE}.md")]) == 0
    assert [p.name for p in (vault / "sessions").rglob("*.md")] == ["0900-box-cccc3333.md"]


LINK = f"- [09:13 @box](../{SESSION_FILE})"


def index_target(vault: Path, **kw) -> DailyTarget:
    return target(vault, session_index="## Sessions", **kw)


def daily_text(vault: Path) -> str:
    return (vault / "daily" / f"{DATE}.md").read_text()


def test_with_a_session_index_the_daily_note_gets_only_a_link(vault):
    assert write(vault, index_target(vault))
    assert "did it" in (vault / SESSION_FILE).read_text()
    assert daily_text(vault) == f"# Day\n\nhand-written\n\n## Sessions\n\n{LINK}\n"
    assert git(vault, "status", "--porcelain") == ""


def test_later_pass_leaves_the_daily_note_alone(vault):
    write(vault, index_target(vault))
    before, commits = daily_text(vault), git(vault, "log", "--format=%h", "--", "daily")
    write(vault, index_target(vault), start_hhmm="09:10", end_hhmm="10:00", timeline_bullets=["- 09:10 more"])
    assert "more" in (vault / SESSION_FILE).read_text()
    assert daily_text(vault) == before and git(vault, "log", "--format=%h", "--", "daily") == commits


def test_links_are_appended_under_an_existing_heading(vault):
    (vault / "daily" / f"{DATE}.md").write_text("## Sessions\n\n- [08:00 @far](x.md)\n\n## Later\n\ntext\n")
    write(vault, index_target(vault))
    assert daily_text(vault) == f"## Sessions\n\n- [08:00 @far](x.md)\n{LINK}\n\n## Later\n\ntext\n"


def test_missing_daily_note_is_seeded_before_the_link(vault):
    (vault / "tmpl.md").write_text("# {{date}}\n\n## Sessions\n")
    path = vault / "daily" / "2026-01-03.md"
    write(vault, index_target(vault, path=path, template=vault / "tmpl.md"))
    assert path.read_text() == f"# {DATE}\n\n## Sessions\n\n{LINK}\n"


def test_no_link_to_a_session_file_the_vault_refused(vault):
    reject_when(vault, "sessions/*", "did it")
    assert not write(vault, index_target(vault))
    assert "Sessions" not in daily_text(vault) and git(vault, "status", "--porcelain") == ""


def test_refused_link_is_taken_out_and_tried_again(vault):
    reject_when(vault, "daily/*", "Sessions")
    assert write(vault, index_target(vault))
    assert "Sessions" not in daily_text(vault) and git(vault, "status", "--porcelain") == ""
    (vault / ".git" / "hooks" / "pre-commit").unlink()
    write(vault, index_target(vault))
    assert LINK in daily_text(vault)


def test_index_without_a_usable_session_file_keeps_the_block(vault):
    write(vault, index_target(vault, session_file=""))
    assert "kg-recap-sid:aaaa1111" in daily_text(vault)


def test_previous_timeline_comes_from_the_session_file(vault):
    t = index_target(vault)
    args = {"date": DATE, "start_hhmm": "09:13", "sid8": "aaaa1111"}
    assert written_timeline(vault, t, **args) == []
    write(vault, t)
    assert written_timeline(vault, t, **args) == ["- 09:13 did it"]


def test_session_that_only_has_a_daily_block_keeps_its_timeline(vault):
    write(vault, target(vault, session_file=""))
    assert written_timeline(vault, index_target(vault), date=DATE, start_hhmm="09:13", sid8="aaaa1111") == ["- 09:13 did it"]


@pytest.fixture
def other(tmp_path, vault, monkeypatch) -> Path:
    """A second machine's clone; pushes are on."""
    monkeypatch.delenv("KG_AUTO_RECAP_NO_PUSH")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(vault, "remote", "add", "origin", str(bare))
    git(vault, "push", "-qu", "origin", "HEAD")
    clone = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(bare), str(clone)], check=True)
    git(clone, "config", "user.name", "o")
    git(clone, "config", "user.email", "o@example.com")
    return clone


@pytest.mark.parametrize("day", [DATE, "2026-01-03"])
def test_links_added_on_two_machines_at_once_both_survive(vault, other, day):
    write(other, index_target(other, path=other / "daily" / f"{day}.md"), sid8="bbbb2222", start_hhmm="09:00")
    write(vault, index_target(vault, path=vault / "daily" / f"{day}.md"))
    git(other, "pull", "-q")
    text = (other / "daily" / f"{day}.md").read_text()
    assert text.count("## Sessions") == 1 and "bbbb2222" in text and "aaaa1111" in text
    assert git(vault, "status", "--porcelain") == ""


def test_link_of_an_earlier_day_that_never_got_pushed_survives_too(vault, other, monkeypatch):
    monkeypatch.setenv("KG_AUTO_RECAP_NO_PUSH", "1")
    write(vault, index_target(vault))
    monkeypatch.delenv("KG_AUTO_RECAP_NO_PUSH")
    write(other, index_target(other), sid8="bbbb2222")
    write(vault, index_target(vault, path=vault / "daily" / "2026-01-03.md"), date="2026-01-03", sid8="cccc3333")
    git(other, "pull", "-q")
    first, second = ((other / "daily" / f"{d}.md").read_text() for d in (DATE, "2026-01-03"))
    assert "bbbb2222" in first and "aaaa1111" in first and "cccc3333" not in first
    assert "cccc3333" in second and "aaaa1111" not in second


def test_conflicting_hand_edits_are_left_for_a_person(vault, other):
    (other / "daily" / f"{DATE}.md").write_text("# Day\n\ntheir edit\n")
    write(other, index_target(other), sid8="bbbb2222")
    (vault / "daily" / f"{DATE}.md").write_text("# Day\n\nour edit\n")
    write(vault, index_target(vault))
    assert "our edit" in daily_text(vault) and git(vault, "status", "--porcelain") == ""
    assert not (vault / ".git" / "rebase-merge").exists()


def test_manual_recap_dry_run_shows_the_session_file_when_there_is_an_index(tmp_path, vault, monkeypatch, capsys):
    monkeypatch.setenv("KG_VAULT", str(vault))
    daily_note_resolver.write_discovery_cache(
        daily_note_resolver.compute_readme_hash(vault),
        {"folder": "daily", "filename_pattern": "{date}.md", "session_file": PATTERN, "session_index": "## Sessions"})
    transcript = write_transcript(tmp_path / "t.jsonl", ["09:00 tool=Edit target=a.md"])
    assert manual_main(["--sid", "cccc3333", "--transcript", str(transcript), "--dry-run",
                        "--daily-path", str(vault / "daily" / f"{DATE}.md")]) == 0
    assert "0900-box-cccc3333.md (new)" in capsys.readouterr().out
    assert list((vault / "sessions").iterdir()) == []
