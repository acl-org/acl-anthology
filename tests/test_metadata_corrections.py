"""Tests for volume support in the metadata correction scripts in bin/correct/."""

import importlib.util
import sys
from pathlib import Path

import pytest

from acl_anthology import Anthology


def load_script(name):
    path = Path(__file__).parents[1] / "bin" / "correct" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


bulk_process_metadata = load_script("bulk_process_metadata")
diff_metadata_issue = load_script("diff_metadata_issue")


@pytest.fixture(scope="module")
def anthology():
    return Anthology.from_within_repo(suppress_warnings=("NameSpecResolutionWarning",))


@pytest.fixture
def updater(anthology):
    # Bypass __init__, which connects to GitHub and the local git repository
    updater = object.__new__(bulk_process_metadata.AnthologyMetadataUpdater)
    updater.anthology = anthology
    return updater


def editor_entries(volume):
    return [
        {
            "first": ns.name.first or "",
            "last": ns.name.last,
            "current_id": ns.resolve().id,
        }
        for ns in volume.editors
    ]


def editor_request(volume, entries):
    def names(authors):
        return " | ".join(f"{a['first']}  {a['last']}" for a in authors)

    return {
        "anthology_id": volume.full_id,
        "authors": entries,
        "authors_old": names(editor_entries(volume)),
        "authors_new": names(entries),
    }


def test_volume_title_and_editor_requests_are_accepted(anthology, updater):
    volume = anthology.get_volume("2024.acl-long")
    entries = editor_entries(volume)
    entries[0], entries[1] = entries[1], entries[0]

    assert updater._is_sensible_request(
        {"anthology_id": "2024.acl-long", "title": "A new title"}
    )
    assert updater._is_sensible_request(editor_request(volume, entries))


@pytest.mark.parametrize(
    "request_",
    [
        {"anthology_id": "2024.acl-long", "abstract": "An abstract"},
        {"anthology_id": "2024.acl-long", "resources": ["https://github.com/x/y"]},
        {"anthology_id": "2024.acl", "title": "A collection, not a volume"},
    ],
)
def test_requests_that_do_not_fit_a_volume_are_rejected(updater, request_):
    assert not updater._is_sensible_request(request_)


def test_volume_corrections_change_title_and_editors(anthology, updater):
    volume = anthology.get_volume("2023.acl-long")
    entries = editor_entries(volume)
    entries[0], entries[1] = entries[1], entries[0]
    request_ = editor_request(volume, entries) | {"title": "A <b>new</b> title"}

    updater._apply_changes_to_paper(volume, request_)

    assert volume.title.as_xml() == "A <b>new</b> title"
    assert [ns.resolve().id for ns in volume.editors] == [
        e["current_id"] for e in entries
    ]


def test_diff_labels_volume_fields(anthology):
    volume = anthology.get_volume("2022.acl-long")
    entries = editor_entries(volume)[::-1]
    text = diff_metadata_issue.describe_changes(
        anthology,
        {"anthology_id": "2022.acl-long", "title": "X", "authors": entries},
        "markdown",
    )

    assert "**Volume title:**" in text
    assert "**Editors:**" in text
    assert "not found" not in text
