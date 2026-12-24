#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
One-off script to turn <frontmatter> into regular <paper type="frontmatter">
entries (see #8072).

Frontmatter used to be a special <frontmatter> element without a title, which
was cited like its volume.  The library still reads such elements (giving them
the volume's title), but always writes them as <paper type="frontmatter">.  For
each frontmatter that has not been converted yet, this script:

1. Deletes it if it has no content at all (no PDF, DOI, attachments, etc.),
   as it then only existed to carry the volume's bibkey (see
   add_volume_bibkeys.py).
2. Otherwise, gives it the title "Front Matter" and a newly generated bibkey.

Frontmatter whose title differs from its volume's title counts as converted, so
the script can safely be re-applied, e.g. after merging in new ingestions from
master.  Run bin/oneoff/add_volume_bibkeys.py first.

Usage:
  uv run bin/oneoff/convert_frontmatter.py [--datadir DIR] [--dry-run]
"""

import argparse
from pathlib import Path

from acl_anthology import Anthology
from acl_anthology.collections import Paper
from acl_anthology.text import MarkupText

FRONTMATTER_TITLE = "Front Matter"


def is_empty(paper: Paper) -> bool:
    """Returns True if a paper has no content other than its metadata."""
    return (
        paper.pdf is None
        and paper.doi is None
        and paper.pages is None
        and not paper.attachments
        and not paper.revisions
        and not paper.errata
        and not paper.urls
        and not paper.videos
    )


def convert_frontmatter(anthology: Anthology) -> tuple[int, int]:
    """Convert all frontmatter that hasn't been converted yet.

    Returns:
        The number of converted and of deleted frontmatter entries.
    """
    to_convert, deleted = [], 0
    for volume in anthology.volumes():
        for paper in list(volume.papers()):
            if not paper.is_frontmatter or paper.title != volume.title:
                continue
            if is_empty(paper):
                del volume[paper.id]
                volume.collection.is_modified = True
                deleted += 1
            else:
                paper.title = MarkupText.from_string(FRONTMATTER_TITLE)
                to_convert.append(paper)

    # Deleting papers doesn't update the bibkey index, so it needs rebuilding
    anthology.collections.bibkeys.reset()
    for paper in to_convert:
        paper.refresh_bibkey()

    return len(to_convert), deleted


def main() -> None:
    parser = argparse.ArgumentParser(
        description='Turn <frontmatter> into <paper type="frontmatter">.'
    )
    parser.add_argument(
        "--datadir",
        type=Path,
        help="Anthology data directory (default: data/ of this repository)",
    )
    parser.add_argument(
        "-n", "--dry-run", action="store_true", help="Do not save any changes"
    )
    args = parser.parse_args()

    if args.datadir is None:
        anthology = Anthology.from_within_repo()
    else:
        anthology = Anthology(datadir=args.datadir)

    converted, deleted = convert_frontmatter(anthology)
    print(f"Converted frontmatter:     {converted}")
    print(f"Deleted empty frontmatter: {deleted}")
    if not args.dry_run:
        anthology.save_all()


if __name__ == "__main__":
    main()
