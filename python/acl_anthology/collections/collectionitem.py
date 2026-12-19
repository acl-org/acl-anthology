# Copyright 2026 Marcel Bollmann <marcel@bollmann.me>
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

"""Provides the base classes for all items in a collection that have an Anthology ID, such as volumes and papers."""

from __future__ import annotations

from abc import ABC, abstractmethod
import attrs
from attrs import define, field, setters, validators
import datetime
from typing import Any, ClassVar, Generic, Optional, TypeVar, TYPE_CHECKING

from .. import constants
from ..containers import DictMixin, repr_data_dict
from ..exceptions import AnthologyInvalidIDError
from ..files import PDFReference, URLReference, validate_url_tuple
from ..people import NameSpecification
from ..text import MarkupText, to_markuptext
from ..utils.citation import citeproc_render_html, render_acl_citation
from ..utils.attrs import (
    auto_validate_types,
    date_to_str,
    int_to_str,
    track_modifications,
    ConvertableIntoDate,
)
from ..utils.ids import build_id, is_valid_item_id, AnthologyIDTuple

if TYPE_CHECKING:
    from ..anthology import Anthology
    from ..people import Person
    from . import Collection, Volume

ParentT = TypeVar("ParentT", bound="Collection | Volume")
ChildT = TypeVar("ChildT")


def _update_person_itemids(
    item: CollectionItem[Any],
    attr: attrs.Attribute[Any],
    value: tuple[NameSpecification, ...],
) -> tuple[NameSpecification, ...]:
    """Update the `item_ids` of persons linked to or unlinked from a collection item.

    Compares the persons that all name specifications on the item resolve to before and after the change, so that a person who is still linked via another name specification on the same item (e.g. as both author and editor) keeps their link.

    Intended to be called from `on_setattr` of an [attrs.field][] that is listed in `_namespec_fields`.
    """
    person_index = item.root.people
    if not person_index.is_data_loaded:
        return value
    persons_before = {namespec.resolve() for namespec in item.namespecs}
    persons_after = {
        person_index._resolve_namespec(namespec, allow_creation=True)
        for name in item._namespec_fields
        for namespec in (value if name == attr.name else getattr(item, name))
    }
    _relink_persons(item, persons_before, persons_after)
    return value


def _update_bibkey_index(
    item: CollectionItem[Any], attr: attrs.Attribute[Any], value: str
) -> str:
    """Update the bibkey in [BibkeyIndex][acl_anthology.collections.bibkeys.BibkeyIndex].

    Intended to be called from `on_setattr` of an [attrs.field][].
    """
    bibkey_index = item.root.collections.bibkeys
    value = bibkey_index._index_item(value, item)
    return value


def _relink_persons(
    item: CollectionItem[Any], persons_before: set[Person], persons_after: set[Person]
) -> None:
    """Update the `item_ids` of persons after the name specifications on a collection item have changed.

    Arguments:
        item: The collection item whose name specifications have changed.
        persons_before: The persons that all name specifications on the item resolved to before the change.
        persons_after: The persons that all name specifications on the item resolve to after the change.
    """
    item_id = item.full_id_tuple
    for person in persons_before - persons_after:
        person.item_ids.discard(item_id)
    for person in persons_after - persons_before:
        person.item_ids.add(item_id)


@define(
    field_transformer=auto_validate_types,
    on_setattr=[setters.convert, setters.validate, track_modifications],
)
class CollectionItem(Generic[ParentT], ABC):
    """Abstract base class for all items in a collection that have an Anthology ID, such as volumes and papers.

    This class cannot be instantiated directly.  Subclasses must implement the abstract properties [collection][acl_anthology.collections.collectionitem.CollectionItem.collection], [full_id_tuple][acl_anthology.collections.collectionitem.CollectionItem.full_id_tuple], and [web_url][acl_anthology.collections.collectionitem.CollectionItem.web_url], as well as the abstract citation methods ([bibtype][acl_anthology.collections.collectionitem.CollectionItem.bibtype], [csltype][acl_anthology.collections.collectionitem.CollectionItem.csltype], [citeproc_dict][acl_anthology.collections.collectionitem.CollectionItem.citeproc_dict], [to_bibtex()][acl_anthology.collections.collectionitem.CollectionItem.to_bibtex], and [to_markdown_citation()][acl_anthology.collections.collectionitem.CollectionItem.to_markdown_citation]).  Subclasses with name specifications (e.g. authors or editors) should list the attributes holding them in `_namespec_fields`.

    Attributes: Required Attributes:
        id: The ID of this item, local to its parent (e.g. "main" for a volume, or "42" for a paper).
        parent: The object this item belongs to.
        bibkey: Bibliography key, e.g. for BibTeX.  Must be unique across all items in the Anthology.  (Keyword-only argument.)
        title: The title of this item.  (Keyword-only argument.)

    Attributes: Tuple Attributes:
        urls: Links to external, non-locally-hosted resources associated with this item (e.g. supplementary materials), as tuples of `(type_of_link, reference)`; can be empty.

    Attributes: Optional Attributes:
        doi: The DOI for this item.
        pdf: A reference to this item's PDF.
    """

    _namespec_fields: ClassVar[tuple[str, ...]] = ()
    """Names of the attributes holding name specifications that are attached to this item; used to implement [`namespecs`][acl_anthology.collections.collectionitem.CollectionItem.namespecs].  Each of these attributes should use `_update_person_itemids` in its `on_setattr` hooks."""

    id: str = field(converter=int_to_str)  # validator defined below
    parent: ParentT = field(repr=False, eq=False)

    # All fields below are keyword-only, so that subclasses can still define
    # positional fields without default values
    bibkey: str = field(
        validator=validators.matches_re(constants.RE_BIBKEY),
        on_setattr=[setters.validate, track_modifications, _update_bibkey_index],
        kw_only=True,
    )
    title: MarkupText = field(converter=to_markuptext, kw_only=True)
    urls: tuple[tuple[str, URLReference], ...] = field(
        default=(),
        converter=tuple,
        validator=validators.deep_iterable(
            member_validator=validate_url_tuple,
            iterable_validator=validators.instance_of(tuple),
        ),  # necessary because auto_validate_types cannot cover this
        kw_only=True,
    )
    doi: Optional[str] = field(default=None, kw_only=True)
    _ingest_date: Optional[str] = field(
        default=None,
        converter=date_to_str,
        validator=validators.optional(validators.matches_re(constants.RE_ISO_DATE)),
        kw_only=True,
    )
    _pdf: Optional[PDFReference] = field(default=None, kw_only=True)

    @id.validator
    def _check_id(self, _: Any, value: str) -> None:
        if not is_valid_item_id(value):
            raise AnthologyInvalidIDError(value, f"Not a valid {type(self).__name__} ID")

    @_pdf.validator
    def _check_pdf(self, _: Any, value: Any) -> None:
        # Adding this validator disables auto_validate_types for this field, so
        # we need to check the type explicitly here, too.
        if value is None:
            return
        if not isinstance(value, PDFReference):
            raise TypeError(
                f"'pdf' must be Optional[{PDFReference!r}] (got '{value!r}' that is a {type(value)!r})"
            )
        # <pdf> must be a local file reference according to the schema
        if not value.is_local:
            raise ValueError(
                f"'pdf' of a {type(self).__name__} must be a local file reference (got '{value}')"
            )
        # If a name is given, it must match what would be derived automatically
        # (an empty name, e.g. from PDFReference.from_xml(), is always fine)
        if value.name and value.name != self.full_id:
            raise ValueError(
                f"PDF reference name {value.name!r} does not match this {type(self).__name__.lower()}'s full_id {self.full_id!r}"
            )

    @property
    @abstractmethod
    def collection(self) -> Collection:
        """The collection this item belongs to."""

    @property
    def collection_id(self) -> str:
        """The collection ID this item belongs to."""
        return self.collection.id

    @property
    def full_id(self) -> str:
        """The full anthology ID of this item (e.g. "2022.emnlp-main" or "2022.emnlp-main.1")."""
        return build_id(*self.full_id_tuple)

    @property
    @abstractmethod
    def full_id_tuple(self) -> AnthologyIDTuple:
        """The full anthology ID of this item, as a tuple (e.g. `("2022.emnlp", "main", None)` or `("2022.emnlp", "main", "1")`)."""

    @property
    def root(self) -> Anthology:
        """The Anthology instance to which this object belongs."""
        return self.collection.root

    @property
    @abstractmethod
    def web_url(self) -> str:
        """The URL of this item's landing page on the ACL Anthology website."""

    @property
    def namespecs(self) -> tuple[NameSpecification, ...]:
        """All name specifications explicitly attached to this item (e.g., authors and/or editors)."""
        return tuple(
            namespec for name in self._namespec_fields for namespec in getattr(self, name)
        )

    @property
    @abstractmethod
    def bibtype(self) -> str:
        """The BibTeX entry type for this item."""

    @property
    @abstractmethod
    def csltype(self) -> str:
        """The [CSL type](https://docs.citationstyles.org/en/stable/specification.html#appendix-iii-types) for this item."""

    @property
    @abstractmethod
    def citeproc_dict(self) -> dict[str, Any]:
        """The citation object corresponding to this item for use with CiteProcJSON."""

    @abstractmethod
    def to_bibtex(self, with_abstract: bool = False) -> str:
        """Generate a BibTeX entry for this item.

        Arguments:
            with_abstract: If True, includes the abstract in the BibTeX entry, if this item has one.

        Returns:
            The BibTeX entry for this item as a formatted string.

        Raises:
            ValueError: If 'bibkey' is set to [`constants.NO_BIBKEY`][acl_anthology.constants.NO_BIBKEY].
        """

    @abstractmethod
    def to_markdown_citation(self) -> str:
        """Generate a brief citation (reference) in Markdown for this item.

        Returns:
            The generated citation reference as a single string with Markdown markup.
        """

    def to_citation(self, style: Optional[str] = None) -> str:
        """Generate a citation (reference) for this item.

        Arguments:
            style: A path to a CSL file.  If None (default), uses the built-in ACL citation style.

        Returns:
            The generated citation reference as a single string with HTML markup.  See [`citeproc_render_html()`][acl_anthology.utils.citation.citeproc_render_html] for the rationale behind returning a single string here.
        """
        if style is None:
            return render_acl_citation(self)
        return citeproc_render_html(self.citeproc_dict, style)

    def refresh_bibkey(self) -> str:
        """Replace this item's bibkey with a unique, automatically-generated one.

        Can be used to re-generate a bibkey after the title or author information has been modified.

        Returns:
            The new bibkey.  (May be identical to the current one.)
        """
        # Triggers the re-creation of the bibkey via on_setattr mechanism
        self.bibkey = constants.NO_BIBKEY
        return self.bibkey

    def get_namespec_for(self, person: Person) -> NameSpecification:
        """Find the NameSpecification on this item that refers to a given Person.

        Arguments:
            person: A person that is linked to this item, e.g. as an author or editor.

        Returns:
            The first NameSpecification that resolves to the given Person.

        Raises:
            ValueError: If none of the name specifications on this item resolve to the given Person.
        """
        for namespec in self.namespecs:
            if namespec.resolve() is person:
                return namespec
        raise ValueError(f"No NameSpecification on {self.full_id} resolves to {person}")

    def _register_namespecs(self) -> None:
        """Normalize the name specifications on this item and add them to the person index.

        Intended to be called when a new item is created, since `on_setattr` hooks don't run on initialization.
        """
        if not self.namespecs:
            return
        person_index = self.root.people
        for namespec in self.namespecs:
            namespec.normalize(skip_setter=True)
            person_index.ingest_namespec(namespec)
        person_index._add_to_index(self.namespecs, self.full_id_tuple)

    @property
    def ingest_date(self) -> datetime.date:
        """The date when this item was added to the Anthology.  If not set explicitly, may be inherited from the parent, or will use [constants.UNKNOWN_INGEST_DATE][acl_anthology.constants.UNKNOWN_INGEST_DATE] instead."""
        if self._ingest_date is None:
            return self._default_ingest_date()
        return datetime.date.fromisoformat(self._ingest_date)

    @ingest_date.setter
    def ingest_date(self, value: ConvertableIntoDate) -> None:
        self._ingest_date = date_to_str(value)

    def _default_ingest_date(self) -> datetime.date:
        """The ingestion date to use if none is set explicitly on this item."""
        return constants.UNKNOWN_INGEST_DATE

    @property
    def pdf(self) -> Optional[PDFReference]:
        """A reference to this item's PDF.

        `<pdf>` always refers to a local file, so the reference's `name` is derived from this item's `full_id` rather than stored -- it is not present in the XML.
        """
        if self._pdf is None:
            return None
        return attrs.evolve(self._pdf, name=self.full_id)

    @pdf.setter
    def pdf(self, value: Optional[PDFReference]) -> None:
        self._pdf = value


@define(
    field_transformer=auto_validate_types,
    on_setattr=[setters.convert, setters.validate, track_modifications],
)
class ContainerItem(CollectionItem[ParentT], DictMixin[ChildT]):
    """Abstract base class for collection items that also act as dictionary-like containers of other items, such as volumes containing papers.

    This class cannot be instantiated directly.  See [CollectionItem][acl_anthology.collections.collectionitem.CollectionItem] for the attributes of all collection items, and [DictMixin][acl_anthology.containers.DictMixin] for the dictionary-like functionality.
    """

    data: dict[str, ChildT] = field(
        init=False,
        repr=repr_data_dict,
        factory=dict,
        metadata={"repr_omits_field_name": True},
    )
    is_data_loaded: bool = field(
        init=False, repr=True, default=True, metadata={"repr_omit_if": True}
    )
