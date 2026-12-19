#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
One-off script to give every volume its own <bibkey> (see #8072).

Previously, a volume's citation was provided by its frontmatter, so volumes
had no bibkey of their own.  For each volume without a bibkey, this script:

1. If the volume has frontmatter, moves the frontmatter's bibkey to the volume,
   and gives the frontmatter the bibkey "{volume_bibkey}-frontmatter".
2. Otherwise, generates a new bibkey for the volume, in the same way as
   `Collection.create_volume()` does.

Volumes that already have a bibkey are left untouched, so the script can safely
be re-applied, e.g. after merging in new ingestions from master.

Usage:
  uv run bin/oneoff/add_volume_bibkeys.py [--datadir DIR] [--dry-run]
"""

import argparse
from pathlib import Path

from acl_anthology import Anthology
from acl_anthology.constants import NO_BIBKEY

FRONTMATTER_SUFFIX = "-frontmatter"


def add_volume_bibkeys(anthology: Anthology) -> tuple[int, int]:
    """Add bibkeys to all volumes that don't have one yet.

    Returns:
        The number of volumes that took over their frontmatter's bibkey, and the number of volumes that got a newly generated bibkey.
    """
    anthology.collections.bibkeys.load()
    moved, generated = 0, 0

    # First, move all frontmatter bibkeys, so that the bibkeys generated in the
    # second pass can't clash with any of them
    for volume in anthology.volumes():
        if volume.bibkey != NO_BIBKEY or (frontmatter := volume.frontmatter) is None:
            continue
        bibkey = frontmatter.bibkey.removesuffix(FRONTMATTER_SUFFIX)
        frontmatter.bibkey = f"{bibkey}{FRONTMATTER_SUFFIX}"
        volume.bibkey = bibkey
        moved += 1

    for volume in anthology.volumes():
        if volume.bibkey == NO_BIBKEY:
            volume.refresh_bibkey()
            generated += 1

    return moved, generated


def main() -> None:
    parser = argparse.ArgumentParser(description="Give every volume its own bibkey.")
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

    moved, generated = add_volume_bibkeys(anthology)
    print(f"Moved frontmatter bibkey to volume: {moved}")
    print(f"Generated new volume bibkey:        {generated}")
    if not args.dry_run:
        anthology.save_all()


if __name__ == "__main__":
    main()
