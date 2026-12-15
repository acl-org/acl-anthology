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

from abc import ABC, abstractmethod
import datetime
from typing import Any, ClassVar, Generic, Optional, TypeVar, TYPE_CHECKING

import attrs
from attrs import define, field, setters, validators as v
from lxml import etree

from .. import constants
from ..files import PDFReference, URLReference, validate_url_tuple
from ..utils.attrs import (
    ConvertableIntoDate,
    auto_validate_types,
    date_to_str,
    int_to_str,
    track_modifications,
)
from ..utils.ids import AnthologyIDTuple, build_id_from_tuple, is_valid_item_id
from ..exceptions import AnthologyInvalidIDError

if TYPE_CHECKING:
    from ..anthology import Anthology
    from ..people import NameSpecification, Person
    from ..text import MarkupText
    from .collection import Collection

ParentT = TypeVar("ParentT")


def _validate_id(item: CollectionItem[Any], _: attrs.Attribute[Any], value: str) -> None:
    item._check_id(value)


@define(
    field_transformer=auto_validate_types,
    on_setattr=[setters.convert, setters.validate, track_modifications],
)
class CollectionItem(ABC, Generic[ParentT]):
    """Base class for identified, contributor-linked items stored in a collection.

    Volumes, papers, frontmatter, and media all inherit the fields defined here,
    so code receiving any `CollectionItem` can rely on them.  Fields with
    defaults are keyword-only, so subclasses can add required positional fields
    after `id` and `parent`.

    Attributes:
        id: The item's ID within its parent (e.g. "1" or "main").
        parent: The object containing this item.
        doi: The DOI for this item.
        urls: Links to external, non-locally-hosted resources associated with this item, as tuples of `(type_of_link, reference)`; can be empty.
    """

    _namespec_fields: ClassVar[tuple[str, ...]] = ()

    id: str = field(converter=int_to_str, validator=_validate_id)
    parent: ParentT = field(repr=False, eq=False)
    doi: Optional[str] = field(default=None, kw_only=True)
    urls: tuple[tuple[str, URLReference], ...] = field(
        default=(),
        converter=tuple,
        validator=v.deep_iterable(
            member_validator=validate_url_tuple,
            iterable_validator=v.instance_of(tuple),
        ),  # necessary because auto_validate_types cannot cover this
        kw_only=True,
    )
    _ingest_date: Optional[str] = field(
        default=None,
        converter=date_to_str,
        validator=v.optional(v.matches_re(constants.RE_ISO_DATE)),
        kw_only=True,
    )

    def _check_id(self, value: str) -> None:
        """Validate this item's ID; subclasses may override this."""
        if not is_valid_item_id(value):
            raise AnthologyInvalidIDError(
                value, f"not a valid {type(self).__name__.lower()} ID"
            )

    @property
    @abstractmethod
    def collection(self) -> Collection:
        """The collection containing this item."""

    @property
    @abstractmethod
    def root(self) -> Anthology:
        """The owning Anthology."""

    @property
    @abstractmethod
    def title(self) -> MarkupText:
        """The item's title."""

    @property
    @abstractmethod
    def full_id_tuple(self) -> AnthologyIDTuple:
        """The item's persistent identifier."""

    @property
    def full_id(self) -> str:
        """The item's full Anthology ID."""
        return build_id_from_tuple(self.full_id_tuple)

    @property
    def collection_id(self) -> str:
        """The ID of the collection containing this item."""
        return self.collection.id

    @property
    @abstractmethod
    def web_url(self) -> str:
        """The item's landing page."""

    def _fallback_ingest_date(self) -> datetime.date:
        return constants.UNKNOWN_INGEST_DATE

    @property
    def ingest_date(self) -> datetime.date:
        """The date this item was added to the Anthology.  If not set explicitly, it is inherited from the parent, if applicable, or [constants.UNKNOWN_INGEST_DATE][acl_anthology.constants.UNKNOWN_INGEST_DATE]."""
        if self._ingest_date is None:
            return self._fallback_ingest_date()
        return datetime.date.fromisoformat(self._ingest_date)

    @ingest_date.setter
    def ingest_date(self, value: ConvertableIntoDate) -> None:
        self._ingest_date = date_to_str(value)

    @property
    def namespecs(self) -> tuple[NameSpecification, ...]:
        """Name specifications explicitly attached to this item."""
        return tuple(
            spec for name in self._namespec_fields for spec in getattr(self, name)
        )

    @property
    def name_spec_item_ids(self) -> tuple[AnthologyIDTuple, ...]:
        """Items whose contributor links depend on this item's name specifications."""
        return (self.full_id_tuple,)

    @property
    def is_media(self) -> bool:
        return False

    @property
    def is_frontmatter(self) -> bool:
        return False

    def get_namespec_for(self, person: Person) -> NameSpecification:
        for spec in self.namespecs:
            if spec.resolve() is person:
                return spec
        raise ValueError(f"No NameSpecification on {self.full_id} resolves to {person}")

    @abstractmethod
    def to_xml(self) -> etree._Element:
        """Serialize this item using its own XML element."""


def update_person_itemids(
    item: CollectionItem[Any],
    attribute: attrs.Attribute[Any],
    value: tuple[NameSpecification, ...],
) -> tuple[NameSpecification, ...]:
    """Update contributor links when any item's author/editor fields change."""
    index = item.root.people
    if not index.is_data_loaded:
        return value
    previous = {spec.resolve() for spec in item.namespecs}
    proposed = {
        index._resolve_namespec(spec, allow_creation=True)
        for name in item._namespec_fields
        for spec in (value if name == attribute.name else getattr(item, name))
    }
    for person in previous - proposed:
        person.item_ids.difference_update(item.name_spec_item_ids)
    for person in proposed - previous:
        person.item_ids.update(item.name_spec_item_ids)
    return value


def validate_pdf(
    item: CollectionItem[Any], _: attrs.Attribute[Any], value: object
) -> None:
    if value is None:
        return
    if not isinstance(value, PDFReference):
        raise TypeError(f"'pdf' must be Optional[PDFReference] (got {value!r})")
    if not value.is_local:
        raise ValueError(f"'pdf' must be a local file reference (got {value!r})")
    if value.name and value.name != item.full_id:
        raise ValueError(
            f"PDF reference name {value.name!r} does not match this item's full_id {item.full_id!r}"
        )
