#!/usr/bin/env python3
# Copyright 2026 Nathan Schneider <nathan.schneider@georgetown.edu>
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

"""Year-to-year flow diagram of unique authors, with first-publication months.

The population is every author (resolved Person ID) with at least one paper in
any of the given years. Each year is a block spanning its 12 months, divided
into groups:

  - published in the year
  - published the previous year but not this one: only for the years given
    by --lapsed (default: the second year)
  - did not publish in the year

Bands between blocks show how authors move between groups from one year to the
next. Inside each year's "published" group, a bar per month shows the share of
that year's published authors whose first publication of the year was in that
month. Months come from volume metadata; volumes with no parseable month are
counted in December. Frontmatter and deleted papers are skipped.

    uv run --with matplotlib bin/analysis/plot_author_timeline.py 2024 2025 2026 \\
        -o author-timeline.png
"""

import argparse
import re
from collections import Counter, defaultdict

from acl_anthology import Anthology

MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]
PUB, LAPSED, NOPUB = 0, 1, 2  # groups, drawn top to bottom
# reference categorical palette slots 1-2; gray for the residual group
COLORS = ["#257de0", "#f47230", "#bdc1c6"]


def group_label(g: int, year: str) -> str:
    prev = str(int(year) - 1)
    return [
        f"published in {year}",
        f"published in {prev}, not in {year}",
        f"did not publish in {year}",
    ][g]


def parse_month(month: str | None) -> int | None:
    """Map a volume's free-text month (e.g. 'August', '3 August', '6', 'Sep') to 0-11."""
    if not month:
        return None
    m = re.search(r"[A-Za-z]{3}", month)
    if m and m.group(0).capitalize() in MONTHS:
        return MONTHS.index(m.group(0).capitalize())
    m = re.fullmatch(r"\s*(\d{1,2})\s*", month)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(1)) - 1
    return None


def first_month_by_author(
    anthology: Anthology, years: list[str]
) -> tuple[dict[str, dict[str, int]], int]:
    """Returns ({person_id: {year: first month index}}, number of volumes without a month)."""
    result: dict[str, dict[str, int]] = defaultdict(dict)
    no_month = 0
    for collection in anthology.collections.values():
        for volume in collection.volumes():
            if volume.year not in years:
                continue
            month = parse_month(volume.month)
            if month is None:
                no_month += 1
                month = 11
            for paper in volume.papers():
                if paper.is_frontmatter or paper.is_deleted:
                    continue
                for spec in paper.authors:
                    seen = result[spec.resolve().id]
                    seen[volume.year] = min(seen.get(volume.year, 11), month)
    return result, no_month


# major conferences to mark; a collection "{year}.{venue}" is looked up for each
CONFERENCES = ["acl", "eacl", "naacl", "aacl", "emnlp", "coling", "lrec", "ijcnlp"]
MARKED = {"acl", "eacl", "naacl", "aacl", "emnlp", "coling", "lrec"}
# shorter display names for some locations, keyed by collection ID
LOCATION_OVERRIDES = {"2024.eacl": "Malta", "2026.lrec": "Mallorca"}


def conference_months(anthology: Anthology, year: str) -> dict[int, list[str]]:
    """Returns {month index: [labels]} for the major conferences held in a year.

    Joint conferences are labeled by their marked venues, e.g. 'LREC-COLING'
    (2024.lrec) or 'AACL' (2025.ijcnlp, IJCNLP-AACL). Each label has the city on
    a second line, from the event's location or else the volume's address.
    """
    result: dict[int, list[str]] = defaultdict(list)
    seen = set()
    for venue in CONFERENCES:
        collection = anthology.get_collection(f"{year}.{venue}")
        volume = next(iter(collection.volumes()), None) if collection else None
        if volume is None:
            continue
        month = parse_month(volume.month)
        label = "-".join(v.upper() for v in volume.venue_ids if v in MARKED)
        if month is None or not label or label in seen:
            continue
        seen.add(label)
        event = collection.get_event()
        location = (event.location if event else None) or volume.address
        city = LOCATION_OVERRIDES.get(collection.id) or (
            location.split(",")[0].strip() if location else None
        )
        if city:
            label += "\n" + city
        result[month].append(label)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("years", nargs="+")
    parser.add_argument(
        "--lapsed",
        nargs="*",
        help="years that get a 'published the previous year, not this year' group "
        "(default: the second year)",
    )
    parser.add_argument("-o", "--output", default="author-timeline.png")
    args = parser.parse_args()
    years: list[str] = args.years
    lapsed_years = set(years[1:2] if args.lapsed is None else args.lapsed)

    anthology = Anthology.from_within_repo()
    by_author, no_month = first_month_by_author(anthology, years)
    total = len(by_author)

    def group(first: dict[str, int], y: str) -> int:
        if y in first:
            return PUB
        if y in lapsed_years and str(int(y) - 1) in first:
            return LAPSED
        return NOPUB

    node = [Counter() for _ in years]  # group -> n
    flow = [Counter() for _ in years[:-1]]  # (g_from, g_to) -> n
    first_month = [Counter() for _ in years]  # month -> n published authors
    for first in by_author.values():
        gs = [group(first, y) for y in years]
        for i, (y, g) in enumerate(zip(years, gs)):
            node[i][g] += 1
            if g == PUB:
                first_month[i][first[y]] += 1
            if i:
                flow[i - 1][gs[i - 1], g] += 1

    print(f"authors in any of {', '.join(years)}: {total:,}")
    print(f"volumes without a parseable month (counted as December): {no_month}")
    for i, y in enumerate(years):
        print(
            y
            + ": "
            + ", ".join(
                f"{group_label(g, y)} {node[i][g]:,}"
                for g in (PUB, LAPSED, NOPUB)
                if node[i][g]
            )
        )
        print(
            "  first month: "
            + ", ".join(
                f"{MONTHS[m]} {100 * first_month[i][m] / node[i][PUB]:.1f}%"
                for m in range(12)
                if first_month[i][m]
            )
        )
    for i in range(len(years) - 1):
        for (ga, gb), n in sorted(flow[i].items()):
            print(
                f"  {group_label(ga, years[i])} -> {group_label(gb, years[i + 1])}: {n:,}"
            )

    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch, Rectangle
    from matplotlib.path import Path

    text_ink = "#202124"
    muted = "#5f6368"
    band_alpha = 0.35
    gap = total * 0.05  # vertical gap between groups (room for conference labels)
    span = 12  # x units per year (one per month)
    flow_w = 1.5  # x units for the transition between years
    x_start = [i * (span + flow_w) for i in range(len(years))]

    # groups stacked bottom-up from the x axis: published, then lapsed. Authors who
    # did not publish in a year are not drawn, so flows into "published" from
    # nowhere are newcomers, and flows out of the drawn groups that end are leavers.
    shown = (PUB, LAPSED)
    seg_y: list[dict[int, float]] = []
    for nc in node:
        y, pos = 0.0, {}
        for g in shown:
            if nc[g]:
                pos[g] = y
                y += nc[g] + gap
        seg_y.append(pos)
    height = max(seg_y[i][g] + node[i][g] for i in range(len(years)) for g in seg_y[i])

    fig, ax = plt.subplots(figsize=(18, 6.5))

    for i, y in enumerate(years):
        # each group is a flat band across the year
        for g, y0 in seg_y[i].items():
            n = node[i][g]
            ax.add_patch(
                Rectangle(
                    (x_start[i], y0),
                    span,
                    n,
                    facecolor=COLORS[g],
                    alpha=band_alpha,
                    edgecolor="none",
                )
            )
            top_left = g == PUB
            ax.text(
                x_start[i] + 0.15 if top_left else x_start[i] + span / 2,
                y0 + n - height * 0.015 if top_left else y0 + n / 2,
                f"{group_label(g, y)}: {n:,}",
                ha="left" if top_left else "center",
                va="top" if top_left else "center",
                fontsize=10,
                fontweight="bold",
                color=text_ink,
            )

        # thin black lines: the slice of the published band whose first publication
        # of the year was in each month, stacked bottom-up so the slices tile the band
        cum = seg_y[i][PUB]
        for m in range(12):
            n = first_month[i][m]
            if not n:
                continue
            x = x_start[i] + m + 0.5
            ax.vlines(x, cum, cum + n, color="black", linewidth=1.5)
            if n >= total * 0.01:
                ax.text(
                    x + 0.12,
                    cum + n / 2,
                    f"{n:,}",
                    ha="left",
                    va="center",
                    fontsize=8,
                    color=text_ink,
                )
            cum += n

    # flows between consecutive years among the drawn groups, colored by the group
    # entered; within each group, flows are stacked bottom-up in group order
    for i, fc in enumerate(flow):
        out_bot = dict(seg_y[i])
        in_bot = dict(seg_y[i + 1])
        x0, x1 = x_start[i] + span, x_start[i + 1]
        xm = (x0 + x1) / 2
        for ga in shown:
            for gb in shown:
                n = fc.get((ga, gb), 0)
                if not n:
                    continue
                s0 = out_bot[ga]
                out_bot[ga] = s1 = s0 + n
                d0 = in_bot[gb]
                in_bot[gb] = d1 = d0 + n
                path = Path(
                    [
                        (x0, s1),
                        (xm, s1),
                        (xm, d1),
                        (x1, d1),
                        (x1, d0),
                        (xm, d0),
                        (xm, s0),
                        (x0, s0),
                        (x0, s1),
                    ],
                    [Path.MOVETO]
                    + [Path.CURVE4] * 3
                    + [Path.LINETO]
                    + [Path.CURVE4] * 3
                    + [Path.CLOSEPOLY],
                )
                ax.add_patch(
                    PathPatch(
                        path, facecolor=COLORS[gb], alpha=band_alpha, edgecolor="none"
                    )
                )
                ax.text(
                    xm,
                    (s0 + s1 + d0 + d1) / 4,
                    f"{n:,}",
                    ha="center",
                    va="center",
                    fontsize=8,
                    color=text_ink,
                )

    # dotted gray lines at the months of major conferences, up to the top of the
    # published band, labeled just above it
    for i, y in enumerate(years):
        pub_top = seg_y[i][PUB] + node[i][PUB]
        confs = conference_months(anthology, y)
        for m, labels in sorted(confs.items()):
            x = x_start[i] + m + 0.5
            ax.vlines(
                x,
                0,
                pub_top,
                color="#9aa0a6",
                linestyle=(0, (1, 2)),
                linewidth=1,
                zorder=0.5,
            )
            # labels of conferences in adjacent months are nudged apart to sit side by side
            nudge = 0.0
            if m - 1 in confs:
                nudge += 0.35
            if m + 1 in confs:
                nudge -= 0.35
            ax.text(
                x + nudge,
                pub_top + height * 0.01,
                "\n".join(labels),
                ha="center",
                va="bottom",
                fontsize=8,
                color=muted,
            )

    ticks = [x_start[i] + m + 0.5 for i in range(len(years)) for m in range(12)]
    ax.set_xticks(ticks)
    ax.set_xticklabels(
        [MONTHS[m][0] for _ in years for m in range(12)], fontsize=9, color=muted
    )
    ax.tick_params(axis="x", length=0)
    for i, y in enumerate(years):
        ax.text(
            x_start[i] + span / 2,
            -height * 0.07,
            y,
            ha="center",
            va="top",
            fontsize=13,
            color=text_ink,
        )
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xlim(-0.2, x_start[-1] + span + 0.2)
    ax.set_ylim(0, height * 1.03)
    ax.set_title(
        f"Unique authors publishing {years[0]}–{years[-1]} ({total:,}): year-to-year flows",
        fontsize=13,
        color=text_ink,
    )
    fig.text(
        0.5,
        0.01,
        "Black lines: authors whose first publication of the year was in that month (stacked so they tile the "
        "published band). Dotted lines: months of flagship conferences. "
        "Authors who did not publish in a year are not drawn. "
        f"Month comes from volume metadata ({no_month} volumes with no month counted in December).",
        ha="center",
        fontsize=8,
        color=muted,
    )
    fig.tight_layout(rect=(0, 0.03, 1, 1))
    fig.savefig(args.output, dpi=200)
    print(f"wrote {args.output}")


if __name__ == "__main__":
    main()
