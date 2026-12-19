# Changelog

## [Unreleased]

### Added

- Support for Python 3.15.
- `MarkupText.as_html()` now takes a `render_paragraphs` argument; if True, the text is wrapped in `<p>` tags, with `<par/>` starting a new paragraph.
- Volumes now have their own `bibkey` (serialized as `<bibkey>` in `<meta>`, required by the schema) and their own citation methods (`bibtype`, `csltype`, `citeproc_dict`, `to_citation()`, `to_markdown_citation()`), independent of their frontmatter.  `Collection.create_volume()` generates a bibkey automatically if none is given.
- `Anthology.get_by_bibkey()` looks up any item (e.g. paper or volume) by its bibkey.

### Changed

- `Volume` and `Paper` now inherit from a common abstract base class `CollectionItem`, which defines their shared attributes (`id`, `parent`, `title`, `doi`, `urls`, `pdf`, `ingest_date`) and properties (`collection_id`, `full_id`, `root`).  `Volume` additionally inherits from `ContainerItem`.
- The dictionary-like functionality of `SlottedDict` was moved into a new mixin class `DictMixin`, so it can be combined with other slotted classes.
- `namespecs` and `get_namespec_for()` are now implemented generically in `CollectionItem`, and code in `acl_anthology.people` uses `CollectionItem` instead of checking for `Paper`/`Volume` explicitly.
- `Volume.to_bibtex()` now returns the volume's own BibTeX entry, instead of its frontmatter's, and also works for volumes without frontmatter.
- `BibkeyIndex` now indexes volumes as well as papers.  `Anthology.get_paper_by_bibkey()` returns None for a volume's bibkey.
- `render_acl_citation()` now accepts any `CollectionItem` (currently implemented for papers and volumes).  The shared logic of `to_markdown_citation()` was moved to a new function `render_markdown_citation()`.
- Frontmatter is now a regular paper with its own title, serialized as `<paper type="frontmatter">`, and is cited like any other paper (with the volume editors as editors).  It is identified by its `type` instead of its ID: `Volume.frontmatter` returns the first paper of type frontmatter, and `constants.FRONTMATTER_ID` was removed.  Legacy `<frontmatter>` elements, which the schema no longer allows, can still be read; they get the volume's title.
- `PersonIndex.find_coauthors()` and `find_coauthors_counter()` with `include_volumes=False` now only count co-authored papers; previously, co-edited volumes with frontmatter were also counted.  Co-editorship of individual papers is no longer counted.
- Volume editors are now only linked to the volume, no longer also to its frontmatter.  This means that `Person.item_ids` and `Person.papers()` no longer include frontmatter for volumes a person has edited (use `Person.volumes()` instead), and `Person.namespecs()` no longer lists volume editors twice.
- `MarkupText.as_html()` now renders `<par/>` as a single space (instead of `<br/><br/>`) when `render_paragraphs` is False.
- `remove_extra_whitespace()` now replaces newlines with a space instead of deleting them, so `MarkupText` no longer glues together words separated only by a line break.
- `MarkupText.as_text()` and `MarkupText.as_html()` now collapse consecutive `<par/>` and drop it at the beginning or end of the text.
- Bugfix: `MarkupText.as_html()` no longer returns a cached result that was rendered with a different `allow_url` setting.
- Bugfix: Removing a name from a paper's authors or editors, or changing the name or ID of a name specification, no longer unlinks that paper from the person if they are still listed in the other role.
- Bugfix: Setting a name specification's name or ID to a value that cannot be resolved now reverts the change before raising the exception, instead of leaving the name specification in an unresolvable state.
- Bugfix: `Volume.create_paper()` no longer links the volume's editors to newly created papers.

## [1.3.5] — 2026-11-26

### Added

- Papers can now carry an editorial note, such as an expression of concern, via `Paper.editorial_note` (a `PaperEditorialNote`, serialized as `<editorial-note type="concern" date="...">`).
- Papers and volumes can now link to code/data via `<url type="resource">`.  Such URLs must start with `https://github.com/`, `https://zenodo.org/`, or `https://doi.org/10.5281/zenodo.` (enforced by the schema).

### Changed

- The schema now only allows these `type` values on `<url>`: `dataset`, `handbook`, `poster`, `presentation`, `resource`, `slides`, `video`, `website`.

## [1.3.4] — 2026-10-16

### Added

- SIGs can now store `venue_ids` to indicate venues that are/have been supported by the SIG.
- People with similar names can now be accessed more directly via `Person.similar()`.
- `Venue` and `SIG` can now store `description` and `related_ids`; the latter are symmetric relations exposed via `Venue.related()` and `SIG.related()`.

### Changed

- Warnings that are mostly relevant to ACL Anthology maintainers, and not end users of the library, now subclass from `MaintainerWarning` and are suppressed by default.  This means considerably fewer (if any) warning messages in ordinary usage.
- `PersonIndex.similar` now uses an internal `SimilarityGroups` structure instead of `scipy.cluster.hierarchy.DisjointSet`.  This is faster, removes `scipy` as a dependency, and allows for correct dynamic updating of this attribute when data is modified (`DisjointSet` does not support removing items).

## [1.3.3] — 2026-09-15

### Changed

- Breaking changes to how local URLs are stored:
  - Local PDFs are now represented as `<pdf hash="..." />` and no longer store their filename.  Instead, the filename is derived automatically from the parent's Anthology ID.
  - External PDFs or other links can now be represented with `<url>` tags instead of or in addition to the new `<pdf>` tag.
  - Errata and revisions no longer store their filename; they are also derived automatically from the parent's Anthology ID.
  - Setting `pdf` on a `Paper`/`Volume`, or `errata`/`revisions` on a `Paper`, now raises `ValueError` if a given `PDFReference`'s `name` is non-empty and does not match the automatically derived name.

## [1.3.2] — 2026-08-26

### Added

- XML serialization now adds comments with the full web URL of each Anthology item, where applicable.
- Added `Event.web_url` in analogy to the same property on other objects.
- LaTeX line breaks are now normalized as whitespace, while blank lines are converted to `<par/>` paragraph breaks.
- Added `Volume.add_sig()`, `Volume.remove_sig()`, `Volume.add_venue()`, `Volume.remove_venue()`.

### Changed

- Sped up `MarkupText` by avoiding unnecessary deep copies of XML elements.
- Sped up BibTeX generation significantly by speeding up Unicode-to-LaTeX encoding.

## [1.3.1] — 2026-08-09

### Changed

- `Name.is_valid()` now catches additional errors involving extra spaces between characters.
- Fix bug in `clean_unicode()` for strings ending in dotless ı.
- Paper awards are now always represented by `Award` objects, with a required name and optional reasoning.

### Removed

- Removed support for setting `year` on the Paper level; can only be set on Volume now.

## [1.3.0] — 2026-07-31

### Added

- Added support for recording OpenReview IDs for authors.
- Added support for (redundant) math-mode delimiters within `<tex-math>` tags.
- Added `Name.latex_normalize()` to parse LaTeX in names.
- Added `NameSpecification.normalize()` to call both LaTeX and case normalization (and potentially others in the future, if we have them), and use this for ingesting new namespecs.
- Added support for more text markup in XML: `<a href=...>`, `<sc>` `<tt>`, `<u>`, `<par/>`.
- Added `Name.is_valid()` to check the basic validity of first and last names.
- `Name.case_normalize()` now repairs lowercase initials (for example, `C.s.` to `C.S.`); this is applied automatically by `create_paper()` and `create_volume()`.
- Added `SIGIndex.create()`, in analogy to `VenueIndex.create()`.

### Changed

- Fixed a bug with `xml.ensure_minimal_diff()` that would sometimes break with markup-containing tags.
- **All YAML data files have been replaced with JSON data files.**  This speeds up loading these files significantly.
  - There are no longer individual data files for venues and SIGs, but instead a single `venues.json` and `sigs.json`, respectively.
  - `SIG.save()` and `Venue.save()` are deprecated as there are no individual venue or SIG data files anymore; use `.save()` on their index instead.
- SIGs now link associated volumes via `<sig>` tags in the XML, rather than in their data files, in analogy to how venues work.  This means:
  - `SIGIndex.reverse` (for reverse-indexing of Volume–SIG) is no longer necessary and has been removed.
  - `SIGIndex.by_volume()` is deprecated in favor of simply calling `Volume.sigs()`, in analogy to `Volume.venues()`.
- `Venue.parent` now points to the `VenueIndex`, not the `Anthology`.  Use `Venue.root` for that, if needed.

### Removed

- Removed `NameSpecification.case_normalize()` in favor of `.normalize()`.

## [1.2.0] — 2026-05-21

This release refactors internals of the library to improve modification tracking and dynamic updating of relevant attributes when data is modified.  The breaking changes here are mostly relevant if you are modifying data.

### Added

- Added `PersonIndex.remove_person()` to properly remove a Person from the index, and make `Person.merge_into()` call this. (fixes #8068)
- `<paper>` elements can now have `<month>` and `<year>` tags.

### Changed

- **Breaking change:** Collection items now use tuples instead of list attributes, and many objects that can be child attributes on collections (e.g. PDFReference, PaperRevision, ...) have been made immutable.
- `Person.parent` now points to the `PersonIndex`, not the `Anthology`.  Use `Person.root` for that, if needed.  (This brings `Person` objects in line with how these attributes work anywhere else in the library.)
- `__repr__` and `__rich_repr__` functions of all objects have been tweaked.
- `Person.item_ids` will now update dynamically when...
  - ...a new Person is created and/or relevant attributes of a Person change (i.e. `names`, `disable_name_matching`). (related to #7879)
  - ...a NameSpecification's `name` or `id` attributes are modified.
  - ...a Paper's or Volume's `authors` or `editors` attributes are modified.
- `Person.item_ids` and `Venue.item_ids` are now sets instead of lists.
- Bugfix: NameSpecifications now prevent having unverified IDs set on them (#7901)
- `Person.names` and other attributes/functions that work with names now accept `ConvertableIntoName` and correctly raise errors on incompatible types (#8040)
- `PersonIndex.create` now deduplicates list of names (#7858)
- `Event.colocated_ids` and `EventIndex.reverse` will now update dynamically when a Volume's `venue_ids` attribute is modified, or when a new Volume is created.
- `Venue.item_ids` will now update dynamically when a Volume's `venue_ids` attribute is modified, or when a new Volume is created.
- `Paper.get_editors()` is deprecated in favor of `Paper.editors`.
- `Paper.get_issue()` is deprecated in favor of `Paper.journal_issue`.
- `{Paper|Volume}.get_journal_title()` is deprecated in favor of `.journal_title`.
- `{Paper|Volume}.get_ingest_date()` is deprecated in favor of `.ingest_date`, which now always returns a `date` object instead of a string.
- Fix a bug in `Name` where "script" attributes were not always preserved.

### Removed

- Dropped support for Python 3.10.

## [1.1.0] — 2026-03-19

### Added

- Files (such as paper PDFs) can now be downloaded from their remote URLs via `.download()`.
- Added `.get_namespec_for(Person)` on papers and volumes, to more easily find the NameSpecification referring to a given Person.
- Added `NameSpecification.case_normalize()` to heuristically fix casing and match spelling details to known canonical names. This is mainly intended for ingestion and called automatically when using `create_paper()`/`create_volume()`.
- Added `Person.namespecs()` to iterate over all NameSpecifications referring to this Person.
- Added `Person.set_id_on_items()` to explicitly set a verified person's ID on all NameSpecifications that currently resolve to them.
- Added `PersonIndex.generate_person_id()` to facilitate generating verified person IDs that don't exist yet in the index.
- Added input conversion for ORCIDs: `person.orcid = "https://orcid.org/..."` works now.
- Added input validation for bibkeys (to follow our convention of all-lowercase keys) and last names (to disallow empty strings).

### Changed

- Switched tooling from Poetry to uv, and from Black to Ruff formatter.
- Renamed `PersonIndex.resolve_namespec` to `_resolve_namespec` to discourage external use.
- Improvements to Names and NameSpecifications:
  - `Name.slugify()` now treats typographic apostrophes (U+02BC and U+2019) the same as regular ones.
  - NameSpecifications now track if they have been modified, and will trigger their parent collection being saved on `Anthology.save_all()`.
  - NameSpecifications can now be resolved via `NameSpecification.resolve()`. Therefore, `Anthology.resolve()` has been deprecated.
- Improvements to Person:
  - `Person.make_explicit()` can now auto-generate an ID.
  - `Person.merge_with_explicit()` has been renamed `Person.merge_into()` and now supports merging two explicit persons.

## [1.0.0] — 2026-01-24

This release implements the new [name resolution and author ID logic](https://github.com/acl-org/acl-anthology/wiki/Author-Page-Plan), and is therefore fundamentally incompatible with ACL Anthology data before the switch to this new system.

### Added

- Support for Python 3.14.
- Anthology now provides `save_all()` to conveniently save all data files.  The library tracks modifications to collection objects to only write XML files that have actually changed.  (Tracking changes does not work on _every_ possible modification, though; see the documentation.)
- `Anthology.from_within_repo()` can be used to quickly instantiate the Anthology from within its own repo.
- Person:
  - Now provides `orcid`, `degree`, `disable_name_matching`, and `similar_ids` fields that correspond to the respective fields in the new `people.yaml`.
  - Changing `id`, `orcid`, `names`, or using `add_name()` or `remove_names()` will now automatically update the PersonIndex.
  - Added `change_id()` that updates a person's ID on all of their connected papers.
  - Added `make_explicit()` that makes all necessary changes to change an implicit ("/unverified") to an explicit Person.
  - Added `merge_with_explicit()` that makes all necessary changes to move an implicit ("/unverified") person's papers/volumes to an explicit Person.
- PersonIndex:
  - Now also indexes Person objects by ORCID, and provides `by_orcid` and `get_by_orcid()`.
  - Now also keeps a mapping of name slugs to (verified) person IDs, via `slugs_to_verified_ids` (mostly for internal use).
  - Added `ingest_namespec()` to implement the [matching logic on ingestion](https://github.com/acl-org/acl-anthology/wiki/Author-Page-Plan#ingestion) of new volumes.
  - Added `PersonIndex.create` to instantiate a new Person and add it to the index.
- MarkupText now provides a `from_()` class method that calls the appropriate builder method, using heuristic markup parsing if instantiated from a string.
- MarkupText now supports some common string methods, such as `__contains__`, `endswith`, `startswith`.
- Venues can now be created via `VenueIndex.create()`.

### Changed

- Several breaking changes to PersonIndex for the new author ID system:
  - Loading the index now expects a `people.yaml` file instead of `name_variants.yaml`.
  - Renamed `get_or_create_person()` to `resolve_namespec()` and refactored it to reflect the [new name resolution logic](https://github.com/acl-org/acl-anthology/wiki/Author-Page-Plan#proposed-name-resolution-logic).
  - Renamed `name_to_ids` to `by_name`, in line with the new `by_orcid` field.
  - Changed the type of exceptions that can be raised; `AmbiguousNameError` was replaced by `NameSpecResolutionError` and `PersonDefinitionError`.
  - Changed the previously experimental `save()` function to serialize the `people.yaml` file.
- Person now stores names as tuples of `(Name, NameLink)`, the latter of which indicates if the name was explicitly defined in `people.yaml` or inferred by the name resolution logic (e.g. via slug matching).  As a consequence, `Person.names` can no longer be modified in-place; use `Person.add_name()`, `Person.remove_name()`, or the setter of `Person.names`.
- Setting a canonical name for a Person changed from `.set_canonical_name()` to `Person.canonical_name = ...`
- Attributes that expect a MarkupText, such as `Volume.title` or `Paper.abstract`, can now be set to a string, in which case the string will be automatically converted to MarkupText, including markup parsing.
- EventLinkingType renamed to EventLink.
- Refactored verbosity handling and progress/log output.  This fixes a bug where empty lines would appear in stdout from Rich's progress bars, even if they were disabled with `verbose=False`.  If stdout is not a TTY, progress/log output will be written to stderr instead.  If stderr is not a TTY, progress bars will be suppressed by default.

### Removed

- Support for "Papers with Code" references has been removed, as the service has been discontinued in August 2025.

## [0.5.4] — 2025-11-27

This release only exists to provide necessary functionality for transitioning to the [new author ID system](https://github.com/acl-org/acl-anthology/wiki/Author-Page-Plan).

### Added

- NameSpecification now provides an `orcid` field.

### Changed

- Updated the XML schema to match the data folder.

## [0.5.3] — 2025-06-22

This release adds more functionality for ingesting new proceedings and modifying existing data.

### Added

- Collections now use a minimal-diff algorithm when saving back to XML, ensuring that `save()` can be called without generating unnecessary changes in the XML files.
- MarkupText can now be instantiated from strings (potentially) containing LaTeX markup.
  - This reimplements functionality used at ingestion time previously found in `bin/latex_to_unicode.py`.
- Paper objects now have a `type` attribute indicating if they are frontmatter, backmatter, or a regular paper.
  - This adds support for the `<paper type="backmatter">` attribute that was previously ignored, and slightly refactors how frontmatter is identified, making it more explicit rather than just relying on the paper ID.
- Paper now exposes `<mrf>` elements, currently only used in a single collection, as "attachments" of type "mrf".

### Changed

- Event: `colocated_ids` has changed from listing VolumeIDs to listing tuples of `(VolumeID, EventLinkingType)`, where EventLinkingType now makes clear if the association between the VolumeID and the Event was inferred or explicitly defined in the XML (in a `<colocated>` block).
- MarkupText: Typographic quotes now convert to/from LaTeX quotes more consistently.
- Names: Fixed some inconsistencies where `<first/>`, `<first></first>`, and a missing "first" tag would not be considered fully equivalent (within `Name` and `utils.xml.assert_equals`).
- Paper attachments without a type attribute in the XML now give their type as an empty string (instead of defaulting to "attachment"), in order to be able to reconstruct whether there was an explicit type attribute or not.
- Made `utils.xml.assert_equals` more robust and added some explicit tests for it.
  - Fixed a bug where `utils.xml.assert_equals` did not take into account that the relative order of some XML tags matters, e.g. `<author>` or `<editor>`, and would still consider them equal if those were reordered.
- Made `utils.xml.indent` more robust to a few edge cases.

## [0.5.2] — 2025-05-16

This release adds support for Python 3.13 and initial functionality for creating new proceedings.

### Added

- Support for Python 3.13.
- Papers are now indexed by their bibkeys and can be retrieved via `Anthology.get_paper_by_bibkey()`.
- Bibkeys can now be generated and updated, guaranteeing uniqueness.
- Collections, Volumes, Papers, and Events can now be newly created with functions on their respective parent objects.
  - Event creation currently has some unintuitive behaviour due to the existence of implicit event creation and linking; see docs.
- FileReferences can now be instantiated from files, and functions for checksum computation have been added.

## [0.5.1] — 2025-01-02

This release changes the PyPI package name from acl-anthology-py to acl-anthology.

### Added

- VenueIndex can now set `no_item_ids=True` to skip reverse-indexing volumes. This avoids parsing all XML files if all you want to access is basic venue information, but means that `Venue.item_ids` will be empty. _You probably don't want to use this unless you know that you are not going to need this information._

### Changed

- LaTeX encoding now uses [pylatexenc](https://pylatexenc.readthedocs.io/) instead of latexcodec, and wraps all macros in braces. This should address problems with BibTeX handling, see [#4280](https://github.com/acl-org/acl-anthology/issues/4280).

## [0.5.0] — 2024-12-25

This release is intended to be feature-complete with regard to generating the entire ACL Anthology website.

### Added

- Papers can now generate citation reference strings via `to_citation()`.
  - Calling `to_citation()` without any arguments will produce ACL-formatted reference entries.
  - Alternatively, `to_citation()` can be called with the path to a CSL style file, in which case it will use citeproc-py to generate an entry formatted to the specifications in that style file.
- Papers can now generate brief markdown reference strings via `to_markdown_citation()`.
- PersonIndex now has function `find_coauthors_counter()` to find not just the identities of co-authors, but also get a count how many items they have co-authored together with someone.
- SIGIndex now reverse-indexes co-located volumes, so it is now possible to get SIGs associated with volumes, e.g. via `Volume.get_sigs()`.
- VenueIndex now reverse-indexes associated volumes, so it is now possible to get volumes associated with venues, e.g. via `Venue.volumes()`.
- Papers now have attribute `thumbnail`.
- Papers now have attribute `language_name`, which uses the [langcodes](https://langcodes-hickford.readthedocs.io/en/) library to map language tags in the XML to proper language names.
- Papers now have attributes `issue` and `journal` for edge cases where these are set on the paper level. `Paper.get_issue()` and `Paper.get_journal_title()` can be used to access them without having to know where they are defined.
- Volumes now have attributes `has_abstracts`, `venue_acronym`, and `web_url`.
- Names now have function `as_full()`, returning the full name in the appropriate format based on whether it is given in Han or Latin script.
- MarkupText now has function `as_xml()` to return a string of the internal XML representation.

### Changed

- `Venue.item_ids` and `Person.item_ids` are now lists instead of sets. This is because we need to preserve the order in which items were added when loading the XML, as this is meaningful (e.g. reflects the order in which items should appear on the Anthology website).
- `Paper.attachments` is now a list of tuples, instead of a dict. This is because attachment types are not always unique (e.g., there can be two "software" attachments).
- Bugfix: Events now use the correct URL template.
- Bugfix: Events that are both implicitly _and_ explicitly created now merge their information, instead of overwriting each other.
- Bugfix: Converting a `<texmath>` expression to Unicode no longer serializes the tail of the XML tag, but only the TeX math expression itself.
- Bugfix: Heuristic scoring of name variants will no longer overwrite canonical names that are explicitly defined in `name_variants.yaml`.
- Bugfix: In first names, the values `None` and `""` (empty string) are now considered equivalent.
- Bugfix: Name variants in different scripts are now correctly recorded as names for the respective author.
- Bugfix: `MarkupText.as_html()` now always correctly HTML-escapes characters.
- Bugfix: `MarkupText.from_xml()` now correctly handles empty tags; got converted to the string `"None"` before.

## [0.4.3] — 2023-11-05

### Added

- Papers and volumes can now generate their BibTeX entries via `to_bibtex()`.  Currently, a volume's BibTeX entry is simply the BibTeX entry of its frontmatter.  (This mirrors how the old library handles it.)
- Volumes now provide `get_journal_title()` to fetch the journal title from the venue metadata if it's not explicit set.
- Papers now have attributes `bibtype` and `web_url`.
- Collections now provide `validate_schema()` to validate their XML source files against the library's RelaxNG schema.

### Changed

- A frontmatter entry now no longer inherits `authors` from the parent volume's editors.
- Bugfix: `parse_id()` now parses old-style frontmatter IDs correctly.

## [0.4.2] — 2023-10-21

### Added

- Lots of documentation, including a web-hosted version.
- Many new convenience functions, such as `Anthology.get_person()`, `Anthology.find_people()`, `Volume.get_events()`, `Person.papers()`, `Person.volumes()`.

### Changed

- Showing progress bars (i.e. `verbose=True`) is now the default.
- Shorter `repr()` output for many classes, sacrificing detail for better usability in interactive settings.
- `Person` objects now require a pointer to the Anthology instance.
- Bugfix: EventIndex didn't reverse-index co-located volumes.

## [0.4.1] — 2023-10-14

### Added

- ACL Anthology data can now be fetched automatically from Github, without the
  need to clone the repo manually.

### Changed

- Fixed an encoding problem when running on Windows.

## [0.4.0] — 2023-10-12

### Added

- Support for saving Anthology XML data, with full test coverage to ensure correctness.
- Support for saving Anthology JSON data for venues and SIGs.
  - This means that `name_variants.yaml` is the only Anthology metadata file
    that currently cannot be programmatically changed with this library.
- Support for Python 3.12.

### Changed

- `MarkupText.as_xml()` removed in favor of `.to_xml()`, with slightly different
  semantics.

## [0.3.0] — 2023-08-21

### Added

- Support for accessing SIG details.
- Support for accessing venue details.
- Basic support for accessing events, both explicitly defined and implicitly
  derived.
- Significant performance improvements for XML parsing and storing markup
  strings.

### Changed

- All "container" classes that wrap access by mapping IDs to objects now inherit
  from `SlottedDict`, which provides dictionary-like functionality.  For
  example, `CollectionIndex` is a container for `Collection` objects, which is a
  container for `Volume` objects, which is a container for `Paper` objects.  All
  functionality that works with dictionaries should work with these classes now,
  assuming IDs as keys and the wrapped objects as values.

## [0.2.1] — 2023-08-08

This can be considered the first release that has useful functionality,
including complete functionality for reading volumes, papers, and their
authors/editors.
