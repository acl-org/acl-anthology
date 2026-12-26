#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright 2026 Nathan Schneider (@nschneid)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""
Shows a word-level diff between the current metadata of a paper or volume and the
changes requested in a metadata correction issue (title, abstract, authors,
resources; for volumes, title and editors).

The issue body is expected to contain the JSON block produced by the "Fix data"
dialog on paper and volume pages (see 99-bulk-metadata-correction.yml).

Usage:
  diff_metadata_issue.py [--format FMT] --body-file FILE
  diff_metadata_issue.py [--format FMT] ISSUE...

Arguments:
  ISSUE              GitHub issue number(s) in acl-org/acl-anthology to fetch
                     (uses the GITHUB_TOKEN environment variable if set).

Options:
  --body-file FILE   Read the issue body from FILE ("-" for stdin).
  --format FMT       Output format: "markdown" (for a GitHub comment, using
                     <del>/<ins>) or "ansi" (colored terminal output).
                     [default: ansi]
  -h, --help         Show this help message.
"""

import difflib
import html
import json
import os
import re
import sys

from docopt import docopt

from acl_anthology import Anthology
from acl_anthology.collections import Paper, Volume

# Marker so that the GitHub workflow can find and update its own comment
COMMENT_MARKER = "<!-- metadata-correction-diff -->"

TOKEN_RE = re.compile(r"\w+|\s+|[^\w\s]")


def parse_issue_json(body: str) -> dict | None:
    """Extract the JSON block from an issue body."""
    body = body.replace("\r", "")
    if (match := re.search(r"```json\s*\n(.*?)\n\s*```", body, re.DOTALL)) is None:
        return None
    try:
        data = json.loads(match[1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _render(tag: str, text: str, fmt: str) -> str:
    if fmt == "ansi":
        color = {"equal": "", "delete": "\x1b[1;31m", "insert": "\x1b[1;32m"}[tag]
        if tag != "equal" and text.isspace():
            text = "␣" * len(text)
        return f"{color}{text}\x1b[0m" if color else text
    # markdown: everything is HTML-escaped and kept on one line, so GitHub treats
    # it as literal text (no Markdown or HTML interpretation of user input)
    text = html.escape(re.sub(r"\s+", " ", text))
    if tag != "equal" and text.isspace():
        text = "␣"
    if tag == "delete":
        return f"<del>{text}</del>"
    if tag == "insert":
        return f"<ins>{text}</ins>"
    return text


def word_diff(old: str, new: str, fmt: str) -> str:
    """Word-level diff of two strings, with deletions and insertions marked."""
    a, b = TOKEN_RE.findall(old), TOKEN_RE.findall(new)
    out = []
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            out.append(_render("equal", "".join(a[i1:i2]), fmt))
        if op in ("delete", "replace"):
            out.append(_render("delete", "".join(a[i1:i2]), fmt))
        if op in ("insert", "replace"):
            out.append(_render("insert", "".join(b[j1:j2]), fmt))
    return "".join(out)


def list_diff(old: list[str], new: list[str], fmt: str) -> list[str]:
    """Item-level diff of two lists; returns one rendered line per item."""
    lines = []
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op == "equal":
            lines.extend(_render("equal", x, fmt) for x in old[i1:i2])
        elif op == "replace" and (i2 - i1) == (j2 - j1):
            # pairwise changes (e.g., a corrected name): show a word diff
            lines.extend(word_diff(x, y, fmt) for x, y in zip(old[i1:i2], new[j1:j2]))
        else:
            lines.extend(_render("delete", x, fmt) for x in old[i1:i2])
            lines.extend(_render("insert", x, fmt) for x in new[j1:j2])
    return lines


def describe_changes(anthology: Anthology, changes: dict, fmt: str) -> str:
    """Render the requested changes as a diff against the current metadata."""
    md = fmt == "markdown"
    anthology_id = changes.get("anthology_id")
    paper = anthology.get(anthology_id) if isinstance(anthology_id, str) else None
    if not isinstance(paper, (Paper, Volume)):
        return f"Paper or volume not found in the Anthology: {html.escape(str(anthology_id))}"
    assert isinstance(anthology_id, str)
    # Corrections to a volume, or (in older requests) to its frontmatter, change
    # the volume's title and editors
    volume = paper if isinstance(paper, Volume) else None
    if isinstance(paper, Paper) and paper.is_frontmatter:
        volume = paper.parent

    sections = []

    def section(label: str, body: str, unchanged: bool) -> None:
        if unchanged:
            body = "(identical to current version)" if md else "(unchanged)"
        if md:
            sections.append(f"**{label}:**\n<blockquote>{body}</blockquote>")
        else:
            sections.append(f"\x1b[1m{label}:\x1b[0m\n{body}")

    if "title" in changes:
        title = volume.title if volume is not None else paper.title
        old = title.as_xml()
        label = "Volume title" if volume is not None else "Title"
        section(label, word_diff(old, changes["title"], fmt), old == changes["title"])

    if "abstract" in changes and isinstance(paper, Paper):
        old = paper.abstract.as_xml() if paper.abstract else ""
        section(
            "Abstract",
            word_diff(old, changes["abstract"], fmt),
            old == changes["abstract"],
        )

    if "authors" in changes:
        if volume is not None:
            people = volume.editors
        else:
            assert isinstance(paper, Paper)
            people = paper.authors

        old_names = [f"{ns.name.first or ''} {ns.name.last}".strip() for ns in people]
        new_names = [
            f"{a.get('first', '')} {a.get('last', '')}".strip()
            for a in changes["authors"]
        ]
        sep = "<br>" if md else "\n"
        section(
            "Editors" if volume is not None else "Authors",
            sep.join(list_diff(old_names, new_names, fmt)),
            old_names == new_names,
        )

    if "resources" in changes and isinstance(paper, Paper):
        old_urls = [ref.name for kind, ref in paper.urls if kind == "resource"]
        new_urls = list(changes["resources"])
        sep = "<br>" if md else "\n"
        section(
            "Code/data links",
            sep.join(list_diff(old_urls, new_urls, fmt)) or "(none)",
            old_urls == new_urls,
        )

    if not sections:
        return "No title, abstract, author, or resource changes found."

    if md:
        header = (
            f"{COMMENT_MARKER}\n"
            f"### Requested changes to {html.escape(anthology_id)}\n"
            "Compared with the current metadata: <del>removed</del>, <ins>added</ins>.\n\n"
        )
    else:
        header = f"\x1b[1m=== {anthology_id} ===\x1b[0m\n"
    return header + "\n\n".join(sections) + "\n"


def get_issue_bodies(issue_numbers: list[str]) -> list[str]:
    from github import Auth, Github

    token = os.environ.get("GITHUB_TOKEN")
    gh = Github(auth=Auth.Token(token)) if token else Github()
    repo = gh.get_repo("acl-org/acl-anthology")
    return [repo.get_issue(int(n)).body or "" for n in issue_numbers]


def main(args: dict) -> int:
    fmt = args["--format"]
    if fmt not in ("markdown", "ansi"):
        print(f"Unknown format: {fmt}", file=sys.stderr)
        return 2

    if args["--body-file"]:
        path = args["--body-file"]
        with open(0 if path == "-" else path, encoding="utf-8") as f:
            bodies = [f.read()]
    else:
        bodies = get_issue_bodies(args["ISSUE"])

    anthology = Anthology.from_within_repo(
        suppress_warnings=("NameSpecResolutionWarning",)
    )

    status = 0
    for body in bodies:
        changes = parse_issue_json(body)
        if changes is None:
            print("Could not find a valid JSON block in the issue body.", file=sys.stderr)
            status = 1
            continue
        print(describe_changes(anthology, changes, fmt))
    return status


if __name__ == "__main__":
    assert __doc__ is not None
    sys.exit(main(docopt(__doc__)))
