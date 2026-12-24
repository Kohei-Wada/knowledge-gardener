"""Subprocess-based tests for recap/auto_recap.py.

These tests mock the headless `claude` binary via $KG_AUTO_RECAP_CLAUDE_CMD,
pointing it at a small shell script that prints a canned recap block. The
real Claude is never invoked.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from recap.autorecap import daily_note  # noqa: E402
from recap.autorecap import daily_note_resolver  # noqa: E402
from recap.shared import hook_io  # noqa: E402
from tests.transcripts import write_transcript  # noqa: E402

# Neutral layout the test vault uses (created by make_vault). Names are
# intentionally generic — knowledge-gardener is format-agnostic, so the test
# vault must not assume any real-world vault's folder naming.
DAILY_FOLDER_REL = "daily"


def happy_env(vault: Path, fake_claude: Path) -> dict[str, str]:
    """Env vars needed for a happy-path auto-recap run against the test vault."""
    return {
        "KG_AUTO_RECAP": "1",
        "KG_VAULT": str(vault),
        "KG_AUTO_RECAP_CLAUDE_CMD": str(fake_claude),
        "KG_DAILY_FOLDER": DAILY_FOLDER_REL,
    }


def make_fake_claude(
    tmp_path: Path,
    output: str,
    exit_code: int = 0,
    sleep: float = 0.0,
    record_prompt_to: Path | None = None,
) -> Path:
    """Create a fake `claude` binary that ignores its args and prints `output`.

    When `record_prompt_to` is given, the script also writes stdin (the prompt
    that `auto_recap.py` pipes into `claude -p`) to that path so tests can
    assert which prompt template was used.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    script = tmp_path / "fake_claude.sh"
    body = "#!/usr/bin/env bash\n"
    if record_prompt_to is not None:
        body += f"cat > {record_prompt_to.as_posix()!r}\n"
    if sleep:
        body += f"sleep {sleep}\n"
    # use printf to preserve exact content
    body += "cat <<'KGEOF'\n" + output + "\nKGEOF\n"
    body += f"exit {exit_code}\n"
    script.write_text(body)
    script.chmod(script.stat().st_mode | stat.S_IEXEC | stat.S_IRWXU)
    return script


def make_vault(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Set up a minimal vault with README + daily-notes folder. Returns (vault, daily_folder, repo_root).

    Folder names here are deliberately neutral (no real-world vault layout
    references); auto-recap learns the layout from env vars (KG_DAILY_FOLDER)
    so it never needs to know names like '04_DailyNotes'.
    """
    repo = tmp_path / "vault-repo"
    vault = repo / "vault"
    daily = vault / DAILY_FOLDER_REL
    repo.mkdir()
    vault.mkdir()
    daily.mkdir()
    (vault / "README.md").write_text(
        textwrap.dedent(
            f"""\
            # Vault README

            ## Conventions
            - Daily notes live in `{DAILY_FOLDER_REL}/`, filename `YYYY-MM-DD.md`.
            """
        )
    )
    # git init so commit/push path is exercised (we'll skip push via env)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    # initial commit so the working tree is well-formed
    (repo / ".gitkeep").write_text("")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return vault, daily, repo


def _transcript_path(state_home: Path, session_id: str) -> Path:
    return state_home / "transcripts" / f"{session_id}.jsonl"


def write_session_log(state_home: Path, sid8: str, lines: list[str], vault: Path | None = None) -> Path:
    """Append tool calls to the session's transcript (see tests/transcripts.py for the line format)."""
    return write_transcript(_transcript_path(state_home, sid8 + "-uuid"), lines, vault)


def run_hook(payload: dict, *, env_extra: dict[str, str], state_home: Path,
             args: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["XDG_STATE_HOME"] = str(state_home)
    env["HOME"] = str(state_home.parent / "fakehome")
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    env["KG_AUTO_RECAP_NO_PUSH"] = "1"  # never push during tests
    env["PYTHONPATH"] = str(REPO_ROOT)
    for k, v in env_extra.items():
        env[k] = v
    transcript = _transcript_path(state_home, str(payload.get("session_id")))
    if "transcript_path" not in payload and transcript.is_file():
        payload = {**payload, "transcript_path": str(transcript)}
    return subprocess.run(
        [sys.executable, "-m", "recap.autorecap", *args],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env=env,
        timeout=30,
        check=False,
    )


def assert_continue(stdout: str) -> None:
    obj = json.loads(stdout.strip().splitlines()[-1])
    assert obj.get("continue") is True
    assert obj.get("suppressOutput") is True


TIMELINE_BODY = "### Timeline\n\n- 11:00–11:05 a/b.py を編集\n"


def _canned_recap_with_discovery(folder=DAILY_FOLDER_REL, filename=None,
                               filename_pattern="{date}.md", insert_before=""):
    """Build a canned Claude output: kg-discovery block + ### Timeline section.

    The new (cold-cache) contract: Claude returns discovery metadata followed
    by a `### Timeline` activity log. Python assembles the block markers and
    header around them.
    """
    if filename is None:
        filename = f"{_dt.date.today().isoformat()}.md"
    return (
        "<!-- kg-discovery -->\n"
        f"folder: {folder}\nfilename: {filename}\n"
        f"filename_pattern: {filename_pattern}\ninsert_before: {insert_before}\n"
        "<!-- /kg-discovery -->\n" + TIMELINE_BODY
    )


def _canned_recap_timeline_only():
    """Canned output with NO kg-discovery block — the warm-cache compose path."""
    return TIMELINE_BODY


CANNED_RECAP = _canned_recap_with_discovery()


# --- opt-in gate -------------------------------------------------------------

def test_no_op_when_env_unset(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    res = run_hook(
        {"session_id": "testabcd-uuid"},
        env_extra={"KG_VAULT": str(vault)},  # KG_AUTO_RECAP NOT set
        state_home=state,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert not (daily / f"{today}.md").exists()


def test_no_op_when_no_vault(tmp_path):
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    res = run_hook(
        {"session_id": "testabcd-uuid"},
        env_extra={"KG_AUTO_RECAP": "1"},  # KG_VAULT unset
        state_home=state,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)


def test_no_op_when_no_session_log(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    fake = make_fake_claude(tmp_path, CANNED_RECAP)
    res = run_hook(
        {"session_id": "testabcd-uuid"},
        env_extra=happy_env(vault, fake),
        state_home=state,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)


# --- discovery / env-var configuration --------------------------------------

def test_writes_via_discovery_when_env_unset(tmp_path):
    """With KG_DAILY_FOLDER unset, Claude's kg-discovery block drives the write."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    # remove both env keys so only the kg-discovery block can resolve the path
    del env["KG_DAILY_FOLDER"]
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert (daily / f"{today}.md").exists(), "discovery-driven write should have created the daily note"


def test_no_op_when_env_unset_and_no_discovery(tmp_path):
    """No env override and no kg-discovery block → no-op (never guess a folder)."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_timeline_only())
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert not (daily / f"{today}.md").exists()


def test_no_op_when_daily_folder_path_invalid(tmp_path):
    """When KG_DAILY_FOLDER points at a missing path, auto-recap degrades to no-op."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, CANNED_RECAP)
    env = happy_env(vault, fake)
    env["KG_DAILY_FOLDER"] = "nonexistent-folder"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert not (daily / f"{today}.md").exists()


def test_logs_hint_when_discovery_prefixes_vault_basename(tmp_path):
    """When discovery emits folder=<vault.basename>/<sub>, log a diagnostic hint.

    Reproduces the failure mode where a tree-format README's top node (which
    represents the vault root itself) is mistakenly included as a path prefix,
    producing a doubled path that does not exist. Auto-recap stays a no-op,
    but the log gains a hint line so the user can clarify their README or
    the discovery prompt.
    """
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    bad_folder = f"{vault.name}/{DAILY_FOLDER_REL}"
    fake = make_fake_claude(
        tmp_path,
        _canned_recap_with_discovery(folder=bad_folder),
    )
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]  # force the discovery path
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert not (daily / f"{today}.md").exists()
    log_path = state / "knowledge-gardener" / "auto-recap.log"
    log_content = log_path.read_text(encoding="utf-8")
    assert "daily folder does not exist" in log_content
    assert "hint:" in log_content
    assert vault.name in log_content


def test_env_override_wins_over_discovery(tmp_path):
    """When both env KG_DAILY_FOLDER and kg-discovery folder are set, env wins."""
    vault, _, _ = make_vault(tmp_path)
    # second folder the env will point to (different from the one Claude discovers)
    alt = vault / "alt-daily"
    alt.mkdir()
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    # Claude discovers DAILY_FOLDER_REL ("daily") but env points at "alt-daily"
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery(folder=DAILY_FOLDER_REL))
    env = happy_env(vault, fake)
    env["KG_DAILY_FOLDER"] = "alt-daily"
    # the discovery's filename still drives the filename (no KG_DAILY_FILENAME set)
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    today = _dt.date.today().isoformat()
    assert (alt / f"{today}.md").exists(), "env override should have placed the note under alt-daily"
    assert not (vault / DAILY_FOLDER_REL / f"{today}.md").exists()


def test_insert_before_anchor_places_block_above_heading(tmp_path):
    """KG_DAILY_INSERT_BEFORE makes the recap block land above the named heading."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    today = _dt.date.today().isoformat()
    # pre-seed the daily note with a trailing section the anchor should land above
    (daily / f"{today}.md").write_text(
        "## Existing top\n\nsome body\n\n## Carry over\n\n- left for tomorrow\n",
        encoding="utf-8",
    )
    fake = make_fake_claude(tmp_path, _canned_recap_timeline_only())
    env = happy_env(vault, fake)
    # Pre-resolve the path (folder+filename) so the env insert_before anchor is
    # honoured via the warm path rather than discovery.
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_DAILY_INSERT_BEFORE"] = "## Carry over"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    content = (daily / f"{today}.md").read_text(encoding="utf-8")
    block_idx = content.index("<!-- kg-recap-sid:testabcd -->")
    anchor_idx = content.index("## Carry over")
    assert block_idx < anchor_idx, "recap block should land before the anchor heading"
    assert "left for tomorrow" in content, "anchor section content must survive"


# --- happy path --------------------------------------------------------------

def test_writes_session_block_on_happy_path(tmp_path):
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd",
                      ["00:00 tool=Edit target=a.md", "09:05 tool=Bash target=git commit -m x"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=happy_env(vault, fake), state_home=state)
    assert res.returncode == 0
    content = (daily / f"{_dt.date.today().isoformat()}.md").read_text()
    assert "<!-- kg-recap-sid:testabcd -->" in content
    assert "### Timeline" in content
    assert "11:00–11:05 a/b.py を編集" in content   # AI timeline upgraded from canned output
    assert "<!-- /kg-recap-sid:testabcd -->" in content


def test_idempotent_replaces_existing_block(tmp_path):
    """Two substantive runs over the SAME window (cursor + throttle marker cleared) →
    the AI Timeline is replaced, not duplicated."""
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake1 = make_fake_claude(tmp_path / "v1", _canned_recap_with_discovery())
    env = happy_env(vault, fake1)
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    # second run with a different AI timeline but same sid → should REPLACE it
    timeline2 = "### Timeline\n\n- 11:00–11:05 更新後のタイムライン\n"
    updated = (
        "<!-- kg-discovery -->\n"
        f"folder: {DAILY_FOLDER_REL}\nfilename: {_dt.date.today().isoformat()}.md\n"
        "filename_pattern: {date}.md\ninsert_before: \n"
        "<!-- /kg-discovery -->\n" + timeline2
    )
    fake2 = make_fake_claude(tmp_path / "v2", updated)
    # bypass the throttle by clearing its marker; also clear cursor so the aggregator
    # re-processes the full log over the same window.
    sessions = state / "knowledge-gardener" / "sessions"
    (sessions / ".last-recap-testabcd").unlink(missing_ok=True)

    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(fake2)
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    content = (daily / f"{_dt.date.today().isoformat()}.md").read_text()
    # one block, second Timeline replaced the first, not duplicated
    assert content.count("<!-- kg-recap-sid:testabcd -->") == 1
    assert "更新後のタイムライン" in content
    assert "11:00–11:05 a/b.py を編集" not in content


# --- error handling ---------------------------------------------------------

def test_llm_success_uses_ai_timeline(tmp_path):
    """When the LLM returns a ### Timeline section, its bullets replace the
    deterministic timeline in the written block."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    # Canned output includes TIMELINE_BODY → AI timeline should be used.
    fake = make_fake_claude(tmp_path, TIMELINE_BODY)
    env = happy_env(vault, fake)
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    content = (daily / f"{today}.md").read_text()
    assert "11:00–11:05 a/b.py を編集" in content   # AI timeline used
    assert "### KPT" not in content


def test_llm_failure_writes_deterministic_timeline(tmp_path):
    """When the LLM fails but the daily path is pre-resolved, the deterministic
    Timeline is still written (no KPT on failure)."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, "", exit_code=2)
    env = happy_env(vault, fake)
    # Pre-resolve the daily path so the LLM failure does not block the write.
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    note = daily / f"{today}.md"
    assert note.exists()
    content = note.read_text()
    assert "### Timeline" in content      # deterministic timeline still written
    assert "a.md" in content             # deterministic timeline carries real bullets, not just a heading
    assert "### KPT" not in content       # no KPT on LLM failure


def test_claude_output_without_a_timeline_section_falls_back_to_deterministic(tmp_path):
    """Substantive Stop, pre-resolved path (compose prompt), claude exits 0 but
    returns output with NO `### Timeline` section → extract_timeline_bullets
    returns None and the deterministic mechanical bullets are written instead.

    Distinct from test_llm_failure_writes_deterministic_timeline, whose fake
    claude exits non-zero (call_claude returns None), and from
    test_topicless_then_substantive_keeps_timeline, whose garbage-output Stop is
    non-substantive so claude is never invoked at all.
    """
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    # Exit 0, non-empty, but no `### Timeline` heading anywhere.
    fake = make_fake_claude(tmp_path, "just some prose, no timeline section")
    env = happy_env(vault, fake)
    # Pre-resolve the path so the compose prompt runs and the write does not
    # depend on a kg-discovery block the garbage output does not carry.
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    assert_continue(res.stdout)
    note = daily / f"{today}.md"
    assert note.exists()
    content = note.read_text()
    assert "<!-- kg-recap-sid:testabcd -->" in content
    assert "### Timeline" in content
    assert "- 00:00  Edit a.md" in content              # deterministic bullets used
    assert "just some prose" not in content             # raw model output never leaks in
    assert "11:00–11:05 a/b.py を編集" not in content    # not the AI TIMELINE_BODY bullet
    assert "### KPT" not in content


def test_no_op_when_claude_nonzero_exit(tmp_path):
    """LLM failure with NO pre-resolved path (cold-cache, no KG_DAILY_FILENAME) → no-op."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, "", exit_code=2)
    res = run_hook(
        {"session_id": "testabcd-uuid"},
        env_extra=happy_env(vault, fake),  # happy_env has KG_DAILY_FOLDER but not KG_DAILY_FILENAME
        state_home=state,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)
    today = _dt.date.today().isoformat()
    assert not (daily / f"{today}.md").exists()


def test_no_op_when_claude_binary_missing(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    res = run_hook(
        {"session_id": "testabcd-uuid"},
        env_extra={
            **happy_env(vault, Path("/nonexistent/path/to/claude")),
        },
        state_home=state,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)


def test_malformed_stdin_does_not_crash(tmp_path):
    env = os.environ.copy()
    env["KG_AUTO_RECAP"] = "1"
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    env["HOME"] = str(tmp_path / "home")
    Path(env["HOME"]).mkdir(parents=True, exist_ok=True)
    env["PYTHONPATH"] = str(REPO_ROOT)
    res = subprocess.run(
        [sys.executable, "-m", "recap.autorecap"],
        input="not json {",
        text=True,
        capture_output=True,
        env=env,
        timeout=10,
        check=False,
    )
    assert res.returncode == 0
    assert_continue(res.stdout)


# --- throttle and final pass --------------------------------------------------

FINAL_WORKER = ("--final-worker",)


def _append_log(state: Path, sid8: str, line: str) -> None:
    write_session_log(state, sid8, [line])


def _timeline(text: str) -> str:
    return "### Timeline\n\n- " + text + "\n"


def test_stop_within_interval_leaves_the_vault_alone(tmp_path):
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery()))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    note = daily / f"{_dt.date.today().isoformat()}.md"
    before = note.read_text()
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    recorded = tmp_path / "second-prompt.txt"
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(
        tmp_path / "v2", _timeline("09:00–09:10 should not appear"), record_prompt_to=recorded))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    assert not recorded.exists(), "a throttled Stop must not call claude"
    assert note.read_text() == before
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout == head


def test_stop_after_interval_composes_again(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery()))
    env["KG_RECAP_INTERVAL_MINUTES"] = "0"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(tmp_path / "v2", _timeline("09:00–09:10 second pass")))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert "second pass" in (daily / f"{_dt.date.today().isoformat()}.md").read_text()


def test_nonsubstantive_stop_writes_nothing_and_does_not_throttle(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "earlyrun"
    today = _dt.date.today().isoformat()
    env_common = {"KG_DAILY_FILENAME": f"{today}.md"}
    write_session_log(state, sid8, ["00:00 tool=mcp__Notion__notion-fetch target=x",
                                    "00:00 tool=WebSearch target=y"])
    recorded = tmp_path / "prompt.txt"
    fake1 = make_fake_claude(tmp_path / "f1", "SHOULD_NOT_APPEAR", record_prompt_to=recorded)
    run_hook({"session_id": sid8 + "-uuid"},
             env_extra={**happy_env(vault, fake1), **env_common}, state_home=state)
    note = daily / f"{today}.md"
    assert not note.exists()
    assert not recorded.exists()

    # the first substantive Stop right after it still writes at once
    _append_log(state, sid8, "now tool=Edit target=a.md")
    fake2 = make_fake_claude(tmp_path / "f2", _canned_recap_timeline_only())
    run_hook({"session_id": sid8 + "-uuid"},
             env_extra={**happy_env(vault, fake2), **env_common}, state_home=state)
    assert "11:00–11:05 a/b.py を編集" in note.read_text()


def test_final_pass_ignores_the_throttle(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery()))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(tmp_path / "v2", _timeline("09:00–09:10 final pass")))
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state, args=FINAL_WORKER)
    assert_continue(res.stdout)
    assert "final pass" in (daily / f"{_dt.date.today().isoformat()}.md").read_text()


def test_final_pass_without_new_activity_does_nothing(tmp_path):
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery()))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout

    recorded = tmp_path / "final-prompt.txt"
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(
        tmp_path / "v2", _timeline("should not appear"), record_prompt_to=recorded))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state, args=FINAL_WORKER)
    assert not recorded.exists()
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout == head


def test_final_pass_writes_the_mechanical_timeline_for_a_small_session(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "readonly"
    today = _dt.date.today().isoformat()
    write_session_log(state, sid8,
                      ["00:00 tool=mcp__Notion__notion-fetch target=x",
                       "00:00 tool=WebSearch target=y"])
    recorded = tmp_path / "prompt.txt"
    env = happy_env(vault, make_fake_claude(tmp_path, "SHOULD_NOT_APPEAR", record_prompt_to=recorded))
    # A non-substantive session never spends an LLM discovery call, so it needs a
    # pre-resolved path (folder+filename) for the Timeline-only write to land.
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    res = run_hook({"session_id": sid8 + "-uuid"}, env_extra=env, state_home=state, args=FINAL_WORKER)
    assert res.returncode == 0
    content = (daily / f"{today}.md").read_text()
    assert "- 00:00  Web×1, MCP Notion×1" in content
    assert not recorded.exists()


def test_final_hook_returns_at_once_and_the_detached_worker_writes(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery(), sleep=2))
    t0 = time.monotonic()
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state, args=("--final",))
    elapsed = time.monotonic() - t0
    assert_continue(res.stdout)
    assert elapsed < 1.5, f"SessionEnd hook took {elapsed:.2f}s"
    note = daily / f"{_dt.date.today().isoformat()}.md"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not (note.exists() and "a/b.py を編集" in note.read_text()):
        time.sleep(0.2)
    assert "a/b.py を編集" in note.read_text()


def test_final_hook_is_a_no_op_without_opt_in(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _canned_recap_with_discovery()))
    env["KG_AUTO_RECAP"] = "0"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state, args=("--final",))
    assert_continue(res.stdout)
    time.sleep(1)
    assert not (daily / f"{_dt.date.today().isoformat()}.md").exists()


def test_later_pass_gets_the_previous_timeline_and_only_the_new_slice(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _timeline("09:00–09:00 a.md を直した(理由: X)")))
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_RECAP_INTERVAL_MINUTES"] = "0"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    recorded = tmp_path / "second-prompt.txt"
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(
        tmp_path / "v2", _timeline("09:00–09:10 merged"), record_prompt_to=recorded))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    prompt = recorded.read_text(encoding="utf-8")
    assert "- 09:00–09:00 a.md を直した(理由: X)" in prompt
    assert re.search(r"- \d\d:\d\d  Edit b\.md", prompt)
    assert "- 00:00  Edit a.md" not in prompt   # only the slice after the previous pass
    assert "{{" not in prompt


def test_first_pass_prompt_says_there_is_no_previous_timeline(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    recorded = tmp_path / "prompt.txt"
    env = happy_env(vault, make_fake_claude(tmp_path, _timeline("09:00–09:00 x"), record_prompt_to=recorded))
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert "(none: this is the first pass for the session)" in recorded.read_text(encoding="utf-8")


def test_failed_later_pass_keeps_the_composed_timeline(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, _timeline("09:00–09:00 composed bullet")))
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_RECAP_INTERVAL_MINUTES"] = "0"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    note = daily / f"{today}.md"
    before = note.read_text()

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(tmp_path / "v2", "boom", exit_code=1))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert note.read_text() == before

    # the uncovered activity is still picked up by the next pass
    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(tmp_path / "v3", _timeline("09:00–09:10 recovered")))
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state, args=FINAL_WORKER)
    assert "recovered" in note.read_text()


def test_mechanical_timeline_is_refreshed_by_a_later_mechanical_pass(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    env = happy_env(vault, make_fake_claude(tmp_path, "boom", exit_code=1))
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_RECAP_INTERVAL_MINUTES"] = "0"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    note = daily / f"{today}.md"
    assert "- 00:00  Edit a.md" in note.read_text()

    _append_log(state, "testabcd", "now tool=Edit target=b.md")
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert re.search(r"- \d\d:\d\d  Edit b\.md", note.read_text())


def test_headless_call_is_lean_and_cannot_recurse(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    argv_file = tmp_path / "argv.txt"
    env_file = tmp_path / "env.txt"
    fake = tmp_path / "fake_claude.sh"
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$@\" > {argv_file.as_posix()!r}\n"
        f"printf '%s' \"$KG_AUTO_RECAP\" > {env_file.as_posix()!r}\n"
        "cat > /dev/null\n"
        "cat <<'KGEOF'\n" + _canned_recap_with_discovery() + "\nKGEOF\n"
    )
    fake.chmod(0o755)
    env = happy_env(vault, fake)
    env["KG_AUTO_RECAP_MODEL"] = "haiku"
    run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)

    argv = argv_file.read_text().split("\n")
    assert argv[0] == "-p"
    assert "--safe-mode" in argv and "--no-session-persistence" in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--system-prompt") + 1]
    assert env_file.read_text() == "0"


def test_headless_call_defaults_to_sonnet(tmp_path, monkeypatch):
    from recap.autorecap import __main__ as autorecap
    seen = {}

    def fake_run(cmd, **kwargs):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    monkeypatch.delenv("KG_AUTO_RECAP_MODEL", raising=False)
    monkeypatch.setattr(autorecap.subprocess, "run", fake_run)
    assert autorecap.call_claude("prompt", timeout=5) == "ok"
    assert seen["cmd"][seen["cmd"].index("--model") + 1] == "sonnet"


def test_no_commit_when_the_note_already_matches_head(tmp_path, monkeypatch):
    """A note that equals HEAD (another session's commit carried the block, or a
    fixer hook restored it) used to end in `git commit failed ... nothing to commit`."""
    vault, daily, repo = make_vault(tmp_path)
    monkeypatch.setenv("KG_AUTO_RECAP_NO_PUSH", "1")
    note = daily / "2026-01-01.md"
    note.write_text("block\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "other session"], cwd=repo, check=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout

    assert daily_note.commit_file(repo, note, "water: x") == daily_note.CLEAN

    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout == head
    log_file = hook_io.log_path()
    assert not log_file.exists() or "git commit failed" not in log_file.read_text()


# --- git commit -------------------------------------------------------------

def test_commit_subject_uses_the_marker_key_form(tmp_path):
    """With no topic source left, every commit subject takes the legacy
    `water: {today} daily auto-recap ({marker_key})` form."""
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "subjfrm1"
    write_session_log(state, sid8, ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    run_hook(
        {"session_id": sid8 + "-uuid"},
        env_extra=happy_env(vault, fake),
        state_home=state,
    )
    proc = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    today = _dt.date.today().isoformat()
    assert proc.stdout.strip() == f"water: {today} daily auto-recap ({sid8})"


# --- per-Stop block accumulation --------------------------------------------

def test_two_stops_coalesce_into_one_block(tmp_path):
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "twostops"
    today = _dt.date.today()
    write_session_log(state, sid8, ["00:00 tool=Edit target=a.md"])
    fake1 = make_fake_claude(tmp_path / "f1", _canned_recap_with_discovery())
    run_hook({"session_id": sid8 + "-uuid"}, env_extra=happy_env(vault, fake1), state_home=state)

    write_session_log(state, sid8, ["now tool=Edit target=b.md"])
    (state / "knowledge-gardener" / "sessions" / f".last-recap-{sid8}").touch()
    os.utime(state / "knowledge-gardener" / "sessions" / f".last-recap-{sid8}", (0, 0))  # interval long past
    fake2 = make_fake_claude(tmp_path / "f2", _canned_recap_timeline_only())
    run_hook({"session_id": sid8 + "-uuid"}, env_extra=happy_env(vault, fake2), state_home=state)

    text = (daily / f"{today.isoformat()}.md").read_text()
    # One block (replace semantics): open + close markers appear exactly once each.
    assert text.count(f"<!-- kg-recap-sid:{sid8} -->") == 1
    assert text.count(f"<!-- /kg-recap-sid:{sid8} -->") == 1
    # Second stop's canned output has TIMELINE_BODY → AI timeline replaces deterministic;
    # the block carries the latest whole-session Timeline from the LLM output.
    assert "11:00–11:05 a/b.py を編集" in text
    assert "### KPT" not in text


def test_rerun_same_window_is_idempotent(tmp_path):
    """Stop hook re-runs with no new activity → no duplicate marker in the daily."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "idemp012"
    today = _dt.date.today()

    write_session_log(state, sid8, ["11:00 tool=Edit target=c.md"])
    fake = make_fake_claude(tmp_path / "fake", _canned_recap_with_discovery())
    # First run.
    run_hook({"session_id": sid8 + "-uuid"}, env_extra=happy_env(vault, fake), state_home=state)
    # Clear the throttle marker so only the lack of new activity stops the second run.
    sessions = state / "knowledge-gardener" / "sessions"
    (sessions / f".last-recap-{sid8}").unlink(missing_ok=True)
    # Second run with no new log activity → cursor at 11:00 → aggregator
    # filters everything out → no-op. The daily must not gain a duplicate.
    run_hook({"session_id": sid8 + "-uuid"}, env_extra=happy_env(vault, fake), state_home=state)

    daily_path = daily / f"{today.isoformat()}.md"
    text = daily_path.read_text()
    # Bare marker appears exactly twice (one open + one close), not four.
    assert text.count(f"kg-recap-sid:{sid8}") == 2
    # AI timeline from canned output appears exactly once (idempotent replace).
    assert text.count("11:00–11:05 a/b.py を編集") == 1


# --- discovery cache --------------------------------------------------------


def _readme_hash_for(vault: Path) -> str:
    """Mirror auto_recap.compute_readme_hash for tests (stdlib only, no import)."""
    import hashlib
    parts: list[bytes] = []
    for candidate in (vault / "README.md", vault.parent / "README.md"):
        if candidate.is_file():
            parts.append(candidate.read_bytes())
            parts.append(b"\x00")
    return hashlib.sha256(b"".join(parts)).hexdigest()


def _cache_path_for(state_home: Path, readme_hash: str) -> Path:
    return state_home / "knowledge-gardener" / "discovery" / f"{readme_hash}.json"


def test_miss_path_writes_discovery_cache(tmp_path):
    """On a cache miss the full prompt is used and the resulting discovery is cached."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]  # force the discovery path
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0
    today = _dt.date.today().isoformat()
    assert (daily / f"{today}.md").exists()

    cache_path = _cache_path_for(state, _readme_hash_for(vault))
    assert cache_path.is_file(), "discovery cache should be written on miss-path success"
    cached = json.loads(cache_path.read_text())
    assert cached["folder"] == DAILY_FOLDER_REL
    assert cached["filename_pattern"] == "{date}.md"
    assert cached["readme_hash"] == _readme_hash_for(vault)


def test_hit_path_uses_compose_only_prompt(tmp_path):
    """A pre-existing cache entry routes the hook through the compose-only prompt."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])

    # Pre-seed the cache so pre_resolve_daily_path succeeds without an LLM call.
    readme_hash = _readme_hash_for(vault)
    cache_path = _cache_path_for(state, readme_hash)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps({
        "schema": daily_note_resolver._CACHE_SCHEMA_VERSION,
        "readme_hash": readme_hash,
        "folder": DAILY_FOLDER_REL,
        "filename_pattern": "{date}.md",
        "insert_before": "",
        "discovered_at": "2026-01-01T00:00:00",
    }))

    # Compose-only fake: returns just a ### Timeline section, no kg-discovery metadata.
    recorded = tmp_path / "claude-prompt.txt"
    fake = make_fake_claude(
        tmp_path,
        _canned_recap_timeline_only(),
        record_prompt_to=recorded,
    )
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]  # would otherwise short-circuit before cache lookup
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0

    today = _dt.date.today().isoformat()
    assert (daily / f"{today}.md").exists()

    prompt_text = recorded.read_text(encoding="utf-8")
    assert "## Discovery rules" not in prompt_text, (
        "compose-only prompt must not contain the discovery rules section"
    )
    assert "Vault README" not in prompt_text, (
        "compose-only prompt must not embed the vault README"
    )
    # The compose prompt no longer carries a marker; it carries the {{...}}-
    # substituted TODAY / TIMELINE / TRANSCRIPT_SLICE inputs (the reduced
    # placeholder set — no DAILY_TEMPLATE, PRIOR_KPT, or VAULT_README).
    assert "kg-recap-sid" not in prompt_text
    assert "- 00:00  Edit a.md" in prompt_text
    assert "{{" not in prompt_text, (
        "every {{...}} placeholder must be substituted; a leftover literal "
        "(e.g. {{PRIOR_KPT}}) would reach the model unsubstituted"
    )


def test_cached_discovery_still_writes_the_references_section(tmp_path):
    """The cache used to drop references_section, so only the cold-cache pass
    recorded the notes a session consulted."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    today = _dt.date.today().isoformat()
    (vault / "notes").mkdir()
    for name in ("first", "second"):
        (vault / "notes" / f"{name}.md").write_text(f"# {name}\n")
    discovery = (
        "<!-- kg-discovery -->\n"
        f"folder: {DAILY_FOLDER_REL}\nfilename: {today}.md\n"
        "filename_pattern: {date}.md\ninsert_before: \n"
        "references_section: ## Consulted\n"
        "<!-- /kg-discovery -->\n" + TIMELINE_BODY
    )
    env = happy_env(vault, make_fake_claude(tmp_path / "f1", discovery))
    del env["KG_DAILY_FOLDER"]  # discovery, then the cache, must supply everything

    write_session_log(state, "coldpass", ["00:00 tool=Edit target=a.md",
                                          "00:00 tool=ReadNote target=notes/first.md"], vault)
    run_hook({"session_id": "coldpass-uuid"}, env_extra=env, state_home=state)
    note = daily / f"{today}.md"
    assert "- [first](../notes/first.md)" in note.read_text()

    env["KG_AUTO_RECAP_CLAUDE_CMD"] = str(make_fake_claude(tmp_path / "f2", _canned_recap_timeline_only()))
    write_session_log(state, "warmpass", ["10:00 tool=Edit target=b.md",
                                          "10:00 tool=ReadNote target=notes/second.md"], vault)
    run_hook({"session_id": "warmpass-uuid"}, env_extra=env, state_home=state)
    text = note.read_text()
    assert "- [second](../notes/second.md)" in text
    assert text.count("## Consulted") == 1


def test_readme_change_invalidates_cache(tmp_path):
    """Editing the README produces a new hash; the old cache entry is bypassed."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])

    # Cache keyed by a stale hash (the README's current hash gets a different file).
    stale_hash = "0" * 64
    stale_cache = _cache_path_for(state, stale_hash)
    stale_cache.parent.mkdir(parents=True, exist_ok=True)
    stale_cache.write_text(json.dumps({
        "schema": daily_note_resolver._CACHE_SCHEMA_VERSION,
        "readme_hash": stale_hash,
        "folder": "stale-folder",  # would resolve to a non-existent path
        "filename_pattern": "{date}.md",
        "insert_before": "",
        "discovered_at": "2026-01-01T00:00:00",
    }))

    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0

    today = _dt.date.today().isoformat()
    assert (daily / f"{today}.md").exists(), "miss-path discovery should have written the daily note"
    fresh_cache = _cache_path_for(state, _readme_hash_for(vault))
    assert fresh_cache.is_file(), "a new cache entry keyed by the current README hash should exist"
    # Stale entry left in place — pruning stale hashes is out of scope; no harm done.
    assert stale_cache.is_file()


def test_corrupted_cache_falls_back_to_discovery(tmp_path):
    """A malformed cache JSON does not crash the hook; it falls back to the miss path."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])

    cache_path = _cache_path_for(state, _readme_hash_for(vault))
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text("{not json")

    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    del env["KG_DAILY_FOLDER"]
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0

    today = _dt.date.today().isoformat()
    assert (daily / f"{today}.md").exists()
    # cache file was overwritten with a valid entry on the miss-path success
    cached = json.loads(cache_path.read_text())
    assert cached.get("readme_hash") == _readme_hash_for(vault)


# --- end discovery cache ----------------------------------------------------


def test_legacy_bare_sid_block_left_untouched(tmp_path):
    """A daily note that already contains a legacy <!-- kg-recap-sid:abc12345 --> block
    (without HHMM suffix) must not be matched, replaced, or collided with by the new code."""
    vault, daily, _ = make_vault(tmp_path)
    state = tmp_path / "state"
    sid8 = "leg00001"
    today = _dt.date.today()
    daily_path = daily / f"{today.isoformat()}.md"
    # Seed two legacy blocks:
    #  - a bare block under a DIFFERENT sid (must stay untouched), and
    #  - an HHMM-suffixed block under the SAME sid we're about to write under
    #    (the (?![-\w]) guard must not let the new bare marker collide with it).
    legacy_block = (
        "<!-- kg-recap-sid:oldlegcy -->\n"
        "## Session legacy 〜 do not touch\n"
        "legacy body\n"
        "<!-- /kg-recap-sid:oldlegcy -->\n"
        f"<!-- kg-recap-sid:{sid8}-1400 -->\n"
        "## Session 14:00 〜 legacy suffixed\n"
        "legacy suffixed body\n"
        f"<!-- /kg-recap-sid:{sid8}-1400 -->\n"
    )
    daily_path.write_text(legacy_block, encoding="utf-8")

    write_session_log(state, sid8, ["14:00 tool=Edit target=d.md"])
    fake = make_fake_claude(tmp_path / "fake", _canned_recap_with_discovery())
    run_hook({"session_id": sid8 + "-uuid"}, env_extra=happy_env(vault, fake), state_home=state)

    text = daily_path.read_text()
    assert "kg-recap-sid:oldlegcy" in text  # legacy (other sid) preserved
    assert f"kg-recap-sid:{sid8}-1400" in text  # legacy suffixed block preserved
    assert "legacy suffixed body" in text
    # the NEW bare-sid8 block is created beside the legacy suffixed one
    assert f"<!-- kg-recap-sid:{sid8} -->" in text


def test_new_daily_note_is_seeded_from_the_template(tmp_path):
    """A daily note the hook creates starts from the vault's template, not an empty file."""
    vault, daily, _ = make_vault(tmp_path)
    tmpl = vault / "templates" / "daily.md"
    tmpl.parent.mkdir(parents=True)
    tmpl.write_text("---\ntitle: {{date}}\ndate: {{date}}\n---\n")
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])
    today = _dt.date.today().isoformat()

    fake = make_fake_claude(tmp_path, _canned_recap_timeline_only())
    env = happy_env(vault, fake)
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_DAILY_TEMPLATE"] = "templates/daily.md"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0

    text = (daily / f"{today}.md").read_text()
    assert text.startswith(f"---\ntitle: {today}\ndate: {today}\n---\n")
    assert "### Timeline" in text


def test_existing_daily_note_is_not_reseeded(tmp_path):
    """The template only seeds a brand-new file; an existing note keeps its own head."""
    vault, daily, _ = make_vault(tmp_path)
    tmpl = vault / "templates" / "daily.md"
    tmpl.parent.mkdir(parents=True)
    tmpl.write_text("---\ntitle: {{date}}\n---\n")
    today = _dt.date.today().isoformat()
    (daily / f"{today}.md").write_text("## 今日作成したノート\n\n- x\n")
    state = tmp_path / "state"
    write_session_log(state, "testabcd", ["00:00 tool=Edit target=a.md"])

    fake = make_fake_claude(tmp_path, _canned_recap_timeline_only())
    env = happy_env(vault, fake)
    env["KG_DAILY_FILENAME"] = f"{today}.md"
    env["KG_DAILY_TEMPLATE"] = "templates/daily.md"
    res = run_hook({"session_id": "testabcd-uuid"}, env_extra=env, state_home=state)
    assert res.returncode == 0

    text = (daily / f"{today}.md").read_text()
    assert text.startswith("## 今日作成したノート\n")
    assert "title:" not in text


# --- commit scope / push retry ----------------------------------------------

def test_commit_does_not_sweep_in_other_staged_files(tmp_path):
    """A file staged by someone else must not be swept into the recap commit.

    The vault is shared: the user's own session (or another agent) can have
    files staged in the index while the Stop hook fires. A bare `git commit`
    would commit those too.
    """
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    other = repo / "unrelated.md"
    other.write_text("staged by someone else\n")
    subprocess.run(["git", "add", "unrelated.md"], cwd=repo, check=True)

    write_session_log(state, "scopetst", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    run_hook(
        {"session_id": "scopetst-uuid"},
        env_extra=happy_env(vault, fake),
        state_home=state,
    )

    proc = subprocess.run(
        ["git", "show", "--name-only", "--pretty=format:", "HEAD"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    committed = [line for line in proc.stdout.splitlines() if line.strip()]
    today = _dt.date.today().isoformat()
    assert len(committed) == 1
    assert committed[0].endswith(f"{DAILY_FOLDER_REL}/{today}.md")
    assert "unrelated.md" not in committed

    # the other file is still staged and uncommitted, exactly as it was
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "unrelated.md" in staged.stdout


def _init_remote(tmp_path: Path, repo: Path) -> tuple[Path, Path]:
    """Give `repo` a bare origin and return (remote, a second clone of it)."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=repo, check=True)
    subprocess.run(["git", "push", "-q", "-u", "origin", "HEAD"], cwd=repo, check=True)
    other = tmp_path / "otherclone"
    subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
    subprocess.run(["git", "config", "user.name", "other"], cwd=other, check=True)
    subprocess.run(["git", "config", "user.email", "o@example.com"], cwd=other, check=True)
    return remote, other


def test_push_retries_after_rebasing_on_remote_changes(tmp_path):
    """Another machine pushing first must not leave the recap commit stranded locally."""
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    remote, other = _init_remote(tmp_path, repo)

    # another machine pushes a commit first → our push would be rejected
    (other / "from-other-machine.md").write_text("earlier push\n")
    subprocess.run(["git", "add", "from-other-machine.md"], cwd=other, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "from other machine"], cwd=other, check=True)
    subprocess.run(["git", "push", "-q"], cwd=other, check=True)

    write_session_log(state, "pushtest", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    env["KG_AUTO_RECAP_NO_PUSH"] = "0"
    run_hook({"session_id": "pushtest-uuid"}, env_extra=env, state_home=state)

    # the recap landed on the remote, on top of the other machine's commit
    subprocess.run(["git", "fetch", "-q"], cwd=other, check=True)
    remote_log = subprocess.run(
        ["git", "log", "--oneline", "-3", "FETCH_HEAD"],
        cwd=other,
        capture_output=True,
        text=True,
        check=True,
    )
    today = _dt.date.today().isoformat()
    assert f"water: {today}" in remote_log.stdout
    assert "from other machine" in remote_log.stdout

    # and nothing is left half-rebased locally
    assert not (repo / ".git" / "rebase-merge").exists()
    assert not (repo / ".git" / "rebase-apply").exists()


def test_push_reapplies_block_when_both_machines_created_the_daily_note(tmp_path):
    """Two machines creating today's note independently must not strand the recap.

    Both sides add the same path, so `pull --rebase` conflicts (add/add). The
    recap is re-applied onto the remote's note instead of aborting, so both
    machines' blocks survive and the branch does not diverge.
    """
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    remote, other = _init_remote(tmp_path, repo)
    today = _dt.date.today().isoformat()

    other_daily = other / "vault" / DAILY_FOLDER_REL / f"{today}.md"
    other_daily.parent.mkdir(parents=True, exist_ok=True)
    other_daily.write_text(
        "<!-- kg-recap-sid:othersid -->\n"
        "## Session 08:00〜08:30  @other\n"
        "\n"
        "### Timeline\n"
        "- 08:00 work on the other machine\n"
        "<!-- /kg-recap-sid:othersid -->\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=other, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "other machine recap"], cwd=other, check=True)
    subprocess.run(["git", "push", "-q"], cwd=other, check=True)

    write_session_log(state, "bothnew0", ["00:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    env["KG_AUTO_RECAP_NO_PUSH"] = "0"
    run_hook({"session_id": "bothnew0-uuid"}, env_extra=env, state_home=state)

    assert not (repo / ".git" / "rebase-merge").exists()
    assert not (repo / ".git" / "rebase-apply").exists()
    subprocess.run(["git", "fetch", "-q"], cwd=repo, check=True)
    ahead_behind = subprocess.run(
        ["git", "rev-list", "--left-right", "--count", "HEAD...@{u}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert ahead_behind.stdout.split() == ["0", "0"]

    subprocess.run(["git", "pull", "-q"], cwd=other, check=True)
    text = other_daily.read_text()
    assert text.count("<!-- kg-recap-sid:othersid -->") == 1
    assert "- 08:00 work on the other machine" in text
    assert text.count("<!-- kg-recap-sid:bothnew0 -->") == 1
    assert "<<<<<<<" not in text


def test_conflicted_push_rebase_finishes_when_git_editor_is_set(tmp_path):
    """A `GIT_EDITOR` in the environment outranks `core.editor`.

    `rebase --continue` then opens that editor; with no terminal it hangs or
    fails, the rebase is aborted, and every later recap stacks on the conflict.
    """
    vault, daily, repo = make_vault(tmp_path)
    state = tmp_path / "state"
    remote, other = _init_remote(tmp_path, repo)
    today = _dt.date.today().isoformat()

    other_daily = other / "vault" / DAILY_FOLDER_REL / f"{today}.md"
    other_daily.parent.mkdir(parents=True, exist_ok=True)
    other_daily.write_text(
        "<!-- kg-recap-sid:othersid -->\n"
        "## Session 08:00〜08:30  @other\n"
        "\n"
        "### Timeline\n"
        "- 08:00 work on the other machine\n"
        "<!-- /kg-recap-sid:othersid -->\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=other, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "other machine recap"], cwd=other, check=True)
    subprocess.run(["git", "push", "-q"], cwd=other, check=True)

    write_session_log(state, "editor00", ["09:00 tool=Edit target=a.md"])
    fake = make_fake_claude(tmp_path, _canned_recap_with_discovery())
    env = happy_env(vault, fake)
    env["KG_AUTO_RECAP_NO_PUSH"] = "0"
    env["GIT_EDITOR"] = "false"  # an editor that cannot run here
    run_hook({"session_id": "editor00-uuid"}, env_extra=env, state_home=state)

    assert not (repo / ".git" / "rebase-merge").exists()
    subprocess.run(["git", "fetch", "-q"], cwd=repo, check=True)
    ahead_behind = subprocess.run(
        ["git", "rev-list", "--left-right", "--count", "HEAD...@{u}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert ahead_behind.stdout.split() == ["0", "0"]


def test_failed_conflict_check_after_continue_aborts_instead_of_skipping(tmp_path, monkeypatch):
    """A failing `git diff` must not be read as "no conflicts left".

    Its stdout is empty on failure, the same as when nothing is unmerged, so
    trusting it alone would `rebase --skip` and drop our commit.
    """
    (tmp_path / "daily").mkdir()
    calls: list[list[str]] = []
    unmerged = [(0, "daily/today.md\n", "")]  # then every check fails

    def fake_git(args, cwd):
        calls.append(args)
        if args == ["push"]:
            return 1, "", "rejected"
        if args == ["pull", "--rebase"]:
            return 1, "", "conflict"
        if args == ["diff", "--name-only", "--diff-filter=U"]:
            return unmerged.pop(0) if unmerged else (128, "", "fatal: index broken")
        if args == ["rebase", "--continue"]:
            return 1, "", "could not commit"
        return 0, "", ""

    monkeypatch.setattr(daily_note, "run_git", fake_git)
    monkeypatch.setattr(daily_note, "_rebase_in_progress", lambda repo_root: True)
    daily_note._push_with_rebase(tmp_path, lambda rel, base, ours: "merged\n")

    assert ["rebase", "--skip"] not in calls
    assert ["rebase", "--abort"] in calls
    assert "push abandoned" in hook_io.log_path().read_text()
