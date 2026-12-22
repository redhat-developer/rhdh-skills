#!/usr/bin/env python3
"""Convert Jira wiki markup (template subset) to Atlassian Document Format JSON.

Handles: headings (hN.), paragraphs, bullet lists (* item), ordered lists (# item),
         task items ((?) TODO, (/) DONE), wiki tables (||Header|| / |cell|),
         bold (*text*), italic (_text_), monospace ({{text}} and `backtick`),
         and URLs (https://, http://, oci://, file://) as links.
         Monospace spans tolerate one level of balanced {...} inside them.

Usage:
    python scripts/jira-wiki-to-adf.py <input.txt>              # stdout
    python scripts/jira-wiki-to-adf.py <input.txt> <output.json>  # file
"""

import json
import re

# Inline marks, in priority order. Code spans come first so their contents
# (including URLs) stay shielded. URL tokens are matched before emphasis so
# underscores inside URLs and OCI references are never treated as italic
# delimiters. Emphasis delimiters must sit at word boundaries (CommonMark
# rule of thumb: an opening * or _ not preceded by a word character, a
# closing one not followed by one), so snake_case identifiers and intraword
# asterisks stay literal.
INLINE_RE = re.compile(
    # {{mono}} allows one level of balanced braces inside, so {{support: {a, b}}}
    # keeps the inner closing brace instead of truncating the span. Unbalanced
    # braces make the span fall back to literal text on purpose (truncation was
    # the original defect).
    r"\{\{((?:[^{}]|\{[^{}]*\})+)\}\}"
    r"|`([^`\n]+)`"
    r"|(?<!\w)((?:https?|oci|file)://\S+)"
    r"|(?<!\w)\*([^*\n]+)\*(?!\w)"
    r"|(?<!\w)_([^_\n]+)_(?!\w)"
)

# Sentence punctuation clinging to a URL token is not part of the URL
# (GFM autolink behaviour): trim it from the link and emit it as text.
_URL_TRAILING = ".,;:!?'\""
_URL_BRACKETS = {")": "(", "]": "[", "}": "{"}


def _split_url(token):
    """Split a matched URL token into (url, trailing literal text)."""
    url = token.rstrip(_URL_TRAILING)
    # Trim closing brackets that have no matching opener inside the token,
    # so "https://x/a_b)" loses the ")" but wiki/Foo_(bar) keeps its pair.
    while (
        url and url[-1] in _URL_BRACKETS and url.count(url[-1]) > url.count(_URL_BRACKETS[url[-1]])
    ):
        url = url[:-1]
    return url, token[len(url) :]


def parse_inline(text):
    """Parse Jira wiki inline marks into ADF text nodes.

    Order matters: monospace ({{text}}) before backticks, URLs before
    emphasis, bold (*text*) before bare asterisks.
    """
    nodes = []
    last = 0
    for m in INLINE_RE.finditer(text):
        if m.start() > last:
            nodes.append({"type": "text", "text": text[last : m.start()]})
        if m.group(1) is not None:  # {{monospace}}
            nodes.append({"type": "text", "text": m.group(1), "marks": [{"type": "code"}]})
        elif m.group(2) is not None:  # `backtick`
            nodes.append({"type": "text", "text": m.group(2), "marks": [{"type": "code"}]})
        elif m.group(3) is not None:  # URL
            url, trailing = _split_url(m.group(3))
            nodes.append(
                {"type": "text", "text": url, "marks": [{"type": "link", "attrs": {"href": url}}]}
            )
            if trailing:
                nodes.append({"type": "text", "text": trailing})
        elif m.group(4) is not None:  # *bold*
            nodes.append({"type": "text", "text": m.group(4), "marks": [{"type": "strong"}]})
        else:  # _italic_
            nodes.append({"type": "text", "text": m.group(5), "marks": [{"type": "em"}]})
        last = m.end()
    if last < len(text):
        nodes.append({"type": "text", "text": text[last:]})
    return nodes or [{"type": "text", "text": ""}]


def _para(text):
    return {"type": "paragraph", "content": parse_inline(text)}


def _heading(level, text):
    return {"type": "heading", "attrs": {"level": level}, "content": parse_inline(text)}


def _task_list(items, idx):
    return {
        "type": "taskList",
        "attrs": {"localId": f"tl-{idx}"},
        "content": [
            {
                "type": "taskItem",
                "attrs": {"localId": f"ti-{idx}-{i}", "state": "DONE" if checked else "TODO"},
                "content": parse_inline(text),
            }
            for i, (checked, text) in enumerate(items)
        ],
    }


def _bullet_list(items):
    return {
        "type": "bulletList",
        "content": [{"type": "listItem", "content": [_para(item)]} for item in items],
    }


def _ordered_list(items):
    return {
        "type": "orderedList",
        "content": [{"type": "listItem", "content": [_para(item)]} for item in items],
    }


def _table_cell(text):
    # A paragraph with no content key is ADF's representation of an empty cell.
    if not text:
        return {"type": "paragraph"}
    return _para(text)


def _table_row(cells, header):
    cell_type = "tableHeader" if header else "tableCell"
    return {
        "type": "tableRow",
        "content": [{"type": cell_type, "content": [_table_cell(c)]} for c in cells],
    }


# hN. text  (heading)
HEADING_RE = re.compile(r"^h([1-6])\.\s+(.*)")
# (?) text  (task item, unchecked)
TASK_TODO_RE = re.compile(r"^\(\?\)\s+(.*)")
# (/) text  (task item, checked)
TASK_DONE_RE = re.compile(r"^\(/\)\s+(.*)")
# * text  (bullet — asterisk + whitespace; does NOT match *bold*)
BULLET_RE = re.compile(r"^\*\s+(.*)")
# # text or  # text  (ordered list — optional leading whitespace)
ORDERED_RE = re.compile(r"^\s*#\s+(.*)")


def _split_table_row(s):
    """Split a ||Header||Header|| or |cell|cell| row into cell strings."""
    delim = "||" if s.startswith("||") else "|"
    return [c.strip() for c in s.strip(delim).split(delim)]


def convert(wiki):
    lines = wiki.splitlines()
    content = []
    tl_idx = 0
    i = 0

    while i < len(lines):
        line = lines[i]
        s = line.strip()

        if not s:
            i += 1
            continue

        # Heading
        m = HEADING_RE.match(s)
        if m:
            content.append(_heading(int(m.group(1)), m.group(2).strip()))
            i += 1
            continue

        # Table — collect consecutive ||header|| / |cell| lines into one table
        if s.startswith("|"):
            rows = []
            while i < len(lines):
                s2 = lines[i].strip()
                if not s2.startswith("|"):
                    break
                rows.append(_table_row(_split_table_row(s2), s2.startswith("||")))
                i += 1
            content.append({"type": "table", "attrs": {"layout": "default"}, "content": rows})
            continue

        # Task items — collect consecutive (?) and (/) lines into one taskList
        if TASK_TODO_RE.match(s) or TASK_DONE_RE.match(s):
            items = []
            while i < len(lines):
                s2 = lines[i].strip()
                mt = TASK_TODO_RE.match(s2)
                md = TASK_DONE_RE.match(s2)
                if mt:
                    items.append((False, mt.group(1)))
                    i += 1
                elif md:
                    items.append((True, md.group(1)))
                    i += 1
                else:
                    break
            content.append(_task_list(items, tl_idx))
            tl_idx += 1
            continue

        # Bullet list (* item — requires space after *, so *bold* is not matched)
        m = BULLET_RE.match(s)
        if m:
            items = []
            while i < len(lines):
                bm = BULLET_RE.match(lines[i].strip())
                if bm:
                    items.append(bm.group(1))
                    i += 1
                else:
                    break
            if items:
                content.append(_bullet_list(items))
            continue

        # Ordered list (# item or  # item with leading whitespace)
        m = ORDERED_RE.match(line)
        if m:
            items = []
            while i < len(lines):
                om = ORDERED_RE.match(lines[i])
                if om:
                    items.append(om.group(1))
                    i += 1
                else:
                    break
            if items:
                content.append(_ordered_list(items))
            continue

        # Paragraph — collect consecutive non-special lines
        para_lines = []
        while i < len(lines):
            s2 = lines[i].strip()
            raw = lines[i]
            if not s2:
                break
            if HEADING_RE.match(s2):
                break
            if TASK_TODO_RE.match(s2) or TASK_DONE_RE.match(s2):
                break
            if BULLET_RE.match(s2):
                break
            if ORDERED_RE.match(raw):
                break
            if s2.startswith("|"):
                break
            para_lines.append(s2)
            i += 1
        if para_lines:
            content.append(_para(" ".join(para_lines)))

    return {"version": 1, "type": "doc", "content": content}


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Convert Jira wiki markup to Atlassian Document Format (ADF) JSON."
    )
    parser.add_argument("input", help="Input file containing Jira wiki markup")
    parser.add_argument("output", nargs="?", help="Output JSON file (default: stdout)")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8") as f:
        wiki = f.read()

    result = json.dumps(convert(wiki), ensure_ascii=False)

    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write(result)
    else:
        print(result)
