"""Which vault notes a shell command opened by name.

Only commands that print a named file count (`cat note.md`, `sed -n 1,40p note.md`).
A search over a folder does not: it touches every note and consults none.
"""
from __future__ import annotations

import os
import pathlib
import re
import shlex
from typing import Iterator

_READERS = frozenset({"awk", "bat", "cat", "head", "less", "nl", "sed", "tail"})
_PREFIXES = frozenset({"do", "then", "else", "time", "command"})
_OPERATORS = "();<>|&\n"
_ASSIGNMENT_RE = re.compile(r"([A-Za-z_]\w*)=(.*)", re.DOTALL)
_VARIABLE_RE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_MAX_VALUES = 50


def _simple_commands(command: str) -> Iterator[list[str]]:
    """Words of each simple command, redirect targets left out."""
    lexer = shlex.shlex(command, posix=True, punctuation_chars=_OPERATORS)
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    lexer.commenters = ""
    words: list[str] = []
    redirect = False
    try:
        for token in lexer:
            if token and all(c in _OPERATORS for c in token):
                redirect = token[-1] in "<>"
                if not redirect:
                    yield words
                    words = []
            elif redirect:
                redirect = False
            else:
                words.append(token)
    except ValueError:  # unbalanced quote, e.g. an apostrophe in a heredoc body
        pass
    yield words


def _expand(word: str, variables: dict[str, list[str]]) -> list[str]:
    """`word` with its variables filled in; a loop variable gives one result per value."""
    m = _VARIABLE_RE.search(word)
    if m is None:
        return [word]
    values = variables.get(m[1] or m[2])
    if values is None:
        return []
    tails = _expand(word[m.end():], variables)
    return [word[: m.start()] + value + tail for value in values for tail in tails][:_MAX_VALUES]


def shell_read_paths(command: str, cwd: str | None) -> list[pathlib.Path]:
    """Existing files a command printed by name, with `cd` and plain variables followed."""
    variables = {name: [value] for name, value in os.environ.items()}
    base = pathlib.Path(cwd or "/")
    found: dict[pathlib.Path, None] = {}
    for words in _simple_commands(command):
        while words:
            assigned = _ASSIGNMENT_RE.match(words[0])
            if assigned:
                variables[assigned[1]] = _expand(assigned[2], variables)
            elif words[0] not in _PREFIXES:
                break
            words = words[1:]
        if not words:
            continue
        head, args = words[0], [value for word in words[1:] for value in _expand(word, variables)]
        try:
            if head == "for" and args[1:2] == ["in"]:
                variables[args[0]] = args[2:]
            elif head == "cd" and args:
                base = base / pathlib.Path(args[0]).expanduser()
            elif head in _READERS and not (head == "sed" and any(a.startswith(("-i", "--in-place")) for a in args)):
                for arg in args:
                    path = base / pathlib.Path(arg).expanduser()
                    if path.is_file():
                        found[path] = None
        except (OSError, RuntimeError, ValueError):  # an argument that is no path at all
            continue
    return list(found)
