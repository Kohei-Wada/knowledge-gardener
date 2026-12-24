from __future__ import annotations

import pytest

from recap.shared.shell_reads import shell_read_paths


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "vault").mkdir()
    for name in ("a.md", "b.md", "with space.md"):
        (tmp_path / "vault" / name).write_text("x\n")
    return tmp_path


@pytest.mark.parametrize("command, names", [
    ("cat vault/a.md", ["a.md"]),
    ("cd vault && sed -n '1,40p' a.md; head -5 b.md | tail -2", ["a.md", "b.md"]),
    ("cd vault\ncat 'with space.md' 2>/dev/null", ["with space.md"]),
    ("git status -sb; cat vault/a.md vault/b.md vault/gone.md", ["a.md", "b.md"]),
    ("cat vault/a.md > vault/b.md", ["a.md"]),
    ("cat vault/a.md <<'E'\nit's fine\nE", ["a.md"]),
    ("cat > vault/a.md <<'E'\nx\nE", []),
    ("sed -i s/x/y/ vault/a.md", []),
    ("grep -rn x vault; ls vault/a.md; git add vault/a.md", []),
    ("ssh host 'cd vault && cat vault/a.md'", []),
    ("for f in vault/*.md; do cat $f; done; cat vault/*.md", []),
    ("V=vault; cat $V/a.md ${V}/b.md $NOPE/a.md", ["a.md", "b.md"]),
    ("cd $NOTES && cat a.md", ["a.md"]),
    ("V=vault; for f in a.md 'with space.md'; do head -3 $V/$f; done", ["a.md", "with space.md"]),
])
def test_files_printed_by_name(repo, monkeypatch, command, names):
    monkeypatch.setenv("NOTES", str(repo / "vault"))
    assert [p.name for p in shell_read_paths(command, str(repo))] == names
