from __future__ import annotations

import json
from pathlib import Path

import pytest

from recap.autorecap import daily_note_resolver
from recap.autorecap.daily_note_resolver import parse_discovery, resolve_session_template
from recap.autorecap.session_template import SessionTemplate, load_template
from recap.autorecap.writer import written_timeline
from recap.shared.tool_calls import session_cwd
from tests.test_writer import DATE, SESSION_FILE, index_target, vault, write  # noqa: F401

TEMPLATE = """---
date: {{date}}
start: "{{start}}"
end: "{{end}}"
host: {{host}}
cwd: {{cwd}}
sid: "{{sid}}"
---

## Session {{start}}〜{{end}}  @{{host}}

### Log

{{timeline}}

### New notes

{{created}}

### Read notes

{{references}}
"""


@pytest.fixture
def templated(vault):  # noqa: F811
    (vault / "session.md").write_text(TEMPLATE)
    return index_target(vault, session_template=vault / "session.md")


def text(vault: Path) -> str:  # noqa: F811
    return (vault / SESSION_FILE).read_text()


def test_the_vault_template_gives_the_file_its_shape(vault, templated):  # noqa: F811
    write(vault, templated, cwd="~/work")
    assert text(vault) == f"""---
date: {DATE}
start: "09:13"
end: "09:40"
host: box
cwd: ~/work
sid: "aaaa1111"
---

## Session 09:13〜09:40  @box

### Log

- 09:13 did it

### Read notes

- [howto](../../notes/howto.md)
"""


def test_a_section_with_nothing_to_list_goes_with_its_heading(vault, templated):  # noqa: F811
    write(vault, templated, note_rels=[])
    assert text(vault).endswith("### Log\n\n- 09:13 did it\n")


def test_a_created_note_is_not_repeated_among_the_read_ones(vault, templated):  # noqa: F811
    write(vault, templated, created_rels=["notes/howto.md"])
    assert text(vault).endswith("### New notes\n\n- [howto](../../notes/howto.md)\n")


def test_the_next_pass_reads_the_timeline_under_the_template_heading(vault, templated):  # noqa: F811
    write(vault, templated, timeline_bullets=["- 09:13 a", "- 09:20 b"])
    assert written_timeline(vault, templated, date=DATE, start_hhmm="09:13", sid8="aaaa1111") == [
        "- 09:13 a", "- 09:20 b"]


def test_a_file_from_before_the_template_keeps_its_timeline(vault, templated):  # noqa: F811
    write(vault, index_target(vault))
    assert written_timeline(vault, templated, date=DATE, start_hhmm="09:13", sid8="aaaa1111") == ["- 09:13 did it"]


def test_text_in_a_value_is_never_treated_as_a_placeholder():
    out = SessionTemplate("### T\n\n{{timeline}}\n").render({"timeline": "- wrote {{date}} and {{created}}", "date": "x"})
    assert out == "### T\n\n- wrote {{date}} and {{created}}\n"


def test_an_unknown_placeholder_counts_as_empty():
    assert SessionTemplate("a {{nope}}b\n{{nope}}\n### T\n{{timeline}}\n").render({"timeline": "- x"}) == "a b\n### T\n- x\n"


def test_a_comment_in_frontmatter_is_not_a_heading():
    t = SessionTemplate("---\n# note\nk: 1\n---\n\n### T\n\n{{timeline}}\n")
    assert t.timeline_heading == "### T"
    assert t.render({"timeline": "- x"}).startswith("---\n# note\nk: 1\n---\n")


@pytest.mark.parametrize("body", ["### T\n\nno list\n", "{{timeline}}\n", "### At {{start}}\n\n{{timeline}}\n"])
def test_a_template_that_cannot_hold_a_timeline_falls_back(vault, body):  # noqa: F811
    path = vault / "bad.md"
    path.write_text(body)
    assert load_template(path) is None
    write(vault, index_target(vault, session_template=path))
    assert "### Timeline\n\n- 09:13 did it" in text(vault)


def test_the_template_path_is_discovered_and_cached(vault):  # noqa: F811
    (vault / "session.md").write_text(TEMPLATE)
    out = parse_discovery("<!-- kg-discovery -->\nfolder: daily\nfilename_pattern: {date}.md\n"
                          "session_template: session.md\n<!-- /kg-discovery -->")
    daily_note_resolver.write_discovery_cache("b" * 64, out)
    cached = daily_note_resolver.read_discovery_cache("b" * 64)
    assert resolve_session_template(vault, cached["session_template"]) == (vault / "session.md").resolve()
    assert resolve_session_template(vault, "gone.md") is None and resolve_session_template(vault, "") is None


@pytest.mark.parametrize("cwd, shown", [("{home}/work", "~/work"), ("{home}", "~/"), ("{home}x/a", "{home}x/a"), ("/srv", "/srv")])
def test_session_cwd_is_the_first_one_with_home_shortened(tmp_path, cwd, shown):
    home = str(Path.home())
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(['{"type":"summary"}', json.dumps({"cwd": cwd.format(home=home)}), json.dumps({"cwd": "/later"})]))
    assert session_cwd(path) == shown.format(home=home)


def test_session_cwd_without_one_is_empty(tmp_path):
    (tmp_path / "t.jsonl").write_text("{}\n")
    assert session_cwd(tmp_path / "t.jsonl") == "" and session_cwd(tmp_path / "none") == ""
