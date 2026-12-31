#!/usr/bin/env python3
"""Paired log-scale bar plot of papers (up) and unique authors (down) per venue.

Counts come from the ACL Anthology data in this repository. Earlier years are
overlaid as tick marks (first prior year: horizontal line; second: dot) for
venues with the same venue ID in that year. On the x-axis, non-workshop venues
are bold and journals are additionally underlined (per venue metadata `type`).

Usage (from within the acl-anthology checkout):

    uv run --with matplotlib plot_venue_sizes.py
    uv run --with matplotlib plot_venue_sizes.py --year 2025 --prior 2024 2023 -o out.png

Notes on counting:
  - Frontmatter is excluded.
  - Authors are deduplicated per venue by resolved person ID.
  - A volume listed under several venues counts toward each.
  - The 'ws' umbrella venue is omitted.
"""

import argparse
import collections
import math
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from acl_anthology import Anthology
from acl_anthology.exceptions import NameSpecResolutionError
from matplotlib import font_manager
from matplotlib.lines import Line2D
from matplotlib.ticker import FuncFormatter

# Palette (light mode); text uses neutral inks, never series colors.
INK, MUTED, GRID, GUIDE = "#191919", "#666666", "#dddddd", "#9a9a9a"
PAPERS_COLOR, AUTHORS_COLOR = "#257de0", "#f47230"
EXCLUDED_VENUES = {"ws"}
DEFAULT_FONT_FILES = [
    "~/Library/Fonts/WindowsFonts/NWGTHC.TTF",
    "~/Library/Fonts/WindowsFonts/NWGTHCB.TTF",
    "~/Library/Fonts/WindowsFonts/NWGTHCI.TTF",
]


def count_venues(anthology, years):
    """Return {(year, venue_id): (n_papers, n_unique_authors)}."""
    papers = collections.Counter()
    authors = collections.defaultdict(set)
    for coll in anthology.collections.values():
        year = coll.id.split(".")[0]
        if year not in years:
            continue
        for vol in coll.volumes():
            venue_ids = vol.venue_ids or [coll.id.split(".")[1]]
            for paper in vol.papers():
                if paper.is_frontmatter:
                    continue
                ids = set()
                for ns in paper.authors:
                    try:
                        ids.add(ns.resolve().id)
                    except NameSpecResolutionError:
                        ids.add(str(ns.name))
                for v in venue_ids:
                    if v in EXCLUDED_VENUES:
                        continue
                    papers[year, v] += 1
                    authors[year, v] |= ids
    return {k: (n, len(authors[k])) for k, n in papers.items()}


def venue_types(anthology, venue_ids):
    """Return {venue_id: 'journal' | 'workshop' | 'other'} from venue metadata."""
    out = {}
    for v in venue_ids:
        venue = anthology.venues.get(v)
        out[v] = (venue.type if venue else "workshop") or "other"
    return out


def setup_font(font_name, font_files):
    for f in font_files:
        try:
            font_manager.fontManager.addfont(f)
        except (FileNotFoundError, RuntimeError):
            pass
    available = {f.name for f in font_manager.fontManager.ttflist}
    if font_name in available:
        # DejaVu Sans fills in glyphs (e.g. arrows) the main font lacks.
        plt.rcParams["font.family"] = [font_name, "DejaVu Sans"]
    else:
        print(f"Font {font_name!r} not found; using default.")


def plot(counts, types, year, prior, out_path):
    log = math.log10
    rows = sorted(
        ((v, n) for (y, v), n in counts.items() if y == year),
        key=lambda r: (-r[1][0], -r[1][1], r[0]),
    )
    venues = [v for v, _ in rows]
    P = [log(n[0]) for _, n in rows]
    A = [log(n[1]) for _, n in rows]

    top_p = max(
        P + [log(counts[y, v][0]) for y in prior for v in venues if (y, v) in counts]
    )
    top_a = max(
        A + [log(counts[y, v][1]) for y in prior for v in venues if (y, v) in counts]
    )
    ymax, ymin = math.ceil(top_p + 0.15), -(math.ceil(top_a + 0.15) + 0.0)
    ymin = min(ymin, -(top_a + 0.75))  # room for direct value labels

    fig, ax = plt.subplots(figsize=(30, 9), dpi=150)
    x = range(len(venues))
    ax.bar(x, P, width=0.8, color=PAPERS_COLOR, label="Papers", linewidth=0, zorder=2)
    ax.bar(
        x,
        [-a for a in A],
        width=0.8,
        color=AUTHORS_COLOR,
        label="Unique authors",
        linewidth=0,
        zorder=2,
    )
    ax.axhline(0, color=INK, lw=0.8, zorder=3)

    n_labeled = 6
    prior_styles = [
        {"kind": "line", "handle": Line2D([], [], color=INK, lw=1.6)},
        {
            "kind": "dot",
            "handle": Line2D([], [], ls="none", marker="o", ms=4, mfc=INK, mec="white"),
        },
    ]
    for i, v in enumerate(venues):
        # Alternating column bands help match far-right labels to bars.
        if i % 2 == 0:
            ax.axvspan(i - 0.5, i + 0.5, color="#000000", alpha=0.035, lw=0, zorder=0)
        hi, lo = P[i], -A[i]
        for y, style in zip(prior, prior_styles):
            if (y, v) not in counts:
                continue
            pp, pa = log(counts[y, v][0]), -log(counts[y, v][1])
            hi, lo = max(hi, pp), min(lo, pa)
            if style["kind"] == "line":
                ax.hlines([pp, pa], i - 0.45, i + 0.45, color=INK, lw=1.6, zorder=3)
            else:
                ax.plot(
                    [i, i],
                    [pp, pa],
                    ls="none",
                    marker="o",
                    ms=3.2,
                    mfc=INK,
                    mec="white",
                    mew=0.6,
                    zorder=4,
                )
        if i < n_labeled:
            ax.text(
                i,
                hi + 0.05,
                str(rows[i][1][0]),
                ha="center",
                va="bottom",
                fontsize=6.5,
                color=INK,
                rotation=90,
            )
            ax.text(
                i,
                lo - 0.05,
                str(rows[i][1][1]),
                ha="center",
                va="top",
                fontsize=6.5,
                color=INK,
                rotation=90,
            )
            lo -= 0.75
        # Dotted leader from the lowest mark down to the venue label.
        ax.vlines(
            i, ymin, lo - 0.06, color=GUIDE, lw=0.6, linestyles=(0, (1, 2)), zorder=1
        )

    ax.set_xticks(list(x))
    ax.set_xticklabels(venues, rotation=90, fontsize=7, color=INK)
    ax.set_xlim(-0.7, len(venues) - 0.3)
    ax.set_yticks(range(math.floor(ymin), ymax + 1))
    ax.yaxis.set_major_formatter(
        FuncFormatter(lambda t, _: f"{10 ** abs(t):,.0f}" if t else "1")
    )
    ax.set_ylim(ymin, ymax)
    ax.tick_params(axis="y", colors=MUTED, labelsize=9)
    ax.grid(axis="y", color=GRID, lw=0.6, zorder=0)
    ax.set_axisbelow(True)
    for s in ("top", "right", "bottom"):
        ax.spines[s].set_visible(False)
    ax.spines["left"].set_color(GRID)
    ax.text(
        -0.027,
        0.72,
        "Papers (log scale) ↑",
        transform=ax.transAxes,
        rotation=90,
        ha="right",
        va="center",
        color=MUTED,
        fontsize=10,
    )
    ax.text(
        -0.027,
        0.28,
        "↓ Unique authors (log scale)",
        transform=ax.transAxes,
        rotation=90,
        ha="right",
        va="center",
        color=MUTED,
        fontsize=10,
    )

    prior_label = " and ".join(prior)
    title = f"ACL Anthology {year}: papers and unique authors by venue"
    if prior:
        title += f", with {prior_label} counts marked"
    ax.set_title(
        f"{title} ({len(venues)} venues, sorted by paper count)",
        loc="left",
        fontsize=14,
        color=INK,
    )

    h, l = ax.get_legend_handles_labels()
    for y, style in zip(prior, prior_styles):
        n = sum((y, v) in counts for v in venues)
        h.append(style["handle"])
        l.append(f"{y} count ({n} venues)")
    ax.legend(h, l, frameon=False, loc="upper right", fontsize=10)

    for lab in ax.get_xticklabels():
        if types.get(lab.get_text(), "workshop") != "workshop":
            lab.set_fontweight("bold")

    fig.text(
        0.01,
        0.005,
        "Frontmatter excluded. Authors deduplicated by resolved person ID within a venue. "
        "A volume listed under multiple venues counts toward each. 'ws' umbrella venue omitted. "
        "X-axis: bold = non-workshop venue; bold+underlined = journal (per venue metadata). "
        "Earlier-year marks shown only where the same venue ID appears that year.",
        fontsize=8,
        color=MUTED,
    )
    fig.tight_layout(rect=(0.008, 0, 1, 1))

    # Underline journals: needs final layout. Labels are rotated 90°, so the
    # baseline runs along the right edge of each label's bounding box.
    fig.canvas.draw()
    inv = fig.transFigure.inverted()
    for lab in ax.get_xticklabels():
        if types.get(lab.get_text()) == "journal":
            bb = lab.get_window_extent().transformed(inv)
            fig.add_artist(
                Line2D([bb.x1 + 0.0004] * 2, [bb.y0, bb.y1], color=INK, lw=0.8)
            )

    fig.savefig(out_path)
    print(f"Wrote {out_path}")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--year", default="2026", help="Year to plot as bars (default: 2026)")
    ap.add_argument(
        "--prior",
        nargs="*",
        default=None,
        help="Up to two earlier years to mark (default: the two preceding years)",
    )
    ap.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output image (default: venues<YEAR>_paired.png)",
    )
    ap.add_argument(
        "--font", default="News Gothic MT", help="Font family (default: News Gothic MT)"
    )
    ap.add_argument(
        "--font-file",
        action="append",
        default=None,
        help="Font file(s) to register; repeatable",
    )
    args = ap.parse_args()

    prior = (
        args.prior
        if args.prior is not None
        else [str(int(args.year) - 1), str(int(args.year) - 2)]
    )
    if len(prior) > 2:
        ap.error("--prior takes at most two years")
    font_files = args.font_file or [os.path.expanduser(f) for f in DEFAULT_FONT_FILES]
    setup_font(args.font, font_files)

    anthology = Anthology.from_within_repo(suppress_warnings=True)
    counts = count_venues(anthology, {args.year, *prior})
    types = venue_types(anthology, {v for (y, v) in counts if y == args.year})
    plot(counts, types, args.year, prior, args.output or f"venues{args.year}_paired.png")


if __name__ == "__main__":
    main()
