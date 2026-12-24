"""The shape of a session file: a template the vault owns, or the built-in one.

`{{date}}`, `{{start}}`, `{{end}}`, `{{host}}`, `{{cwd}}` and `{{sid}}` are single
values. `{{timeline}}`, `{{created}}` and `{{references}}` are lists. A heading
whose lists are all empty is left out together with its section.
"""
from __future__ import annotations

import pathlib
import re

from ..shared.hook_io import log
from .block import extract_timeline_bullets

LISTS = frozenset({"timeline", "created", "references"})
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_HEADING_RE = re.compile(r"#{1,6}[ \t]")
_TIMELINE_HEADING = "### Timeline"


def _sections(text: str) -> list[list[str]]:
    """Split at headings; the first section is whatever precedes the first one, frontmatter included."""
    lines = text.splitlines()
    body = 0
    if lines and lines[0] == "---" and "---" in lines[1:]:
        body = lines.index("---", 1) + 1
    out: list[list[str]] = [[]]
    for i, line in enumerate(lines):
        if i >= body and _HEADING_RE.match(line):
            out.append([])
        out[-1].append(line)
    return out


def _names(lines: list[str]) -> set[str]:
    return set(_PLACEHOLDER_RE.findall("\n".join(lines)))


class SessionTemplate:
    def __init__(self, text: str) -> None:
        self._sections = _sections(text)
        self.names = _names(text.splitlines())
        self.timeline_heading = next(
            (s[0].strip() for s in self._sections[1:] if "timeline" in _names(s)), "")

    def usable(self) -> bool:
        """The next pass finds the Timeline by its heading, so that heading must exist and never change."""
        return bool(self.timeline_heading) and "{{" not in self.timeline_heading

    def render(self, values: dict[str, str]) -> str:
        out: list[str] = []
        for i, section in enumerate(self._sections):
            lists = _names(section) & LISTS
            if i and lists and not any(values.get(name) for name in lists):
                continue
            for line in section:
                filled = _PLACEHOLDER_RE.sub(lambda m: values.get(m.group(1), ""), line)
                if filled.strip() or not line.strip():
                    out.append(filled)
        return "\n".join(out).rstrip("\n") + "\n"

    def timeline_bullets(self, text: str) -> list[str]:
        """The Timeline of a file rendered from this template, or from the built-in one before it existed."""
        for section in _sections(text)[1:]:
            if section[0].strip() == self.timeline_heading:
                return [line for line in section[1:] if line.strip()]
        return extract_timeline_bullets(text) or []


def load_template(path: pathlib.Path | None) -> SessionTemplate | None:
    """The vault's template; None when it names none or the file cannot hold a Timeline."""
    if path is None:
        return None
    try:
        template = SessionTemplate(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        log(f"session template unreadable, using the built-in form: {e!r}")
        return None
    if not template.usable():
        log(f"session template needs {{{{timeline}}}} under a fixed heading, using the built-in form: {path}")
        return None
    return template


def built_in_template(header: str, created_heading: str, references_heading: str) -> SessionTemplate:
    parts = ["", header, "", _TIMELINE_HEADING, "", "{{timeline}}"]
    if created_heading:
        parts += ["", created_heading, "", "{{created}}"]
    if references_heading:
        parts += ["", references_heading, "", "{{references}}"]
    return SessionTemplate("\n".join(parts) + "\n")
