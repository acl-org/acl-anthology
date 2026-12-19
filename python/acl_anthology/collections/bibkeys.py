# Copyright 2025 Marcel Bollmann <marcel@bollmann.me>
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

from attrs import define, field
import re
from rich.progress import track
from slugify import slugify
from typing import Any, Iterable, TYPE_CHECKING

from .. import constants
from ..config import primary_console
from ..containers import SlottedDict
from ..exceptions import AnthologyDuplicateIDError
from ..text import StopWords
from ..utils.attrs import attach_custom_repr
from ..utils.logging import get_logger
from .collectionitem import CollectionItem
from .paper import Paper
from .volume import Volume

if TYPE_CHECKING:
    from .collection import Collection
    from .index import CollectionIndex


log = get_logger()


BIBKEY_MAX_NAMES = 2
"""The maximum number of names to consider when generating bibkeys."""


@attach_custom_repr
@define
class BibkeyIndex(SlottedDict[CollectionItem[Any]]):
    """Index object which collects citation keys for all items in the Anthology.

    Provides dictionary-like functionality mapping bibkeys to [CollectionItem][acl_anthology.collections.collectionitem.CollectionItem] objects (e.g. papers and volumes) in the Anthology.

    Attributes:
        parent: The parent CollectionIndex instance to which this index belongs.
        is_data_loaded: A flag indicating whether the XML directory has already been indexed.
    """

    parent: CollectionIndex = field(repr=False, eq=False)
    is_data_loaded: bool = field(
        init=False, default=False, metadata={"repr_omit_if": True}
    )

    def generate_bibkey(self, item: CollectionItem[Any]) -> str:
        """Generate a unique bibkey for the given item.

        Parameters:
            item: The item (e.g. paper or volume) for which a bibkey should be generated.

        Returns:
            The generated bibkey.

        Important:
            Calling this function will _not change_ the item's bibkey nor add the bibkey to the index.  Use [`refresh_bibkey()`][acl_anthology.collections.collectionitem.CollectionItem.refresh_bibkey] to automatically generate and set a bibkey for an item.
        """
        if not self.is_data_loaded:
            self.load()

        title_words = None

        if isinstance(item, Volume):
            # Volumes use {venue}-{year}-{volume_id}; the venue acronym excludes
            # "ws", so can be empty if that is the only venue
            venue = slugify(item.venue_acronym) or "ws"
            bibkey = f"{venue}-{item.year}-{item.id}"
        elif isinstance(item, Paper) and item.is_frontmatter:
            # TEMPORARY: Frontmatter uses {volume_bibkey}-frontmatter, as its
            # previous bibkeys were moved to the volumes.  This will change once
            # frontmatter gets its own title and is cited like a paper (see #8072).
            if item.parent.bibkey == constants.NO_BIBKEY:
                raise ValueError(
                    f"Cannot generate bibkey for frontmatter {item.full_id} before its volume has a bibkey"
                )
            bibkey = f"{item.parent.bibkey}-frontmatter"
        elif isinstance(item, Paper):
            # Generate slugified author string, using '-etal' if necessary
            namespecs = item.authors if item.authors else item.editors
            if not namespecs:
                bibnames = "nn"
            elif len(namespecs) > BIBKEY_MAX_NAMES:
                bibnames = f"{slugify(namespecs[0].last)}-etal"
            else:
                bibnames = "-".join(slugify(ns.last) for ns in namespecs)

            # Generate slugified and filtered list of title words
            title_words = [
                word
                for word in slugify(item.title.as_text()).split("-")
                if not StopWords.contains(word)
            ]
            # Edge case: ensure title_words is never empty
            if not title_words:
                title_words = [
                    word for word in slugify(item.title.as_text()).split("-")
                ] + ["0"]

            # Regular papers use {authors}-{year}-{first_title_words}
            bibkey = f"{bibnames}-{item.year}-{title_words.pop(0)}"
        else:  # pragma: no cover
            raise TypeError(f"Cannot generate bibkey for {type(item).__name__}")

        # Guarantee uniqueness
        while bibkey in self.data:
            if title_words:
                # If we have unused title words, take the next one
                bibkey = f"{bibkey}-{title_words.pop(0)}"
            else:
                # Otherwise, add a number, starting from 2
                if (m := re.search(r"-([0-9]+)$", bibkey)) is not None:
                    number = int(m.group(1)) + 1
                    bibkey = m.re.sub(f"-{number}", bibkey)
                else:
                    bibkey = f"{bibkey}-2"

        return bibkey

    def _index_item(self, bibkey: str, item: CollectionItem[Any]) -> str:
        """Add an item (e.g. paper or volume) to the index.

        If the supplied bibkey is [`constants.NO_BIBKEY`][acl_anthology.constants.NO_BIBKEY], this will trigger creation of a new bibkey.

        Warning:
            This function should not be called manually. It is invoked automatically when an item's bibkey is changed.

        Returns:
            The bibkey that was indexed.

        Raises:
            AnthologyDuplicateIDError: If the bibkey is not [`constants.NO_BIBKEY`][acl_anthology.constants.NO_BIBKEY] and is already in the index pointing to another item.
        """
        if not self.is_data_loaded:
            self.load()

        if self.data.get(item.bibkey) is item:
            del self.data[item.bibkey]

        if bibkey == constants.NO_BIBKEY:
            bibkey = self.generate_bibkey(item)
            # Not covered by the attribute validator, which only sees NO_BIBKEY
            if not constants.RE_BIBKEY.fullmatch(bibkey):  # pragma: no cover
                raise ValueError(
                    f"Generated invalid bibkey '{bibkey}' for {item.full_id}"
                )
        elif bibkey in self.data:
            raise AnthologyDuplicateIDError(
                bibkey,
                f"Cannot index bibkey '{bibkey}' for {item.full_id}; already assigned to {self.data[bibkey].full_id}",
            )

        self.data[bibkey] = item
        return bibkey

    def load(self) -> None:
        """Load an index of bibkeys."""
        # This function exists so we can later add the option to read the index
        # from a cache if it doesn't need re-building.
        if self.is_data_loaded:
            return
        self.build(show_progress=self.parent.parent.verbose)
        self.is_data_loaded = True

    def reset(self) -> None:
        """Reset the index."""
        self.data = {}
        self.is_data_loaded = False

    def build(self, show_progress: bool = False) -> None:
        """Load the entire Anthology data and build an index of bibkeys.

        Raises:
            AnthologyDuplicateIDError: If a non-unique bibkey is encountered.  In case of multiple errors, only one exception is raised at the end, and all errors are sent to the logger.
        """
        self.reset()
        # Go through every single paper
        if not show_progress:
            iterator: Iterable[Collection] = self.parent.values()
        else:
            iterator = track(
                self.parent.values(),
                total=len(self.parent),
                description="Building bibkey index...",
                console=primary_console,
            )
        errors = []
        for collection in iterator:
            for volume in collection.volumes():
                items: tuple[CollectionItem[Any], ...] = (volume, *volume.papers())
                for item in items:
                    if item.bibkey == constants.NO_BIBKEY:
                        # Can only happen for volumes that were loaded without
                        # a <bibkey>; these will need one generated before saving
                        continue
                    if item.bibkey in self.data:
                        log.error(
                            f"{item.full_id} has bibkey {item.bibkey}, which is already assigned to {self.data[item.bibkey].full_id}"
                        )
                        errors.append(item.bibkey)
                    self.data[item.bibkey] = item
        if errors:
            raise AnthologyDuplicateIDError(
                errors, "There were duplicate bibkeys while building the bibkey index."
            )
        self.is_data_loaded = True
