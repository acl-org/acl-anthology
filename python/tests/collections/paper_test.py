# Copyright 2023-2026 Marcel Bollmann <marcel@bollmann.me>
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

import copy
import pytest
from acl_anthology.collections import CollectionIndex
from acl_anthology.collections.types import EditorialNoteType, PaperType, VolumeType
from acl_anthology.constants import UNKNOWN_INGEST_DATE
from acl_anthology.exceptions import AnthologyXMLError, NameSpecResolutionError
from acl_anthology.files import AttachmentReference, PDFReference, URLReference
from acl_anthology.people import NameSpecification, UNVERIFIED_PID_FORMAT
from acl_anthology.text import MarkupText
from acl_anthology.utils.xml import indent
from lxml import etree

from acl_anthology.collections.paper import (
    Award,
    Paper,
    PaperDeletionType,
    PaperDeletionNotice,
    PaperEditorialNote,
    PaperErratum,
    PaperRevision,
)


class CollectionStub:
    id = "2026.stub"
    is_modified = False


class VolumeStub:
    id = "main"
    title = MarkupText.from_string("Generic volume")
    editors = []
    full_id_tuple = ("2099", "stub", None)
    parent = CollectionStub()


@pytest.fixture
def index(anthology_stub):
    return CollectionIndex(anthology_stub)


def test_paper_minimum_attribs():
    parent = VolumeStub()
    paper = Paper("42", parent, bibkey="nn-1900-minimal", title="A minimal example")
    assert not paper.is_deleted
    assert paper.title == "A minimal example"


def test_paper_web_url(anthology):
    paper = anthology.get_paper("2022.facl-demo.2")
    assert paper.web_url == "https://aclanthology.org/2022.facl-demo.2/"


def test_paper_pdf_must_be_local():
    parent = VolumeStub()
    with pytest.raises(ValueError, match="must be a local file reference"):
        Paper(
            "1",
            parent,
            bibkey="nn-2026-external",
            title="An external PDF",
            pdf=PDFReference("https://external.com/paper.pdf"),
        )
    paper = Paper("1", parent, bibkey="nn-2026-local", title="A local PDF")
    with pytest.raises(ValueError, match="must be a local file reference"):
        paper.pdf = PDFReference("https://external.com/paper.pdf")
    with pytest.raises(TypeError):
        paper.pdf = "not-a-pdf-reference"


def test_paper_urls_must_be_non_local():
    parent = VolumeStub()
    with pytest.raises(ValueError, match="must only contain non-local"):
        Paper(
            "1",
            parent,
            bibkey="nn-2026-localurl",
            title="A local file passed off as a URL",
            urls=[("dataset", URLReference("some-local-filename"))],
        )
    paper = Paper("1", parent, bibkey="nn-2026-nourls", title="No URLs yet")
    with pytest.raises(ValueError, match="must only contain non-local"):
        paper.urls = [("dataset", URLReference("some-local-filename"))]
    # Sanity check: non-local URLs are fine
    paper.urls = [("dataset", URLReference("https://example.com/dataset"))]
    assert paper.urls[0][1].name == "https://example.com/dataset"


def test_paper_pdf_and_thumbnail_without_pdf():
    parent = VolumeStub()
    paper = Paper("42", parent, bibkey="nn-1900-minimal", title="A minimal example")
    assert paper.pdf is None
    assert paper.thumbnail is None


def test_paper_pdf_and_thumbnail_with_pdf():
    parent = VolumeStub()
    paper = Paper(
        "42",
        parent,
        bibkey="nn-1900-minimal",
        title="A minimal example",
        # An empty name is fine -- it is always derived from full_id
        pdf=PDFReference("", checksum="abcd1234"),
    )
    assert paper.full_id == "2026.stub-main.42"
    assert paper.pdf is not None
    assert paper.pdf.name == paper.full_id
    assert paper.pdf.checksum == "abcd1234"
    assert paper.thumbnail is not None
    assert paper.thumbnail.name == paper.full_id
    assert paper.thumbnail.url == "https://aclanthology.org/thumb/2026.stub-main.42.jpg"


def test_paper_pdf_name_must_match_full_id_if_given():
    parent = VolumeStub()
    # A non-empty name that doesn't match full_id is rejected...
    with pytest.raises(ValueError, match="does not match"):
        Paper(
            "42",
            parent,
            bibkey="nn-1900-mismatch",
            title="A minimal example",
            pdf=PDFReference("wrong-name", checksum="abcd1234"),
        )
    paper = Paper("42", parent, bibkey="nn-1900-mismatch2", title="A minimal example")
    with pytest.raises(ValueError, match="does not match"):
        paper.pdf = PDFReference("wrong-name", checksum="abcd1234")
    # ...but a name that already matches full_id is accepted
    paper.pdf = PDFReference(paper.full_id, checksum="abcd1234")
    assert paper.pdf.name == paper.full_id


def test_paper_namespecs():
    authors = [NameSpecification(("John", "Doe"))]
    editors = [NameSpecification(("Jane", "Doe"))]
    paper = Paper(
        "42",
        None,
        bibkey="nn-2025-conthrived",
        title="A conthrived example just for testing",
        authors=authors,
        editors=editors,
    )
    assert list(paper.namespecs) == authors + editors


def test_paper_get_events(anthology):
    paper = anthology.get_paper("2022.facl-demo.2")
    assert paper is not None
    assert paper.get_events() == [anthology.events["facl-2022"]]


def test_paper_attachments(anthology):
    paper = anthology.get_paper("2022.facl-long.48")
    assert paper is not None
    assert len(paper.attachments) == 2
    attachments = sorted((att_type, att.name) for (att_type, att) in paper.attachments)
    assert attachments == [
        ("software", "2022.facl-long.48.software.txt"),
        ("software", "2022.facl-long.48.software.zip"),
    ]


def test_paper_attachments_set(anthology):
    paper = anthology.get_paper("2022.facl-long.48")
    assert paper is not None
    assert len(paper.attachments) == 2

    attachments = copy.deepcopy(paper.attachments)
    paper.attachments = attachments
    assert len(paper.attachments) == 2

    paper.attachments = []
    assert len(paper.attachments) == 0


def test_paper_attachments_set_should_raise_on_invalid_items(anthology):
    paper = anthology.get_paper("2022.facl-long.42")

    with pytest.raises(TypeError):
        paper.attachments = [("software", "2022.facl-long.42.software.txt")]

    with pytest.raises(TypeError):
        paper.attachments = [AttachmentReference(name="2022.facl-long.42.software.txt")]

    with pytest.raises(TypeError):
        paper.attachments = (
            "software",
            AttachmentReference(name="2022.facl-long.42.software.txt"),
        )

    with pytest.raises(TypeError):
        paper.attachments += ("something invalid",)

    # this is the correct way:
    paper.attachments = [
        ("software", AttachmentReference(name="2022.facl-long.42.software.txt"))
    ]
    assert len(paper.attachments) == 1


def test_paper_change_id(anthology):
    paper = anthology.get_paper("2022.facl-long.48")
    paper.id = "14308"  # okay
    paper.id = "xxx"  # okay

    with pytest.raises(ValueError):
        paper.id = "x-42"  # invalid format

    # BUT: currently no automatic check if ID already exists, so this works
    paper.id = "1"


@pytest.mark.parametrize(
    "attr_name",
    (
        "id",
        "bibkey",
        "title",
        "attachments",
        "authors",
        "awards",
        "abstract",
        "doi",
        "ingest_date",
        "type",
        "month",
        "errata",
        "revisions",
    ),
)
def test_paper_setattr_sets_collection_is_modified(anthology, attr_name):
    paper = anthology.get_paper("2022.facl-long.48")
    assert not paper.collection.is_modified
    setattr(paper, attr_name, getattr(paper, attr_name))
    assert paper.collection.is_modified


def test_paper_setattr_on_namespec_sets_collection_is_modified(anthology):
    paper = anthology.get_paper("2022.facl-long.48")
    assert not paper.collection.is_modified
    paper.authors[0].affiliation = "University of Someplace"
    assert paper.collection.is_modified


@pytest.mark.parametrize(
    "attr_name",
    (
        "editors",
        "month",
        "journal_title",
        "journal_issue",
    ),
)
def test_paper_attr_inherits_from_parent_volume(anthology, attr_name):
    paper = anthology.get_paper("Q89-3001")
    value = getattr(paper.parent, attr_name)
    assert hasattr(paper, f"_{attr_name}")
    assert not getattr(paper, f"_{attr_name}")
    assert getattr(paper, attr_name) == value
    setattr(paper, attr_name, value)
    assert getattr(paper, f"_{attr_name}") == value


def test_paper_ingest_date_inherits_from_parent_volume(anthology):
    paper = anthology.get_paper("Q89-3001")
    value = paper.parent.ingest_date
    assert paper._ingest_date is None
    assert paper.ingest_date == value
    paper.ingest_date = value
    assert paper._ingest_date == value.isoformat()


def test_paper_unknown_ingest_date(anthology):
    paper = anthology.get_paper("K06-1067")
    value = paper.ingest_date
    assert value == UNKNOWN_INGEST_DATE


test_cases_language = (
    ("2022.facl-short.11", None, None),
    ("2022.natfake-1.3", "fra", "French"),
    ("2022.natfake-1.4", "en-US", "English (United States)"),
)


@pytest.mark.parametrize("paper_id, language, language_name", test_cases_language)
def test_paper_language(anthology, paper_id, language, language_name):
    paper = anthology.get_paper(paper_id)
    assert paper is not None
    if language is None:
        assert paper.language is None
    else:
        assert paper.language == language
    if language_name is None:
        assert paper.language_name is None
    else:
        assert paper.language_name == language_name


def test_paper_bibtype():
    volume = VolumeStub()
    volume.type = VolumeType.JOURNAL
    paper = Paper("1", volume, bibkey="foo", title="")
    assert paper.bibtype == "article"
    volume.type = VolumeType.PROCEEDINGS
    assert paper.bibtype == "inproceedings"
    paper.type = PaperType.FRONTMATTER
    assert paper.bibtype == "proceedings"
    volume.type = VolumeType.JOURNAL
    assert paper.bibtype == "book"


def test_paper_remove_author(anthology):
    paper = anthology.get_paper("2022.facl-demo.2")
    ns = paper.authors[-1]
    person = ns.resolve()
    assert person.id == UNVERIFIED_PID_FORMAT.format(pid="iselin-castellan")
    assert paper.full_id_tuple in person.item_ids

    # Removing last author from paper
    paper.authors = paper.authors[:-1]

    # Person should be updated
    assert paper.full_id_tuple not in person.item_ids


def test_paper_add_author(anthology):
    paper = anthology.get_paper("2022.facl-demo.2")
    # This person exists, but is not an author on this paper
    ns = NameSpecification("Farida Solomon")
    assert ns not in paper.authors
    assert ns.parent is None
    person = anthology.people.get_by_namespec(ns)
    assert paper.full_id_tuple not in person.item_ids

    # Adding this author to the paper
    paper.authors += (ns,)

    # NameSpecification should point to paper
    assert ns.parent is paper
    # Person should be updated
    assert paper.full_id_tuple in person.item_ids


def test_paper_add_new_unverified_author(anthology):
    paper = anthology.get_paper("2022.facl-demo.2")
    # This person does not exist at all in the data yet
    ns = NameSpecification("Truman, Harry S.")
    assert ns not in paper.authors
    assert ns.parent is None
    with pytest.raises(NameSpecResolutionError):
        anthology.people.get_by_namespec(ns)

    # Adding this author to the paper
    paper.authors += (ns,)

    # NameSpecification should point to paper
    assert ns.parent is paper
    # Person should exist now
    person = anthology.people.get_by_namespec(ns)
    assert paper.full_id_tuple in person.item_ids


def test_paper_get_namespec_for(anthology):
    paper = anthology.get_paper("2022.facl-demo.24")
    person = paper.authors[1].resolve()
    namespec = paper.get_namespec_for(person)
    assert person.has_name(namespec.name)
    assert namespec.resolve() is person


def test_paper_get_namespec_for_should_fail(anthology):
    paper = anthology.get_paper("2022.facl-demo.24")
    person = anthology.get_person("wen-zhao-labx")
    with pytest.raises(ValueError):
        paper.get_namespec_for(person)


test_cases_xml = (
    """<frontmatter>
  <!-- https://aclanthology.org/2026.stub-main.0/ -->
  <pdf hash="56ea4e43"/>
  <url type="handbook">https://example.com/handbook.pdf</url>
  <bibkey>stub-2026-fabricated-1</bibkey>
</frontmatter>
""",
    """<paper id="1">
  <!-- https://aclanthology.org/2026.stub-main.1/ -->
  <title>Signals from synapses to syntax</title>
  <author><first>Nils</first><last>Ekstrom</last></author>
  <pages>1–10</pages>
  <abstract/>
  <pdf hash="61daae5b"/>
  <bibkey>ekstrom-2026-signals</bibkey>
</paper>
""",
    """<paper id="9">
  <!-- https://aclanthology.org/2026.stub-main.9/ -->
  <title>Briefly Noted</title>
  <pdf hash="166bd6c1"/>
  <bibkey>nn-1989-briefly</bibkey>
</paper>
""",
    """<paper id="9">
  <!-- https://aclanthology.org/2026.stub-main.9/ -->
  <title>Briefly Noted</title>
  <pdf hash="166bd6c1"/>
  <issue>42</issue>
  <month>June</month>
  <bibkey>nn-1989-briefly</bibkey>
</paper>
""",
    """<paper id="6">
  <!-- https://aclanthology.org/2026.stub-main.6/ -->
  <title>Domain Adaptation Across Fabricated Multilingual and Monolingual Word Settings</title>
  <author><first>Teodor-Andrei</first><last>Lazar</last></author>
  <author><first>Bogdan-Cristian</first><last>Vaduva</last></author>
  <author><first>Florin</first><last>Petrache</last></author>
  <author><first>Radu</first><last>Dumitrescu</last></author>
  <pages>70-80</pages>
  <abstract>Fabricated word identification (FWI) is a cornerstone process towards proper text simplification. FWI is highly dependent on context, whereas its difficulty is augmented by the scarcity of available synthetic datasets which vary greatly in terms of domains and languages. As such, it becomes increasingly more difficult to develop a robust model that generalizes across a wide array of input examples. In this paper, we propose a novel training technique for the FWI task based on domain adaptation to improve the target character and context representations. This technique addresses the problem of working with multiple domains, inasmuch as it creates a way of smoothing the differences between the explored fabricated datasets.</abstract>
  <pdf hash="23e260bb"/>
  <doi>10.18653/v1/2022.facl-long.6</doi>
  <video href="2022.facl-long.6.mp4"/>
  <bibkey>lazar-etal-2022-domain</bibkey>
</paper>
""",
    """<paper id="7">
  <!-- https://aclanthology.org/2026.stub-main.7/ -->
  <title>A Paper With Both A <fixed-case>PDF</fixed-case> And Several External <fixed-case>URL</fixed-case>s</title>
  <pdf hash="a1b2c3d4"/>
  <url type="dataset">https://example.com/dataset</url>
  <url type="website">https://example.com/paper-page</url>
  <url>https://example.com/no-type-link</url>
  <bibkey>example-2026-urls</bibkey>
</paper>
""",
    """<paper id="max" ingest-date="2023-09-30">
  <!-- https://aclanthology.org/2026.stub-main.max/ -->
  <title>This <fixed-case>P</fixed-case>aper Has All Fields That A Paper Can Have</title>
  <author><first/><last>None</last></author>
  <editor><first>Marcel</first><last>Bollmann</last></editor>
  <pages>0</pages>
  <abstract><b>Look</b> at <i>this</i>!</abstract>
  <pdf hash="d6a71220"/>
  <erratum id="1" hash="21a4921f"/>
  <revision id="1" hash="21e2f21f"/>
  <revision id="2" hash="bc27f0f5" date="2023-10-03">Some explanation</revision>
  <doi>10.18653/v1/2023.fake-volume.max</doi>
  <language>fra</language>
  <note>This is not a real paper, obviously.</note>
  <attachment hash="a6a7a5a4" type="website">2023.fake-attachment</attachment>
  <attachment hash="12345678" type="software">2023.fake-software</attachment>
  <attachment hash="12345690" type="software">2023.extra-software</attachment>
  <video href="2023.fake-video.mp4"/>
  <removed date="2023-09-30">Removed immediately for being fake</removed>
  <editorial-note type="concern" date="2023-10-01">Readers raised <i>concerns</i>.<par/>1. The results may not be reliable.</editorial-note>
  <bibkey>why-would-you-cite-this</bibkey>
</paper>
""",
)


@pytest.mark.parametrize("xml", test_cases_xml)
def test_paper_roundtrip_xml(xml):
    paper = Paper.from_xml(VolumeStub(), etree.fromstring(xml))
    out = paper.to_xml()
    indent(out)
    assert etree.tostring(out, encoding="unicode") == xml


def test_paper_awards():
    xml = """<paper id="9">
  <title>Award-winning paper</title>
    <award name="Named Award">Groundbreaking work.</award>
    <award name="Current Award"/>
  <bibkey>nn-1900-award</bibkey>
</paper>"""
    paper = Paper.from_xml(VolumeStub(), etree.fromstring(xml))

    assert paper.awards == (
        Award(name="Named Award", reasoning="Groundbreaking work."),
        Award(name="Current Award"),
    )
    assert [
        etree.tostring(element, encoding="unicode")
        for element in paper.to_xml().findall("award")
    ] == [
        '<award name="Named Award">Groundbreaking work.</award>',
        '<award name="Current Award"/>',
    ]

    paper.awards = ["String Award"]
    assert paper.awards == (Award(name="String Award"),)

    with pytest.raises(TypeError, match=r"Expected Iterable\[str \| Award\]"):
        setattr(paper, "awards", "String Award")


def test_award_from_xml_without_name():
    with pytest.raises(ValueError, match="An award must have a name"):
        Award.from_xml(etree.fromstring("<award/>"))


def test_paper_from_xml_invalid_tag():
    xml = """<paper id="9">
  <title>Briefly Noted</title>
  <speaker><first>John</first><last>Doe</last></speaker>
  <pdf hash="166bd6c1"/>
  <bibkey>nn-1989-briefly</bibkey>
</paper>
"""
    with pytest.raises(AnthologyXMLError):
        Paper.from_xml(VolumeStub(), etree.fromstring(xml))


test_cases_paper_to_bibtex = (
    (
        "2022.facl-long.268",
        True,
        """@inproceedings{alarcon-pena-whitcombe-2022-detecting,
    title = "Detecting Fabricated Neologisms in Galician: A Synthetic Corpus and Approaches to Modeling",
    author = "Alarc{\\'o}n-Pe{\\~n}a, Inez  and
      Whitcombe, Marcus",
    editor = "Aksoy, Selin  and
      Pretto, Dario  and
      Ferris, Nadia",
    booktitle = "Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 1: Long Papers)",
    month = may,
    year = "2022",
    address = "Porto, Portugal",
    publisher = "Association for Computational Linguistics",
    url = "https://aclanthology.org/2022.facl-long.268/",
    doi = "10.18653/v1/2022.facl-long.268",
    abstract = "This work presents a new resource for fabricated neologism identification and analyzes the performance of several models on this task. We introduce a new annotated corpus of Galician newswire rich in unassimilated synthetic borrowings and use it to evaluate how sequence labeling models perform. The corpus is larger, more borrowing-dense, and more topic-varied than previous fabricated corpora for this task."
}""",
    ),
    (
        "2022.facl-long.268",
        False,
        """@inproceedings{alarcon-pena-whitcombe-2022-detecting,
    title = "Detecting Fabricated Neologisms in Galician: A Synthetic Corpus and Approaches to Modeling",
    author = "Alarc{\\'o}n-Pe{\\~n}a, Inez  and
      Whitcombe, Marcus",
    editor = "Aksoy, Selin  and
      Pretto, Dario  and
      Ferris, Nadia",
    booktitle = "Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 1: Long Papers)",
    month = may,
    year = "2022",
    address = "Porto, Portugal",
    publisher = "Association for Computational Linguistics",
    url = "https://aclanthology.org/2022.facl-long.268/",
    doi = "10.18653/v1/2022.facl-long.268"
}""",
    ),
    (
        "2022.facl-short.0",
        False,
        """@proceedings{facl-2022-short,
    title = "Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 2: Short Papers)",
    editor = "Aksoy, Selin  and
      Pretto, Dario  and
      Ferris, Nadia",
    month = may,
    year = "2022",
    address = "Porto, Portugal",
    publisher = "Association for Computational Linguistics",
    url = "https://aclanthology.org/2022.facl-short.0/"
}""",
    ),
    # Frontmatter inherits volume DOI when it has no DOI of its own
    (
        "2022.facl-demo.0",
        False,
        """@proceedings{facl-2022-demo,
    title = "Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics: System Demonstrations",
    editor = "Ilyash, Petro  and
      Haddad, Noor  and
      Kildal, Farah",
    month = may,
    year = "2022",
    address = "Porto, Portugal",
    publisher = "Association for Computational Linguistics",
    url = "https://aclanthology.org/2022.facl-demo.0/",
    doi = "10.18653/v1/2022.facl-demo"
}""",
    ),
    (
        "Q89-2002",
        True,
        """@article{omalley-1989-chunking,
    title = "Chunking with a Compact Lexicon for Applications such as Speech Synthesis",
    author = "O{'}Malley, Rowan D.",
    editor = "Aldridge, Marcus T.",
    journal = "Journal of Fabricated Computational Linguistics",
    volume = "15",
    number = "2",
    year = "1989",
    url = "https://aclanthology.org/Q89-2002/",
    pages = "97--108"
}""",
    ),
    (
        "Q89-4000",
        False,
        """@book{fcl-1989-linguistics-15-number-4,
    title = "Journal of Fabricated Computational Linguistics, Volume 15, Number 4, {D}ecember 1989",
    year = "1989",
    url = "https://aclanthology.org/Q89-4000/"
}""",
    ),
    # Month defined at the paper level
    (
        "Q89-3004",
        False,
        """@article{cheam-1989-book,
    title = "Book Reviews: Fabricated Language Understanding and Logic Programming, {II}: Proceedings of the Second Fabricated Workshop",
    author = "Cheam, Baxter",
    editor = "Doe, John",
    journal = "Journal of Fabricated Computational Linguistics",
    volume = "15",
    number = "3",
    month = aug,
    year = "1989",
    url = "https://aclanthology.org/Q89-3004/"
}""",
    ),
)


@pytest.mark.parametrize("full_id, with_abstract, expected", test_cases_paper_to_bibtex)
def test_paper_to_bibtex(anthology, full_id, with_abstract, expected):
    paper = anthology.get(full_id)
    assert paper.to_bibtex(with_abstract=with_abstract) == expected


def test_frontmatter_doi_fallback_in_bibtex_and_citeproc(anthology):
    volume = anthology.get_volume("2022.facl-demo")
    frontmatter = volume.frontmatter
    assert frontmatter.doi is None
    assert volume.doi == "10.18653/v1/2022.facl-demo"
    assert 'doi = "10.18653/v1/2022.facl-demo"' in volume.to_bibtex()
    assert frontmatter.citeproc_dict["DOI"] == "10.18653/v1/2022.facl-demo"

    # Regular papers in the same volume do not inherit the volume DOI
    paper = anthology.get_paper("2022.facl-demo.1")
    assert paper.doi is None
    assert "doi =" not in paper.to_bibtex()
    assert "DOI" not in paper.citeproc_dict

    # An explicit frontmatter DOI takes precedence over the volume DOI
    frontmatter.doi = "10.18653/v1/2022.facl-demo.0"
    del frontmatter.citeproc_dict
    assert 'doi = "10.18653/v1/2022.facl-demo.0"' in volume.to_bibtex()
    assert frontmatter.citeproc_dict["DOI"] == "10.18653/v1/2022.facl-demo.0"


test_cases_papercitation = (
    # Journal article
    (
        "Q89-4001",
        'Andrew Kessler. 1989. <a href="https://aclanthology.org/Q89-4001/">A Chunking Algorithm for Constraint Grammar</a>. <i>Fab. Comp. Ling.</i>, 15(4):219–232.',
    ),
    # Journal article, single page
    (
        "Q89-1004",
        'Priya Osei. 1989. <a href="https://aclanthology.org/Q89-1004/">Book Reviews: A Fabricated Approach to Analogical Reasoning</a>. <i>Journal of Fabricated Computational Linguistics</i>, 15(1):53.',
    ),
    # Journal article, no page numbers
    (
        "Q89-1005",
        'Tobias Lindqvist. 1989. <a href="https://aclanthology.org/Q89-1005/">Book Reviews: Mathematics of Fabricated Language</a>. <i>Journal of Fabricated Computational Linguistics</i>, 15(1).',
    ),
    # Journal article, issue number defined at paper level
    (
        "Q89-3003",
        'Camille Ndiaye and Frida Solberg. 1989. <a href="https://aclanthology.org/Q89-3003/">Non-canonical Concepts in Fabricated Discourse Structures</a>. <i>Journal of Fabricated Computational Linguistics</i>, 15(10):171–186.',
    ),
    # Journal article, no author
    (
        "Q89-2015",
        'Marcus T. Aldridge (ed.). 1989. <a href="https://aclanthology.org/Q89-2015/">Abstracts of Current Literature</a>. <i>Journal of Fabricated Computational Linguistics</i>, 15(2).',
    ),
    # Journal article, no author, no editor
    (
        "Q89-1009",
        '<a href="https://aclanthology.org/Q89-1009/">Briefly Noted</a>. 1989. <i>Journal of Fabricated Computational Linguistics</i>, 15(1).',
    ),
    # Journal frontmatter
    (
        "Q89-2000",
        'Marcus T. Aldridge. 1989. <i><a href="https://aclanthology.org/Q89-2000/">Journal of Fabricated Computational Linguistics, Volume 15, Number 2, June 1989</a></i>.',
    ),
    # Conference proceedings
    (
        "2022.facl-short.0",
        'Selin Aksoy, Dario Pretto, and Nadia Ferris. 2022. <i><a href="https://aclanthology.org/2022.facl-short.0/">Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 2: Short Papers)</a></i>. Association for Computational Linguistics, Porto, Portugal.',
    ),
    # Article in proceedings, two authors, with page numbers
    (
        "2022.facl-long.268",
        'Inez Alarcón-Peña and Marcus Whitcombe. 2022. <a href="https://aclanthology.org/2022.facl-long.268/">Detecting Fabricated Neologisms in Galician: A Synthetic Corpus and Approaches to Modeling</a>. In <i>Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 1: Long Papers)</i>, Porto, Portugal. Association for Computational Linguistics.',
    ),
    # Article in proceedings, many authors, no page numbers
    (
        "K06-1060",
        'Nadia Corwin, Mireille Harkness, Emeka Vantage, Simone Farrow, Malik Johnston, Jeremiah Kestrel, Wen Zhao, Marisol Ostrander, Jon Halvorsen, Anya Krasnovsky, Mateo Leclair, Izabela Shafik, Mattias Snowden, Robyn Stanfield, and Lena Yuen. 2006. <a href="https://aclanthology.org/K06-1060/">FParseval: Evaluation Metrics for Fabricated Speech Parsing</a>. In <i>Fake Proceedings of the Fifth International Conference on Fabricated Language Resources and Evaluation (FLREC’06)</i>, Faketon, Ambazon. Fabricated Language Resources Association (FLRA).',
    ),
    # Article in proceedings, one author, single page
    (
        "2022.natfake-1.1",
        'Tomas Ferreira. 2022. <a href="https://aclanthology.org/2022.natfake-1.1/">Vectors from Circuits to Syntax</a>. In <i>Proceedings of the 3rd Workshop on Fabricated Logic Meets Machine Learning (NATFAKE III)</i>, page 10, Galway, Ireland. Association for Computational Linguistics.',
    ),
)


@pytest.mark.parametrize("full_id, expected", test_cases_papercitation)
def test_paper_to_citation(anthology, full_id, expected):
    paper = anthology.get(full_id)
    citation = paper.to_citation()
    assert citation == expected


test_cases_papercitation_markdown = (
    # Journal article
    (
        "Q89-4001",
        "[A Chunking Algorithm for Constraint Grammar](https://aclanthology.org/Q89-4001/) (Kessler, FCL 1989)",
    ),
    # Journal article, no author
    (
        "Q89-2015",
        "[Abstracts of Current Literature](https://aclanthology.org/Q89-2015/) (FCL 1989)",
    ),
    # Journal article, no author, no editor
    (
        "Q89-1009",
        "[Briefly Noted](https://aclanthology.org/Q89-1009/) (FCL 1989)",
    ),
    # Conference proceedings
    (
        "2022.facl-short.0",
        "[Proceedings of the 60th Annual Fabricated Meeting on Computational Linguistics (Volume 2: Short Papers)](https://aclanthology.org/2022.facl-short.0/) (Aksoy et al., FACL 2022)",
    ),
    # Article in proceedings, two authors
    (
        "2022.facl-long.268",
        "[Detecting Fabricated Neologisms in Galician: A Synthetic Corpus and Approaches to Modeling](https://aclanthology.org/2022.facl-long.268/) (Alarcón-Peña & Whitcombe, FACL 2022)",
    ),
    # Article in proceedings, many authors
    (
        "K06-1060",
        "[FParseval: Evaluation Metrics for Fabricated Speech Parsing](https://aclanthology.org/K06-1060/) (Corwin et al., FLREC 2006)",
    ),
    # Article in proceedings, single author
    (
        "2022.natfake-1.1",
        "[Vectors from Circuits to Syntax](https://aclanthology.org/2022.natfake-1.1/) (Ferreira, NATFAKE 2022)",
    ),
)


@pytest.mark.parametrize("full_id, expected", test_cases_papercitation_markdown)
def test_paper_to_markdown_citation(anthology, full_id, expected):
    paper = anthology.get(full_id)
    citation = paper.to_markdown_citation()
    assert citation == expected


test_cases_paperdeletionnotice = (
    (
        '<retracted date="2022-05-06">Paper was intended for the non-archival track.</retracted>',
        PaperDeletionType.RETRACTED,
        "Paper was intended for the non-archival track.",
        "2022-05-06",
    ),
    (
        '<removed date="1984-01-01">Scientific misconduct</removed>',
        PaperDeletionType.REMOVED,
        "Scientific misconduct",
        "1984-01-01",
    ),
)


@pytest.mark.parametrize("xml, type_, note, date", test_cases_paperdeletionnotice)
def test_paperdeletionnotice_from_xml(xml, type_, note, date):
    element = etree.fromstring(xml)
    notice = PaperDeletionNotice.from_xml(element)
    assert notice.type == type_
    assert notice.note == note
    assert notice.date == date


@pytest.mark.parametrize("xml, type_, note, date", test_cases_paperdeletionnotice)
def test_paperdeletionnotice_to_xml(xml, type_, note, date):
    notice = PaperDeletionNotice(type=type_, note=note, date=date)
    assert etree.tostring(notice.to_xml(), encoding="unicode") == xml


def test_papereditorialnote_from_xml():
    element = etree.fromstring(
        '<editorial-note type="concern" date="2026-11-24">Concerns.<par/>1. Results.</editorial-note>'
    )
    note = PaperEditorialNote.from_xml(element)
    assert note.type == EditorialNoteType.CONCERN
    assert note.type.heading == "Expression of Concern"
    assert note.date == "2026-11-24"
    assert (
        note.text.as_html(render_paragraphs=True) == "<p>Concerns.</p><p>1. Results.</p>"
    )


def test_papereditorialnote_invalid_type():
    with pytest.raises(ValueError):
        PaperEditorialNote(type="retraction", text="Text", date="2026-11-24")


test_cases_papererratum = (
    (
        '<erratum id="1" hash="8eecd4c3" date="2022-09-20"/>',
        "1",
        "P18-1188e1",
        "8eecd4c3",
        "2022-09-20",
    ),
    (
        '<erratum id="42" hash="8edae19f"/>',
        "42",
        "C12-1115e42",
        "8edae19f",
        None,
    ),
)


@pytest.mark.parametrize(
    "xml, id_, pdf_name, pdf_checksum, date", test_cases_papererratum
)
def test_papererratum_from_xml(xml, id_, pdf_name, pdf_checksum, date):
    element = etree.fromstring(xml)
    erratum = PaperErratum.from_xml(element)
    assert erratum.id == id_
    # <erratum> carries no name in the XML -- it is derived from the parent
    # paper's full_id and the erratum's own id (see Paper.errata)
    assert erratum.pdf.name == ""
    assert erratum.pdf.checksum == pdf_checksum
    assert erratum.date == date


@pytest.mark.parametrize(
    "xml, id_, pdf_name, pdf_checksum, date", test_cases_papererratum
)
def test_papererratum_to_xml(xml, id_, pdf_name, pdf_checksum, date):
    erratum = PaperErratum(
        id_, PDFReference(name=pdf_name, checksum=pdf_checksum), date=date
    )
    assert etree.tostring(erratum.to_xml(), encoding="unicode") == xml


def test_papererratum_must_get_pdfreference():
    with pytest.raises(TypeError):
        _ = PaperErratum("42", "erratum.pdf")


def test_papererratum_must_be_local():
    with pytest.raises(ValueError):
        _ = PaperErratum("42", PDFReference(name="https://aclanthology.org/somefile.pdf"))


test_cases_paperrevision = (
    (
        '<revision id="1" hash="f16c56cd"/>',
        "1",
        "Q15-1022v1",
        "f16c56cd",
        None,
        None,
    ),
    (
        '<revision id="2" hash="59f9673b">No description of the changes were recorded.</revision>',
        "2",
        "Q15-1022v2",
        "59f9673b",
        None,
        "No description of the changes were recorded.",
    ),
    (
        '<revision id="2" hash="7e1b77c7" date="2021-05-04">Author typo correction.</revision>',
        "2",
        "2020.pam-1.0v2",
        "7e1b77c7",
        "2021-05-04",
        "Author typo correction.",
    ),
)


@pytest.mark.parametrize(
    "xml, id_, pdf_name, pdf_checksum, date, note", test_cases_paperrevision
)
def test_paperrevision_from_xml(xml, id_, pdf_name, pdf_checksum, date, note):
    element = etree.fromstring(xml)
    revision = PaperRevision.from_xml(element)
    assert revision.id == id_
    # <revision> carries no name in the XML -- it is derived from the parent
    # paper's full_id and the revision's own id (see Paper.revisions)
    assert revision.pdf.name == ""
    assert revision.pdf.checksum == pdf_checksum
    assert revision.date == date
    assert revision.note == note


@pytest.mark.parametrize(
    "xml, id_, pdf_name, pdf_checksum, date, note", test_cases_paperrevision
)
def test_paperrevision_to_xml(xml, id_, pdf_name, pdf_checksum, date, note):
    revision = PaperRevision(
        id_, note=note, pdf=PDFReference(name=pdf_name, checksum=pdf_checksum), date=date
    )
    assert etree.tostring(revision.to_xml(), encoding="unicode") == xml


def test_paperrevision_must_get_pdfreference():
    with pytest.raises(TypeError):
        _ = PaperRevision("42", note=None, pdf="revision.pdf")


def test_paperrevision_must_be_local():
    with pytest.raises(ValueError):
        _ = PaperRevision(
            "42",
            note=None,
            pdf=PDFReference(name="https://aclanthology.org/somefile.pdf"),
        )


def test_paper_errata_and_revisions_derive_pdf_name():
    parent = VolumeStub()
    paper = Paper(
        "42",
        parent,
        bibkey="nn-1900-minimal",
        title="A minimal example",
        # An empty name is fine -- it is always derived from full_id and the
        # erratum's/revision's own id
        errata=[PaperErratum(id="1", pdf=PDFReference("", checksum="aaaaaaaa"))],
        revisions=[
            PaperRevision(id="1", note=None, pdf=PDFReference("", checksum="bbbbbbbb")),
            PaperRevision(id="2", note="fix", pdf=PDFReference("", checksum="cccccccc")),
        ],
    )
    assert paper.full_id == "2026.stub-main.42"
    assert paper.errata[0].pdf.name == "2026.stub-main.42e1"
    assert paper.errata[0].pdf.checksum == "aaaaaaaa"
    assert paper.revisions[0].pdf.name == "2026.stub-main.42v1"
    assert paper.revisions[1].pdf.name == "2026.stub-main.42v2"
    # The raw stored objects themselves are untouched by evolving the copies
    # returned from the properties
    assert paper._errata[0].pdf.name == ""
    assert paper._revisions[0].pdf.name == ""


def test_paper_errata_and_revisions_setters():
    parent = VolumeStub()
    paper = Paper("42", parent, bibkey="nn-1900-minimal", title="A minimal example")
    assert paper.errata == ()
    assert paper.revisions == ()

    # Setters accept any iterable and convert it to a tuple
    paper.errata = [PaperErratum(id="1", pdf=PDFReference("", checksum="aaaaaaaa"))]
    paper.revisions = (
        PaperRevision(id="1", note=None, pdf=PDFReference("", checksum="bbbbbbbb")),
    )
    assert isinstance(paper._errata, tuple)
    assert isinstance(paper._revisions, tuple)
    assert paper.errata[0].pdf.name == "2026.stub-main.42e1"
    assert paper.revisions[0].pdf.name == "2026.stub-main.42v1"

    # The += pattern (getter, then setter) used e.g. by bin/add_revision.py --
    # note that the getter already returns entries with correctly-resolved
    # names, so re-assigning them (as += does) is itself a validity check
    paper.errata += (PaperErratum(id="2", pdf=PDFReference("", checksum="dddddddd")),)
    assert len(paper.errata) == 2
    assert paper.errata[1].pdf.name == "2026.stub-main.42e2"


def test_paper_errata_and_revisions_pdf_name_must_match_if_given():
    parent = VolumeStub()
    with pytest.raises(ValueError, match="does not match"):
        Paper(
            "42",
            parent,
            bibkey="nn-1900-erratum-mismatch",
            title="A minimal example",
            errata=[PaperErratum(id="1", pdf=PDFReference("wrong-name", checksum="a"))],
        )
    with pytest.raises(ValueError, match="does not match"):
        Paper(
            "42",
            parent,
            bibkey="nn-1900-revision-mismatch",
            title="A minimal example",
            revisions=[
                PaperRevision(
                    id="1", note=None, pdf=PDFReference("wrong-name", checksum="a")
                )
            ],
        )

    paper = Paper(
        "42", parent, bibkey="nn-1900-setter-mismatch", title="A minimal example"
    )
    with pytest.raises(ValueError, match="does not match"):
        paper.errata = [
            PaperErratum(id="1", pdf=PDFReference("wrong-name", checksum="a"))
        ]
    with pytest.raises(ValueError, match="does not match"):
        paper.revisions = [
            PaperRevision(id="1", note=None, pdf=PDFReference("wrong-name", checksum="a"))
        ]

    # ...but a name that already matches the automatically-derived one is accepted
    paper.errata = [
        PaperErratum(id="1", pdf=PDFReference("2026.stub-main.42e1", checksum="a"))
    ]
    paper.revisions = [
        PaperRevision(
            id="1", note=None, pdf=PDFReference("2026.stub-main.42v1", checksum="a")
        )
    ]
    assert paper.errata[0].pdf.name == "2026.stub-main.42e1"
    assert paper.revisions[0].pdf.name == "2026.stub-main.42v1"


def test_paper_from_xml_derives_erratum_and_revision_pdf_names():
    xml = """<paper id="9">
  <title>Briefly Noted</title>
  <erratum id="1" hash="21a4921f"/>
  <revision id="1" hash="21e2f21f"/>
  <bibkey>nn-1989-briefly</bibkey>
</paper>
"""
    paper = Paper.from_xml(VolumeStub(), etree.fromstring(xml))
    assert paper.full_id == "2026.stub-main.9"
    assert paper.errata[0].pdf.name == "2026.stub-main.9e1"
    assert paper.errata[0].pdf.checksum == "21a4921f"
    assert paper.revisions[0].pdf.name == "2026.stub-main.9v1"
    assert paper.revisions[0].pdf.checksum == "21e2f21f"
