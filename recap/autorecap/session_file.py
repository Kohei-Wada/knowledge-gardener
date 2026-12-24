"""One recap file per (session, day), at the path pattern the vault declares.

Only the session that owns the file writes it, so machines never conflict on
it. The whole file is rendered each pass, from the vault's template when it has
one. The built-in form opens with a blank line: hooks trim trailing ones, and
`cat` of a day's files needs the sections kept apart.
"""
from __future__ import annotations

import pathlib
import re

from ..shared.fs import write_atomic
from ..shared.hook_io import log
from .block import escape_inline_tags, recap_host, render_header
from .daily_note import REJECTED, commit_file, roll_back
from .references import link_for
from .session_template import SessionTemplate, built_in_template

_PLACEHOLDER_RE = re.compile(r"\{(date|start|host|sid)\}")


def resolve_session_path(vault: pathlib.Path, pattern: str, *, date: str,
                         start_hhmm: str, sid8: str) -> pathlib.Path | None:
    """Today's file for this session, or None when the pattern is empty or unusable.

    A file the session already has wins over the computed name, so a start time
    that moved never leaves two files behind.
    """
    pattern = pattern.strip()
    if not pattern:
        return None
    parts = pathlib.PurePosixPath(pattern).parts
    if pattern.startswith("/") or ".." in parts or "{date}" not in pattern or "{sid}" not in parts[-1]:
        log(f"session file pattern refused: {pattern!r}")
        return None
    if len(parts) > 1 and "{" not in parts[0] and not (vault / parts[0]).is_dir():
        log(f"session folder does not exist: {vault / parts[0]}")
        return None
    values = {
        "date": date,
        "start": start_hhmm.replace(":", ""),
        "host": re.sub(r"[^\w.-]", "-", recap_host()) or "unknown",
        "sid": sid8,
    }

    def fill(overrides: dict[str, str]) -> str:
        return _PLACEHOLDER_RE.sub(lambda m: {**values, **overrides}[m.group(1)], pattern)

    existing = sorted(vault.glob(fill({"start": "*"})))
    return existing[0] if existing else vault / fill({})


class SessionFile:
    def __init__(self, vault: pathlib.Path, path: pathlib.Path) -> None:
        self._vault = vault
        self._path = path
        self._before: str | None = None
        self._written = ""

    def render(self, *, template: SessionTemplate | None, date: str, sid8: str, cwd: str,
               start_hhmm: str, end_hhmm: str, timeline_bullets: list[str],
               created_heading: str, created_rels: list[str],
               references_heading: str, note_rels: list[str], skip_folders: str = "") -> str:
        skip = tuple(f"{name.strip().strip('/')}/" for name in skip_folders.split(",") if name.strip(" /"))
        created = self._linkable(created_rels, skip)
        consulted = self._linkable(note_rels, skip)
        if template is None:
            template = built_in_template(
                render_header(start_hhmm, end_hhmm),
                created_heading if created else "",
                references_heading if [r for r in consulted if not created_heading or r not in created] else "")
        if "created" in template.names:
            consulted = [rel for rel in consulted if rel not in created]
        return template.render({
            "date": date, "start": start_hhmm, "end": end_hhmm, "host": recap_host(), "cwd": cwd, "sid": sid8,
            "timeline": "\n".join(escape_inline_tags(b) for b in timeline_bullets),
            "created": self._links(created), "references": self._links(consulted),
        })

    def _linkable(self, rels: list[str], skip: tuple[str, ...]) -> list[str]:
        return [rel for rel in rels if not rel.startswith(skip) and (self._vault / rel).is_file()]

    def _links(self, rels: list[str]) -> str:
        folder = str(self._path.parent.relative_to(self._vault))
        return "\n".join(f"- [{pathlib.PurePosixPath(rel).stem}]({link_for(rel, folder)})" for rel in rels)

    def write(self, new: str) -> bool:
        try:
            self._before = self._path.read_text(encoding="utf-8") if self._path.exists() else None
            if new == self._before:
                return False
            write_atomic(self._path, new)
        except OSError as e:
            log(f"session file write failed: {e!r}")
            return False
        self._written = new
        return True

    def commit(self, repo_root: pathlib.Path, *, date: str, sid8: str) -> str:
        status = commit_file(repo_root, self._path, f"water: {date} session recap ({sid8})")
        if status == REJECTED:
            roll_back(repo_root, self._path, self._written, self._before)
        return status
