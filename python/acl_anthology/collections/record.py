# Copyright 2026 ACL Anthology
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

from __future__ import annotations

from abc import abstractmethod
import datetime
from typing import Any, ClassVar, Iterable, Optional, TYPE_CHECKING, cast

import attrs
from attrs import converters, define, field, setters, validators as v
import langcodes
from lxml import etree
from lxml.builder import E

from .item import CollectionItem, update_person_itemids
from .types import MediaType, PaperDeletionType, PaperType, VolumeType
from .. import constants
from ..config import config
from ..files import (
    AttachmentReference,
    AudioReference,
    PDFReference,
    PDFThumbnailReference,
    VideoReference,
)
from ..people import NameSpecification
from ..text import MarkupText, to_markuptext
from ..utils.attrs import (
    attach_custom_repr,
    attach_parent,
    auto_validate_types,
    date_to_str,
    into_namespec_tuple,
    track_modifications,
)
from ..utils.citation import citeproc_render_html, render_acl_citation
from ..utils.ids import AnthologyIDTuple
from ..utils.latex import make_bibtex_entry

if TYPE_CHECKING:
    from ..anthology import Anthology
    from ..utils.latex import SerializableAsBibTeX
    from .collection import Collection
    from .event import Event
    from .volume import Volume  # noqa: F401 (used in a string base-class subscript)
    from .paper import Award, PaperEditorialNote, PaperErratum, PaperRevision


@attach_custom_repr
@define(field_transformer=auto_validate_types, frozen=True)
class DeletionNotice:
    """A retraction or removal of a citable record."""

    type: PaperDeletionType = field(converter=PaperDeletionType)
    note: Optional[str] = field()
    date: str = field(
        default=None, converter=date_to_str, validator=v.matches_re(constants.RE_ISO_DATE)
    )

    @classmethod
    def from_xml(cls, element: etree._Element) -> DeletionNotice:
        return cls(
            type=PaperDeletionType(str(element.tag)),
            note=element.text or None,
            date=str(element.get("date")),
        )

    def to_xml(self) -> etree._Element:
        return cast(
            etree._Element,
            getattr(E, self.type.value)(self.note or "", date=self.date),
        )


def update_bibkey(item: Record, _: attrs.Attribute[Any], value: str) -> str:
    return item.root.collections.bibkeys._index_record(value, item)


def validate_attachment(_: Record, __: Any, value: Any) -> None:
    if (
        not isinstance(value, tuple)
        or len(value) != 2
        or not isinstance(value[0], str)
        or not isinstance(value[1], AttachmentReference)
    ):
        raise TypeError(
            f"'attachments' needs tuples of (str, AttachmentReference) (got {value!r})"
        )


@define(
    field_transformer=auto_validate_types,
    on_setattr=[setters.convert, setters.validate, track_modifications],
)
class Record(CollectionItem["Volume"]):
    """Base class for citable items contained in a volume.

    Provides the fields, metadata defaults, and citation behavior shared by
    papers, frontmatter, and media.  Concrete record types add their own fields
    and XML serializers; this class does not make media or frontmatter
    instances of `Paper`.

    Attributes:
        bibkey: Bibliography key, e.g. for BibTeX.  Must be unique across all records in the Anthology.
        attachments: File attachments of this record, as tuples of the format `(type_of_attachment, attachment_file)`; can be empty.
    """

    bibkey: str = field(
        validator=v.matches_re(constants.RE_BIBKEY),
        on_setattr=[setters.validate, track_modifications, update_bibkey],
    )
    attachments: tuple[tuple[str, AttachmentReference], ...] = field(
        default=(),
        converter=tuple,
        validator=v.deep_iterable(
            member_validator=validate_attachment,
            iterable_validator=v.instance_of(tuple),
        ),
        kw_only=True,
    )

    @property
    @abstractmethod
    def type(self) -> PaperType | MediaType:
        """The concrete record's type discriminator."""

    @property
    def collection(self) -> Collection:
        return self.parent.parent

    @property
    def root(self) -> Anthology:
        return self.parent.parent.parent.parent

    @property
    def volume_id(self) -> str:
        return self.parent.id

    @property
    def full_id_tuple(self) -> AnthologyIDTuple:
        return (self.parent.parent.id, self.parent.id, self.id)

    def _fallback_ingest_date(self) -> datetime.date:
        return self.parent.ingest_date

    @property
    def web_url(self) -> str:
        return cast(str, config["paper_page_template"]).format(self.full_id)

    @property
    def authors(self) -> tuple[NameSpecification, ...]:
        return ()

    @property
    def editors(self) -> tuple[NameSpecification, ...]:
        return self.parent.editors

    @property
    def abstract(self) -> Optional[MarkupText]:
        return None

    @property
    def deletion(self) -> Optional[DeletionNotice]:
        return None

    @property
    def editorial_note(self) -> Optional[PaperEditorialNote]:
        return None

    @property
    def is_deleted(self) -> bool:
        return self.deletion is not None

    @property
    def pages(self) -> Optional[str]:
        return None

    @property
    def language(self) -> Optional[str]:
        return None

    @property
    def language_name(self) -> Optional[str]:
        return (
            langcodes.Language.get(self.language).display_name()
            if self.language
            else None
        )

    @property
    def note(self) -> Optional[str]:
        return None

    @property
    def videos(self) -> tuple[VideoReference, ...]:
        return ()

    @property
    def audios(self) -> tuple[AudioReference, ...]:
        return ()

    @property
    def pdf(self) -> Optional[PDFReference]:
        return None

    @property
    def thumbnail(self) -> Optional[PDFThumbnailReference]:
        return None

    @property
    def awards(self) -> tuple[Award, ...]:
        return ()

    @property
    def errata(self) -> tuple[PaperErratum, ...]:
        return ()

    @property
    def revisions(self) -> tuple[PaperRevision, ...]:
        return ()

    @property
    def address(self) -> Optional[str]:
        return self.parent.address

    @property
    def publisher(self) -> Optional[str]:
        return self.parent.publisher

    @property
    def year(self) -> str:
        return self.parent.year

    @property
    def month(self) -> Optional[str]:
        return self.parent.month

    @property
    def journal_title(self) -> Optional[str]:
        return self.parent.journal_title

    @property
    def journal_volume(self) -> Optional[str]:
        return self.parent.journal_volume

    @property
    def journal_issue(self) -> Optional[str]:
        return self.parent.journal_issue

    @property
    def venue_ids(self) -> tuple[str, ...]:
        return self.parent.venue_ids

    @property
    @abstractmethod
    def bibtype(self) -> str:
        """The BibTeX entry type for this concrete record."""

    @property
    @abstractmethod
    def csltype(self) -> str:
        """The CSL entry type for this concrete record."""

    def get_events(self) -> list[Event]:
        """Return the events associated with this record's volume."""
        return self.root.events.by_volume(self.parent.full_id_tuple)

    @property
    def citation_authors(self) -> tuple[NameSpecification, ...]:
        return self.authors

    def _citeproc_fields(self) -> dict[str, Any]:
        if self.parent.type == VolumeType.JOURNAL:
            return {
                "container-title": self.journal_title,
                "volume": self.journal_volume,
                "issue": self.journal_issue,
            }
        return {"container-title": self.parent.title.as_text()}

    @property
    def citeproc_dict(self) -> dict[str, Any]:
        """Return CSL-JSON metadata for this concrete bibliographic record."""
        data: dict[str, Any] = {
            "id": self.bibkey,
            "title": self.title.as_text(),
            "type": self.csltype,
            "author": [spec.citeproc_dict for spec in self.citation_authors],
            "editor": [spec.citeproc_dict for spec in self.editors],
            "publisher": self.publisher,
            "publisher-place": self.address,
            "issued": {"date-parts": [[self.year]]},
            "URL": self.web_url,
            "DOI": self.doi,
            "ISBN": self.parent.isbn,
            "page": self.pages,
            **self._citeproc_fields(),
        }
        return {key: value for key, value in data.items() if value is not None}

    def refresh_bibkey(self) -> str:
        """Generate and index a unique citation key for this record."""
        self.bibkey = constants.NO_BIBKEY
        return self.bibkey

    def _bibtex_container_fields(self) -> list[tuple[str, SerializableAsBibTeX]]:
        return []

    def _bibtex_note(self) -> Optional[str]:
        return self.note

    def to_bibtex(self, with_abstract: bool = False) -> str:
        """Generate a BibTeX entry, optionally including the abstract."""
        if self.bibkey == constants.NO_BIBKEY:
            raise ValueError("Cannot generate BibTeX entry without bibkey")
        fields: list[tuple[str, SerializableAsBibTeX]] = [
            ("title", self.title),
            ("author", self.authors),
            ("editor", self.editors),
            *self._bibtex_container_fields(),
            ("month", self.month),
            ("year", self.year),
            ("address", self.address),
            ("publisher", self.publisher),
            ("note", self._bibtex_note()),
            ("url", self.web_url),
            ("doi", self.doi),
            ("pages", self.pages),
            ("language", self.language),
            ("ISBN", self.parent.isbn),
        ]
        if with_abstract and self.abstract is not None:
            fields.append(("abstract", self.abstract))
        return make_bibtex_entry(self.bibtype, self.bibkey, fields)

    def to_citation(self, style: Optional[str] = None) -> str:
        """Render an ACL citation, or use the supplied CSL style file."""
        if style is None:
            return render_acl_citation(self)
        return citeproc_render_html(self.citeproc_dict, style)

    def to_markdown_citation(self) -> str:
        """Generate the brief, linked Markdown citation used in Anthology lists."""
        specs = self.citation_authors
        if not specs:
            name = ""
        elif len(specs) == 1:
            name = specs[0].last
        elif len(specs) == 2:
            name = f"{specs[0].last} & {specs[1].last}"
        else:
            name = f"{specs[0].last} et al."
        venue_year = (
            self.year
            if self.parent.venue_acronym == "WS"
            else f"{self.parent.venue_acronym} {self.year}"
        )
        suffix = f"{name}, {venue_year}" if name else venue_year
        return f"[{self.title.as_text()}]({self.web_url}) ({suffix})"


@define(
    field_transformer=auto_validate_types,
    on_setattr=[setters.convert, setters.validate, track_modifications],
)
class AuthoredRecord(Record):
    """Base class for records with their own title, contributors, and descriptive metadata.

    Shared by papers and media; frontmatter instead derives its title and
    contributors from its volume.

    Attributes:
        title: The title of the record.
        authors: Names of authors associated with this record; can be empty.
        editors: Names of editors associated with this record.  If empty, these are inherited from the parent volume.
        videos: Zero or more references to video recordings.
        audios: Zero or more references to audio recordings.
        abstract: The full abstract.
        deletion: A notice of the record's retraction or removal, if applicable.
        language: The language this record is (mainly) in.  When given, this should be a ISO 639-2 code (e.g. "eng"), though occasionally IETF is used (e.g. "pt-BR").
        month: The month of publication.  If not set on the record, this is inherited from the parent volume.
        note: A note attached to this record.  Used very sparingly.
    """

    _namespec_fields: ClassVar[tuple[str, ...]] = ("authors", "_editors")

    title: MarkupText = field(converter=to_markuptext)
    authors: tuple[NameSpecification, ...] = field(
        default=(),
        converter=into_namespec_tuple,
        on_setattr=[
            setters.convert,
            setters.validate,
            attach_parent,
            update_person_itemids,
            track_modifications,
        ],
    )
    _editors: tuple[NameSpecification, ...] = field(
        default=(),
        converter=into_namespec_tuple,
        on_setattr=[
            setters.convert,
            setters.validate,
            attach_parent,
            update_person_itemids,
            track_modifications,
        ],
    )
    videos: tuple[VideoReference, ...] = field(
        default=(), converter=tuple
    )  # auto_validate_types covers this, so no validator necessary
    audios: tuple[AudioReference, ...] = field(default=(), converter=tuple)
    abstract: Optional[MarkupText] = field(
        default=None, converter=converters.optional(to_markuptext)
    )
    deletion: Optional[DeletionNotice] = field(
        default=None, validator=v.optional(v.instance_of(DeletionNotice))
    )
    language: Optional[str] = field(default=None)
    _month: Optional[str] = field(default=None)
    note: Optional[str] = field(default=None)

    def __attrs_post_init__(self) -> None:
        for namespec in self.namespecs:
            namespec.parent = self

    @property
    def editors(self) -> tuple[NameSpecification, ...]:
        """The editors for this record. Uses the record's own editor list if set, otherwise inherited from the parent Volume."""
        return self._editors or self.parent.editors

    @editors.setter
    def editors(self, value: Iterable[NameSpecification]) -> None:
        self._editors = into_namespec_tuple(value)

    @property
    def month(self) -> Optional[str]:
        """The month of publication. Uses the record's own month if set, otherwise inherited from the parent Volume."""
        if self._month is None:
            return self.parent.month
        return self._month

    @month.setter
    def month(self, value: Optional[str]) -> None:
        self._month = value


class PDFRecord(Record):
    """Mixin providing PDF and revision access for papers and frontmatter, not media.

    This class has no instance layout of its own, so it can be combined with
    [AuthoredRecord][acl_anthology.collections.record.AuthoredRecord].  Classes
    using it must define `_pdf` and `_revisions` fields.
    """

    __slots__ = ()
    _pdf: Optional[PDFReference]
    _revisions: tuple[PaperRevision, ...]

    @property
    def pdf(self) -> Optional[PDFReference]:
        """Return the canonical PDF reference with its persistent filename."""
        return attrs.evolve(self._pdf, name=self.full_id) if self._pdf else None

    @pdf.setter
    def pdf(self, value: Optional[PDFReference]) -> None:
        self._pdf = value

    @property
    def thumbnail(self) -> Optional[PDFThumbnailReference]:
        """Return a PDF thumbnail reference when a canonical PDF exists."""
        return PDFThumbnailReference(self.full_id) if self._pdf else None

    @property
    def revisions(self) -> tuple[PaperRevision, ...]:
        """Return PDF revisions with filenames derived from this record's ID."""
        return tuple(
            attrs.evolve(
                revision,
                pdf=attrs.evolve(revision.pdf, name=f"{self.full_id}v{revision.id}"),
            )
            for revision in self._revisions
        )

    @revisions.setter
    def revisions(self, value: Iterable[PaperRevision]) -> None:
        self._revisions = tuple(value)
