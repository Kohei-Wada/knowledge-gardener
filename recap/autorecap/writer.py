"""Put one recap into the vault: the daily note's block and the session's own file."""
from __future__ import annotations

import contextlib
import fcntl
import pathlib
from typing import Iterator

from ..shared.hook_io import log
from ..shared.paths import vault_lock_path
from .block import existing_timeline_bullets, extract_timeline_bullets, recap_host
from .daily_note import COMMITTED, REJECTED, DailyNote, find_repo_root, push
from .daily_note_resolver import DailyTarget
from .session_file import SessionFile, resolve_session_path
from .session_template import load_template


@contextlib.contextmanager
def _vault_lock() -> Iterator[None]:
    """Serialize vault writes on this machine: concurrent sessions share one index and one daily note."""
    path = vault_lock_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        f = path.open("w")
    except OSError as e:
        log(f"vault lock unavailable: {e!r}")
        yield
        return
    with f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def render_session(session: SessionFile, target: DailyTarget, *, date: str, sid8: str, cwd: str,
                   start_hhmm: str, end_hhmm: str, timeline_bullets: list[str], created_rels: list[str], consulted_rels: list[str]) -> str:
    return session.render(
        template=load_template(target.session_template), date=date, sid8=sid8, cwd=cwd,
        start_hhmm=start_hhmm, end_hhmm=end_hhmm, timeline_bullets=timeline_bullets,
        created_heading=target.session_created, created_rels=created_rels,
        references_heading=target.session_references, note_rels=consulted_rels,
        skip_folders=target.session_links_skip)


def written_timeline(vault: pathlib.Path, target: DailyTarget, *, date: str, start_hhmm: str, sid8: str) -> list[str]:
    """The Timeline an earlier pass left for this session; [] when there is none."""
    if target.session_index:
        path = resolve_session_path(vault, target.session_file, date=date, start_hhmm=start_hhmm, sid8=sid8)
        if path is not None and path.is_file():
            text = path.read_text(encoding="utf-8")
            template = load_template(target.session_template)
            return template.timeline_bullets(text) if template else extract_timeline_bullets(text) or []
    if target.path.is_file():
        return existing_timeline_bullets(target.path.read_text(encoding="utf-8"), sid8)
    return []


def session_label(start_hhmm: str) -> str:
    return f"{start_hhmm} @{recap_host()}"


def write_recap(vault: pathlib.Path, target: DailyTarget, *, date: str, sid8: str,
                start_hhmm: str, end_hhmm: str, timeline_bullets: list[str],
                note_rels: list[str], created_rels: list[str], consulted_rels: list[str],
                cwd: str = "", commit: bool = True) -> bool:
    """Write, commit and push. False when the vault refused the file that holds the Timeline.

    That is the session's own file when the vault keeps a session index in the
    daily note, which then gets one link per session; otherwise it is the daily
    note's block. `note_rels` go to the daily note, `created_rels` and
    `consulted_rels` to the session's file.
    """
    with _vault_lock():
        repo_root = find_repo_root(vault) if commit else None
        if commit and repo_root is None:
            log("vault not in a git repo - skipping commit")
        note = DailyNote(vault, target.path, template=target.template, today_str=date)

        path = resolve_session_path(vault, target.session_file, date=date, start_hhmm=start_hhmm, sid8=sid8)
        indexed = bool(target.session_index and path)
        note_changed = False
        if not indexed:
            note_changed = note.apply_block(
                sid8, start_hhmm=start_hhmm, end_hhmm=end_hhmm,
                timeline_bullets=timeline_bullets, insert_before=target.insert_before,
            )
            if note_changed:
                note.apply_references(target.references_section, note_rels, vault=vault)

        # separate commits: a hook that refuses one file must not hold back the other
        session_status = None
        if path is not None:
            session = SessionFile(vault, path)
            text = render_session(session, target, date=date, sid8=sid8, cwd=cwd, start_hhmm=start_hhmm, end_hhmm=end_hhmm,
                                  timeline_bullets=timeline_bullets, created_rels=created_rels,
                                  consulted_rels=consulted_rels)
            if session.write(text) and repo_root is not None:
                session_status = session.commit(repo_root, date=date, sid8=sid8)

        # after the file's commit, so the note never links to a file the vault refused
        if indexed and path.is_file():
            note_changed = note.apply_session_link(target.session_index, session_label(start_hhmm), path)

        if repo_root is None:
            return not indexed or path.is_file()
        note_status = note.commit(sid8) if note_changed else None
        if COMMITTED in (session_status, note_status):
            push(repo_root, note.resolve_conflict)
        if indexed:
            return session_status != REJECTED and path.is_file()
        return note_status != REJECTED
