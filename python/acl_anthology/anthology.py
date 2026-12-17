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

from __future__ import annotations

import gc
import itertools as it
import pkgutil
import warnings
from git.repo import Repo
from lxml.etree import RelaxNG
from pathlib import Path
from rich.progress import track
from slugify import slugify
from typing import (
    Any,
    cast,
    overload,
    Iterable,
    Iterator,
    Optional,
    Self,
    TypeAlias,
    TYPE_CHECKING,
)
import sys

if sys.version_info >= (3, 13):
    from warnings import deprecated
else:
    from typing_extensions import deprecated

if TYPE_CHECKING:
    from _typeshed import StrPath

from .config import config, dirs, primary_console
from .exceptions import (
    SchemaMismatchWarning,
    MaintainerWarning,
    suppress_maintainer_warnings,
)
from .utils import git
from .utils.ids import AnthologyID, parse_id
from .utils.logging import get_logger
from .collections import (
    CollectionIndex,
    Collection,
    CollectionItem,
    Event,
    EventIndex,
    Frontmatter,
    Media,
    Paper,
    Record,
    Volume,
)
from .people import PersonIndex, Person, Name, NameSpecification, ConvertableIntoName
from .sigs import SIGIndex
from .venues import VenueIndex

NameSpecificationOrIter: TypeAlias = NameSpecification | Iterator[NameSpecification]
PersonOrList: TypeAlias = Person | list[Person]

log = get_logger()


class Anthology:
    """An instance of the ACL Anthology data.

    Attributes:
        datadir: The path to the data folder.
        suppress_warnings: Whether or not to suppress warnings in the [MaintainerWarning][acl_anthology.exceptions.MaintainerWarning] category.  Can also be given a list of warnings to selectively suppress.  By default, all are suppressed.
        verbose: Whether or not to show progress bars during longer operations.  If this argument is not supplied explicitly, it will default to True _if_ the standard output is a terminal.
    """

    def __init__(
        self,
        datadir: StrPath,
        suppress_warnings: Optional[
            bool | Iterable[str | type[MaintainerWarning]]
        ] = None,
        verbose: Optional[bool] = None,
    ) -> None:
        if not Path(datadir).is_dir():  # pragma: no cover
            raise FileNotFoundError(f"Not a directory: {datadir}")

        self.datadir = Path(datadir)
        if suppress_warnings is not None:
            suppress_maintainer_warnings(suppress_warnings)  # pragma: no cover
        if verbose is None:
            verbose = primary_console.is_terminal
        self.verbose = verbose
        self._check_schema_compatibility()
        self._relaxng: Optional[RelaxNG] = None
        self._is_in_default_path: bool = False
        """If set to True by Anthology.from_repo(), attempts to save will throw a warning."""

        self.collections = CollectionIndex(self)
        """The [CollectionIndex][acl_anthology.collections.CollectionIndex] for accessing collections, volumes, and papers."""

        self.events = EventIndex(self)
        """The [EventIndex][acl_anthology.collections.EventIndex] for accessing events."""

        self.people = PersonIndex(self)
        """The [PersonIndex][acl_anthology.people.PersonIndex] for accessing authors and editors."""

        self.sigs = SIGIndex(self)
        """The [SIGIndex][acl_anthology.sigs.SIGIndex] for accessing SIGs."""

        self.venues = VenueIndex(self)
        """The [VenueIndex][acl_anthology.venues.VenueIndex] for accessing venues."""

    def __repr__(self) -> str:
        return f"Anthology(datadir={repr(self.datadir)}, verbose={self.verbose})"

    def _check_schema_compatibility(self) -> None:
        """
        Checks if the XML schema in the data directory is identical to
        the one in the package directory, and emits a warning if it
        is not."""
        expected_schema = pkgutil.get_data("acl_anthology", "data/schema.rnc")
        with open(self.datadir / "xml" / "schema.rnc", "rb") as f:
            datadir_schema = f.read()
        if datadir_schema != expected_schema:
            warnings.warn(SchemaMismatchWarning())

    @classmethod
    def from_repo(
        cls,
        repo_url: str = "https://github.com/acl-org/acl-anthology.git",
        path: Optional[StrPath] = None,
        suppress_warnings: Optional[
            bool | Iterable[str | type[MaintainerWarning]]
        ] = False,
        verbose: Optional[bool] = None,
    ) -> Self:
        """Instantiates the Anthology from a Git repo.

        Arguments:
            repo_url: The URL of a Git repo with Anthology data.  If not given, defaults to the official ACL Anthology repo.
            path: The local path for the repo data.  If not given, automatically determines a path within the user's data directory.
            suppress_warnings: Whether or not to suppress warnings in the [MaintainerWarning][acl_anthology.exceptions.MaintainerWarning] category.  Can also be given a list of warnings to selectively suppress.  By default, all are suppressed.
            verbose: Whether or not to show progress bars during longer operations.  If this argument is not supplied explicitly, it will default to True _if_ the standard output is a terminal.

        Note:
            If no explicit `path` is supplied, attempts to call any save functions on the returned objects will throw a warning, since this is likely a user error.
        """
        in_default_path = False
        if path is None:  # pragma: no cover
            path = (
                dirs.user_data_path
                / "git"
                / slugify(repo_url).replace("https-github-com-", "")
            )
            in_default_path = True
        else:
            path = Path(path)
        git.clone_or_pull_from_repo(repo_url, path, verbose)
        anthology = cls(
            datadir=path / "data", suppress_warnings=suppress_warnings, verbose=verbose
        )
        anthology._is_in_default_path = in_default_path
        return anthology

    @classmethod
    def from_within_repo(
        cls,
        suppress_warnings: Optional[
            bool | Iterable[str | type[MaintainerWarning]]
        ] = False,
        verbose: Optional[bool] = None,
    ) -> Self:
        """Instantiates the Anthology from within its own Git repo, using the repo's main data folder.

        Assumes that you have cloned the acl-org/acl-anthology repo and run a script that imports this library from within the repo.

        Arguments:
            suppress_warnings: Whether or not to suppress warnings in the [MaintainerWarning][acl_anthology.exceptions.MaintainerWarning] category.  Can also be given a list of warnings to selectively suppress.  By default, all are suppressed.
            verbose: Whether or not to show progress bars during longer operations.  If this argument is not supplied explicitly, it will default to True _if_ the standard output is a terminal.

        Raises:
            git.InvalidGitRepositoryError: If this module is not within a Git repository, e.g. if it was pip-installed.
        """
        path = Path(Repo(__file__, search_parent_directories=True).working_dir)
        return cls(
            datadir=path / "data", suppress_warnings=suppress_warnings, verbose=verbose
        )

    def load_all(self) -> Self:
        """Load all Anthology data files.

        **Calling this function is not strictly necessary.** If you access Anthology data through object methods or [SlottedDict][acl_anthology.containers.SlottedDict] functionality, data will be loaded on-the-fly as required. However, if you know that your program will load all data files (particularly the XML files) eventually, for example by iterating over all volumes/papers, loading everything at once with this function can result in a considerable speed-up.

        Important:
            Exceptions raised during the index creation are sent to the logger, and only a generic exception is raised at the end.
        """
        was_gc_enabled = False
        if config["disable_gc"]:
            was_gc_enabled = gc.isenabled()
            gc.disable()
        elem = None
        raised_exceptions = []
        was_verbose = self.verbose
        try:
            indices_to_load = (
                self.collections.bibkeys,
                self.people,
                self.events,
                self.sigs,
                self.venues,
            )
            iterator: Iterable[object] = it.chain(
                self.collections.values(),
                indices_to_load,
            )
            if self.verbose:
                iterator = track(
                    iterator,
                    total=len(self.collections) + len(indices_to_load),
                    description="Loading Anthology data...",
                    console=primary_console,
                )
                self.verbose = False
            for elem in iterator:
                try:
                    elem.load()  # type: ignore
                except Exception as exc:  # pragma: no cover
                    if elem is not None:
                        exc.add_note(f"Raised in {elem!r}")
                    raised_exceptions.append(exc)
            if was_verbose:
                self.verbose = True
        finally:
            if was_gc_enabled:
                gc.enable()
        if raised_exceptions:
            raise ExceptionGroup(
                "An exception was raised during load_all().",
                raised_exceptions,
            )  # pragma: no cover
        return self

    def _warn_if_in_default_path(self) -> None:
        """Check if the data directory is the default path set by `Anthology.from_repo()` and throw a warning if that is the case, because saving data there is likely a user error."""
        if self._is_in_default_path:
            warnings.warn(
                UserWarning(
                    f"Anthology datadir is {self.datadir} -- are you sure you want to save there?"
                )
            )

    def save_all(self) -> Self:
        """Save all Anthology data files."""
        self._warn_if_in_default_path()
        for collection in self.collections.values():
            if collection.is_modified:
                collection.save()
        if self.people.is_data_loaded:
            self.people.save()
        if self.venues.is_data_loaded:
            self.venues.save()
        if self.sigs.is_data_loaded:
            self.sigs.save()
        return self

    def reset_indices(self) -> Self:
        """Reset all non-collection indices.

        Note:
            - **Calling this function should normally not be necessary, as indices (and their child objects) update automatically when making changes.**
            - Any modifications to data stored directly by the indices (i.e. stored in the JSON files, rather than inferred from the XML) need to be saved before calling this, or they will be lost.
            - This will not update any Event, Person, or Venue objects you may have already obtained, but any objects returned by an index after the reset will reflect the new data.
        """
        self.events.reset()
        self.people.reset()
        self.venues.reset()
        self.sigs.reset()
        return self

    @property
    def relaxng(self) -> RelaxNG:
        """The RelaxNG schema for the Anthology's XML data files."""
        if self._relaxng is None:
            schema = cast(bytes, pkgutil.get_data("acl_anthology", "data/schema.rnc"))
            self._relaxng = RelaxNG.from_rnc_string(schema.decode("utf-8"))
        return self._relaxng

    def volumes(self, collection_id: Optional[str] = None) -> Iterator[Volume]:
        """Returns an iterator over all volumes.

        Parameters:
            collection_id: If provided, only volumes belonging to the given collection ID will be included.
        """
        if collection_id is not None:
            if (collection := self.collections.get(collection_id)) is None:
                return
            yield from collection.volumes()
        else:
            for collection in self.collections.values():
                yield from collection.volumes()

    def records(self, full_id: Optional[AnthologyID] = None) -> Iterator[Record]:
        """Iterate over papers, frontmatter, and media, optionally restricted to an ID.

        Parameters:
            full_id: If provided, only papers matching the given ID will be included.
        """
        if full_id is not None:
            if (element := self.get(full_id)) is None:
                return
            elif isinstance(element, Record):
                yield element
            elif isinstance(element, Volume):
                yield from element.records()
            elif isinstance(element, Collection):
                yield from element.records()
        else:
            for collection in self.collections.values():
                yield from collection.records()

    def items(
        self, full_id: Optional[AnthologyID] = None
    ) -> Iterator[CollectionItem[Any]]:
        """Iterate over all identified collection items, including volumes."""
        if full_id is not None:
            item = self.get(full_id)
            if item is None:
                return
            if isinstance(item, Record):
                yield item
            elif isinstance(item, Volume):
                yield item
                yield from item.records()
            elif isinstance(item, Collection):
                for volume in item.volumes():
                    yield volume
                    yield from volume.records()
            return
        for volume in self.volumes():
            yield volume
            yield from volume.records()

    def papers(self, full_id: Optional[AnthologyID] = None) -> Iterator[Paper]:
        """Iterate over printed papers only, excluding frontmatter and media."""
        yield from (item for item in self.records(full_id) if isinstance(item, Paper))

    def media(self, full_id: Optional[AnthologyID] = None) -> Iterator[Media]:
        """Iterate over standalone media, optionally restricted to an Anthology ID."""
        yield from (item for item in self.records(full_id) if isinstance(item, Media))

    def get(self, full_id: AnthologyID) -> Optional[Collection | CollectionItem[Any]]:
        """Access collections, volumes, and papers, depending on the provided ID.

        Parameters:
            full_id: An Anthology ID that refers to a collection, volume, or paper.

        Returns:
            The object corresponding to the given ID.
        """
        collection_id, volume_id, paper_id = parse_id(full_id)
        collection = self.collections.get(collection_id)
        if collection is None or volume_id is None:
            return collection
        volume = collection.get(volume_id)
        if volume is None or paper_id is None:
            return volume
        return volume.get(paper_id)

    def get_collection(self, full_id: AnthologyID) -> Optional[Collection]:
        """Access a collection by its ID or the ID of a contained volume or paper.

        Parameters:
            full_id: An Anthology ID.

        Returns:
            The collection associated with the given ID.
        """
        collection_id, *_ = parse_id(full_id)
        return self.collections.get(collection_id)

    def get_volume(self, full_id: AnthologyID) -> Optional[Volume]:
        """Access a volume by its ID or the ID of a contained paper.

        Parameters:
            full_id: An Anthology ID that refers to a volume or paper.

        Returns:
            The volume associated with the given ID.
        """
        collection_id, volume_id, _ = parse_id(full_id)
        collection = self.collections.get(collection_id)
        if collection is None or volume_id is None:
            return None
        return collection.get(volume_id)

    def get_record(self, full_id: AnthologyID) -> Optional[Record]:
        """Look up any paper, frontmatter, or media record by its persistent ID."""
        collection_id, volume_id, item_id = parse_id(full_id)
        volume = self.get_volume((collection_id, volume_id, None))
        if volume is None or item_id is None:
            return None
        return volume.get(item_id)

    def get_paper(self, full_id: AnthologyID) -> Optional[Paper]:
        """Access a paper by its ID.

        Parameters:
            full_id: An Anthology ID that refers to a paper.

        Returns:
            The paper associated with the given ID.
        """
        item = self.get_record(full_id)
        return item if isinstance(item, Paper) else None

    def get_media(self, full_id: AnthologyID) -> Optional[Media]:
        """Look up a standalone media record; never return a paper."""
        item = self.get_record(full_id)
        return item if isinstance(item, Media) else None

    def get_frontmatter(self, full_id: AnthologyID) -> Optional[Frontmatter]:
        """Look up a volume's frontmatter by its item ID."""
        item = self.get_record(full_id)
        return item if isinstance(item, Frontmatter) else None

    def get_record_by_bibkey(self, bibkey: str) -> Optional[Record]:
        """Look up any concrete bibliographic record by its citation key."""
        return self.collections.bibkeys.get(bibkey)

    def get_paper_by_bibkey(self, bibkey: str) -> Optional[Paper]:
        """Access a paper by its citation key/bibkey.

        Parameters:
            bibkey: A bibkey belonging to an Anthology paper, e.g. 'devlin-etal-2019-bert'.

        Returns:
            The paper associated with the given bibkey.
        """
        item = self.get_record_by_bibkey(bibkey)
        return item if isinstance(item, Paper) else None

    def get_event(self, event_id: str) -> Optional[Event]:
        """Access an event by its ID.

        Parameters:
            event_id: An ID that refers to an event, e.g. "acl-2022".

        Returns:
            The event associated with the given ID.
        """
        return self.events.get(event_id)

    def get_person(self, person_id: str) -> Optional[Person]:
        """Access a person by their ID.

        See also: [`find_people()`][acl_anthology.anthology.Anthology.find_people] to find a person by name.

        Parameters:
            person_id: An ID that refers to a person.

        Returns:
            The person associated with the given ID.
        """
        return self.people.get(person_id)

    def find_people(self, name_def: ConvertableIntoName) -> list[Person]:
        """Find people by name.

        See also: [`get_person()`][acl_anthology.anthology.Anthology.get_person] to find a person by their ID.

        Parameters:
            name_def: Anything that can be resolved to a name; see below for examples.

        Returns:
            A list of [`Person`][acl_anthology.people.person.Person] objects with the given name.

        Examples:
            >>> anthology.find_people("Doe, Jane")       # all of these are identical
            >>> anthology.find_people(("Jane", "Doe"))
            >>> anthology.find_people({"first": "Jane", "last": "Doe"})
            >>> anthology.find_people(Name("Jane", "Doe"))
        """
        name = Name.from_(name_def)
        return self.people.get_by_name(name)

    @overload
    def resolve(self, name_spec: NameSpecification) -> Person:  # pragma: no cover
        ...

    @overload
    def resolve(
        self, name_spec: Iterator[NameSpecification]
    ) -> list[Person]:  # pragma: no cover
        ...

    @deprecated(
        "Anthology.resolve() is deprecated in favor of NameSpecification.resolve()"
    )
    def resolve(
        self, name_spec: NameSpecificationOrIter
    ) -> PersonOrList:  # pragma: no cover
        """Resolve a name specification (e.g. as attached to papers) to a natural person.

        Warning:
            Deprecated in favor of [`NameSpecification.resolve()`][acl_anthology.people.name.NameSpecification.resolve]; alternatively, [`PersonIndex.get_by_namespec()`][acl_anthology.people.index.PersonIndex.get_by_namespec] if you want to see what a hypothetical NameSpecification would resolve to that is not yet attached to a paper.

        Parameters:
            name_spec: A name specification, or an iterator over name specifications.

        Returns:
            A single Person object if a single name specification was given, or a list of Person objects with equal length to the input iterable otherwise.

        Examples:
            >>> paper = anthology.get("C92-1025")
            >>> anthology.resolve(paper.authors)
            [Person(id='lauri-karttunen', ...), Person(id='ronald-kaplan', ...), Person(id='annie-zaenen', ...)]
        """
        if isinstance(name_spec, NameSpecification):
            return self.people.get_by_namespec(name_spec)
        return [self.people.get_by_namespec(ns) for ns in name_spec]

    def create_collection(self, id: str) -> Collection:  # pragma: no cover
        """Create a new [Collection][acl_anthology.collections.collection.Collection] object.

        Alias for [`CollectionIndex.create()`][acl_anthology.collections.index.CollectionIndex.create].
        """
        return self.collections.create(id)
