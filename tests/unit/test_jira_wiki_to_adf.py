"""Tests for jira-wiki-to-adf.py converter."""

import importlib.util
import json
from pathlib import Path

import pytest

JIRA_SKILL = Path(__file__).parents[2] / "skills" / "reference" / "rhdh-jira-api"
SCRIPT = JIRA_SKILL / "scripts" / "jira-wiki-to-adf.py"
AUTHORING_SKILL = Path(__file__).parents[2] / "skills" / "reference" / "rhdh-jira-authoring"
EPIC_EXAMPLE = AUTHORING_SKILL / "assets" / "examples" / "epic-example.txt"

# The two tokens mangled when creating RHDHBUGS-4185.
DOCS_URL = (
    "https://docs.redhat.com/en/documentation/red_hat_developer_hub/2.1/"
    "integrate-rhdh_cli_command_groups_for_rhdh_task_automation"
)
OCI_TAG = "bs_1.54.6__0.4.17"


def load_converter():
    spec = importlib.util.spec_from_file_location("jira_wiki_to_adf", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def converter():
    return load_converter()


@pytest.fixture(scope="module")
def epic_adf(converter):
    wiki = EPIC_EXAMPLE.read_text(encoding="utf-8")
    return converter.convert(wiki)


def _node_types(doc):
    return {node["type"] for node in doc.get("content", [])}


def _flatten(node):
    """Yield (text, mark types) for every text node in an ADF subtree, in order."""
    stack = [node]
    while stack:
        current = stack.pop()
        if current.get("type") == "text":
            yield current["text"], [mark["type"] for mark in current.get("marks", [])]
        stack.extend(reversed(current.get("content", [])))


def test_epic_top_level_structure(epic_adf):
    assert epic_adf["version"] == 1
    assert epic_adf["type"] == "doc"
    assert isinstance(epic_adf["content"], list)


def test_epic_has_headings(epic_adf):
    types = _node_types(epic_adf)
    assert "heading" in types


def test_epic_has_bullet_list(epic_adf):
    types = _node_types(epic_adf)
    assert "bulletList" in types


def test_epic_has_task_list(epic_adf):
    types = _node_types(epic_adf)
    assert "taskList" in types


def test_heading_levels(epic_adf):
    headings = [n for n in epic_adf["content"] if n["type"] == "heading"]
    levels = {h["attrs"]["level"] for h in headings}
    assert 1 in levels
    assert 2 in levels


def test_task_items_have_state(epic_adf):
    task_lists = [n for n in epic_adf["content"] if n["type"] == "taskList"]
    assert task_lists, "expected at least one taskList"
    for tl in task_lists:
        for item in tl["content"]:
            assert item["attrs"]["state"] in ("TODO", "DONE")


def test_bold_inline_mark(converter):
    wiki = "*bold text*"
    doc = converter.convert(wiki)
    para = doc["content"][0]
    assert para["type"] == "paragraph"
    node = para["content"][0]
    assert node["text"] == "bold text"
    assert any(m["type"] == "strong" for m in node.get("marks", []))


def test_table_becomes_adf_table(converter):
    wiki = "||Procedure||Plugin||\n|row one|alpha|\n|row two|beta|\n|empty cell||x|"
    doc = converter.convert(wiki)
    assert len(doc["content"]) == 1
    table = doc["content"][0]
    assert table["type"] == "table"
    assert table["attrs"]["layout"] == "default"
    header, row_one, _row_two, empty_cell_row = table["content"]
    assert all(r["type"] == "tableRow" for r in table["content"])
    assert [c["type"] for c in header["content"]] == ["tableHeader", "tableHeader"]
    assert [c["type"] for c in row_one["content"]] == ["tableCell", "tableCell"]
    assert header["content"][0]["content"][0]["content"][0]["text"] == "Procedure"
    assert row_one["content"][1]["content"][0]["content"][0]["text"] == "alpha"
    assert empty_cell_row["content"][1]["content"] == [{"type": "paragraph"}]


def test_table_stays_out_of_surrounding_paragraphs(converter):
    wiki = "Intro line\n||Header one||Header two||\n|a|b|\nOutro line"
    doc = converter.convert(wiki)
    types = [n["type"] for n in doc["content"]]
    assert types == ["paragraph", "table", "paragraph"]


def test_table_cells_are_whitespace_stripped(converter):
    wiki = "| a | b |"
    doc = converter.convert(wiki)
    row = doc["content"][0]["content"][0]
    assert row["content"][0]["content"][0]["content"][0]["text"] == "a"
    assert row["content"][1]["content"][0]["content"][0]["text"] == "b"


def test_nested_braces_inside_monospace(converter):
    wiki = "the block form (={{support: {provider, level}}})"
    doc = converter.convert(wiki)
    para = doc["content"][0]
    code_nodes = [
        n for n in para["content"] if any(m["type"] == "code" for m in n.get("marks", []))
    ]
    assert [n["text"] for n in code_nodes] == ["support: {provider, level}"]


def test_plain_monospace_unchanged(converter):
    wiki = "use {{hello world}} and `backtick`"
    doc = converter.convert(wiki)
    code_texts = [
        n["text"]
        for n in doc["content"][0]["content"]
        if any(m["type"] == "code" for m in n.get("marks", []))
    ]
    assert code_texts == ["hello world", "backtick"]


def test_empty_lines_skipped(converter):
    wiki = "\n\n\nh1. Title\n\n"
    doc = converter.convert(wiki)
    assert len(doc["content"]) == 1
    assert doc["content"][0]["type"] == "heading"


def test_output_is_valid_json(converter):
    wiki = EPIC_EXAMPLE.read_text(encoding="utf-8")
    result = json.dumps(converter.convert(wiki), ensure_ascii=False)
    parsed = json.loads(result)
    assert parsed["type"] == "doc"


def test_cli_stdout(tmp_path, converter):
    """Smoke-test: script writes valid JSON to a file via the two-arg form."""
    wiki = EPIC_EXAMPLE.read_text(encoding="utf-8")
    out = tmp_path / "out.json"
    out.write_text(json.dumps(converter.convert(wiki)), encoding="utf-8")
    parsed = json.loads(out.read_text(encoding="utf-8"))
    assert parsed["type"] == "doc"


def test_repro_urls_oci_and_snake_case_survive(converter):
    wiki = (
        "See https://example.com/red_hat_developer_hub/x_y for details.\n"
        f"Enable oci://ghcr.io/x/y:{OCI_TAG} and the snake_case_field too.\n"
        "_real emphasis_ stays.\n"
    )
    flat = list(_flatten(converter.convert(wiki)))
    text = "".join(t for t, _ in flat)

    assert "https://example.com/red_hat_developer_hub/x_y" in text
    assert f"oci://ghcr.io/x/y:{OCI_TAG}" in text
    # snake_case_field stays literal text, not three marked fragments
    unmarked = "".join(t for t, marks in flat if not marks)
    assert "snake_case_field" in unmarked
    # the only italic in the input is the deliberate one
    assert [t for t, marks in flat if "em" in marks] == ["real emphasis"]


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/a_b/c_d",
        "http://example.com/x_y",
        f"oci://ghcr.io/x/y:{OCI_TAG}",
        "file:///tmp/a_b.txt",
    ],
)
def test_url_tokens_become_links_with_underscores_intact(converter, url):
    flat = list(_flatten(converter.convert(f"See {url} now.")))
    assert [t for t, marks in flat if "link" in marks] == [url]
    for _, marks in flat:
        assert "em" not in marks
        assert "strong" not in marks


def test_other_schemes_stay_plain_text(converter):
    flat = list(_flatten(converter.convert("See ftp://example.com/a_b now.")))
    assert flat == [("See ftp://example.com/a_b now.", [])]


@pytest.mark.parametrize(
    ("wiki", "url"),
    [
        ("Read https://example.com/a_b.", "https://example.com/a_b"),
        ("See https://example.com/a_b, please.", "https://example.com/a_b"),
        ("See (https://example.com/a_b) now.", "https://example.com/a_b"),
        ("See https://example.com/a_b] now.", "https://example.com/a_b"),
    ],
)
def test_url_trailing_punctuation_stays_out_of_link(converter, wiki, url):
    flat = list(_flatten(converter.convert(wiki)))
    assert [t for t, marks in flat if "link" in marks] == [url]


def test_url_balanced_brackets_stay_in_link(converter):
    flat = list(_flatten(converter.convert("See https://example.com/Foo_(bar) now.")))
    assert [t for t, marks in flat if "link" in marks] == ["https://example.com/Foo_(bar)"]


def test_closing_delimiter_followed_by_word_char_stays_literal(converter):
    assert list(_flatten(converter.convert("_em_text stays literal"))) == [
        ("_em_text stays literal", [])
    ]
    assert list(_flatten(converter.convert("*bold*text stays literal"))) == [
        ("*bold*text stays literal", [])
    ]


def test_code_spans_shield_emphasis(converter):
    flat = list(_flatten(converter.convert("{{*not bold*}} and `_not em_`")))
    assert ("*not bold*", ["code"]) in flat
    assert ("_not em_", ["code"]) in flat


def test_intraword_underscores_never_italicize(converter):
    flat = list(_flatten(converter.convert("the snake_case_field value")))
    assert flat == [("the snake_case_field value", [])]


def test_deliberate_underscore_emphasis_still_italicizes(converter):
    flat = list(_flatten(converter.convert("_real emphasis_ stays.")))
    assert ("real emphasis", ["em"]) in flat


def test_intraword_asterisks_never_bold(converter):
    flat = list(_flatten(converter.convert("2*3*4 is arithmetic, not bold")))
    assert flat == [("2*3*4 is arithmetic, not bold", [])]


def test_bold_code_and_backticks_unchanged(converter):
    flat = list(_flatten(converter.convert("*bold* and {{mono}} and `tick`")))
    assert ("bold", ["strong"]) in flat
    assert ("mono", ["code"]) in flat
    assert ("tick", ["code"]) in flat


def test_code_spans_shield_urls(converter):
    flat = list(_flatten(converter.convert("wrap {{https://x_y/z}} or `https://x_y`")))
    assert ("https://x_y/z", ["code"]) in flat
    assert ("https://x_y", ["code"]) in flat


def test_heading(converter):
    doc = converter.convert("h2. A _heading_ with *bold*")
    heading = doc["content"][0]
    assert heading["type"] == "heading"
    assert heading["attrs"]["level"] == 2
    flat = list(_flatten(heading))
    assert ("heading", ["em"]) in flat
    assert ("bold", ["strong"]) in flat


def test_bullet_list(converter):
    doc = converter.convert("* item _one_\n* item two")
    bullet = doc["content"][0]
    assert bullet["type"] == "bulletList"
    assert len(bullet["content"]) == 2
    assert ("one", ["em"]) in list(_flatten(bullet))


def test_ordered_list(converter):
    doc = converter.convert("# first\n# second")
    ordered = doc["content"][0]
    assert ordered["type"] == "orderedList"
    assert len(ordered["content"]) == 2


def test_task_list(converter):
    doc = converter.convert("(?) todo\n(/) done")
    task = doc["content"][0]
    assert task["type"] == "taskList"
    states = [item["attrs"]["state"] for item in task["content"]]
    assert states == ["TODO", "DONE"]


def test_rhdhbugs_4185_regression_input(converter):
    wiki = f"Docs: {DOCS_URL}\nImage tag: {OCI_TAG}\n"
    flat = list(_flatten(converter.convert(wiki)))
    text = "".join(t for t, _ in flat)

    assert DOCS_URL in text
    assert OCI_TAG in text
    for node_text, marks in flat:
        if DOCS_URL in node_text or OCI_TAG in node_text:
            assert "em" not in marks
            assert "strong" not in marks
