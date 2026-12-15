"""Tests for bin/get_changes_from_git_diff.py."""

import json

from bin.get_changes_from_git_diff import (
    ChangeSet,
    DiffEntry,
    collect_changes,
    diff_json_index,
    diff_xml_collection,
    format_changes,
    pages_for_hugo_path,
    parse_name_status_z,
)

BASE_URL = "https://preview.aclanthology.org/test-branch"


def _make_collection_xml(
    collection_id: str,
    volumes: list[tuple[str, list[str]]],
    event_xml: str = "",
) -> bytes:
    """Builds a minimal valid-looking collection XML document for testing."""
    vol_blocks = []
    for vol_id, paper_xmls in volumes:
        papers_str = "\n".join(f"    {p}" for p in paper_xmls)
        vol_blocks.append(
            f'  <volume id="{vol_id}" type="proceedings">\n'
            f"    <meta><booktitle>Proceedings {vol_id}</booktitle><year>2026</year><venue>acl</venue></meta>\n"
            f"{papers_str}\n"
            f"  </volume>"
        )
    parts = [f'<collection id="{collection_id}">', *vol_blocks]
    if event_xml:
        parts.append(f"  {event_xml}")
    parts.append("</collection>\n")
    return "\n".join(parts).encode("utf-8")


def test_new_collection_reports_volumes_and_events_not_papers():
    xml = _make_collection_xml(
        "2026.inlg",
        [
            (
                "main",
                [
                    '<paper id="1"><title>First</title><author id="alice"><first>Alice</first><last>A</last></author></paper>',
                    '<paper id="2"><title>Second</title></paper>',
                ],
            )
        ],
        event_xml='<event id="inlg-2026"><meta><title>INLG 2026</title></meta></event>',
    )
    res = diff_xml_collection(None, xml)
    assert res.volumes == {"2026.inlg-main"}
    assert res.events == {"inlg-2026"}
    assert res.papers == set()
    # Newly ingested papers should not emit author IDs as disambiguation changes.
    assert res.people == set()


def test_bulk_video_additions_roll_up_to_modified_volumes_only():
    old_xml = _make_collection_xml(
        "2026.findings",
        [
            (
                "acl",
                [
                    f'<paper id="{i}"><title>Paper {i}</title></paper>'
                    for i in range(1, 11)
                ],
            ),
            (
                "eacl",
                [
                    f'<paper id="{i}"><title>EACL {i}</title></paper>'
                    for i in range(1, 11)
                ],
            ),
        ],
    )
    new_xml = _make_collection_xml(
        "2026.findings",
        [
            (
                "acl",
                [
                    f'<paper id="{i}"><title>Paper {i}</title><video href="2026.findings-acl.{i}.mp4"/></paper>'
                    if i <= 6
                    else f'<paper id="{i}"><title>Paper {i}</title></paper>'
                    for i in range(1, 11)
                ],
            ),
            (
                "eacl",
                [
                    f'<paper id="{i}"><title>EACL {i}</title></paper>'
                    for i in range(1, 11)
                ],
            ),
        ],
    )
    res = diff_xml_collection(old_xml, new_xml)
    assert res.volumes == {"2026.findings-acl"}
    assert res.papers == set()
    assert res.events == set()


def test_small_volume_majority_edit_rolls_up_to_volume():
    old_xml = _make_collection_xml(
        "2026.tiny",
        [("1", [f'<paper id="{i}"><title>P{i}</title></paper>' for i in range(1, 4)])],
    )
    new_xml = _make_collection_xml(
        "2026.tiny",
        [
            (
                "1",
                [
                    '<paper id="1"><title>P1</title><video href="2026.tiny-1.1.mp4"/></paper>',
                    '<paper id="2"><title>P2</title><video href="2026.tiny-1.2.mp4"/></paper>',
                    '<paper id="3"><title>P3</title></paper>',
                ],
            )
        ],
    )
    res = diff_xml_collection(old_xml, new_xml)
    assert res.volumes == {"2026.tiny-1"}
    assert res.papers == set()


def test_few_paper_edits_report_individual_papers_and_old_style_ids():
    old_xml = _make_collection_xml(
        "W18",
        [
            ("1", [f'<paper id="{i}"><title>P{i}</title></paper>' for i in range(1, 10)]),
            ("2", [f'<paper id="{i}"><title>Q{i}</title></paper>' for i in range(1, 10)]),
        ],
    )
    new_xml = _make_collection_xml(
        "W18",
        [
            (
                "1",
                [
                    '<paper id="1"><title>P1 updated</title></paper>'
                    if i == 1
                    else f'<paper id="{i}"><title>P{i}</title></paper>'
                    for i in range(1, 10)
                ],
            ),
            ("2", [f'<paper id="{i}"><title>Q{i}</title></paper>' for i in range(1, 10)]),
        ],
    )
    res = diff_xml_collection(old_xml, new_xml)
    assert res.volumes == set()
    assert res.papers == {"W18-0101"}


def test_event_only_edit_reports_event_not_volumes():
    old_xml = _make_collection_xml(
        "2026.acl",
        [("long", ['<paper id="1"><title>P1</title></paper>'])],
        event_xml='<event id="acl-2026"><colocated><volume-id>2026.bea-1</volume-id></colocated></event>',
    )
    new_xml = _make_collection_xml(
        "2026.acl",
        [("long", ['<paper id="1"><title>P1</title></paper>'])],
        event_xml=(
            '<event id="acl-2026"><colocated>'
            "<volume-id>2026.bea-1</volume-id><volume-id>2026.bionlp-1</volume-id>"
            "</colocated></event>"
        ),
    )
    res = diff_xml_collection(old_xml, new_xml)
    assert res.events == {"acl-2026"}
    assert res.volumes == set()
    assert res.papers == set()


def test_comment_and_indentation_only_xml_diff_produces_no_changes():
    old_xml = b"""<collection id="2026.acl">
  <volume id="long" type="proceedings">
    <meta><booktitle>Proceedings</booktitle><year>2026</year><venue>acl</venue></meta>
    <paper id="1">
      <title>A Title</title>
    </paper>
  </volume>
</collection>
"""
    new_xml = b"""<collection id="2026.acl">
  <volume id="long" type="proceedings">
    <!-- https://aclanthology.org/2026.acl-long/ -->
    <meta>
      <booktitle>Proceedings</booktitle>
      <year>2026</year>
      <venue>acl</venue>
    </meta>
    <paper id="1">
      <!-- https://aclanthology.org/2026.acl-long.1/ -->
      <title>A Title</title>
    </paper>
  </volume>
</collection>
"""
    res = diff_xml_collection(old_xml, new_xml)
    assert res.volumes == set()
    assert res.papers == set()
    assert res.events == set()


def test_author_id_reassignment_in_xml_surfaces_affected_people_unless_removed():
    old_xml = _make_collection_xml(
        "2025.acl",
        [
            (
                "long",
                [
                    '<paper id="1"><title>P1</title><author id="john-smith"><first>John</first><last>Smith</last></author></paper>',
                    '<paper id="2"><title>P2</title></paper>',
                    '<paper id="3"><title>P3</title></paper>',
                    '<paper id="4"><title>P4</title></paper>',
                ],
            )
        ],
    )
    new_xml = _make_collection_xml(
        "2025.acl",
        [
            (
                "long",
                [
                    '<paper id="1"><title>P1</title><author id="john-smith-2"><first>John</first><last>Smith</last></author></paper>',
                    '<paper id="2"><title>P2</title></paper>',
                    '<paper id="3"><title>P3</title></paper>',
                    '<paper id="4"><title>P4</title></paper>',
                ],
            )
        ],
    )
    old_people = json.dumps(
        {
            "john-smith": {"names": [{"first": "John", "last": "Smith"}]},
            "unchanged": {"names": [{"first": "Jane", "last": "Doe"}]},
        }
    ).encode()
    new_people = json.dumps(
        {
            "john-smith-2": {"names": [{"first": "John", "last": "Smith"}]},
            "unchanged": {"names": [{"first": "Jane", "last": "Doe"}]},
        }
    ).encode()

    entries = [
        DiffEntry(status="M", path="data/xml/2025.acl.xml"),
        DiffEntry(status="M", path="data/json/people.json"),
    ]
    old_blobs = {
        "data/xml/2025.acl.xml": old_xml,
        "data/json/people.json": old_people,
    }
    new_blobs = {
        "data/xml/2025.acl.xml": new_xml,
        "data/json/people.json": new_people,
    }
    changes = collect_changes(entries, old_blobs.get, new_blobs.get)
    assert changes.papers == {"2025.acl-long.1"}
    # john-smith was removed from people.json, so only john-smith-2 should be linked.
    assert changes.people == {"john-smith-2"}


def test_json_index_diff_for_venues_and_sigs():
    old_data = json.dumps({"acl": {"name": "ACL"}, "removed": {"name": "Old"}}).encode()
    new_data = json.dumps({"acl": {"name": "ACL"}, "inlg": {"name": "INLG"}}).encode()
    changed, removed = diff_json_index(old_data, new_data)
    assert changed == {"inlg"}
    assert removed == {"removed"}


def test_hugo_content_layouts_and_assets_mapping():
    assert pages_for_hugo_path("hugo/content/faq/author-page.md") == [
        ("FAQ: author-page", "/faq/#author-page")
    ]
    assert pages_for_hugo_path("hugo/content/faq/_index.md") == [("FAQ", "/faq/")]
    assert pages_for_hugo_path("hugo/content/info/corrections.md") == [
        ("Info: corrections", "/info/corrections/")
    ]
    assert pages_for_hugo_path("hugo/content/posts/2026-08-07-new-landing-page.md") == [
        ("Post: 2026-08-07-new-landing-page", "/posts/2026-08-07-new-landing-page/")
    ]
    assert pages_for_hugo_path("hugo/layouts/volumes/single.html") == [
        ("Volumes", "/volumes/")
    ]
    assert pages_for_hugo_path("hugo/layouts/events/single.html") == [
        ("Events", "/events/")
    ]
    assert pages_for_hugo_path("hugo/assets/js/author-correction.js") == [
        ("Authors", "/people/")
    ]
    assert pages_for_hugo_path("hugo/assets/data/author-history.json") == [
        ("Authors", "/people/")
    ]
    assert pages_for_hugo_path("hugo/static/.htaccess") == []


def test_ignores_deleted_files_and_non_collection_xml():
    entries = [
        DiffEntry(status="D", path="data/xml/2025.deleted.xml"),
        DiffEntry(status="D", path="hugo/content/info/old-page.md"),
        DiffEntry(status="M", path="tests/data/crossref_W10-17.xml"),
        DiffEntry(status="M", path=".github/workflows/preview.yml"),
    ]
    blobs = {"tests/data/crossref_W10-17.xml": b"<doi_batch/>"}
    changes = collect_changes(entries, blobs.get, blobs.get)
    assert changes.is_empty()


def test_format_changes_ordering_counts_and_truncation():
    changes = ChangeSet(
        events={"acl-2026"},
        volumes={"2026.acl-long", "2026.acl-short"},
        papers={"2026.scil-main.18", "2026.scil-main.7", "2026.scil-main.40"},
    )
    changes.add_page("Info: corrections", "/info/corrections/")
    formatted = format_changes(changes, BASE_URL + "/", max_links=2)
    lines = formatted.splitlines()
    assert lines == [
        f"  * **Event:** [acl-2026]({BASE_URL}/events/acl-2026/)",
        f"  * **Volumes (2):** [2026.acl-long]({BASE_URL}/volumes/2026.acl-long/), [2026.acl-short]({BASE_URL}/volumes/2026.acl-short/)",
        f"  * **Papers (3):** [2026.scil-main.7]({BASE_URL}/2026.scil-main.7/), [2026.scil-main.18]({BASE_URL}/2026.scil-main.18/), (plus 1 more...)",
        f"  * **Page:** [Info: corrections]({BASE_URL}/info/corrections/)",
    ]
    assert format_changes(ChangeSet(), BASE_URL) == ""


def test_parse_name_status_z():
    raw = b"M\x00data/xml/2026.acl.xml\x00R100\x00old.md\x00new.md\x00D\x00gone.xml\x00"
    assert parse_name_status_z(raw) == [
        DiffEntry(status="M", path="data/xml/2026.acl.xml"),
        DiffEntry(status="R100", path="new.md", old_path="old.md"),
        DiffEntry(status="D", path="gone.xml"),
    ]
