#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright 2019-2026 Marcel Bollmann <marcel@bollmann.me>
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

"""Usage: create_hugo_data.py [--importdir=DIR] [--exportdir=DIR] [options]

Creates Hugo data files containing all necessary Anthology data for the website generation.

This will write JSON data files to `{exportdir}/data/` as well as volume-level BibTeX files
to `{exportdir}/data-export/volumes/`.

Options:
  --importdir=DIR          Directory to import XML files from. [default: {scriptdir}/../data/]
  --exportdir=DIR          Directory to write build files to.   [default: {scriptdir}/../build/]
  --bib-limit=N            Only generate bibliographic information for the first N papers per volume.
  --debug                  Output debug-level log messages.
  -c, --clean              Delete existing files in target directory before generation.
  -n, --dry-run            Do not write data files (useful for debugging).
  -h, --help               Display this helpful text.
"""

from docopt import docopt
from collections import Counter
from datetime import date, timedelta
from functools import cache
from typing import Any, Iterable
import logging as log
import msgspec
from omegaconf import OmegaConf
import os
import re
from rich.progress import (
    Progress,
    TextColumn,
    BarColumn,
    TaskProgressColumn,
    TimeRemainingColumn,
)
import shutil
import unicodedata

from acl_anthology import Anthology, config, primary_console
from acl_anthology.collections import CollectionItem
from acl_anthology.collections.types import EventLink, PaperDeletionType, VolumeType
from acl_anthology.collections.volume import Volume
from acl_anthology.constants import UNKNOWN_INGEST_DATE
from acl_anthology.utils.logging import setup_rich_logging
from acl_anthology.utils.ids import is_verified_person_id
from acl_anthology.utils.text import (
    interpret_pages,
    month_str2num,
    remove_extra_whitespace,
)

if __package__:
    from .author_stats import compute_authorship_stats
else:
    from author_stats import compute_authorship_stats

BIBLIMIT = None
ENCODER = msgspec.json.Encoder()
SCRIPTDIR = os.path.dirname(os.path.realpath(__file__))
HOMEPAGE_FLAGSHIP_VENUES = (
    "acl",
    "aacl",
    "cl",
    "coling",
    "eacl",
    "emnlp",
    "findings",
    "lrec",
    "naacl",
    "tacl",
)


def check_directory(cdir, clean=False):
    if not os.path.isdir(cdir) and not os.path.exists(cdir):
        os.makedirs(cdir)
        return True
    entries = os.listdir(cdir)
    if "_index.md" in entries:
        entries.remove("_index.md")
    if entries and not clean:
        log.critical("Directory already exists and has content files: {}".format(cdir))
        log.info(
            "Call this script with the -c/--clean flag to automatically DELETE existing files"
        )
        return False
    for entry in entries:
        entry = "{}/{}".format(cdir, entry)
        if os.path.isdir(entry):
            shutil.rmtree(entry)
        else:
            os.remove(entry)
    return True


def make_progress():
    columns = [
        TextColumn("[progress.description]{task.description:25s}"),
        BarColumn(),
        TaskProgressColumn(show_speed=True),
        TimeRemainingColumn(elapsed_when_finished=True),
    ]
    return Progress(*columns, console=primary_console)


def author_publications_by_year(papers):
    """Count an author's papers by publication year."""
    return Counter(
        int(paper.year) for paper in papers if paper.year and paper.year.isdigit()
    )


def publication_decades(counts):
    """Group yearly publication counts into decade rows with relative intensities."""
    if not counts:
        return []

    first_decade = min(counts) // 10 * 10
    last_decade = max(counts) // 10 * 10
    max_count = max(counts.values())
    return [
        {
            "label": f"{decade}s",
            "years": [
                {
                    "count": count,
                    "level": min(4, (count * 4 + max_count - 1) // max_count)
                    if count
                    else 0,
                    "year": year,
                }
                for year in range(decade, decade + 10)
                for count in (counts.get(year, 0),)
            ],
        }
        for decade in range(first_decade, last_decade + 1, 10)
    ]


def load_hall_of_fame(path):
    """Load the consolidated ACL honors source data."""
    with open(path, "rb") as json_file:
        return msgspec.json.decode(json_file.read())


def honor_cohorts(cohorts, honor_name):
    """Yield validated integer years and recipient lists from JSON data."""
    if not isinstance(cohorts, dict):
        log.error(f"Invalid {honor_name} data: expected an object")
        return

    for year_value, entries in cohorts.items():
        try:
            year = int(year_value)
        except (TypeError, ValueError):
            log.error(f"Invalid {honor_name} cohort: {year_value!r}")
            continue
        if not isinstance(entries, list):
            log.error(f"Invalid {honor_name} cohort: {year_value!r}")
            continue
        yield year, entries


def load_fellows(anthology, cohorts):
    """Load ACL Fellows and enrich them with data from their author pages."""
    fellows = []
    seen_ids = set()
    for year, entries in honor_cohorts(cohorts, "ACL Fellows"):
        for cohort_order, entry in enumerate(entries):
            if isinstance(entry, str):
                person_id = entry
                metadata = {}
            elif isinstance(entry, dict) and "id" in entry:
                person_id = entry["id"]
                metadata = entry
            else:
                log.error(f"Invalid ACL Fellow entry in {year}: {entry!r}")
                continue

            reason = metadata.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                log.error(f"Missing citation for ACL Fellow: {person_id}")
                continue

            if person_id in seen_ids:
                log.error(f"Duplicate ACL Fellow: {person_id}")
                continue
            seen_ids.add(person_id)

            person = anthology.get_person(person_id)
            if person is None:
                # Some fellow entries intentionally use /unverified IDs; if that
                # record is absent, fall back to the corresponding verified ID.
                fallback_person_id = person_id.removesuffix("/unverified")
                if fallback_person_id != person_id:
                    person = anthology.get_person(fallback_person_id)
                if person is None:
                    log.error(f"Unresolvable person ID for ACL Fellow: {person_id}")
                    continue

            person_id = person.id
            canonical_name = person.canonical_name
            papers = list(person.papers())
            publication_counts = author_publications_by_year(papers)
            timeline_available = person.is_explicit and "/unverified" not in person_id
            fellow = {
                "_cohort_order": cohort_order,
                "_publication_counts": publication_counts,
                "honor": "fellow",
                "id": person_id,
                "initials": "".join(
                    part[0]
                    for part in (canonical_name.first, canonical_name.last)
                    if part
                ),
                "name": canonical_name.as_full(),
                "reason": reason.strip(),
                "timeline_available": timeline_available,
                "year": year,
            }
            for key in ("photo", "photo_alt", "photo_credit", "photo_source"):
                if value := metadata.get(key):
                    fellow[key] = value
            fellows.append(fellow)

    return sorted(
        fellows,
        key=lambda fellow: (-fellow["year"], fellow["_cohort_order"]),
    )


def load_lifetime_achievement_awards(anthology, cohorts, fellows):
    """Load ACL Lifetime Achievement Award recipients and acceptance speeches."""
    fellow_photos = {
        fellow["id"]: {
            key: fellow[key]
            for key in ("photo", "photo_alt", "photo_credit", "photo_source")
            if key in fellow
        }
        for fellow in fellows
    }
    awards = []
    seen_ids = set()
    for year, entries in honor_cohorts(cohorts, "ACL Lifetime Achievement Award"):
        for cohort_order, entry in enumerate(entries):
            if not isinstance(entry, dict) or "id" not in entry:
                log.error(
                    f"Invalid ACL Lifetime Achievement Award entry in {year}: {entry!r}"
                )
                continue

            person_id = entry["id"]
            if person_id in seen_ids:
                log.error(
                    f"Duplicate ACL Lifetime Achievement Award recipient: {person_id}"
                )
                continue
            seen_ids.add(person_id)

            talk_title = entry.get("talk_title")
            talk_url = entry.get("talk_url")
            if bool(talk_title) != bool(talk_url):
                log.error(
                    f"Incomplete ACL Lifetime Achievement Award talk for {person_id}"
                )
                continue

            person = anthology.get_person(person_id)
            if person is None:
                log.error(
                    f"Unknown person ID for ACL Lifetime Achievement Award: {person_id}"
                )
                continue

            canonical_name = person.canonical_name
            publication_counts = author_publications_by_year(person.papers())
            award = {
                "_cohort_order": cohort_order,
                "_publication_counts": publication_counts,
                "honor": "lifetime-achievement-award",
                "id": person_id,
                "initials": "".join(
                    part[0]
                    for part in (canonical_name.first, canonical_name.last)
                    if part
                ),
                "name": canonical_name.as_full(),
                "timeline_available": person.is_explicit
                and "/unverified" not in person_id,
                "year": year,
            }
            award.update(fellow_photos.get(person_id, {}))
            for key in (
                "photo",
                "photo_alt",
                "photo_credit",
                "photo_source",
                "talk_title",
                "talk_url",
                "video_url",
            ):
                if value := entry.get(key):
                    award[key] = value
            awards.append(award)

    return sorted(
        awards,
        key=lambda award: (-award["year"], award["_cohort_order"]),
    )


def load_distinguished_service_awards(anthology, cohorts, fellows):
    """Load ACL Distinguished Service Award recipients."""
    fellow_photos = {
        fellow["id"]: {
            key: fellow[key]
            for key in ("photo", "photo_alt", "photo_credit", "photo_source")
            if key in fellow
        }
        for fellow in fellows
    }
    awards = []
    seen_ids = set()
    for year, entries in honor_cohorts(cohorts, "ACL Distinguished Service Award"):
        for cohort_order, entry in enumerate(entries):
            if not isinstance(entry, dict) or "id" not in entry:
                log.error(
                    f"Invalid ACL Distinguished Service Award entry in {year}: {entry!r}"
                )
                continue

            person_id = entry["id"]
            if person_id in seen_ids:
                log.error(
                    f"Duplicate ACL Distinguished Service Award recipient: {person_id}"
                )
                continue
            seen_ids.add(person_id)

            award_url = entry.get("award_url")
            if not isinstance(award_url, str) or not award_url.startswith("https://"):
                log.error(
                    f"Missing ACL Distinguished Service Award announcement for {person_id}"
                )
                continue
            reason = entry.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                log.error(
                    f"Missing ACL Distinguished Service Award citation for {person_id}"
                )
                continue

            person = anthology.get_person(person_id)
            if person is None:
                log.error(
                    f"Unknown person ID for ACL Distinguished Service Award: {person_id}"
                )
                continue

            canonical_name = person.canonical_name
            publication_counts = author_publications_by_year(person.papers())
            award_name = (
                "ACL Dragomir Radev Distinguished Service Award"
                if year >= 2023
                else "ACL Distinguished Service Award"
            )
            award = {
                "_cohort_order": cohort_order,
                "_publication_counts": publication_counts,
                "award_name": award_name,
                "award_url": award_url,
                "honor": "distinguished-service-award",
                "id": person_id,
                "initials": "".join(
                    part[0]
                    for part in (canonical_name.first, canonical_name.last)
                    if part
                ),
                "name": canonical_name.as_full(),
                "reason": reason.strip(),
                "timeline_available": person.is_explicit
                and "/unverified" not in person_id,
                "year": year,
            }
            award.update(fellow_photos.get(person_id, {}))
            for key in ("photo", "photo_alt", "photo_credit", "photo_source"):
                if value := entry.get(key):
                    award[key] = value
            awards.append(award)

    return sorted(
        awards,
        key=lambda award: (-award["year"], award["_cohort_order"]),
    )


@cache
def person_to_dict(person_id, ns):
    full_name = ns.name.as_full()
    if ns.variants:
        full_name = f"{full_name} ({', '.join(var.as_full() for var in ns.variants)})"
    data = {
        "id": person_id,
        "first": ns.first,
        "last": ns.last,
        "full": full_name,
    }
    if ns.id is not None:
        # Linked to the person by ID in the XML, not just by name
        data["namespec_has_id"] = True
    return data


def paper_to_dict(paper):
    """
    Turn a single paper into a dictionary as used by the Hugo templates.
    """
    data = {
        "bibkey": paper.bibkey,
        "bibtype": paper.bibtype,
        "paper_id": paper.id,
        "title": paper.title.as_text(),
        "title_html": remove_extra_whitespace(paper.title.as_html(allow_url=False)),
        "title_raw": paper.title.as_xml(),
        "url": paper.web_url,
        "citation": paper.to_markdown_citation(),
        "citation_acl": paper.to_citation(),
        "year": paper.year,
    }
    if paper.ingest_date != UNKNOWN_INGEST_DATE:
        data["ingest_date"] = paper.ingest_date.isoformat()
    editors = [person_to_dict(ns.resolve().id, ns) for ns in paper.editors]
    if BIBLIMIT is None or int(paper.id) <= BIBLIMIT:
        data["bibtex"] = paper.to_bibtex(with_abstract=True)
    if paper.is_frontmatter:
        # Editors are considered authors for the frontmatter
        if editors:
            data["author"] = editors
    else:
        if paper.authors:
            data["author"] = [person_to_dict(ns.resolve().id, ns) for ns in paper.authors]
        if editors:
            data["editor"] = editors
    if "author" in data:
        data["author_string"] = ", ".join(author["full"] for author in data["author"])
    for key in ("doi", "journal_issue", "journal_title", "note", "month"):
        # TODO: 'journal_*' keys are currently unused on Hugo templates
        if (value := getattr(paper, key)) is not None:
            data[key] = value
    # Frontmatter inherits DOI from volume ... not sure if it should, and this is a bit messy
    if (
        paper.is_frontmatter
        and "doi" not in data
        and (value := paper.parent.doi) is not None
    ):
        data["doi"] = value
    if (language_name := paper.language_name) is not None:
        data["language"] = language_name
    if (abstract := paper.abstract) is not None:
        try:
            data["abstract_html"] = remove_extra_whitespace(
                abstract.as_html(render_paragraphs=True)
            )
        except ValueError as e:
            log.error(f"Paper {paper.full_id}: error processing abstract: {e}")
            data["abstract_html"] = abstract.as_xml()
        data["abstract_raw"] = abstract.as_xml()
    if paper.attachments:
        data["attachment"] = [
            {
                "filename": attachment[1].name,
                "type": attachment[0].capitalize() if attachment[0] else "Attachment",
                "url": attachment[1].url,
            }
            for attachment in paper.attachments
            if attachment[0] != "mrf"  # exclude <mrf>
        ]
    if paper.awards:
        data["award"] = [
            {"name": award.name, "reasoning": award.reasoning} for award in paper.awards
        ]
    if paper.deletion:
        match paper.deletion.type:
            case PaperDeletionType.RETRACTED:
                data["retracted"] = paper.deletion.note if paper.deletion.note else " "
                data["title"] = f"[RETRACTED] {data['title']}"
                data["title_html"] = f"[RETRACTED] {data['title_html']}"
            case PaperDeletionType.REMOVED:
                data["removed"] = paper.deletion.note if paper.deletion.note else " "
                data["title"] = f"[REMOVED] {data['title']}"
                data["title_html"] = f"[REMOVED] {data['title_html']}"
    if (note := paper.editorial_note) is not None:
        data["editorial_note"] = {
            "type": note.type.value,
            "heading": note.type.heading,
            "date": note.date,
            "html": remove_extra_whitespace(note.text.as_html(render_paragraphs=True)),
        }
    if paper.pages is not None:
        page_first, page_last = interpret_pages(paper.pages)
        data["page_first"] = page_first
        data["page_last"] = page_last
        if page_first != page_last:
            # Ensures consistent formatting of page range strings
            data["pages"] = f"{page_first}–{page_last}"
        else:
            data["pages"] = page_first
    if paper.pdf is not None:
        data["pdf"] = paper.pdf.url
        data["thumbnail"] = paper.thumbnail.url
    if paper.urls:
        data["urls"] = [
            {"type": type_.capitalize() if type_ else "External", "url": ref.url}
            for type_, ref in paper.urls
        ]
    if paper.errata:
        data["erratum"] = [
            {
                "id": erratum.id,
                "url": erratum.pdf.url,
                "value": erratum.pdf.name,
            }
            for erratum in paper.errata
        ]
    if paper.revisions:
        data["revision"] = [
            {
                "explanation": revision.note,
                "id": revision.id,
                "url": revision.pdf.url,
                "value": revision.pdf.name,
            }
            for revision in paper.revisions
        ]
    if paper.videos:
        videos = [video.url for video in paper.videos if video.permission]
        if videos:
            data["video"] = videos
    return data


def author_stats(volumes: Iterable[Volume]):
    """Count papers (and those with DOIs) and unique authors (and those with ORCID iDs) across volumes.

    Frontmatter is excluded, as its "authors" are the volume editors.
    """
    papers = [
        paper
        for volume in volumes
        for paper in volume.papers()
        if not paper.is_frontmatter
    ]
    authors = {ns.resolve() for paper in papers for ns in paper.authors}
    return {
        "paper_count": len(papers),
        "doi_paper_count": sum(1 for paper in papers if paper.doi is not None),
        "author_count": len(authors),
        "orcid_author_count": sum(1 for person in authors if person.orcid is not None),
    }


def volume_to_dict(volume):
    """
    Turn a single volume into a dictionary as used by the Hugo templates.
    """
    data = {
        **author_stats([volume]),
        "has_abstracts": volume.has_abstracts,
        "meta_date": volume.year,  # may be overwritten below
        "papers": [paper.full_id for paper in volume.papers()],
        "title": volume.title.as_text(),
        "title_html": remove_extra_whitespace(volume.title.as_html(allow_url=False)),
        "title_raw": volume.title.as_xml(),
        "year": volume.year,
        "sigs": [],
        "url": volume.web_url,
        "venues": volume.venue_ids,
    }
    for key in ("address", "doi", "isbn", "publisher"):
        if (value := getattr(volume, key)) is not None:
            data[key] = value
    if volume.month:
        data["month"] = volume.month
        if (month_str := month_str2num(volume.month)) is not None:
            data["meta_date"] = f"{volume.year}/{month_str}"
    if volume.shorttitle:
        data["shortbooktitle"] = volume.shorttitle.as_text()
    if volume.editors:
        data["editor"] = [person_to_dict(ns.resolve().id, ns) for ns in volume.editors]
    if volume.type != VolumeType.JOURNAL and (events := volume.get_events()):
        data["events"] = sorted(event.id for event in events)
    if sigs := volume.get_sigs():
        data["sigs"] = sorted(sig.acronym for sig in sigs)
    if volume.type == VolumeType.JOURNAL:
        data["meta_journal_title"] = volume.journal_title
        data["meta_issue"] = volume.journal_issue
        data["meta_volume"] = volume.journal_volume
    if volume.pdf is not None:
        data["pdf"] = volume.pdf.url
    if volume.urls:
        data["urls"] = [
            {"type": type_.capitalize() if type_ else "External", "url": ref.url}
            for type_, ref in volume.urls
        ]
    return data


def explicitly_colocated_volume_ids(anthology: Anthology):
    """Return volumes explicitly attached to a parent event."""
    return {
        volume_id
        for event in anthology.events.values()
        for volume_id, link_type in event.colocated_ids.items()
        if link_type == EventLink.EXPLICIT
    }


def latest_owned_ingest_date(
    items: Iterable[CollectionItem[Any]], explicitly_colocated_ids
):
    """Return the latest ingest date excluding volumes owned by a parent event."""
    return max(
        (
            item.ingest_date
            for item in items
            if item.full_id_tuple not in explicitly_colocated_ids
        ),
        default=UNKNOWN_INGEST_DATE,
    )


def newly_ingested_years(
    volumes: list[Volume], current_date=None, excluded_volume_ids=frozenset()
):
    """Return years containing a volume ingested within the past 45 days."""
    current_date = current_date or date.today()
    cutoff = current_date - timedelta(days=45)
    return sorted(
        {
            volume.year
            for volume in volumes
            if (
                (
                    not excluded_volume_ids
                    or volume.full_id_tuple not in excluded_volume_ids
                )
                and cutoff <= volume.ingest_date <= current_date
            )
        }
    )


def homepage_venue_group(venue_id, newly_ingested_owned_years):
    """Return the venue's ordered homepage group number."""
    if venue_id == "ws":
        return 4
    if newly_ingested_owned_years:
        return 1
    if venue_id in HOMEPAGE_FLAGSHIP_VENUES:
        return 2
    return 3


def homepage_venue_sort_key(venue_id, acronym, homepage_group):
    """Return the venue's sort key within its ordered homepage group."""
    if homepage_group == 2:
        position = HOMEPAGE_FLAGSHIP_VENUES.index(venue_id)
        return f"{homepage_group}:{position:02d}:{venue_id}"
    return f"{homepage_group}:{acronym.casefold().lstrip('*')}:{venue_id}"


def homepage_stats(anthology: Anthology):
    """Compute collection statistics displayed on the homepage."""
    volumes = list(anthology.volumes())
    all_venues = list(anthology.venues.values())
    top_level_venues = [venue for venue in all_venues if venue.is_toplevel]

    return {
        "paper_count": sum(1 for _ in anthology.papers()),
        "author_count": len(anthology.people),
        "volume_count": len(volumes),
        "venue_count": len(all_venues),
        "venue_year_count": sum(
            len({volume.year for volume in venue.volumes()}) for venue in top_level_venues
        ),
        "oldest_year": min(volume.year for volume in volumes),
        "newest_year": max(volume.year for volume in volumes),
    }


def export_homepage_stats(anthology: Anthology, builddir, dryrun):
    data = homepage_stats(anthology)
    if not dryrun:
        with open(f"{builddir}/data/homepage.json", "wb") as f:
            f.write(ENCODER.encode(data))
    return data


def export_papers_and_volumes(anthology: Anthology, builddir, dryrun, paper_count=None):
    all_volumes = {}
    with make_progress() as progress:
        if paper_count is None:
            paper_count = sum(1 for _ in anthology.papers())
        task = progress.add_task("Exporting papers...", total=paper_count)
        for collection in anthology.collections.values():
            collection_papers = {}
            volume_bibtex = {}
            for volume in collection.volumes():
                # Compute volume-level information that gets appended to every paper
                # TODO: Could this be changed in the Hugo templates to
                # fetch the information from the volume, instead of duplicating
                # this information on every paper?
                # --- this also applies to some information from paper_to_dict()
                # which may be fetched from the volume if not set for the paper
                volume_bibtex[volume.full_id] = []
                volume_data = {
                    "booktitle": volume.title.as_text(),
                    "parent_volume_id": volume.full_id,
                    "year": volume.year,
                    "venue": volume.venue_ids,
                }
                for key in ("address", "publisher", "isbn", "month"):
                    if (value := getattr(volume, key)) is not None:
                        volume_data[key] = value
                if events := volume.get_events():
                    # TODO: This information is currently not used on paper templates
                    volume_data["events"] = sorted(
                        event.id for event in events if event.is_explicit
                    )

                # Now build the data for every paper
                for paper in volume.papers():
                    data = volume_data.copy()
                    try:
                        data.update(paper_to_dict(paper))
                    except ValueError as e:
                        log.error(f"Paper {paper.full_id}: {e}")
                        continue
                    collection_papers[paper.full_id] = data
                    if "bibtex" in data:
                        volume_bibtex[volume.full_id].append(
                            paper.to_bibtex(with_abstract=False)
                        )

                # We build the volume data separately since it uses slightly
                # different fields than what gets attached to papers
                all_volumes[volume.full_id] = volume_to_dict(volume)

            if not dryrun:
                with open(f"{builddir}/data/papers/{collection.id}.json", "wb") as f:
                    f.write(ENCODER.encode(collection_papers))

                for volume_id, bibtex in volume_bibtex.items():
                    with open(
                        f"{builddir}/data-export/volumes/{volume_id}.bib", "w"
                    ) as f:
                        print("\n".join(bibtex), file=f)

            progress.update(task, advance=len(collection_papers))

    # Export volumes
    if not dryrun:
        with open(f"{builddir}/data/volumes.json", "wb") as f:
            f.write(ENCODER.encode(all_volumes))


AUTHOR_INDEX_BUCKETS = (*"abcdefghijklmnopqrstuvwxyz", "other")

# Sentinels for a person ID that the browser can rebuild from the display name.
# Keep slugify_display_name() in sync with slugifyName() in author-search.js.
AUTHOR_ID_FROM_NAME = 0
AUTHOR_ID_FROM_NAME_UNVERIFIED = 1


def slugify_display_name(name: str) -> str:
    """Reduce a display name to the person ID it would normally produce."""
    stripped = "".join(
        char
        for char in unicodedata.normalize("NFKD", name)
        if not 0x0300 <= ord(char) <= 0x036F
    ).lower()
    return re.sub(r"[^a-z0-9]+", "-", stripped).strip("-")


def encode_author_id(person_id: str, full_name: str):
    """Replace an ID derivable from the name with a sentinel, else keep it."""
    slug = slugify_display_name(full_name)
    if person_id == slug:
        return AUTHOR_ID_FROM_NAME
    if person_id == f"{slug}/unverified":
        return AUTHOR_ID_FROM_NAME_UNVERIFIED
    return person_id


def trim_trailing_empty(row: list) -> list:
    """Drop trailing empty fields; the browser restores them as defaults."""
    while len(row) > 2 and row[-1] in ("", []):
        row.pop()
    return row


def collect_search_bucket_keys(searchable: str) -> set[str]:
    """Return initial-character buckets for all searchable tokens."""
    bucket_keys = set()
    for token in re.findall(r"\w+", unicodedata.normalize("NFKD", searchable)):
        initial = token[0].casefold()
        bucket_keys.add(initial if initial in AUTHOR_INDEX_BUCKETS else "other")
    return bucket_keys or {"other"}


def compute_first_paper_year_histogram(people):
    """Count authors by the year of their first paper.

    Returns a year-ordered list of ``{"year", "count", "verified_count"}``
    entries spanning every year between the earliest and latest debut. Years in
    which no author published a first paper are included with zero counts so the
    histogram forms a continuous timeline. Authors without any papers (and
    therefore without a ``first_year``) are ignored.
    """
    counts = Counter()
    verified_counts = Counter()
    for person_id, person in people.items():
        if (first_year := person.get("first_year")) is None:
            continue
        counts[first_year] += 1
        if is_verified_person_id(person_id):
            verified_counts[first_year] += 1

    if not counts:
        return []
    return [
        {
            "year": year,
            "count": counts.get(year, 0),
            "verified_count": verified_counts.get(year, 0),
        }
        for year in range(min(counts), max(counts) + 1)
    ]


def compute_author_stats(people):
    """Compute statistics for the author index."""
    verified_count = sum(is_verified_person_id(person_id) for person_id in people.keys())
    return {
        "author_count": len(people),
        "verified_author_count": verified_count,
        "unverified_author_count": len(people) - verified_count,
        "orcid_author_count": sum(
            bool(person.get("orcid")) for person in people.values()
        ),
        "first_paper_year_hist": compute_first_paper_year_histogram(people),
    }


def build_author_search_index(people):
    """Build compact author-search buckets keyed by name-token initial."""
    buckets = {bucket: [] for bucket in AUTHOR_INDEX_BUCKETS}

    for person_id, person in people.items():
        alternate_names = [
            variant["full"] for variant in person.get("variant_entries", [])
        ]
        name_variants = person.get("name_variants", [])
        comment = person.get("comment", "")
        orcid = person.get("orcid", "")
        row = [
            person["full"],
            encode_author_id(person_id, person["full"]),
            len(person["papers"]),
            orcid,
            alternate_names,
            comment,
            name_variants,
        ]
        canonical_name = " ".join(
            name_part
            for name_part in (person.get("first"), person.get("last"))
            if name_part
        )
        if canonical_name and canonical_name != person["full"]:
            row.append(canonical_name)
        trim_trailing_empty(row)
        searchable = " ".join(
            [person["full"], canonical_name, *alternate_names, *name_variants, orcid]
        )
        for bucket in collect_search_bucket_keys(searchable):
            buckets[bucket].append((person_id, row))

    return {
        bucket: [
            row
            for _, row in sorted(
                entries, key=lambda entry: (entry[1][0].casefold(), entry[0])
            )
        ]
        for bucket, entries in buckets.items()
    }


def build_orcid_index(people):
    """Map ORCID iDs to person IDs, sharded by the iD's final (check) character.

    Lets the author correction panel check whether an ORCID iD is already in use
    without downloading the author search index.
    """
    shards = {}
    for person_id, person in people.items():
        if orcid := person.get("orcid"):
            shards.setdefault(orcid[-1], {})[orcid] = person_id
    return shards


def export_author_index(people, builddir):
    """Write aggregate and browser-search data for the author directory."""
    author_index = build_author_search_index(people)
    stats = compute_author_stats(people)
    with open(f"{builddir}/data/people_stats.json", "wb") as f:
        f.write(ENCODER.encode(stats))

    index_dir = f"{builddir}/static/people/index"
    if os.path.isdir(index_dir):
        shutil.rmtree(index_dir)
    os.makedirs(index_dir)
    for bucket, rows in author_index.items():
        with open(f"{index_dir}/{bucket}.json", "wb") as f:
            f.write(ENCODER.encode(rows))

    orcid_dir = f"{builddir}/static/people/orcid"
    if os.path.isdir(orcid_dir):
        shutil.rmtree(orcid_dir)
    os.makedirs(orcid_dir)
    for shard, mapping in build_orcid_index(people).items():
        with open(f"{orcid_dir}/{shard}.json", "wb") as f:
            f.write(ENCODER.encode(mapping))


def build_venue_search_index(venues):
    """Build compact browser-search rows for the venue directory."""
    return sorted(
        (
            [
                venue["name"],
                venue["acronym"],
                venue_id,
                sum(len(volumes) for volumes in venue["volumes_by_year"].values()),
            ]
            for venue_id, venue in venues.items()
        ),
        key=lambda row: (row[0].casefold(), row[2]),
    )


def export_venue_index(venues, builddir):
    """Write browser-search data shared by the navbar and venue directory."""
    index_dir = f"{builddir}/static/venues"
    os.makedirs(index_dir, exist_ok=True)
    with open(f"{index_dir}/index.json", "wb") as f:
        f.write(ENCODER.encode(build_venue_search_index(venues)))


def awarded_paper_ids(papers):
    """Return IDs for papers that have at least one award."""
    return [paper.full_id for paper in papers if paper.awards]


def export_author_metrics(anthology: Anthology, builddir, dryrun=False):
    """Export current authorship counts without accessing historical Git data."""
    stats = compute_authorship_stats(anthology)
    if not dryrun:
        with open(f"{builddir}/data/author_current.json", "wb") as f:
            f.write(ENCODER.encode(stats))
    return stats


def export_people(anthology: Anthology, builddir, dryrun):
    with make_progress() as progress:
        # Just to make progress bars nicer
        ppl_count = sum(1 for _ in anthology.people.items())
        if not dryrun:
            ppl_count += 100
        task = progress.add_task("Exporting people...", total=ppl_count)

        # Here begins the actual serialization
        people = {}
        for person_id, person in anthology.people.items():
            cname = person.canonical_name
            papers = sorted(
                person.papers(),
                # TODO: Sort by month as well? Converting from string first?
                key=lambda paper: (paper.year, paper.full_id),
                reverse=True,
            )
            data = {
                "first": cname.first,
                "last": cname.last,
                "full": cname.as_full(),
                "slug": person_id,
                "papers": [paper.full_id for paper in papers],
                "coauthors": sorted(
                    anthology.people.find_coauthors_counter(
                        person, include_volumes=False
                    ).most_common(),
                    key=lambda item: (
                        -item[1],
                        anthology.people[item[0]].canonical_name.last,
                        anthology.people[item[0]].canonical_name.as_last_first(),
                        anthology.people[item[0]].id,
                    ),
                ),
                "venues": sorted(
                    Counter(
                        venue for paper in papers for venue in paper.venue_ids
                    ).most_common(),
                    key=lambda item: (-item[1], item[0]),
                ),
            }
            if award_papers := awarded_paper_ids(papers):
                data["award_papers"] = award_papers
            latest_ingest_date = latest_owned_ingest_date(papers, [])
            if latest_ingest_date == UNKNOWN_INGEST_DATE:
                # Write 2018-01-01 by default (earliest recorded ingest date is in 2019)
                # instead of 1900-01-01, which may be disregarded by search engines
                latest_ingest_date = date(2018, 1, 1)
            data["latest_ingest_date"] = latest_ingest_date.isoformat()
            debut_years = [int(paper.year) for paper in papers if paper.year.isdigit()]
            if debut_years:
                data["first_year"] = min(debut_years)
            if len(person.names) > 1:
                data["variant_entries"] = []
                diff_script_variants = []
                for n in person.names[1:]:
                    data["variant_entries"].append(
                        {"first": n.first, "last": n.last, "full": n.as_full()}
                    )
                    if n.script is not None:
                        diff_script_variants.append(n.as_full())
                if diff_script_variants and is_verified_person_id(person_id):
                    data["full"] = f"{data['full']} ({', '.join(diff_script_variants)})"
            name_variants = sorted(
                {
                    variant.as_full()
                    for namespec in person.namespecs()
                    for variant in namespec.variants
                }
            )
            if name_variants:
                data["name_variants"] = name_variants
            if person.comment is not None:
                data["comment"] = person.comment
            if person.orcid is not None:
                data["orcid"] = person.orcid
            similar = person.similar()
            data["similar_verified"] = sorted(
                person.id for person in similar if person.is_explicit
            )
            data["similar_unverified"] = sorted(
                person.id for person in similar if not person.is_explicit
            )
            people[person_id] = data
            progress.update(task, advance=1)

        # Generate redirects _iff_ there's a slug to a verified ID that does not
        # correspond to an existing (verified OR unverified) person ID
        extra_slugs = set(anthology.people.slugs_to_verified_ids.keys()) - set(
            pid.replace("/unverified", "") for pid in people.keys()
        )
        for slug in extra_slugs:
            ids = anthology.people.slugs_to_verified_ids[slug]
            if len(ids) > 1:
                target_id = sorted(
                    ids,
                    key=lambda pid: (
                        len(list(anthology.people[pid].anthology_items())),
                        pid,
                    ),
                )[-1]
            else:
                target_id = list(ids)[0]
            if "aliases" in people[target_id]:
                people[target_id]["aliases"].append(slug)
            else:
                people[target_id]["aliases"] = [slug]
        for person in people.values():
            if "aliases" in person:
                person["aliases"].sort()

        if not dryrun:
            with open(f"{builddir}/data/people.json", "wb") as f:
                f.write(ENCODER.encode(people))
            export_author_index(people, builddir)
            progress.update(task, advance=100)


def fellows_to_dict(anthology, path):
    """Build the ACL honors data structure consumed by Hugo."""
    source_data = load_hall_of_fame(path)
    fellows = load_fellows(anthology, source_data["fellows"]["recipients_by_year"])
    lifetime_awards = load_lifetime_achievement_awards(
        anthology,
        source_data["lifetime_achievement_awards"]["recipients_by_year"],
        fellows,
    )
    service_awards = load_distinguished_service_awards(
        anthology,
        source_data["distinguished_service_awards"]["recipients_by_year"],
        fellows,
    )
    for honoree in [*fellows, *lifetime_awards, *service_awards]:
        counts = honoree.pop("_publication_counts")
        honoree.pop("_cohort_order")
        if honoree["timeline_available"]:
            honoree["publication_decades"] = publication_decades(counts)

    honorees_by_id = {
        fellow["id"]: {
            **fellow,
            "fellow_year": fellow["year"],
            "_sort_as_lifetime_award": False,
        }
        for fellow in fellows
    }
    for award in lifetime_awards:
        if honoree := honorees_by_id.get(award["id"]):
            honoree["honor"] = "both"
            honoree["lifetime_achievement_award_year"] = award["year"]
            for key in ("talk_title", "talk_url", "video_url"):
                if key in award:
                    honoree[key] = award[key]
            if award["year"] >= honoree["year"]:
                honoree["year"] = award["year"]
                honoree["_sort_as_lifetime_award"] = True
        else:
            honorees_by_id[award["id"]] = {
                **award,
                "lifetime_achievement_award_year": award["year"],
                "_sort_as_lifetime_award": True,
            }

    for award in service_awards:
        if honoree := honorees_by_id.get(award["id"]):
            honoree["distinguished_service_award_name"] = award["award_name"]
            honoree["distinguished_service_award_reason"] = award["reason"]
            honoree["distinguished_service_award_year"] = award["year"]
            honoree["distinguished_service_award_url"] = award["award_url"]
            if award["year"] > honoree["year"]:
                honoree["year"] = award["year"]
        else:
            honorees_by_id[award["id"]] = {
                **award,
                "distinguished_service_award_name": award["award_name"],
                "distinguished_service_award_reason": award["reason"],
                "distinguished_service_award_year": award["year"],
                "distinguished_service_award_url": award["award_url"],
                "_sort_as_lifetime_award": False,
            }

    honorees = sorted(
        honorees_by_id.values(),
        key=lambda honoree: (
            -honoree["year"],
            not honoree["_sort_as_lifetime_award"],
        ),
    )
    for honoree in honorees:
        honoree.pop("_sort_as_lifetime_award")

    return {
        "cohorts": sorted({fellow["year"] for fellow in fellows}, reverse=True),
        "honorees": honorees,
        "lifetime_achievement_awards": lifetime_awards,
        "distinguished_service_awards": service_awards,
        "people": fellows,
    }


def export_fellows(anthology, importdir, builddir, dryrun):
    print("Exporting ACL honors...")
    data = fellows_to_dict(
        anthology,
        os.path.join(importdir, "json", "hall-of-fame.json"),
    )
    if not dryrun:
        with open(f"{builddir}/data/fellows.json", "wb") as json_file:
            json_file.write(ENCODER.encode(data))


def venue_to_dict(venue_id, venue, explicitly_colocated_ids, current_date=None):
    data = {
        "acronym": venue.acronym,
        "is_acl": venue.is_acl,
        "is_toplevel": venue.is_toplevel,
        "name": venue.name,
        # Note: 'slug' was produced with a separate function in the old
        # library, but in practice it's always just the venue_id — maybe we
        # can refactor this in the depending code as well to just use the
        # venue_id, and get rid of this attribute
        "slug": venue_id,
    }
    if venue.oldstyle_letter is not None:
        data["oldstyle_letter"] = venue.oldstyle_letter
    if venue.url is not None:
        data["url"] = venue.url
    if venue.description is not None:
        data["description"] = venue.description
    if venue.type is not None:
        data["type"] = venue.type
    if related := venue.related():
        data["related"] = set(r.id for r in related)
    data["volumes_by_year"] = {}
    sorted_volumes = sorted(
        venue.volumes(),
        key=lambda volume: (
            volume.year,
            volume.parent.id,
            # Follow order of volumes within a collection
            list(volume.parent.keys()).index(volume.id),
        ),
    )
    for volume in sorted_volumes:
        year, volume_id = volume.year, volume.full_id
        try:
            data["volumes_by_year"][year].append(volume_id)
        except KeyError:
            data["volumes_by_year"][year] = [volume_id]
    data["years"] = list(data["volumes_by_year"].keys())
    data["newly_ingested_years"] = newly_ingested_years(sorted_volumes, current_date)
    newly_ingested_owned_years = newly_ingested_years(
        sorted_volumes,
        current_date,
        excluded_volume_ids=explicitly_colocated_ids,
    )
    data["homepage_group"] = homepage_venue_group(venue_id, newly_ingested_owned_years)
    data["homepage_sort_key"] = homepage_venue_sort_key(
        venue_id, venue.acronym, data["homepage_group"]
    )
    data["latest_ingest_date"] = latest_owned_ingest_date(
        sorted_volumes, explicitly_colocated_ids
    ).isoformat()
    return data


def export_venues(anthology: Anthology, builddir, dryrun):
    all_venues = {}
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)
    print("Exporting venues...")
    for venue_id, venue in anthology.venues.items():
        all_venues[venue_id] = venue_to_dict(venue_id, venue, explicitly_colocated_ids)

    if not dryrun:
        with open(f"{builddir}/data/venues.json", "wb") as f:
            f.write(ENCODER.encode(all_venues))
        export_venue_index(all_venues, builddir)


def export_events(anthology: Anthology, builddir, dryrun):
    # Export events
    all_events = {}
    print("Exporting events...")
    for event in anthology.events.values():
        # TODO: This should probably be refactored
        # (but functionally it's how it's done in the old library)
        main_venue, year = event.id.split("-")
        if main_venue not in anthology.venues:
            log.error(
                f"Event {event.id} has inferred venue {main_venue}, which doesn't exist"
            )
            continue

        data = {
            "venue": main_venue,
            "links": [
                {link_type.capitalize(): ref.url}
                for link_type, ref in event.links.items()
            ],
            "year": year,
        }
        if event.location:
            data["location"] = event.location
        if event.dates:
            data["dates"] = event.dates

        volume_ids = []
        for volume in event.volumes():
            # Default sort order: alphabetically by venue ID
            sort_order = min(volume.venue_ids)
            if main_venue in volume.venue_ids:
                # Volumes in main venue should come first
                sort_order = f"{volume.venue_ids.index(main_venue):04d}"
            elif ".findings" in volume.parent.id:
                # Findings should come next, but before any remaining venues
                sort_order = "0100"
            elif main_venue == volume.id:
                # This was the previous criterion for being moved "to the top"
                # of the workshop, and it may have been used intentionally for
                # that purpose (e.g. 2020.nlpcovid19-acl)?
                sort_order = "0200"
            volume_ids.append((sort_order, volume.full_id))
        data["volumes"] = [tuples[1] for tuples in sorted(volume_ids, key=lambda x: x[0])]
        data["volume_count"] = len(data["volumes"])
        data.update(author_stats(event.volumes()))

        # List venues for each volume in this event
        data["vol_venues"] = {}
        for vol_id in data["volumes"]:
            vol = anthology.get(vol_id)
            assert isinstance(vol, Volume)
            data["vol_venues"][vol_id] = []
            for venue in vol.venues():
                if venue.acronym.lower() == "ws":
                    continue
                data["vol_venues"][vol_id].append(venue.id)

        if event.title is not None:
            data["title"] = event.title.as_text()
        else:
            data["title"] = f"{anthology.venues[main_venue].name} ({data['year']})"

        all_events[event.id] = data

    if not dryrun:
        with open(f"{builddir}/data/events.json", "wb") as f:
            f.write(ENCODER.encode(all_events))


def export_sigs(anthology: Anthology, builddir, dryrun):
    all_sigs = {}
    print("Exporting SIGs...")
    for sig in anthology.sigs.values():
        data = {
            "acronym": sig.acronym,
            "name": sig.name,
            "slug": sig.id,
            "volumes_by_year": {},
        }
        if sig.url is not None:
            data["url"] = sig.url
        if sig.description is not None:
            data["description"] = sig.description
        if related := sig.related():
            data["related"] = set(r.acronym for r in related)
        for year, meetings in sig.get_meetings_by_year().items():
            data["volumes_by_year"][year] = []
            for meeting in meetings:
                if isinstance(meeting, str):
                    data["volumes_by_year"][year].append(meeting)
                else:  # SIGMeeting
                    sigmeeting = {"name": meeting.name}
                    if meeting.url is not None:
                        sigmeeting["url"] = meeting.url
                    data["volumes_by_year"][year].append(sigmeeting)
        data["years"] = sorted(list(data["volumes_by_year"].keys()))
        all_sigs[sig.acronym] = data

    if not dryrun:
        with open(f"{builddir}/data/sigs.json", "wb") as f:
            f.write(ENCODER.encode(all_sigs))


def export_anthology(
    anthology: Anthology, builddir, importdir=None, clean=False, dryrun=False
):
    """
    Dumps files in build/data/*.json, which are used by Hugo templates
    to generate the website, as well as build/data-export/volumes/*.bib,
    which are used later as a basis to generate more bibliographic files.
    """
    # Create directories
    if not dryrun:
        for subdir in ("", "papers", "people"):
            target_dir = "{}/data/{}".format(builddir, subdir)
            if not check_directory(target_dir, clean=clean):
                return
        for subdir in ("", "volumes"):
            target_dir = "{}/data-export/{}".format(builddir, subdir)
            if not check_directory(target_dir, clean=clean):
                return

    stats = export_homepage_stats(anthology, builddir, dryrun)
    export_papers_and_volumes(
        anthology, builddir, dryrun, paper_count=stats["paper_count"]
    )
    export_people(anthology, builddir, dryrun)
    export_fellows(
        anthology,
        importdir or os.path.join(SCRIPTDIR, "..", "data"),
        builddir,
        dryrun,
    )
    export_author_metrics(anthology, builddir, dryrun)
    export_venues(anthology, builddir, dryrun)
    export_events(anthology, builddir, dryrun)
    export_sigs(anthology, builddir, dryrun)


if __name__ == "__main__":
    args = docopt(__doc__)
    scriptdir = os.path.dirname(os.path.abspath(__file__))
    if "{scriptdir}" in args["--importdir"]:
        args["--importdir"] = os.path.abspath(
            args["--importdir"].format(scriptdir=scriptdir)
        )
    if "{scriptdir}" in args["--exportdir"]:
        args["--exportdir"] = os.path.abspath(
            args["--exportdir"].format(scriptdir=scriptdir)
        )

    log_level = log.DEBUG if args["--debug"] else log.INFO
    tracker = setup_rich_logging(level=log_level)

    if limit := args["--bib-limit"]:
        BIBLIMIT = int(limit)

    # This "freezes" the config, resulting in a massive speed-up
    OmegaConf.resolve(config)

    anthology = Anthology(datadir=args["--importdir"], suppress_warnings=False).load_all()
    if tracker.highest >= log.ERROR:
        exit(1)

    export_anthology(
        anthology,
        args["--exportdir"],
        importdir=args["--importdir"],
        clean=args["--clean"],
        dryrun=args["--dry-run"],
    )
    if tracker.highest >= log.ERROR:
        exit(1)
