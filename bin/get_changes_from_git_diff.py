#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# Copyright 2025-2026 Matt Post <post@cs.jhu.edu>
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
Inspects git changes (or a list of changed file paths on STDIN) and prints
Markdown links to preview pages of interest for GitHub PR comments.

Example usage:

    uv run python ./bin/get_changes_from_git_diff.py \\
        --base origin/master https://preview.aclanthology.org/BRANCH

    # Legacy STDIN mode (file paths only, without base-revision diffing):
    git diff --name-only origin/master...HEAD | \\
        uv run python ./bin/get_changes_from_git_diff.py https://preview.aclanthology.org/BRANCH
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Callable, Optional

import lxml.etree as etree

from acl_anthology.utils.ids import build_id

# Roll up paper-level edits in a volume to a volume link when more than this
# many papers in the volume changed (or when >=2 papers and >=50% of the volume
# changed).
DEFAULT_PAPER_ROLLUP_THRESHOLD = 3
DEFAULT_MAX_LINKS_PER_CATEGORY = 25

XML_PARSER = etree.XMLParser(remove_comments=True)
STRUCTURAL_TAGS = frozenset(
    {
        "collection",
        "volume",
        "meta",
        "frontmatter",
        "paper",
        "event",
        "colocated",
        "talk",
        "links",
    }
)
_NUM_SPLIT_RE = re.compile(r"(\d+)")


@dataclass
class ChangeSet:
    """Preview links grouped by Anthology entity/page type."""

    events: set[str] = field(default_factory=set)
    volumes: set[str] = field(default_factory=set)
    papers: set[str] = field(default_factory=set)
    people: set[str] = field(default_factory=set)
    venues: set[str] = field(default_factory=set)
    sigs: set[str] = field(default_factory=set)
    # Ordered unique (label, relative_path) entries for Hugo content/template pages.
    pages: dict[str, str] = field(default_factory=dict)

    def add_page(self, label: str, rel_path: str) -> None:
        self.pages.setdefault(rel_path, label)

    def is_empty(self) -> bool:
        return not any(
            (
                self.events,
                self.volumes,
                self.papers,
                self.people,
                self.venues,
                self.sigs,
                self.pages,
            )
        )


@dataclass
class XmlDiffResult:
    """Entities added or modified within a single collection XML file."""

    events: set[str] = field(default_factory=set)
    volumes: set[str] = field(default_factory=set)
    papers: set[str] = field(default_factory=set)
    people: set[str] = field(default_factory=set)


@dataclass(frozen=True)
class DiffEntry:
    """A single file entry from `git diff --name-status`."""

    status: str  # One of A, M, D, R, C, T, ...
    path: str
    old_path: Optional[str] = None


def _elem_xml(elem: Optional[etree._Element]) -> Optional[bytes]:
    """Serializes an XML element (without trailing tail whitespace) for diffing."""
    if elem is None:
        return None
    return etree.tostring(elem, with_tail=False).strip()


def _person_ids_in_element(
    elem: Optional[etree._Element], tags: tuple[str, ...]
) -> set[str]:
    """Returns all explicit person `id` attributes on child elements with given tags."""
    if elem is None:
        return set()
    ids: set[str] = set()
    for tag in tags:
        for child in elem.findall(tag):
            pid = child.attrib.get("id")
            if pid:
                ids.add(pid)
    return ids


def _natural_sort_key(value: str) -> list[tuple[int, int | str]]:
    """Sorts strings containing integers in natural numeric order (e.g. .7 before .18)."""
    return [
        (0, int(part)) if part.isdigit() else (1, part)
        for part in _NUM_SPLIT_RE.split(value)
        if part
    ]


def _strip_structural_whitespace(root: etree._Element) -> None:
    """Strips indentation whitespace inside structural container elements.

    Leaves mixed-content text (e.g. inside <title>, <abstract>, <booktitle>)
    untouched so genuine text/whitespace edits are preserved while comment-only
    or indentation-only diffs do not cause false positives.
    """
    for elem in root.iter():
        if elem.tag in STRUCTURAL_TAGS:
            if elem.text is not None and not elem.text.strip():
                elem.text = None
            for child in elem:
                if child.tail is not None and not child.tail.strip():
                    child.tail = None


def parse_xml_bytes(data: bytes) -> Optional[etree._Element]:
    """Parses XML bytes into a root element, returning None if not a collection."""
    try:
        root = etree.fromstring(data, parser=XML_PARSER)
    except etree.XMLSyntaxError:
        return None
    if root.tag != "collection" or "id" not in root.attrib:
        return None
    _strip_structural_whitespace(root)
    return root


def diff_xml_collection(
    old_bytes: Optional[bytes],
    new_bytes: bytes,
    paper_rollup_threshold: int = DEFAULT_PAPER_ROLLUP_THRESHOLD,
) -> XmlDiffResult:
    """Infers changed events, volumes, papers, and person IDs from a collection XML diff.

    When `old_bytes` is None (newly added XML file or no base revision), every
    volume and event in `new_bytes` is reported at the volume/event level.
    """
    result = XmlDiffResult()
    new_root = parse_xml_bytes(new_bytes)
    if new_root is None:
        return result

    collection_id = new_root.attrib["id"]
    old_root = parse_xml_bytes(old_bytes) if old_bytes is not None else None

    # Compare <event> elements.
    old_events = (
        {e.attrib["id"]: e for e in old_root.findall("./event") if "id" in e.attrib}
        if old_root is not None
        else {}
    )
    for new_event in new_root.findall("./event"):
        event_id = new_event.attrib.get("id")
        if not event_id:
            continue
        old_event = old_events.get(event_id)
        if old_event is None or _elem_xml(old_event) != _elem_xml(new_event):
            result.events.add(event_id)

    # Compare <volume> elements and their <paper> children.
    old_volumes = (
        {v.attrib["id"]: v for v in old_root.findall("./volume") if "id" in v.attrib}
        if old_root is not None
        else {}
    )
    for new_vol in new_root.findall("./volume"):
        vol_id = new_vol.attrib.get("id")
        if not vol_id:
            continue
        full_vol_id = build_id(collection_id, vol_id)
        old_vol = old_volumes.get(vol_id)

        if old_vol is None:
            # Brand-new volume (or no base revision): report at volume level.
            result.volumes.add(full_vol_id)
            continue

        vol_attrib_changed = dict(old_vol.attrib) != dict(new_vol.attrib)
        old_meta = old_vol.find("meta")
        new_meta = new_vol.find("meta")
        meta_changed = _elem_xml(old_meta) != _elem_xml(new_meta)
        if meta_changed:
            old_editors = _person_ids_in_element(old_meta, ("editor",))
            new_editors = _person_ids_in_element(new_meta, ("editor",))
            result.people.update(old_editors ^ new_editors)

        frontmatter_changed = _elem_xml(old_vol.find("frontmatter")) != _elem_xml(
            new_vol.find("frontmatter")
        )

        old_papers = {
            p.attrib["id"]: p for p in old_vol.findall("./paper") if "id" in p.attrib
        }
        new_papers = {
            p.attrib["id"]: p for p in new_vol.findall("./paper") if "id" in p.attrib
        }

        added_paper_ids = [pid for pid in new_papers if pid not in old_papers]
        deleted_paper_ids = [pid for pid in old_papers if pid not in new_papers]
        modified_paper_ids: list[str] = []
        for pid, new_paper in new_papers.items():
            old_paper = old_papers.get(pid)
            if old_paper is None:
                continue
            if _elem_xml(old_paper) != _elem_xml(new_paper):
                modified_paper_ids.append(pid)
                old_person_ids = _person_ids_in_element(old_paper, ("author", "editor"))
                new_person_ids = _person_ids_in_element(new_paper, ("author", "editor"))
                result.people.update(old_person_ids ^ new_person_ids)

        changed_paper_ids = added_paper_ids + modified_paper_ids
        total_papers = len(new_papers)

        if vol_attrib_changed or meta_changed or frontmatter_changed or deleted_paper_ids:
            result.volumes.add(full_vol_id)

        roll_up_to_volume = len(changed_paper_ids) > paper_rollup_threshold or (
            len(changed_paper_ids) >= 2
            and total_papers > 0
            and len(changed_paper_ids) * 2 >= total_papers
        )
        if roll_up_to_volume:
            result.volumes.add(full_vol_id)
        else:
            for pid in changed_paper_ids:
                result.papers.add(build_id(collection_id, vol_id, pid))

    return result


def diff_json_index(
    old_bytes: Optional[bytes], new_bytes: bytes
) -> tuple[set[str], set[str]]:
    """Diffs a top-level ID-keyed JSON index (people, venues, sigs).

    Returns `(changed_ids, removed_ids)` where `changed_ids` contains IDs added
    or modified in `new_bytes` and `removed_ids` contains IDs deleted since
    `old_bytes`.
    """
    try:
        new_data = json.loads(new_bytes)
    except json.JSONDecodeError:
        return set(), set()
    if not isinstance(new_data, dict):
        return set(), set()

    if old_bytes is None:
        return set(new_data.keys()), set()

    try:
        old_data = json.loads(old_bytes)
    except json.JSONDecodeError:
        return set(new_data.keys()), set()
    if not isinstance(old_data, dict):
        return set(new_data.keys()), set()

    changed = {key for key, value in new_data.items() if old_data.get(key) != value}
    removed = set(old_data.keys()) - set(new_data.keys())
    return changed, removed


def pages_for_hugo_path(filepath: str) -> list[tuple[str, str]]:
    """Maps a changed file under `hugo/` to preview `(label, relative_path)` targets."""
    path = PurePosixPath(filepath)
    parts = path.parts
    if len(parts) < 2 or parts[0] != "hugo":
        return []

    section = parts[1]

    # Content pages under hugo/content/
    if section == "content":
        if len(parts) == 3:
            name = parts[2]
            if name == "_index.md":
                return [("Home", "/")]
            if name == "old.md":
                return [("Old Home", "/old/")]
            if name == "search.md":
                return [("Search", "/search/")]
            if name == "watermark.md":
                return [("Watermark", "/watermark/")]
            return []

        subsection = parts[2]
        filename = parts[-1]
        if subsection == "faq" and filename.endswith(".md"):
            stem = path.stem
            if stem == "_index":
                return [("FAQ", "/faq/")]
            return [(f"FAQ: {stem}", f"/faq/#{stem}")]
        if subsection == "info" and filename.endswith(".md"):
            stem = path.stem
            if stem == "_index":
                return [("Info", "/info/")]
            return [(f"Info: {stem}", f"/info/{stem}/")]
        if subsection == "posts" and filename.endswith(".md"):
            stem = path.stem
            if stem == "_index":
                return [("Posts", "/posts/")]
            return [(f"Post: {stem}", f"/posts/{stem}/")]
        section_pages = {
            "events": ("Events", "/events/"),
            "people": ("Authors", "/people/"),
            "sigs": ("SIGs", "/sigs/"),
            "venues": ("Venues", "/venues/"),
            "volumes": ("Volumes", "/volumes/"),
        }
        if subsection in section_pages and (
            filename == "_index.md" or filename.endswith(".gotmpl")
        ):
            return [section_pages[subsection]]
        return []

    # Hugo templates under hugo/layouts/
    if section == "layouts":
        if len(parts) == 3:
            if parts[2] == "index.html":
                return [("Home", "/")]
            return []

        subdir = parts[2]
        filename = parts[-1]
        if subdir == "partials":
            if filename.startswith("homepage_"):
                return [("Home", "/")]
            if filename.startswith(("author_", "author-")):
                return [("Authors", "/people/")]
            if filename in ("attachment_repr.html", "award_icon.html", "url_repr.html"):
                return [("Volumes", "/volumes/")]
            if filename in ("header_navbar.html", "footer.html"):
                return [("Home", "/")]
            return []
        if subdir == "_default":
            if filename == "old.html":
                return [("Old Home", "/old/")]
            if filename == "watermark.html":
                return [("Watermark", "/watermark/")]
            if filename == "baseof.html":
                return [("Home", "/")]
            return []

        layout_sections = {
            "events": ("Events", "/events/"),
            "faq": ("FAQ", "/faq/"),
            "info": ("Info", "/info/"),
            "papers": ("Volumes", "/volumes/"),
            "people": ("Authors", "/people/"),
            "posts": ("Posts", "/posts/"),
            "search": ("Search", "/search/"),
            "sigs": ("SIGs", "/sigs/"),
            "venues": ("Venues", "/venues/"),
            "volumes": ("Volumes", "/volumes/"),
        }
        if subdir in layout_sections:
            return [layout_sections[subdir]]
        return []

    # Hugo assets under hugo/assets/
    if section == "assets" and len(parts) >= 4:
        asset_type = parts[2]
        filename = parts[-1]
        if asset_type == "css":
            css_map = {
                "_homepage.scss": ("Home", "/"),
                "_colors.scss": ("Home", "/"),
                "main.scss": ("Home", "/"),
                "_people.scss": ("Authors", "/people/"),
                "_info.scss": ("Info", "/info/"),
                "_watermark.scss": ("Watermark", "/watermark/"),
                "_navbar-search.scss": ("Search", "/search/"),
                "_papers.scss": ("Volumes", "/volumes/"),
                "_texmath.scss": ("Volumes", "/volumes/"),
            }
            if filename in css_map:
                return [css_map[filename]]
        elif asset_type == "js":
            if filename.startswith("author-"):
                return [("Authors", "/people/")]
        elif asset_type == "data":
            if filename == "author-history.json":
                return [("Authors", "/people/")]
        return []

    return []


def collect_changes(
    entries: list[DiffEntry],
    read_old: Callable[[str], Optional[bytes]],
    read_new: Callable[[str], Optional[bytes]],
    paper_rollup_threshold: int = DEFAULT_PAPER_ROLLUP_THRESHOLD,
) -> ChangeSet:
    """Collects all preview-worthy changes across the given diff entries."""
    changes = ChangeSet()
    xml_people: set[str] = set()
    removed_people: set[str] = set()

    for entry in entries:
        # Skip deleted files — they have no preview page to link to.
        if entry.status.startswith("D"):
            continue

        filepath = entry.path
        old_filepath = entry.old_path or filepath

        if filepath.startswith("data/xml/") and filepath.endswith(".xml"):
            new_bytes = read_new(filepath)
            if new_bytes is None:
                continue
            old_bytes = (
                None if entry.status.startswith(("A", "C")) else read_old(old_filepath)
            )
            xml_diff = diff_xml_collection(
                old_bytes, new_bytes, paper_rollup_threshold=paper_rollup_threshold
            )
            changes.events.update(xml_diff.events)
            changes.volumes.update(xml_diff.volumes)
            changes.papers.update(xml_diff.papers)
            xml_people.update(xml_diff.people)

        elif filepath in (
            "data/json/people.json",
            "data/json/venues.json",
            "data/json/sigs.json",
        ):
            new_bytes = read_new(filepath)
            if new_bytes is None:
                continue
            is_new_file = entry.status.startswith(("A", "C"))
            old_bytes = None if is_new_file else read_old(old_filepath)
            if old_bytes is None and not is_new_file:
                continue
            changed, removed = diff_json_index(old_bytes, new_bytes)
            if filepath == "data/json/people.json":
                changes.people.update(changed)
                removed_people.update(removed)
            elif filepath == "data/json/venues.json":
                changes.venues.update(changed)
            else:
                changes.sigs.update(changed)

        elif filepath.startswith("hugo/"):
            for label, rel_path in pages_for_hugo_path(filepath):
                changes.add_page(label, rel_path)

    changes.people.update(xml_people - removed_people)
    return changes


def _format_category(
    singular: str,
    plural: str,
    links: list[str],
    max_links: int,
) -> Optional[str]:
    if not links:
        return None
    total = len(links)
    shown = links[:max_links]
    if total > max_links:
        shown.append(f"(plus {total - max_links} more...)")
    heading = f"**{singular}:**" if total == 1 else f"**{plural} ({total}):**"
    return f"  * {heading} {', '.join(shown)}"


def format_changes(
    changes: ChangeSet,
    url_root: str,
    max_links: int = DEFAULT_MAX_LINKS_PER_CATEGORY,
) -> str:
    """Formats a ChangeSet as indented Markdown sub-bullets for PR comments."""
    base = url_root.rstrip("/")
    lines: list[str] = []

    categories = [
        (
            "Event",
            "Events",
            [f"[{eid}]({base}/events/{eid}/)" for eid in sorted(changes.events)],
        ),
        (
            "Volume",
            "Volumes",
            [
                f"[{vid}]({base}/volumes/{vid}/)"
                for vid in sorted(changes.volumes, key=_natural_sort_key)
            ],
        ),
        (
            "Paper",
            "Papers",
            [
                f"[{pid}]({base}/{pid}/)"
                for pid in sorted(changes.papers, key=_natural_sort_key)
            ],
        ),
        (
            "Person",
            "People",
            [f"[{pid}]({base}/people/{pid}/)" for pid in sorted(changes.people)],
        ),
        (
            "Venue",
            "Venues",
            [f"[{vid}]({base}/venues/{vid}/)" for vid in sorted(changes.venues)],
        ),
        (
            "SIG",
            "SIGs",
            [f"[{sid}]({base}/sigs/{sid}/)" for sid in sorted(changes.sigs)],
        ),
        (
            "Page",
            "Pages",
            [
                f"[{label}]({base}{rel_path})"
                for rel_path, label in sorted(
                    changes.pages.items(), key=lambda item: (item[1].lower(), item[0])
                )
            ],
        ),
    ]

    for singular, plural, links in categories:
        line = _format_category(singular, plural, links, max_links=max_links)
        if line is not None:
            lines.append(line)

    return "\n".join(lines)


def _git_merge_base(repo_root: Path, base: str, head: str) -> str:
    """Returns the merge-base commit between `base` and `head`, falling back to `base`."""
    proc = subprocess.run(
        ["git", "merge-base", base, head],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return base


def parse_name_status_z(output: bytes) -> list[DiffEntry]:
    """Parses `git diff --name-status -z` output into DiffEntry objects."""
    if not output:
        return []
    tokens = output.decode("utf-8", errors="surrogateescape").split("\0")
    entries: list[DiffEntry] = []
    idx = 0
    while idx < len(tokens):
        status = tokens[idx]
        idx += 1
        if not status:
            continue
        if status[0] in ("R", "C"):
            if idx + 1 >= len(tokens):
                break
            old_path, new_path = tokens[idx], tokens[idx + 1]
            idx += 2
            entries.append(DiffEntry(status=status, path=new_path, old_path=old_path))
        else:
            if idx >= len(tokens):
                break
            path = tokens[idx]
            idx += 1
            entries.append(DiffEntry(status=status, path=path))
    return entries


def _git_diff_entries(
    repo_root: Path, base_commit: str, head: Optional[str]
) -> list[DiffEntry]:
    cmd = ["git", "diff", "--name-status", "-z", base_commit]
    if head is not None:
        cmd.append(head)
    proc = subprocess.run(cmd, cwd=repo_root, capture_output=True, check=True)
    return parse_name_status_z(proc.stdout)


def _git_show_bytes(repo_root: Path, rev: str, filepath: str) -> Optional[bytes]:
    proc = subprocess.run(
        ["git", "show", f"{rev}:{filepath}"],
        cwd=repo_root,
        capture_output=True,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _disk_read_bytes(repo_root: Path, filepath: str) -> Optional[bytes]:
    target = repo_root / filepath
    if not target.is_file():
        return None
    return target.read_bytes()


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate preview links for changed Anthology files."
    )
    parser.add_argument("url_root", help="Base URL of the preview site.")
    parser.add_argument(
        "--base",
        default=None,
        help="Base git ref to diff against (e.g. origin/master). "
        "If omitted and STDIN is piped, file paths are read from STDIN.",
    )
    parser.add_argument(
        "--head",
        default="HEAD",
        help="Head git ref to diff against --base (default: HEAD). "
        "Pass an empty string to diff against the working tree.",
    )
    parser.add_argument(
        "--paper-rollup-threshold",
        type=int,
        default=DEFAULT_PAPER_ROLLUP_THRESHOLD,
        help="Roll up paper edits in a volume to a volume link when more than "
        "this many papers change (default: %(default)s).",
    )
    parser.add_argument(
        "--max-links",
        type=int,
        default=DEFAULT_MAX_LINKS_PER_CATEGORY,
        help="Maximum number of links to display per category (default: %(default)s).",
    )
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent

    if args.base is not None or sys.stdin.isatty():
        base_ref = args.base or "origin/master"
        head_ref = args.head or None
        effective_base = _git_merge_base(repo_root, base_ref, head_ref or "HEAD")
        entries = _git_diff_entries(repo_root, effective_base, head_ref)

        def read_old(path: str) -> Optional[bytes]:
            return _git_show_bytes(repo_root, effective_base, path)

        def read_new(path: str) -> Optional[bytes]:
            if head_ref is not None:
                return _git_show_bytes(repo_root, head_ref, path)
            return _disk_read_bytes(repo_root, path)
    else:
        # Legacy STDIN mode: file paths only, no base revision available.
        filepaths = [line.strip() for line in sys.stdin if line.strip()]
        entries = [DiffEntry(status="M", path=fp) for fp in filepaths]

        def read_old(_path: str) -> Optional[bytes]:
            return None

        def read_new(path: str) -> Optional[bytes]:
            return _disk_read_bytes(repo_root, path)

    changes = collect_changes(
        entries,
        read_old=read_old,
        read_new=read_new,
        paper_rollup_threshold=args.paper_rollup_threshold,
    )
    output = format_changes(changes, args.url_root, max_links=args.max_links)
    if output:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
