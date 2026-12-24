#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright 2019, 2020 Matt Post <post@cs.jhu.edu>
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
Ingests data into the ACL Anthology from either ACLPUB or aclpub2 formats.

Each format has a metadata file (meta for ACLPUB, conference_details.yml for ACLPUB2)
that describes the volume to be ingested, and a set of papers with associated metadata
and files. These papers are abstracted away into a stream. The script copies the PDFs
and attachments to their final location in the anthology directory structure, creates
the relevant entries in the anthology data model, and links them together.
"""

import argparse
import iso639  # iso-639 pypi package
import logging as log
import pybtex.database.input.bibtex
import yaml
import re
import shutil
import sys
import pypdf

from collections import defaultdict
from datetime import datetime
from pathlib import Path
from slugify import slugify
from typing import Any, Dict, Iterator, Optional, List, Tuple

from acl_anthology import Anthology
from acl_anthology.collections import Collection
from acl_anthology.collections.types import PaperType, VolumeType
from acl_anthology.collections.volume import Volume
from acl_anthology.files import (
    AttachmentReference,
    EventFileReference,
    PDFReference,
)
from acl_anthology.people import Name, NameSpecification
from acl_anthology.text import MarkupText
from acl_anthology.utils import setup_rich_logging
from fixedcase.protect import protect as protect_fixedcase

ARCHIVAL_DEFAULT = True
FRONTMATTER_TITLE = "Front Matter"
"""Title given to the frontmatter of newly ingested volumes."""


def read_meta(path: str) -> Dict[str, Any]:
    """Reads the ACLPUB meta file, which is a simple space-delimited key-value format with one entry per line. The "chair" key can be repeated for multiple chairs.
    Each chair is expected to be in BibTeX format, e.g., "Last name, First name(s)"."""
    meta = {"editors": []}
    with open(path) as instream:
        for line in instream:
            if re.match(r"^\s*$", line):
                continue
            key, value = re.split(r"\s+", line.rstrip(), maxsplit=1)
            if key.startswith("chair") or key.startswith("editor"):
                # Allow for Bib format, an occasional error in the meta file
                for value in value.split(" and "):
                    meta["editors"].append(value)
            else:
                meta[key] = value
    if "volume" in meta and re.match(r"^[a-z0-9]+$", meta["volume"]) is None:
        raise Exception(f"Invalid volume key '{meta['volume']}' in {path}")

    return meta


def detect_ingestion_format(path: str) -> str:
    src = Path(path)
    has_meta = (src / "meta").is_file()
    has_cdrom = (src / "cdrom").is_dir()
    has_conf = any(
        p.is_file()
        for p in [
            src / "conference_details.yml",
            src / "inputs" / "conference_details.yml",
        ]
    )
    has_papers = any(
        p.is_file() for p in [src / "papers.yml", src / "inputs" / "papers.yml"]
    )

    if has_meta and has_cdrom:
        return "aclpub"
    if has_conf and has_papers:
        return "aclpub2"
    raise Exception(
        f"Could not detect ingestion format for {path}; expected ACLPUB (meta + cdrom/) or ACLPUB2 (conference_details.yml + papers.yml)"
    )


def parse_conf_yaml(ingestion_dir: str) -> Dict[str, Any]:
    ingestion_dir = Path(ingestion_dir)
    paths_to_check = [
        ingestion_dir / "inputs" / "conference_details.yml",
        ingestion_dir / "conference_details.yml",
    ]
    meta = None
    for path in paths_to_check:
        if path.exists():
            meta = yaml.safe_load(path.read_text())
            break
    else:
        raise Exception(f"Can't find conference_details.yml (looked in {paths_to_check})")

    meta["month"] = meta["start_date"].strftime("%B")
    meta["year"] = str(meta["start_date"].year)

    must_have_keys = [
        "book_title",
        "anthology_venue_id",
        "volume_name",
        "month",
        "year",
        "location",
        "editors",
        "publisher",
        "event_name",
    ]
    for key in must_have_keys:
        assert key in meta.keys(), f"{key} is missing in the conference_details.yml file"

    meta["volume_name"] = str(meta["volume_name"])
    if re.match(r"^[a-z0-9]+$", meta["volume_name"]) is None:
        raise Exception(
            f"Invalid volume key '{meta['volume_name']}' in {ingestion_dir / 'inputs' / 'conference_details.yml'}"
        )

    return meta


def parse_paper_yaml(ingestion_dir: str) -> List[Dict[str, Any]]:
    ingestion_dir = Path(ingestion_dir)
    paths_to_check = [
        ingestion_dir / "inputs" / "papers.yml",
        ingestion_dir / "papers.yml",
    ]
    papers = None
    for path in paths_to_check:
        if path.exists():
            papers = yaml.safe_load(path.read_text())
            break
    else:
        raise Exception("Can't find papers.yml (looked in root dir and under inputs/)")

    for paper in papers:
        if "archival" not in paper:
            paper["archival"] = ARCHIVAL_DEFAULT
    return papers


def add_page_numbers(
    papers: List[Dict[str, Any]], ingestion_dir: str
) -> List[Dict[str, Any]]:
    ingestion_dir = Path(ingestion_dir)
    start, end = 1, 0
    for paper in papers:
        if not paper["archival"]:
            continue
        assert "file" in paper.keys(), f"{paper['id']} is missing key 'file'"
        paper_id = str(paper["id"])
        paper_path = paper["file"]
        paths_to_check = [
            ingestion_dir / "watermarked_pdfs" / paper_path,
            ingestion_dir / "watermarked_pdfs" / f"{paper_id}.pdf",
        ]
        paper_need_read_path = None
        for path in paths_to_check:
            if path.exists():
                paper_need_read_path = path
                break
        else:
            raise Exception(
                f"* Fatal: could not find paper ID {paper_id} ({paths_to_check})"
            )

        with open(paper_need_read_path, "rb") as pdf:
            pdf_reader = pypdf.PdfReader(pdf)
            num_of_pages = len(pdf_reader.pages)
            start = end + 1
            end = start + num_of_pages - 1
            paper["pages"] = f"{start}-{end}"

    return papers


def correct_names(author: Dict[str, Any]) -> Dict[str, Any]:
    """
    Fold middle name into the first name.
    """
    if author.get("middle_name") is not None:
        author["first_name"] = author["first_name"] + " " + author["middle_name"]
        del author["middle_name"]
    return author


def join_names(author: Dict[str, Any], fields=None) -> str:
    """
    Joins first and middle name, if present.
    """
    if fields is None:
        fields = ["first_name", "middle_name"]
    return " ".join(author[field] for field in fields if author.get(field) is not None)


# Repairs for common LaTeX quirks introduced by upstream export pipelines
# (aclpub2, OpenReview, START, etc.) before the text is handed to
# ``MarkupText.from_latex_maybe()``. Each entry is a ``(name, pattern, repl)``
# tuple applied in order via ``re.sub``. Add new repairs here as additional
# malformed-LaTeX patterns are discovered.
#
# - over_escaped_dollar: An intended literal dollar (``\$``, e.g. the currency
#   "$1") gets double-escaped to ``\\$``, which LaTeX reads as a line break
#   (``\\``) followed by a math-mode toggle (``$``). The stray toggle then
#   desynchronizes every following ``$...$`` span. Collapse it back to ``\$``.
LATEX_REPAIRS: List[Tuple[str, "re.Pattern[str]", str]] = [
    (
        "over_escaped_dollar",
        re.compile(r"\\\\\$"),
        r"\\$",
    ),
]


def repair_latex(text: str) -> str:
    """Apply known repairs for malformed/over-escaped LaTeX produced by upstream
    export pipelines, so the text can be parsed correctly by
    ``MarkupText.from_latex_maybe()``. See ``LATEX_REPAIRS`` for the individual
    fixes."""
    for _name, pattern, repl in LATEX_REPAIRS:
        text = pattern.sub(repl, text)
    return text


def abstract_has_empty_markup(abstract: MarkupText) -> bool:
    """Return True if the abstract contains an empty markup element, e.g. an
    empty ``<i/>`` left behind when a LaTeX command (such as a custom macro)
    expands to nothing.

    With the exception of ``<par/>``, markup elements with neither text nor child
    elements are invalid and make the XML fail schema validation at build time.
    Such abstracts render without raising, so they must be detected explicitly.
    """
    root = abstract.to_xml()
    for element in root.iter():
        if element is root:
            continue
        if element.tag != "par" and len(element) == 0 and not element.text:
            return True
    return False


# Maps (slugified full name, number of spaces in the full name) -> set of
# preferred or observed split points (the number of tokens in the first name).
# A unique explicit canonical split takes precedence over aliases. Built in main()
# used by resegment_name() to align ingested name splits with existing ones.
NameSplitIndex = Dict[Tuple[str, int], set[int]]
_name_split_index: Optional[NameSplitIndex] = None


def build_name_split_index(anthology: Anthology) -> NameSplitIndex:
    """Builds an index of how multi-token names are split into first/last in the
    existing Anthology data.

    aclpub2 (and other upstream sources) use heuristics to split a full name into
    first and last name, which are sometimes wrong (e.g. splitting "Sang Won Kim"
    as "Sang" / "Won Kim" instead of "Sang Won" / "Kim"). When a person already
    exists in the Anthology with a particular split, we prefer to reuse that
    split, to avoid creating spurious duplicate (and possibly verified) persons
    (see acl-anthology issue #7567).

    The index is keyed by the slugified full name together with the number of
    spaces in the full name (so that, e.g., "Jean-Pierre Dupont" and
    "Jean Pierre Dupont" -- which share a slug but differ in token count -- are
    kept distinct). A unique canonical split from explicitly defined persons
    takes precedence over aliases and historical paper names. Persons with
    name matching disabled do not supply preferences. If canonical splits
    conflict or no canonical preference exists, retain the observed splits.

    Returns:
        The index, which can be assigned to the module-level ``_name_split_index``.
    """
    index: NameSplitIndex = defaultdict(set)
    for name in anthology.people.by_name:
        # Only Latin-script, multi-token names have an ambiguous split point.
        if not name.first or name.script is not None:
            continue
        num_spaces = name.as_first_last().count(" ")
        if num_spaces < 2:
            continue
        index[(name.slugify(), num_spaces)].add(len(name.first.split()))

    canonical_splits: NameSplitIndex = defaultdict(set)
    for person in anthology.people.values():
        if not person.is_explicit or person.disable_name_matching:
            continue
        name = person.canonical_name
        if not name.first or name.script is not None:
            continue
        num_spaces = name.as_first_last().count(" ")
        if num_spaces < 2:
            continue
        canonical_splits[(name.slugify(), num_spaces)].add(len(name.first.split()))
    for key, splits in canonical_splits.items():
        if len(splits) == 1:
            index[key] = splits
    return index


def resegment_name(name: Name, name_split_index: Optional[NameSplitIndex] = None) -> Name:
    """Re-splits a name's first/last segmentation to match an existing name in
    the Anthology, if one with the same full form but a different split exists.

    Does nothing if the name-split index has not been built, the name has no
    first name, is a non-Latin-script variant, or has fewer than two spaces (no
    ambiguity). The spelling and casing of the name are preserved; only the
    boundary between first and last name may change.
    """
    split_index = _name_split_index if name_split_index is None else name_split_index
    if split_index is None or not name.first or name.script is not None:
        return name
    full = name.as_first_last()
    num_spaces = full.count(" ")
    if num_spaces < 2:
        return name
    existing_split_points = split_index.get((name.slugify(), num_spaces))
    if not existing_split_points:
        return name
    current_split_point = len(name.first.split())
    if current_split_point in existing_split_points:
        return name
    new_split_point = max(existing_split_points)
    tokens = full.split()
    resegmented = Name(
        " ".join(tokens[:new_split_point]), " ".join(tokens[new_split_point:])
    )
    log.info(f"Resegmented name based on database match: {name} -> {resegmented}")
    return resegmented


def namespec_from(
    first: Optional[str],
    last: str,
    orcid: Optional[str] = None,
    openreview: Optional[str] = None,
    affiliation: Optional[str] = None,
) -> NameSpecification:
    """Creates a NameSpecification from name parts, converting any LaTeX-style
    diacritics in the names to Unicode. Invalid ORCIDs are dropped with a warning.
    The OpenReview ID is only stored when no ORCID is available."""
    raw_first, raw_last = first, last
    first = first.strip() if first else None
    last = last.strip() if last else ""
    try:
        name = Name(first or None, last)
    except ValueError as e:
        log.error(
            f"Could not create name from first={raw_first!r} last={raw_last!r} "
            f"(converted to first={first!r} last={last!r}): {e}"
        )
        raise
    name = resegment_name(name)
    kwargs: Dict[str, Any] = {"name": name}
    if orcid:
        kwargs["orcid"] = str(orcid)
    if openreview:
        kwargs["openreview"] = str(openreview)
    if affiliation:
        # Collapse internal whitespace (tabs, newlines, repeated spaces) to single
        # spaces; stray tabs in affiliations otherwise produce invalid XML.
        affiliation = " ".join(affiliation.split())
        if affiliation:
            kwargs["affiliation"] = affiliation
    try:
        return NameSpecification(**kwargs)
    except ValueError as e:
        if "orcid" in kwargs:
            log.warning(
                f"Dropping invalid ORCID '{kwargs['orcid']}' for author "
                f"'{first} {last}': {e}"
            )
            del kwargs["orcid"]
            if openreview:
                kwargs["openreview"] = str(openreview)
            return NameSpecification(**kwargs)
        raise


def namespec_from_author(author: Dict[str, Any]) -> NameSpecification:
    """Creates a NameSpecification from an author dictionary (aclpub2)."""
    return namespec_from(
        first=join_names(author),
        last=author.get("last_name") or "",
        orcid=author.get("orcid"),
        openreview=author.get("openreview"),
        affiliation=author.get("institution") or author.get("affiliation"),
    )


def add_parent_event(
    anthology: Anthology, parent_event: Optional[str], volume_full_id: str
) -> None:
    """
    If a parent event is specified, then this volume should be listed in
    that parent's <event> block. This facilitates listing colocated volumes
    (mostly workshops, but also Findings) in a main volume's event page.
    """
    if parent_event is None:
        return

    event = anthology.get_event(parent_event)
    if event is None:
        log.warning(f"No event node with id '{parent_event}' found")
        return
    if (volume := anthology.get_volume(volume_full_id)) is None:
        log.warning(f"No such ingested volume {volume_full_id}")
        return

    # A derived/implicit event is never serialized: a collection only writes its
    # event when one is explicitly defined on it. If the parent event isn't yet
    # explicit, promote it to an explicit event on its collection so that the
    # colocation is persisted to the XML.
    if not event.is_explicit and event.collection.get_event() is None:
        event = event.collection.create_event(id=event.id)

    if event in volume.get_events():
        log.info(
            f"Event {volume_full_id} already listed as colocated with {parent_event}, skipping"
        )
    else:
        event.add_colocated(volume_full_id)
        log.info(f"Created event entry in {parent_event} for {volume_full_id}")

    sorted_colocated_ids = dict(sorted(event.colocated_ids.items()))
    if list(event.colocated_ids) != list(sorted_colocated_ids):
        event.colocated_ids = sorted_colocated_ids
        event.collection.is_modified = True


def configure_event(collection: Collection, args: argparse.Namespace) -> None:
    """Create or update event metadata supplied on the command line."""
    values = {
        "title": args.event_title,
        "location": args.event_location,
        "dates": args.event_dates,
    }
    if not any(values.values()) and not args.event_website and not args.event_handbook:
        return

    event = collection.get_event()
    if event is None:
        event = collection.create_event()

    for field_name, value in values.items():
        if value is not None:
            setattr(event, field_name, value)

    links = dict(event.links)
    if args.event_website:
        links["website"] = EventFileReference(args.event_website)
    if args.event_handbook:
        source = Path(args.event_handbook)
        if not source.is_file():
            raise FileNotFoundError(f"Not a file: {source}")
        venue_id = collection.id.split(".", maxsplit=1)[-1]
        destination = (
            Path(args.event_files_dir)
            / "handbooks"
            / venue_id
            / f"{collection.id}.handbook.pdf"
        )
        maybe_copy(str(source), str(destination), dry_run=args.dry_run)
        links["handbook"] = EventFileReference(destination.name)
    if links != event.links:
        event.links = links


def ensure_venue(
    anthology: Anthology,
    venue_abbrev: str,
    venue_title: str,
    is_workshop: bool = False,
    is_journal: bool = False,
    is_conference: bool = False,
) -> Tuple[str, str]:
    """
    Looks for existing venue or creates a new one.
    The venue type may be specified by setting one of `is_workshop`, `is_journal`, `is_conference`; the recorded type will be looked up if the venue is already in the database. Returns the venue slug and type.
    """
    venue_slug = venue_slug_from_acronym(venue_abbrev)
    year = str(datetime.now().year)
    if year in venue_abbrev or year[2:] in venue_abbrev:
        print(f"Fatal: Venue assembler put year in acronym: '{venue_abbrev}'")
        sys.exit(1)
    if re.match(r".*\d$", venue_abbrev) is not None:
        print(
            f"WARNING: Venue {venue_abbrev} ends in a number, this is probably a mistake"
        )
    requested_type = next(
        (
            venue_type
            for venue_type, enabled in (
                ("workshop", is_workshop),
                ("journal", is_journal),
                ("conference", is_conference),
            )
            if enabled
        ),
        None,
    )
    if venue_slug not in anthology.venues:
        if not any((is_workshop, is_journal, is_conference)):
            raise ValueError(f"New venue '{venue_abbrev}' requires one of -w, -j, or -c")
        print(f"Creating venue '{venue_abbrev}' ({venue_title}) slug {venue_slug}")
        kwargs = {}
        if is_journal:
            kwargs["type"] = "journal"
        elif is_workshop:
            kwargs["type"] = "workshop"
        anthology.venues.create(
            id=venue_slug, acronym=venue_abbrev, name=venue_title, **kwargs
        )
        venue_type = requested_type
    else:
        venue_type = anthology.venues[venue_slug].type or "conference"
        if requested_type is not None and requested_type != venue_type:
            print(
                f"WARNING: Venue {venue_abbrev} is declared as type {venue_type} "
                f"in venue index, but --is-{requested_type} was provided"
            )

    if "workshop" in venue_title.lower() and venue_type != "workshop":
        print(
            f"WARNING: Venue type is {venue_type} but venue title contains "
            f"'workshop': {venue_title}"
        )
    if "conference" in venue_title.lower() and venue_type != "conference":
        print(
            f"WARNING: Venue type is {venue_type} but venue title contains "
            f"'conference': {venue_title}"
        )

    return venue_slug, venue_type


def _find_book_pdf(
    path: str, year: str, venue_name: str, volume_name: str
) -> Optional[Path]:
    """
    Searches for the full-book PDF.
    """
    path = Path(path)
    potential_paths = [
        path / "book.pdf",
        path / "cdrom" / "book.pdf",
        path / "cdrom" / f"{year}-{venue_name.lower()}-{volume_name}.pdf",
        path / "cdrom" / f"{venue_name.lower()}-{year}-{volume_name}.pdf",
        path / "cdrom" / f"{venue_name.lower()}-{year}.{volume_name}.pdf",
        path / "cdrom" / f"{venue_name.upper()}-{year}.pdf",
    ]
    for book_path in potential_paths:
        if book_path.exists():
            return book_path
    return None


def _aclpub_attachment_map(
    root_path: str,
    year: str,
    collection_id: str,
    volume_name: str,
    attachments_dest_dir: str,
) -> Dict[int, List[Dict[str, Any]]]:
    attachments: Dict[int, List[Dict[str, Any]]] = {}
    additional_dir = Path(root_path) / "additional"
    if not additional_dir.exists():
        return attachments
    attachments_dest = Path(attachments_dest_dir)
    for attachment_path in additional_dir.iterdir():
        attachment_file = attachment_path.name
        if attachment_file.startswith("."):
            continue
        match = re.match(rf"{year}\..*-\w+\.(\d+)_?(\w+)\.(\w+)$", attachment_file)
        if match is None:
            log.warning(f"no attachment match for {attachment_file}")
            continue
        paper_num, type_, ext = match.groups()
        paper_num = int(paper_num)
        file_name = f"{collection_id}-{volume_name}.{paper_num}.{type_}.{ext}"
        dest_path = attachments_dest / file_name
        attachments.setdefault(paper_num, []).append(
            {"src": attachment_path, "dest": dest_path, "type": type_}
        )
    return attachments


def _aclpub_frontmatter_data(
    root_path: str, collection_id: str, volume_name: str
) -> Optional[Dict[str, Any]]:
    bib0 = Path(root_path) / "bib" / "0.bib"
    if not bib0.exists():
        return None
    return read_bib_entry(bib0, "0")


def normalize_book_title(title: MarkupText | str) -> MarkupText | str:
    """Remove a duplicated article from an ingested volume title."""
    pattern = r"\bthe [Tt]he\b"
    if isinstance(title, str):
        return re.sub(pattern, "the", title)
    if not re.search(pattern, title.as_text()):
        return title
    element = title.to_xml()
    for node in element.iter():
        if node.text:
            node.text = re.sub(pattern, "the", node.text)
        if node.tail:
            node.tail = re.sub(pattern, "the", node.tail)
    return MarkupText.from_xml(element)


def read_ingest_metadata(
    anthology: Anthology, source: str, format_: str, args: argparse.Namespace
) -> Dict[str, Any]:
    if format_ == "aclpub":
        source_path = Path(source)
        meta = read_meta(source_path / "meta")
        venue_abbrev = meta["abbrev"]
        venue_slug, venue_type = ensure_venue(
            anthology,
            venue_abbrev,
            meta.get("title", venue_abbrev),
            args.is_workshop,
            args.is_journal,
            args.is_conference,
        )
        is_workshop = venue_type == "workshop"
        is_journal = venue_type == "journal"
        collection_id = meta["year"] + "." + venue_slug
        volume_name = meta.get("issue", meta["volume"]).lower()
        venue_name = venue_abbrev.lower()
        root_path = source_path / "cdrom"
        pdfs_dest_dir = Path(args.pdfs_dir) / venue_name
        attachments_dest_dir = Path(args.attachments_dir) / venue_name
        book_src = _find_book_pdf(source, str(meta["year"]), venue_name, volume_name)
        book_dest = (
            pdfs_dest_dir / f"{collection_id}-{volume_name}.pdf"
            if book_src is not None
            else None
        )
        frontmatter_data = _aclpub_frontmatter_data(root_path, collection_id, volume_name)
        volume_title = (
            (frontmatter_data or {}).get("title")
            or normalize_latex(meta.get("booktitle") or meta.get("title"))
            or f"{meta['abbrev']} {meta['year']}"
        )
        volume_title = normalize_book_title(volume_title)
        volume_editors = []
        if frontmatter_data is not None:
            volume_editors = frontmatter_data["editors"] + frontmatter_data["authors"]
        if not volume_editors and meta.get("editors"):
            volume_editors = [
                namespec_from_bib(pybtex.database.Person(name))
                for name in meta["editors"]
            ]
        return {
            "format": format_,
            "source": source_path,
            "raw_meta": meta,
            "collection_id": collection_id,
            "volume_name": volume_name,
            "volume_full_id": f"{collection_id}-{volume_name}",
            "venue_name": venue_name,
            "venue_abbrev": venue_abbrev,
            "volume_type": VolumeType.JOURNAL if is_journal else VolumeType.PROCEEDINGS,
            "year": str(meta["year"]),
            "month": (frontmatter_data or {}).get("month") or meta.get("month"),
            "publisher": (frontmatter_data or {}).get("publisher")
            or meta.get("publisher"),
            "address": (frontmatter_data or {}).get("address") or meta.get("location"),
            "title": volume_title,
            "editors": volume_editors,
            "venue_ids": [venue_name] + (["ws"] if is_workshop else []),
            "isbn": meta.get("isbn"),
            "journal_volume": meta.get("volume") if is_journal else None,
            "journal_issue": meta.get("issue") if is_journal else None,
            "root_path": root_path,
            "pdfs_dest_dir": pdfs_dest_dir,
            "attachments_dest_dir": attachments_dest_dir,
            "proceedings_pdf_src": book_src,
            "proceedings_pdf_dest": book_dest,
            "sig": meta.get("sig"),
            "booktitle": meta.get("booktitle"),
        }

    if format_ == "aclpub2":
        meta = parse_conf_yaml(source)
        venue_abbrev = meta["anthology_venue_id"]
        venue_slug, venue_type = ensure_venue(
            anthology,
            venue_abbrev,
            meta["event_name"],
            args.is_workshop,
            args.is_journal,
            args.is_conference,
        )
        is_workshop = venue_type == "workshop"
        is_journal = venue_type == "journal"
        collection_id = meta["year"] + "." + venue_slug
        volume_name = meta["volume_name"].lower()
        # Use the registered venue slug (letters/digits only) for the venue tag
        # and file paths; `anthology_venue_id` may contain hyphens/`+`/case
        # (e.g. "LT-EDI", "CODI-CRAC") that don't match the venue key.
        venue_name = venue_slug
        pdfs_dest_dir = Path(args.pdfs_dir) / venue_name
        attachments_dest_dir = Path(args.attachments_dir) / venue_name
        source_path = Path(source)
        proceedings_pdf_src = None
        for path in [
            source_path / "proceedings.pdf",
            source_path / "build" / "proceedings.pdf",
        ]:
            if path.exists():
                proceedings_pdf_src = path
                break

        proceedings_pdf_dest = (
            pdfs_dest_dir / f"{collection_id}-{volume_name}.pdf"
            if proceedings_pdf_src is not None
            else None
        )
        return {
            "format": format_,
            "source": source_path,
            "raw_meta": meta,
            "collection_id": collection_id,
            "volume_name": volume_name,
            "volume_full_id": f"{collection_id}-{volume_name}",
            "venue_name": venue_name,
            "venue_abbrev": venue_abbrev,
            "volume_type": VolumeType.JOURNAL if is_journal else VolumeType.PROCEEDINGS,
            "year": str(meta["year"]),
            "month": meta.get("month"),
            "publisher": meta.get("publisher"),
            "address": meta.get("location"),
            "title": normalize_book_title(
                normalize_latex(meta["book_title"]) or meta["book_title"]
            ),
            "editors": [namespec_from_author(author) for author in meta["editors"]],
            "venue_ids": [venue_name] + (["ws"] if is_workshop else []),
            "isbn": str(meta["isbn"]) if meta.get("isbn") else None,
            "journal_volume": None,
            "root_path": source_path,
            "pdfs_dest_dir": pdfs_dest_dir,
            "attachments_dest_dir": attachments_dest_dir,
            "proceedings_pdf_src": proceedings_pdf_src,
            "proceedings_pdf_dest": proceedings_pdf_dest,
            "sig": meta.get("sig"),
            "booktitle": meta.get("book_title"),
        }

    raise Exception(f"Unknown format: {format_}")


def iter_aclpub_papers(metadata: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """
    ACLPUB papers are read in from the cdrom/bib directory, which expects
    one paper per file. It parses this file to get paper information, and
    then finds the associated PDF in the cdrom/pdf directory. Attachments
    are read from the cdrom/additional directory.
    """
    collection_id = metadata["collection_id"]
    volume_name = metadata["volume_name"]
    root_path = Path(metadata["root_path"])
    pdfs_dest_dir = Path(metadata["pdfs_dest_dir"])
    attachments_map = _aclpub_attachment_map(
        root_path,
        metadata["year"],
        collection_id,
        volume_name,
        metadata["attachments_dest_dir"],
    )
    pdf_src_dir = root_path / "pdf"
    paper_entries: List[tuple[int, Path]] = []
    for pdf_path in pdf_src_dir.iterdir():
        if pdf_path.name.startswith("."):
            continue
        match = re.match(r".*?(\d+)\.pdf", pdf_path.name)
        if match is None:
            continue
        paper_entries.append((int(match[1]), pdf_path))

    for paper_num, pdf_path in sorted(paper_entries):
        anthology_id = f"{collection_id}-{volume_name}.{paper_num}"
        bib_path = root_path / "bib" / f"{pdf_path.stem}.bib"
        parsed = read_bib_entry(bib_path, paper_num)
        if parsed is None:
            continue
        pdf_src_path = pdf_path
        pdf_dest_path = pdfs_dest_dir / f"{anthology_id}.pdf"
        if paper_num == 0:
            # Frontmatter inherits its editors from the volume
            yield {
                "id": "0",
                "type": PaperType.FRONTMATTER,
                "title": FRONTMATTER_TITLE,
                "authors": [],
                "editors": [],
                "pdf_src": pdf_src_path,
                "pdf_dest": pdf_dest_path,
                "anthology_id": anthology_id,
                "archival": True,
                "attachments": [],
            }
            continue
        yield {
            "id": str(paper_num),
            "type": PaperType.PAPER,
            "title": parsed["title"],
            "authors": parsed["authors"],
            "editors": parsed["editors"],
            "abstract": parsed.get("abstract"),
            "doi": parsed.get("doi"),
            "pages": parsed.get("pages"),
            "language": parsed.get("language"),
            "month": parsed.get("month"),
            "year": parsed.get("year"),
            "pdf_src": pdf_src_path,
            "pdf_dest": pdf_dest_path,
            "anthology_id": anthology_id,
            "archival": True,
            "attachments": attachments_map.get(paper_num, []),
        }


def iter_aclpub2_papers(metadata: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """
    The aclpub2 paper stream is read from the papers.yml file. Each entry
    contains a reference to the PDF file name, which is expected to be
    found in the watermarked_pdfs directory in the root folder.
    """
    collection_id = metadata["collection_id"]
    volume_name = metadata["volume_name"]
    source_path = Path(metadata["source"])
    papers = add_page_numbers(parse_paper_yaml(metadata["source"]), metadata["source"])
    pdfs_src_dir = source_path / "watermarked_pdfs"

    frontmatter_src = None
    for path in [
        source_path / "front_matter.pdf",
        source_path / "watermarked_pdfs" / "front_matter.pdf",
        source_path / "watermarked_pdfs" / "0.pdf",
    ]:
        if path.exists():
            frontmatter_src = path
            break
    frontmatter_dest = (
        Path(metadata["pdfs_dest_dir"]) / f"{collection_id}-{volume_name}.0.pdf"
        if frontmatter_src is not None
        else None
    )
    # Frontmatter inherits its editors from the volume
    yield {
        "id": "0",
        "type": PaperType.FRONTMATTER,
        "title": FRONTMATTER_TITLE,
        "authors": [],
        "editors": [],
        "pdf_src": frontmatter_src,
        "pdf_dest": frontmatter_dest,
        "anthology_id": f"{collection_id}-{volume_name}.0",
        "archival": True,
        "attachments": [],
    }

    attachments_src_dir = source_path / "attachments"
    for paper_num, paper in enumerate(papers, start=1):
        archival = paper.get("archival", ARCHIVAL_DEFAULT)
        anthology_id = f"{collection_id}-{volume_name}.{paper_num}"
        if not archival:
            continue
        paper_name = paper["file"]
        paper_id = str(paper["id"])
        pdf_src_path = (
            pdfs_src_dir / paper_name
            if (pdfs_src_dir / paper_name).exists()
            else pdfs_src_dir / f"{paper_id}.pdf"
        )
        pdf_dest_path = Path(metadata["pdfs_dest_dir"]) / f"{anthology_id}.pdf"
        attachments = []
        for attachment in paper.get("attachments", []):
            file_path_value = attachment.get("file")
            if file_path_value is None:
                continue
            file_path = Path(file_path_value)
            attach_src_path = None
            for p in [
                attachments_src_dir / file_path,
                attachments_src_dir / file_path.name,
            ]:
                if p.exists():
                    attach_src_path = p
                    break
            if attach_src_path is None:
                continue
            attach_src_extension = attach_src_path.suffix.lstrip(".")
            type_ = str(attachment["type"]).replace(" ", "")
            file_name = f"{collection_id}-{volume_name}.{paper_num}.{type_}.{attach_src_extension}"
            attach_dest_path = Path(metadata["attachments_dest_dir"]) / file_name
            attachments.append(
                {"src": attach_src_path, "dest": attach_dest_path, "type": type_}
            )
        try:
            if (abstract := paper.get("abstract")) is not None:
                abstract = MarkupText.from_latex_maybe(repair_latex(abstract))
                # ensure the abstract can be rendered without error
                _ = abstract.as_text()
                _ = abstract.as_html()
                # reject abstracts with empty markup elements (e.g. an empty
                # <i/>), which are invalid per the schema and break the build
                if abstract_has_empty_markup(abstract):
                    raise ValueError("abstract contains an empty markup element")
        except Exception as e:
            log.warning(
                f"Error parsing abstract for paper {paper_num} ({paper.get('title', 'Unknown Title')}): {e}"
            )
            abstract = None
        yield {
            "id": str(paper_num),
            "type": PaperType.PAPER,
            "title": normalize_latex(paper.get("title")),
            "authors": [
                namespec_from_author(author) for author in paper.get("authors", [])
            ],
            "editors": [],
            "abstract": abstract,
            "doi": paper.get("doi"),
            "pages": paper.get("pages"),
            "language": paper.get("language"),
            "month": paper.get("month"),
            "year": paper.get("year"),
            "pdf_src": pdf_src_path,
            "pdf_dest": pdf_dest_path,
            "anthology_id": anthology_id,
            "archival": True,
            "attachments": attachments,
        }


def iter_papers(metadata: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
    """
    Yields paper metadata dictionaries for the given volume, abstracting away the differences between ACLPUB and aclpub2 formats.
    """
    if metadata["format"] == "aclpub":
        yield from iter_aclpub_papers(metadata)
        return
    if metadata["format"] == "aclpub2":
        yield from iter_aclpub2_papers(metadata)
        return
    raise Exception(f"Unknown metadata format: {metadata['format']}")


def ingest(
    anthology: Anthology,
    metadata: Dict[str, Any],
    paper_stream: Iterator[Dict[str, Any]],
    seen_volume_ids: set[str],
    args: argparse.Namespace,
) -> None:
    """
    Ingests the volume and its papers into the Anthology, agnostic to the underlying
    ingestion format. Replacing a volume preserves its position and invalidates
    the citation-key index so removed papers do not reserve replacement keys.
    """
    volume_full_id = metadata["volume_full_id"]
    if volume_full_id in seen_volume_ids:
        raise Exception(f"Duplicate volume ID encountered: {volume_full_id}")
    seen_volume_ids.add(volume_full_id)

    collection = anthology.get_collection(metadata["collection_id"])
    if collection is None:
        collection = anthology.collections.create(metadata["collection_id"])
    original_volume_order = list(collection)
    if metadata["volume_name"] in original_volume_order:
        del collection[metadata["volume_name"]]
        anthology.collections.bibkeys.reset()

    volume_kwargs: Dict[str, Any] = {
        "id": metadata["volume_name"],
        "title": metadata["title"],
        "year": metadata["year"],
        "type": metadata["volume_type"],
        "ingest_date": args.ingest_date,
        "editors": metadata["editors"],
        "venue_ids": metadata["venue_ids"],
        "publisher": metadata["publisher"],
        "address": metadata["address"],
        "month": metadata["month"],
    }
    volume_kwargs["journal_volume"] = metadata.get("journal_volume")
    volume_kwargs["journal_issue"] = metadata.get("journal_issue")
    volume_kwargs["isbn"] = metadata.get("isbn")
    if metadata.get("proceedings_pdf_src") and metadata.get("proceedings_pdf_dest"):
        maybe_copy(metadata["proceedings_pdf_src"], metadata["proceedings_pdf_dest"])
        volume_kwargs["pdf"] = PDFReference.from_file(
            str(metadata["proceedings_pdf_dest"])
        )

    volume_obj = collection.create_volume(**volume_kwargs)
    if metadata["volume_name"] in original_volume_order:
        for volume_id in original_volume_order:
            volume = collection[volume_id]
            del collection[volume_id]
            collection[volume_id] = volume

    for paper in paper_stream:
        if not paper.get("archival", True):
            continue
        kwargs: Dict[str, Any] = {
            "id": paper["id"],
            "type": paper["type"],
            "title": paper["title"],
            "authors": paper.get("authors", []),
            "editors": paper.get("editors", []),
        }
        if paper.get("pdf_src") and paper.get("pdf_dest"):
            check_for_anonymous_pdf(paper["pdf_src"])
            maybe_copy(paper["pdf_src"], paper["pdf_dest"], dry_run=args.dry_run)
            kwargs["pdf"] = PDFReference.from_file(str(paper["pdf_dest"]))
        for key in ("abstract", "doi", "pages"):
            if value := paper.get(key):
                kwargs[key] = value
        paper_month = paper.get("month")
        if paper_month and paper_month != metadata["month"]:
            kwargs["month"] = paper_month
        paper_year = paper.get("year")
        if paper_year and str(paper_year) != str(metadata["year"]):
            kwargs["year"] = str(paper_year)
        language = paper.get("language")
        if language:
            try:
                lang = iso639.languages.get(name=language)
                kwargs["language"] = lang.part3
            except KeyError:
                raise Exception(f"Can't find language '{language}'")
        attachment_refs = []
        for attachment in paper.get("attachments", []):
            # The copyright transfer forms are sometimes inclued as attachments,
            # but we don't want to publish them.
            if "copyright" in attachment["type"]:
                continue
            maybe_copy(attachment["src"], attachment["dest"], dry_run=args.dry_run)
            attachment_refs.append(
                (
                    attachment["type"],
                    AttachmentReference.from_file(str(attachment["dest"])),
                )
            )
        if attachment_refs:
            kwargs["attachments"] = attachment_refs
        volume_obj.create_paper(**kwargs)

    if metadata.get("sig"):
        register_volume_with_sig(
            anthology,
            metadata["sig"],
            volume_obj,
        )
    register_suggested_sigs(volume_obj)
    configure_event(collection, args)
    add_parent_event(anthology, args.parent_event, volume_full_id)


ANONYMOUS_PATTERN = re.compile(r"\bAnonymous\s+[\w-]+\s+submission\b")


def check_for_anonymous_pdf(source_path: str) -> None:
    """
    Checks for signs of anonymous PDFs and outputs a warning; does nothing otherwise.
    """
    source = Path(source_path)
    with open(source, "rb") as pdf:
        pdf_reader = pypdf.PdfReader(pdf)
        # Check for "Anonymous [XXX] submission" string on first page
        text = pdf_reader.pages[0].extract_text() or ""
        if ANONYMOUS_PATTERN.search(text) is not None:
            log.warning(f"Potentially anonymous PDF: {source}")


def maybe_copy(source_path: str, dest_path: str, dry_run: bool = False) -> None:
    """Copies the file if it's different from the target."""
    source = Path(source_path)
    dest = Path(dest_path)
    try:
        if dry_run:
            log.info(f"[dry-run] Skipping copy {source} -> {dest}")
            return
        dest.parent.mkdir(parents=True, exist_ok=True)
        if (
            not dest.exists()
            or PDFReference.from_file(str(source)).checksum
            != PDFReference.from_file(str(dest)).checksum
        ):
            log.info(f"Copying {source} -> {dest}")
            shutil.copyfile(source, dest)
    except Exception as e:
        log.error(f"Error copying {source} to {dest}: {e}")
        raise


def venue_slug_from_acronym(acronym: str) -> str:
    """Build a venue slug from an acronym (legacy-compatible behavior)."""
    slug = slugify(acronym.replace("-", ""))
    if re.match(r"^[a-z][a-z0-9]+$", slug) is None:
        raise Exception(f"Invalid venue slug '{slug}' derived from '{acronym}'")
    return slug


def normalize_latex(text: Optional[str], is_title: bool = True) -> Optional[MarkupText]:
    """Normalize and apply truelist-based fixed-case protection for (potentially) LaTeX
    text. If is_title is true, we also apply fixed-case protection. Used for both
    titles and abstracts."""
    if text is None:
        return None
    markup = MarkupText.from_latex_maybe(repair_latex(text))
    if is_title:
        elem = markup.to_xml()
        protect_fixedcase(elem)
        markup = MarkupText.from_xml(elem)
    # Ensure the markup renders to HTML without error, so that invalid markup
    # (e.g. malformed TeX-math) is caught here at ingestion rather than later
    # breaking the website build in create_hugo_data.py.
    try:
        _ = markup.as_html(allow_url=not is_title)
    except Exception as e:
        snippet = text if len(text) <= 100 else text[:97] + "..."
        log.warning(f"Error rendering markup to HTML for {snippet!r}: {e}")
    return markup


def namespec_from_bib(person, orcid: Optional[str] = None) -> NameSpecification:
    """Creates a NameSpecification from a pybtex Person object."""
    first_text = " ".join(person.first_names + person.middle_names)
    last_text = " ".join(person.prelast_names + person.last_names)

    if person.lineage_names:
        last_text += ", " + " ".join(person.lineage_names)

    if last_text.strip() in {"", "-"}:
        last_text = first_text
        first_text = ""

    return namespec_from(first=first_text, last=last_text, orcid=orcid)


def read_orc_file(orcfilename: Path | str) -> Dict[int, str]:
    """Parse an ACLPUB .orc sidecar into 1-based author-indexed ORCIDs."""
    path = Path(orcfilename)
    if not path.is_file():
        return {}

    orcids = {}
    with open(path) as instream:
        for line in instream:
            match = re.fullmatch(r"Author\{(\d+)\}\{Orcid\}\s*:\s*(\S*)", line.strip())
            if match is not None and match[2]:
                orcids[int(match[1])] = match[2]
    return orcids


def read_bib_entry(bibfilename: Path | str, paper_id: str) -> Optional[Dict[str, Any]]:
    """Parse a BibTeX entry and its optional ACLPUB .orc sidecar."""

    try:
        bibdata = pybtex.database.input.bibtex.Parser().parse_file(bibfilename)
    except pybtex.scanner.PybtexSyntaxError:
        log.error(f"error parsing {bibfilename}")
        raise

    if len(bibdata.entries) != 1:
        log.warning(f"more than one entry in {bibfilename}")

    bibentry = next(iter(bibdata.entries.values()))
    if len(bibentry.fields) == 0:
        log.error(f"parsing bib of paper {paper_id} failed")
        sys.exit(1)

    page_range = bibentry.fields.get("pages")
    if page_range is not None:
        page_range = page_range.replace("--", "-")

    orcids = read_orc_file(Path(bibfilename).with_suffix(".orc"))

    return {
        "title": normalize_latex(bibentry.fields.get("title")),
        "booktitle": normalize_latex(bibentry.fields.get("booktitle")),
        "month": bibentry.fields.get("month"),
        "year": bibentry.fields.get("year"),
        "address": bibentry.fields.get("address"),
        "publisher": bibentry.fields.get("publisher"),
        "pages": page_range,
        "abstract": normalize_latex(bibentry.fields.get("abstract"), is_title=False),
        "doi": bibentry.fields.get("doi"),
        "language": bibentry.fields.get("language"),
        "authors": [
            namespec_from_bib(person, orcids.get(index))
            for index, person in enumerate(bibentry.persons.get("author", []), start=1)
        ],
        "editors": [
            namespec_from_bib(person) for person in bibentry.persons.get("editor", [])
        ],
    }


def register_volume_with_sig(
    anthology: Anthology,
    sig_id: str,
    volume: Volume,
) -> None:
    """Store a SIG association on an ingested volume if that SIG exists."""
    sig_key = sig_id.lower()
    if sig_key not in anthology.sigs:
        log.warning(f"SIG '{sig_key}' not found; cannot register {volume.full_id}")
        return

    if sig_key not in volume.sig_ids:
        volume.sig_ids += (sig_key,)


def register_suggested_sigs(volume: Volume) -> None:
    """Store venue-suggested SIGs, including EMNLP's for Findings: EMNLP."""
    venues = list(volume.venues())
    if "findings" in volume.venue_ids and volume.id == "emnlp":
        venues.append(volume.root.venues["emnlp"])
    for venue in venues:
        for sig in sorted(venue.sigs(), key=lambda item: item.id):
            if sig.id in volume.sig_ids:
                continue
            log.info(
                f"Adding SIG '{sig.id}' to {volume.full_id} based on venue "
                f"association(s): {venue.id}"
            )
            volume.add_sig(sig)


def main(args):
    setup_rich_logging()

    # Validate all proceedings up front, before loading the (slow) Anthology.
    formats: Dict[str, str] = {}
    for source in args.proceedings:
        if not Path(source).is_dir():
            raise Exception(
                f"Proceedings path does not exist or is not a directory: {source}"
            )
        format_ = detect_ingestion_format(source)
        log.info(f"Detected {format_} format for {source}")
        formats[source] = format_

    anthology = Anthology.from_within_repo(suppress_warnings=False)

    anthology.load_all()

    # Build an index of existing name splits so that ingested names reuse the
    # segmentation already present in the Anthology (see build_name_split_index).
    global _name_split_index
    _name_split_index = build_name_split_index(anthology)

    seen_volume_ids: set[str] = set()
    for source in args.proceedings:
        format_ = formats[source]
        metadata = read_ingest_metadata(anthology, source, format_, args)
        ingest(
            anthology=anthology,
            metadata=metadata,
            paper_stream=iter_papers(metadata),
            seen_volume_ids=seen_volume_ids,
            args=args,
        )

    anthology.save_all()
    if args.parent_event:
        event = anthology.get_event(args.parent_event)
        if event is not None:
            # Minimal-diff serialization preserves the previous colocated order.
            event.collection.save(minimal_diff=False)


if __name__ == "__main__":
    now = datetime.now()
    today = f"{now.year}-{now.month:02d}-{now.day:02d}"

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "proceedings",
        nargs="+",
        help="List of paths to proceedings directories (ACLPUB or aclpub2).",
    )
    parser.add_argument(
        "--ingest-date",
        "-d",
        type=str,
        default=today,
        help="Ingestion date as YYYY-MM-DD. Default: %(default)s.",
    )
    pdfs_path = Path.home() / "anthology-files" / "pdf"
    parser.add_argument(
        "--pdfs-dir", default=pdfs_path, help="Root path for placement of PDF files"
    )
    attachments_path = Path.home() / "anthology-files" / "attachments"
    parser.add_argument(
        "--attachments-dir",
        "-a",
        default=attachments_path,
        help="Root path for placement of PDF files",
    )
    venue_type = parser.add_mutually_exclusive_group()
    venue_type.add_argument(
        "--is-workshop", "-w", action="store_true", help="Venue is a workshop"
    )
    venue_type.add_argument(
        "--is-journal", "-j", action="store_true", help="Venue is a journal"
    )
    venue_type.add_argument(
        "--is-conference", "-c", action="store_true", help="Venue is a conference"
    )
    parser.add_argument(
        "--parent-event",
        "-p",
        default=None,
        help="Event ID (e.g., naacl-2025) workshop was colocated with",
    )
    parser.add_argument(
        "--event-title",
        help="Full title for the event associated with the ingested collection",
    )
    parser.add_argument(
        "--event-location",
        help="Location for the event associated with the ingested collection",
    )
    parser.add_argument(
        "--event-dates",
        help="Date range for the event associated with the ingested collection",
    )
    parser.add_argument(
        "--event-website",
        help="Website URL for the event associated with the ingested collection",
    )
    parser.add_argument(
        "--event-handbook",
        type=Path,
        help="Path to the event handbook PDF to copy and link",
    )
    parser.add_argument(
        "--event-files-dir",
        type=Path,
        default=Path.home() / "anthology-files",
        help="Root path containing handbooks/{venue}",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run ingestion without copying paper/frontmatter PDFs and attachments.",
    )
    args = parser.parse_args()

    main(args)
