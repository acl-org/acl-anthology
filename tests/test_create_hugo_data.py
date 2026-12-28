"""Tests for bin/create_hugo_data.py."""

import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bin.create_hugo_data import (
    AUTHOR_ID_FROM_NAME,
    AUTHOR_ID_FROM_NAME_UNVERIFIED,
    AUTHOR_INDEX_BUCKETS,
    author_stats,
    awarded_paper_ids,
    build_author_search_index,
    build_orcid_index,
    build_venue_search_index,
    compute_author_stats,
    compute_first_paper_year_histogram,
    explicitly_colocated_volume_ids,
    export_author_index,
    export_author_metrics,
    export_homepage_stats,
    export_sigs,
    export_venue_index,
    honoree_name_key,
    honors_to_dict,
    homepage_venue_group,
    homepage_venue_sort_key,
    homepage_stats,
    latest_owned_ingest_date,
    newly_ingested_years,
    paper_to_dict,
    person_items,
    venue_to_dict,
    VenueStats,
    volume_to_dict,
)

from acl_anthology import Anthology, config
from acl_anthology.collections.types import EventLink
from acl_anthology.constants import UNKNOWN_INGEST_DATE
from acl_anthology.files import VideoReference
from acl_anthology.people import Name


@pytest.fixture(scope="module")
def anthology():
    return Anthology.from_within_repo()


def test_awarded_paper_ids_filters_unawarded_papers():
    papers = [
        SimpleNamespace(full_id="2025.test.1", awards=()),
        SimpleNamespace(full_id="2025.test.2", awards=(SimpleNamespace(),)),
        SimpleNamespace(full_id="2025.test.3", awards=()),
        SimpleNamespace(full_id="2025.test.4", awards=(SimpleNamespace(),)),
    ]

    assert awarded_paper_ids(papers) == ["2025.test.2", "2025.test.4"]


def test_honoree_name_key_sorts_by_surname_then_given_name():
    people = [
        SimpleNamespace(id="alex-sproat", canonical_name=Name("Alex", "Sproat")),
        SimpleNamespace(
            id="zoe-sparck-jones", canonical_name=Name("Zo\u00eb", "Sp\u00e4rck Jones")
        ),
        SimpleNamespace(
            id="ana-sparck-jones", canonical_name=Name("Ana", "Sp\u00e4rck Jones")
        ),
    ]

    assert [person.id for person in sorted(people, key=honoree_name_key)] == [
        "ana-sparck-jones",
        "zoe-sparck-jones",
        "alex-sproat",
    ]


def test_acl_fellows_are_complete_and_resolved(anthology):
    static_path = Path(__file__).parent.parent / "hugo" / "static"
    fellows = [
        honoree
        for honoree in honors_to_dict(anthology).values()
        if "fellow_year" in honoree
    ]

    assert len(fellows) == 118
    assert {fellow["fellow_year"] for fellow in fellows} == set(range(2011, 2027))
    assert len({fellow["id"] for fellow in fellows}) == len(fellows)
    assert all(anthology.get_person(fellow["id"]) is not None for fellow in fellows)
    assert all(fellow["reason"].startswith("For ") for fellow in fellows)
    photographed_fellows = [fellow for fellow in fellows if "photo" in fellow]
    assert all(
        fellow["photo"].startswith("images/honors/") for fellow in photographed_fellows
    )
    assert all(
        fellow["photo_source"].startswith("http") for fellow in photographed_fellows
    )
    assert all(fellow["initials"] for fellow in fellows if "photo" not in fellow)
    for fellow in photographed_fellows:
        photo_path = static_path / fellow["photo"]
        assert photo_path.is_file()
        with Image.open(photo_path) as photo:
            assert photo.format == "WEBP"
            assert photo.size == (400, 600)


def test_honors_export_has_one_record_per_recipient(anthology):
    static_path = Path(__file__).parent.parent / "hugo" / "static"
    honorees = honors_to_dict(anthology)
    lifetime_year = "lifetime_achievement_award_year"
    service_year = "distinguished_service_award_year"
    awards = [honoree for honoree in honorees.values() if lifetime_year in honoree]
    service_awards = [honoree for honoree in honorees.values() if service_year in honoree]

    recipients = [person for person in anthology.people.values() if person.honors]
    assert honorees.keys() == {person.id for person in recipients}
    assert all(person_id == honoree["id"] for person_id, honoree in honorees.items())
    assert all(person.is_explicit for person in recipients)
    source_honors = [honor for person in recipients for honor in person.honors]
    assert Counter(honor.kind for honor in source_honors) == {
        "acl-fellow": 118,
        "acl-lifetime-achievement-award": 25,
        "acl-distinguished-service-award": 6,
    }
    assert all(
        honor.source and honor.source.startswith("https://") for honor in source_honors
    )
    assert len(awards) == 25
    assert len(service_awards) == 6
    assert len(honorees) == 130
    alphabetical_honorees = sorted(
        honorees.values(), key=lambda honoree: honoree["alphabetical_rank"]
    )
    assert [honoree["id"] for honoree in alphabetical_honorees] == [
        person.id for person in sorted(recipients, key=honoree_name_key)
    ]
    assert {award[lifetime_year] for award in awards} == set(range(2002, 2027))
    fernando = honorees["fernando-pereira"]
    assert fernando["lifetime_achievement_award_reason"] == (
        "In recognition of multiple fundamental research accomplishments which span "
        "both a time range of roughly 40 years and an intellectual range from "
        "unification grammars to today’s LLMs."
    )
    assert fernando["reason"].startswith("For wide-ranging contributions")
    assert all(award["photo"].startswith("images/honors/") for award in awards)
    assert all(award["photo_source"].startswith("http") for award in awards)
    for award in awards:
        with Image.open(static_path / award["photo"]) as photo:
            assert photo.format == "WEBP"
            assert photo.size == (400, 600)
    assert all(
        honoree["year"]
        == max(
            honoree.get(key, 0) for key in ("fellow_year", lifetime_year, service_year)
        )
        for honoree in honorees.values()
    )
    assert sum("fellow_year" in award for award in awards) == 14
    assert honorees["eugene-charniak"]["year"] == 2011
    assert honorees["barbara-j-grosz"]["fellow_year"] == 2019
    assert honorees["barbara-j-grosz"][lifetime_year] == 2017

    article_awards = [
        award
        for award in awards
        if award.get("talk_url", "").startswith("https://aclanthology.org/")
        and not award["talk_url"].endswith(".mp4")
    ]
    assert len(article_awards) == 20
    for award in article_awards:
        paper_id = urlparse(award["talk_url"]).path.strip("/")
        paper = anthology.get_paper(paper_id)
        assert paper is not None
        assert award["talk_title"] in str(paper.title)

    awards_by_year = {award[lifetime_year]: award for award in awards}
    assert awards_by_year[2014]["talk_url"] == (
        "https://aclanthology.org/2014.acl-laa.1.mp4"
    )
    assert awards_by_year[2025]["talk_url"].startswith("https://direct.mit.edu/")
    assert all("talk_url" not in awards_by_year[year] for year in (2002, 2003))
    assert awards_by_year[2018]["photo"] == "images/honors/mark-steedman.webp"

    assert {award[service_year]: award["id"] for award in service_awards} == {
        2019: "min-yen-kan",
        2020: "graeme-hirst",
        2021: "lillian-lee",
        2022: "dragomir-radev",
        2023: "joakim-nivre",
        2025: "julia-hirschberg",
    }
    assert all(
        award["distinguished_service_award_name"] == "ACL Distinguished Service Award"
        for award in service_awards
        if award[service_year] <= 2022
    )
    assert all(
        award["distinguished_service_award_name"]
        == "ACL Dragomir Radev Distinguished Service Award"
        for award in service_awards
        if award[service_year] >= 2023
    )
    assert all(
        award["distinguished_service_award_url"].startswith("https://www.aclweb.org/")
        for award in service_awards
    )
    assert all(
        award["distinguished_service_award_reason"].startswith("For ")
        for award in service_awards
    )
    min_yen_kan = honorees["min-yen-kan"]
    assert min_yen_kan["photo"] == "images/honors/min-yen-kan.webp"
    assert min_yen_kan["photo_source"] == "https://www.comp.nus.edu.sg/~kanmy/"
    with Image.open(static_path / min_yen_kan["photo"]) as photo:
        assert photo.format == "WEBP"
        assert photo.size == (400, 600)


def test_homepage_stats_are_computed_from_anthology(anthology):
    stats = homepage_stats(anthology)
    top_level_venues = [venue for venue in anthology.venues.values() if venue.is_toplevel]

    assert stats["paper_count"] == sum(1 for _ in anthology.papers())
    assert stats["author_count"] == len(anthology.people)
    assert stats["volume_count"] == sum(1 for _ in anthology.volumes())
    assert stats["venue_count"] == len(anthology.venues)
    assert stats["venue_year_count"] == sum(
        len({volume.year for volume in venue.volumes()}) for venue in top_level_venues
    )
    assert stats["oldest_year"] == min(volume.year for volume in anthology.volumes())
    assert stats["newest_year"] == max(volume.year for volume in anthology.volumes())


def test_person_items_include_edited_volumes_but_not_frontmatter(anthology):
    volume = anthology.get_volume("2024.scalellm-1")
    assert volume.frontmatter is not None
    editor = volume.editors[0].resolve()
    items = person_items(editor)
    assert volume in items
    assert volume.frontmatter not in items
    assert [item.year for item in items] == sorted(
        (item.year for item in items), reverse=True
    )


def test_volume_to_dict_includes_own_citation(anthology):
    volume = anthology.get_volume("2023.woah-1")
    assert volume.frontmatter is None
    data = volume_to_dict(volume)
    assert data["bibkey"] == volume.bibkey
    assert data["bibtex"].startswith(f"@proceedings{{{volume.bibkey},")
    assert volume.web_url in data["citation_acl"]
    assert volume.web_url in data["citation"]


def test_homepage_stats_are_exported(anthology, tmp_path):
    data_dir = tmp_path / "data"
    data_dir.mkdir()

    export_homepage_stats(anthology, tmp_path, dryrun=False)

    with open(data_dir / "homepage.json") as f:
        assert json.load(f) == homepage_stats(anthology)


def test_author_index_data_supports_stats_and_token_lookup(tmp_path):
    people = {
        "ada-lovelace": {
            "full": "Ada Lovelace",
            "items": ["paper-1"],
            "orcid": "0000-0000-0000-0001",
            "variant_entries": [
                {"full": "Augusta Ada King"},
                {"full": "Ada King, Countess of Lovelace"},
            ],
            "name_variants": ["埃达·洛夫莱斯"],
            "comment": "Analytical Engine Institute",
            "first_year": 2018,
        },
        "elodie-durand": {
            "full": "Élodie Durand",
            "items": ["paper-2"],
            "first_year": 2019,
        },
        "wei-zhang/unverified": {
            "full": "Wei Zhang",
            "items": ["paper-3", "paper-4"],
            "first_year": 2021,
        },
    }

    expected_stats = {
        "author_count": 3,
        "verified_author_count": 2,
        "unverified_author_count": 1,
        "orcid_author_count": 1,
        "first_paper_year_hist": [
            {"year": 2018, "count": 1, "verified_count": 1},
            {"year": 2019, "count": 1, "verified_count": 1},
            {"year": 2020, "count": 0, "verified_count": 0},
            {"year": 2021, "count": 1, "verified_count": 0},
        ],
    }
    assert compute_author_stats(people) == expected_stats

    index = build_author_search_index(people)
    ada_row = [
        "Ada Lovelace",
        0,  # ID rebuilt from the name by the browser
        1,
        "0000-0000-0000-0001",
        ["Augusta Ada King", "Ada King, Countess of Lovelace"],
        "Analytical Engine Institute",
        ["埃达·洛夫莱斯"],
    ]
    assert ada_row in index["a"]
    assert ada_row in index["k"]
    assert ada_row in index["l"]
    assert ada_row in index["other"]
    assert any(row[0] == "Élodie Durand" for row in index["e"])
    assert any(row[0] == "Wei Zhang" for row in index["z"])

    (tmp_path / "data").mkdir()
    stale_paper_index = tmp_path / "static" / "people" / "index" / "papers"
    stale_paper_index.mkdir(parents=True)
    (stale_paper_index / "old.json").write_text("[]")
    export_author_index(people, tmp_path)

    with open(tmp_path / "data" / "people_stats.json") as f:
        exported_stats = json.load(f)
    assert exported_stats == expected_stats
    index_dir = tmp_path / "static" / "people" / "index"
    assert {path.stem for path in index_dir.glob("*.json")} == set(AUTHOR_INDEX_BUCKETS)
    with open(index_dir / "l.json") as f:
        assert ada_row in json.load(f)
    assert not stale_paper_index.exists()
    with open(tmp_path / "static" / "people" / "orcid" / "1.json") as f:
        assert json.load(f) == {"0000-0000-0000-0001": "ada-lovelace"}


def test_orcid_index_is_sharded_by_check_character():
    people = {
        "ada-lovelace": {"orcid": "0000-0000-0000-0001"},
        "grace-hopper": {"orcid": "0000-0002-1825-009X"},
        "alan-turing": {"orcid": "0000-0003-0000-0001"},
        "wei-zhang/unverified": {},
    }
    assert build_orcid_index(people) == {
        "1": {
            "0000-0000-0000-0001": "ada-lovelace",
            "0000-0003-0000-0001": "alan-turing",
        },
        "X": {"0000-0002-1825-009X": "grace-hopper"},
    }


def test_author_metrics_export(tmp_path, monkeypatch):
    stats = {
        "years": [{"year": 2026, "authorships": [2, 1, 0, 1], "authors": [1, 1, 0, 1]}],
        "totals": [1, 1, 0, 1],
    }
    marker = object()

    def compute(anthology):
        assert anthology is marker
        return stats

    monkeypatch.setattr("bin.create_hugo_data.compute_authorship_stats", compute)
    (tmp_path / "data").mkdir()
    assert export_author_metrics(marker, tmp_path, dryrun=True) == stats
    assert not (tmp_path / "data" / "author_current.json").exists()
    assert export_author_metrics(marker, tmp_path) == stats
    assert json.loads((tmp_path / "data" / "author_current.json").read_text()) == stats


def test_author_index_includes_hyphenated_name_parts():
    people = {
        "aaron-galiano-jimenez": {
            "full": "Aarón Galiano-Jiménez",
            "items": ["paper-1"],
            "variant_entries": [],
        }
    }

    assert any(
        row[0] == "Aarón Galiano-Jiménez"
        for row in build_author_search_index(people)["j"]
    )


def test_author_index_includes_undecorated_canonical_name_for_ranking():
    people = {
        "yang-liu-icsi": {
            "first": "Yang",
            "last": "Liu",
            "full": "Yang Liu (刘扬)",
            "items": ["paper-1"],
            "variant_entries": [{"full": "刘扬"}],
            "name_variants": ["刘扬"],
        }
    }

    row = next(
        row
        for row in build_author_search_index(people)["y"]
        if row[0] == "Yang Liu (刘扬)"
    )
    assert row[1] == "yang-liu-icsi"
    assert row[7] == "Yang Liu"


def test_author_index_omits_ids_the_browser_can_rebuild():
    people = {
        "ada-lovelace": {"full": "Ada Lovelace", "items": ["paper-1"]},
        "wei-zhang/unverified": {"full": "Wei Zhang", "items": ["paper-2"]},
        # 'ø' survives NFKD, so this ID cannot be derived and is kept verbatim
        "anne-moller": {"full": "Anne Møller", "items": ["paper-3"]},
    }

    rows = {row[0]: row for row in build_author_search_index(people)["a"]}
    assert rows["Ada Lovelace"][1] == AUTHOR_ID_FROM_NAME
    assert rows["Anne Møller"][1] == "anne-moller"
    zhang = next(row for row in build_author_search_index(people)["z"])
    assert zhang[1] == AUTHOR_ID_FROM_NAME_UNVERIFIED


def test_author_index_drops_trailing_empty_fields():
    people = {"ada-lovelace": {"full": "Ada Lovelace", "items": ["paper-1"]}}

    (row,) = build_author_search_index(people)["a"]

    assert row == ["Ada Lovelace", AUTHOR_ID_FROM_NAME, 1]


def test_venue_index_supports_name_acronym_id_and_volume_count(tmp_path):
    venues = {
        "emnlp": {
            "name": "Empirical Methods in Natural Language Processing",
            "acronym": "EMNLP",
            "volumes_by_year": {
                2025: ["2025.emnlp-main", "2025.emnlp-demo"],
                2026: ["2026.emnlp-main"],
            },
        },
        "acl": {
            "name": "Annual Meeting of the Association for Computational Linguistics",
            "acronym": "ACL",
            "volumes_by_year": {2026: ["2026.acl-long", "2026.acl-short"]},
        },
    }

    assert build_venue_search_index(venues) == [
        [
            "Annual Meeting of the Association for Computational Linguistics",
            "ACL",
            "acl",
            2,
        ],
        [
            "Empirical Methods in Natural Language Processing",
            "EMNLP",
            "emnlp",
            3,
        ],
    ]

    export_venue_index(venues, tmp_path)
    with open(tmp_path / "static" / "venues" / "index.json") as f:
        assert json.load(f) == build_venue_search_index(venues)


def test_first_paper_year_histogram_fills_gaps_and_skips_authors_without_papers():
    people = {
        "alice-smith": {"first_year": 2005},
        "bob-jones/unverified": {"first_year": 2005},
        "carol-lee": {"first_year": 2008},
        "editor-only": {"full": "No Papers"},  # no first_year -> excluded
    }
    assert compute_first_paper_year_histogram(people) == [
        {"year": 2005, "count": 2, "verified_count": 1},
        {"year": 2006, "count": 0, "verified_count": 0},
        {"year": 2007, "count": 0, "verified_count": 0},
        {"year": 2008, "count": 1, "verified_count": 1},
    ]


def test_first_paper_year_histogram_is_empty_without_debut_years():
    assert (
        compute_first_paper_year_histogram({"editor-only": {"full": "No Papers"}}) == []
    )


def test_latest_owned_ingest_date_ignores_explicitly_colocated_volumes():
    own_id = ("parent-2026", "1", None)
    child_id = ("child-2026", "1", None)
    anthology = SimpleNamespace(
        events={
            "parent-2026": SimpleNamespace(
                colocated_ids={
                    own_id: EventLink.INFERRED,
                    child_id: EventLink.EXPLICIT,
                }
            )
        },
    )
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)
    own_volume = SimpleNamespace(full_id_tuple=own_id, ingest_date=date(2026, 6, 1))
    child_volume = SimpleNamespace(full_id_tuple=child_id, ingest_date=date(2026, 7, 1))

    assert explicitly_colocated_ids == {child_id}
    assert latest_owned_ingest_date(
        [own_volume, child_volume], explicitly_colocated_ids
    ) == date(2026, 6, 1)
    assert (
        latest_owned_ingest_date([child_volume], explicitly_colocated_ids)
        == UNKNOWN_INGEST_DATE
    )


def test_newly_ingested_years_uses_45_day_window():
    current_date = date(2026, 7, 30)
    volumes = [
        SimpleNamespace(year="2023", ingest_date=date(2026, 6, 14)),
        SimpleNamespace(year="2024", ingest_date=date(2026, 6, 15)),
        SimpleNamespace(year="2025", ingest_date=date(2026, 7, 31)),
        SimpleNamespace(year="2026", ingest_date=current_date),
    ]

    assert newly_ingested_years(volumes, current_date) == ["2024", "2026"]


def test_homepage_venue_groups_are_prioritized():
    assert homepage_venue_group("updated", ["2026"]) == 1
    assert homepage_venue_group("acl", []) == 2
    assert homepage_venue_group("other", []) == 3
    assert homepage_venue_group("ws", ["2026"]) == 4


def test_homepage_venue_sort_keys_follow_requested_order():
    flagships = ["acl", "aacl", "cl", "emnlp", "findings", "lrec", "naacl", "tacl"]

    assert (
        sorted(
            flagships,
            key=lambda venue_id: homepage_venue_sort_key(venue_id, venue_id.upper(), 2),
        )
        == flagships
    )
    assert homepage_venue_sort_key("starsem", "*SEM", 3) == "3:sem:starsem"


def test_venue_data_uses_latest_owned_volume_ingest_date(anthology):
    venue = anthology.venues["iwslt"]
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)
    data = venue_to_dict("iwslt", venue, explicitly_colocated_ids)

    assert (
        data["latest_ingest_date"]
        == max(
            volume.ingest_date
            for volume in venue.volumes()
            if volume.full_id_tuple not in explicitly_colocated_ids
        ).isoformat()
    )
    assert (
        data["latest_ingest_date"]
        < max(volume.ingest_date for volume in venue.volumes()).isoformat()
    )
    assert data["newly_ingested_years"] == newly_ingested_years(venue.volumes())


def test_venue_data_exports_summary_counts(anthology):
    venue = anthology.venues["law"]
    data = venue_to_dict("law", venue, explicitly_colocated_volume_ids(anthology))
    volumes = list(venue.volumes())
    papers = [p for volume in volumes for p in volume.papers() if not p.is_frontmatter]

    assert data["volume_count"] == len(volumes)
    assert data["paper_count"] == len(papers)
    assert data["author_count"] == len(
        {ns.resolve() for paper in papers for ns in paper.authors}
    )
    assert data["years"] == sorted({volume.year for volume in volumes})


def test_venue_data_lists_associated_sigs(anthology):
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)
    siglex = anthology.sigs["siglex"]
    sigsem = anthology.sigs["sigsem"]

    gems = venue_to_dict("gems", anthology.venues["gems"], explicitly_colocated_ids)
    assert gems["sigs"] == sorted([siglex.acronym, sigsem.acronym])

    acl = venue_to_dict("acl", anthology.venues["acl"], explicitly_colocated_ids)
    assert "sigs" not in acl


def test_sig_data_lists_associated_venues(anthology, tmp_path):
    (tmp_path / "data").mkdir()
    export_sigs(anthology, tmp_path, dryrun=False)
    with open(tmp_path / "data" / "sigs.json") as f:
        sigs = json.load(f)

    siggen = anthology.sigs["siggen"]
    assert sigs[siggen.acronym]["venues"] == list(siggen.venue_ids)
    assert "venues" not in sigs[anthology.sigs["semitic"].acronym]


def test_venue_top_authors_rank_by_distinct_years(anthology):
    venue = anthology.venues["acl"]
    top = VenueStats.top_authors(anthology, venue, limit=10, min_years=2)

    assert 0 < len(top) <= 10
    assert all(n_years >= 2 and n_papers >= n_years for _, n_years, n_papers in top)
    assert [(-y, -p) for _, y, p in top] == sorted((-y, -p) for _, y, p in top)

    person_id, n_years, n_papers = top[0]
    papers = [
        paper
        for volume in venue.volumes()
        for paper in volume.papers()
        if not paper.is_frontmatter
        and not paper.is_deleted
        and any(
            anthology.people.get_by_namespec(ns).id == person_id for ns in paper.authors
        )
    ]
    assert n_papers == len(papers)
    assert n_years == len({paper.year for paper in papers})


def test_venue_top_authors_respects_min_years(anthology):
    venue = anthology.venues["acl"]
    assert VenueStats.top_authors(anthology, venue, min_years=1000) == []


def test_similar_venues_rank_by_jaccard_similarity():
    author_sets = {
        "a": {"p1", "p2", "p3", "p4"},
        "b": {"p1", "p2", "p3", "p5"},  # J(a,b) = 3/5
        "c": {"p1", "p6", "p7", "p8"},  # J(a,c) = 1/7
        "d": {"p9", "p10", "p11", "p12"},  # shares no authors
    }
    result = VenueStats.similar_venues(author_sets, limit=5, min_authors=4)

    assert result["a"] == [["b", 0.6, 3], ["c", round(1 / 7, 4), 1]]
    assert result["d"] == []
    assert [
        v
        for v, _, _ in VenueStats.similar_venues(author_sets, limit=1, min_authors=4)["a"]
    ] == ["b"]


def test_similar_venues_ignore_small_venues():
    author_sets = {
        "big1": {"p1", "p2", "p3"},
        "big2": {"p1", "p2", "p4"},
        "small": {"p1", "p2"},
    }
    result = VenueStats.similar_venues(author_sets, min_authors=3)

    assert set(result) == {"big1", "big2"}
    assert result["big1"] == [["big2", 0.5, 2]]


def test_venue_data_exports_workshop_type(anthology):
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)

    workshop = venue_to_dict(
        "textgraphs", anthology.venues["textgraphs"], explicitly_colocated_ids
    )
    other = venue_to_dict("bcs", anthology.venues["bcs"], explicitly_colocated_ids)

    assert workshop["type"] == "workshop"
    assert "type" not in other


def test_homepage_group_excludes_parent_event_updates(anthology):
    explicitly_colocated_ids = explicitly_colocated_volume_ids(anthology)
    current_date = date(2026, 7, 30)
    acl = venue_to_dict(
        "acl", anthology.venues["acl"], explicitly_colocated_ids, current_date
    )
    iwslt = venue_to_dict(
        "iwslt", anthology.venues["iwslt"], explicitly_colocated_ids, current_date
    )
    ws = venue_to_dict(
        "ws", anthology.venues["ws"], explicitly_colocated_ids, current_date
    )

    assert acl["homepage_group"] == 1
    assert iwslt["newly_ingested_years"] == ["2026"]
    assert iwslt["homepage_group"] == 3
    assert ws["homepage_group"] == 4


def test_external_paper_url_is_not_exported_as_pdf(anthology):
    data = paper_to_dict(anthology.get_paper("1998.amta-papers.1"))

    assert data["urls"] == [
        {
            "type": "External",
            "url": "https://link.springer.com/chapter/10.1007/3-540-49478-2_1",
        }
    ]
    assert "pdf" not in data
    assert "thumbnail" not in data


def test_author_entries_mark_links_by_id(anthology):
    data = paper_to_dict(anthology.get_paper("2024.emnlp-demo.34"))
    authors = {author["full"]: author for author in data["author"]}

    assert authors["Matt Post"]["namespec_has_id"] is True


def test_local_paper_url_is_exported_as_pdf(anthology):
    data = paper_to_dict(anthology.get_paper("2025.acl-long.1"))

    assert data["pdf"] == f"{config.url_prefix}/2025.acl-long.1.pdf"
    assert data["thumbnail"] == f"{config.url_prefix}/thumb/2025.acl-long.1.jpg"
    assert "external" not in data


@pytest.mark.parametrize(
    ("videos", "expected_names"),
    (
        (
            (
                VideoReference("2025.acl-long.1.webm"),
                VideoReference("2025.acl-long.1.1.mp4"),
                VideoReference("2025.acl-long.1.2.mp4", permission=False),
            ),
            ("2025.acl-long.1.webm", "2025.acl-long.1.1.mp4"),
        ),
        ((VideoReference("2025.acl-long.1.mp4", permission=False),), ()),
        ((), ()),
    ),
)
def test_paper_video_urls_preserve_formats_order_and_permissions(
    anthology, monkeypatch, videos, expected_names
):
    paper = anthology.get_paper("2025.acl-long.1")
    assert paper is not None
    monkeypatch.setattr(paper, "videos", videos)

    data = paper_to_dict(paper)

    if expected_names:
        assert data["video"] == [f"{config.url_prefix}/{name}" for name in expected_names]
    else:
        assert "video" not in data


@pytest.mark.parametrize(
    "volume_ids", [["2022.acl-long"], ["2022.acl-long", "2022.acl-short"]]
)
def test_author_stats_excludes_frontmatter(anthology, volume_ids):
    volumes = [anthology.get_volume(volume_id) for volume_id in volume_ids]
    stats = author_stats(volumes)
    papers = [
        paper
        for volume in volumes
        for paper in volume.papers()
        if not paper.is_frontmatter
    ]
    authors = {ns.resolve().id for paper in papers for ns in paper.authors}

    assert stats["paper_count"] == len(papers)
    assert stats["doi_paper_count"] == sum(1 for paper in papers if paper.doi)
    assert stats["author_count"] == len(authors)
    assert 0 < stats["orcid_author_count"] <= stats["author_count"]
