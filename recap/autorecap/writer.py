"""Put one recap into the vault: the daily note's block and the session's own file."""
from __future__ import annotations

import contextlib
import fcntl
import pathlib
from typing import Iterator

from ..shared.hook_io import log
from ..shared.paths import vault_lock_path
from .daily_note import COMMITTED, REJECTED, DailyNote, find_repo_root, push
from .daily_note_resolver import DailyTarget
from .session_file import SessionFile, resolve_session_path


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


def write_recap(vault: pathlib.Path, target: DailyTarget, *, date: str, sid8: str,
                start_hhmm: str, end_hhmm: str, timeline_bullets: list[str],
                note_rels: list[str], created_rels: list[str], consulted_rels: list[str],
                commit: bool = True) -> bool:
    """Write, commit and push. False when the vault refused the daily note's block.

    `note_rels` go to the daily note, `created_rels` and `consulted_rels` to the session's file.
    """
    with _vault_lock():
        note = DailyNote(vault, target.path, template=target.template, today_str=date)
        note_changed = note.apply_block(
            sid8, start_hhmm=start_hhmm, end_hhmm=end_hhmm,
            timeline_bullets=timeline_bullets, insert_before=target.insert_before,
        )
        if note_changed:
            note.apply_references(target.references_section, note_rels, vault=vault)

        session = None
        path = resolve_session_path(vault, target.session_file, date=date, start_hhmm=start_hhmm, sid8=sid8)
        if path is not None:
            candidate = SessionFile(vault, path)
            if candidate.write(start_hhmm=start_hhmm, end_hhmm=end_hhmm, timeline_bullets=timeline_bullets,
                               created_heading=target.session_created, created_rels=created_rels,
                               references_heading=target.session_references, note_rels=consulted_rels,
                               skip_folders=target.session_links_skip):
                session = candidate

        if not commit:
            return True
        repo_root = find_repo_root(vault)
        if repo_root is None:
            log("vault not in a git repo - skipping commit")
            return True
        # separate commits: a hook that refuses one file must not hold back the other
        session_status = session.commit(repo_root, date=date, sid8=sid8) if session else None
        note_status = note.commit(sid8) if note_changed else None
        if COMMITTED in (session_status, note_status):
            push(repo_root, note.resolve_conflict)
        return note_status != REJECTED
