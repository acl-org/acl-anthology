# Copyright 2024 Marcel Bollmann <marcel@bollmann.me>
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

"""Functions for generating citation references."""

from __future__ import annotations

import citeproc
from citeproc import (
    Citation,
    CitationItem,
    CitationStylesBibliography,
    CitationStylesStyle,
)
from citeproc.source.json import CiteProcJSON
from pathlib import Path
from typing import Any, Optional, Sequence, TYPE_CHECKING

if TYPE_CHECKING:
    from ..collections import CollectionItem, Paper
    from ..people import NameSpecification


class CitationStyleDict(dict[str | Path, Any]):
    """Dictionary mapping names of citation styles to their `citeproc.CitationStylesStyle` objects, auto-loading styles on first access."""

    def __getitem__(self, key: str | Path) -> CitationStylesStyle:
        style = dict.get(self, key)
        if style is None:
            if Path(key).is_file():
                # Assume that key is a filename
                filename = key
            else:
                # Assume that key is the name of a style in citeproc-py-styles
                raise ValueError(
                    "Names of citation styles are currently not supported; give the name to a CSL file instead."
                )
            if not Path(filename).is_file():
                raise KeyError(
                    f"Could not resolve '{key}' to a filename of a citation style"
                )
            style = CitationStylesStyle(filename)
            self.__setitem__(key, style)
        return style


citation_styles = CitationStyleDict()
"""Global object for accessing `citeproc.CitationStylesStyle` objects."""


def citeproc_render_html(
    citeproc_dict: dict[str, Any],
    style: str | Path,
    link_title: bool = True,
) -> str:
    """Render a bibliography entry with a given CSL style.

    Arguments:
        citeproc_dict: A dictionary with publication metadata as expected by CiteProcJSON.
        style: A path to a CSL file.
        link_title: If True, wraps the title in a link to the entry's URL.

    Returns:
        The bibliography entry as a single string with HTML markup.

    Note:
        The reason for returning a string is that this is what we get from citeproc-py's `render_bibliography()` function.  If the result was parsed with LXML, we could turn it into a proper [MarkupText][acl_anthology.text.MarkupText] object.  However, since the most common use case of this function requires the HTML-ified string, we do not do this here as it would introduce unnecessary overhead in this case.
    """
    source = CiteProcJSON([citeproc_dict])
    item = CitationItem(citeproc_dict["id"])
    bib = CitationStylesBibliography(
        citation_styles[style], source, citeproc.formatter.html
    )
    bib.register(Citation([item]))
    rendered_list = bib.style.render_bibliography([item])[0]
    if link_title:
        link_text = f'<a href="{citeproc_dict["URL"]}">{citeproc_dict["title"]}</a>'
        rendered_list = [
            str(x) if x != citeproc_dict["title"] else link_text for x in rendered_list
        ]
    return "".join(rendered_list)


def _format_names(names: Sequence[NameSpecification]) -> str:
    match len(names):
        case 0:
            return "N.N."
        case 1:
            return names[0].name.as_first_last()
        case 2:
            return " and ".join(ns.name.as_first_last() for ns in names)
        case _:
            return f"{', '.join(ns.name.as_first_last() for ns in names[:-1])}, and {names[-1].name.as_first_last()}"


def _format_pages(pages: str) -> str:
    return pages.replace("--", "–").replace("-", "–")


def render_markdown_citation(
    title: str,
    url: str,
    names: Sequence[NameSpecification],
    venue_acronym: str,
    year: str,
) -> str:
    """Render a brief citation in Markdown, e.g. `[Title](url) (Smith & Jones, ACL 2025)`.

    Arguments:
        title: The title of the cited item, as plain text.
        url: The URL of the cited item.
        names: The authors or editors of the cited item; can be empty.
        venue_acronym: The acronym of the venue(s) of the cited item.
        year: The year of publication.

    Returns:
        The citation as a single string with Markdown markup.
    """
    if len(names) == 0:
        name = ""
    elif len(names) == 1:
        name = names[0].last
    elif len(names) == 2:
        name = f"{names[0].last} & {names[1].last}"
    else:
        name = f"{names[0].last} et al."

    venue_year = f"{year}" if venue_acronym == "WS" else f"{venue_acronym} {year}"
    if name:
        return f"[{title}]({url}) ({name}, {venue_year})"
    else:
        return f"[{title}]({url}) ({venue_year})"


def render_acl_citation(item: CollectionItem[Any]) -> str:
    """Render a bibliography entry in ACL style.

    Arguments:
        item: The item (e.g. paper or volume) for which to generate the bibliography entry.

    Returns:
        The bibliography entry as a single string with HTML markup.

    Raises:
        TypeError: If the ACL citation style is not implemented for this type of item.

    Note:
        This function re-implements (parts of) the ACL citation style in pure Python, making it a much faster alternative to [citeproc_render_html][acl_anthology.utils.citation.citeproc_render_html].
    """
    from ..collections import Paper, Volume

    if isinstance(item, Volume):
        return _render_acl_book(
            item, item.editors, item.year, item.publisher, item.address
        )
    if isinstance(item, Paper):
        if item.is_frontmatter:
            # TEMPORARY: Frontmatter is currently cited like its parent volume.
            # This will change once frontmatter gets its own title (see #8072).
            return _render_acl_book(
                item, item.editors, item.year, item.publisher, item.address
            )
        return _render_acl_paper(item)
    raise TypeError(f"ACL citation style not implemented for {type(item).__name__}")


def _render_acl_book(
    item: CollectionItem[Any],
    editors: Sequence[NameSpecification],
    year: str,
    publisher: Optional[str],
    address: Optional[str],
) -> str:
    """Render a bibliography entry in ACL style for a book or proceedings volume."""
    names = _format_names(editors) if editors else ""
    title = f'<i><a href="{item.web_url}">{item.title.as_text()}</a></i>'
    parent = []
    if publisher:
        parent.append(publisher)
        if address:
            parent.append(f", {address}")
    return _assemble_acl_citation(names, year, title, parent)


def _render_acl_paper(paper: Paper) -> str:
    """Render a bibliography entry in ACL style for a paper in a proceedings volume or journal."""
    if paper.authors:
        names = _format_names(paper.authors)
    elif editors := paper.editors:
        names = f"{_format_names(editors)} ({'eds.' if len(editors) > 1 else 'ed.'})"
    else:
        # No authors, no editors
        names = ""
    title = f'<a href="{paper.web_url}">{paper.title.as_text()}</a>'
    parent = []
    if paper.bibtype == "inproceedings":
        parent = [f"In <i>{paper.parent.title.as_text()}</i>"]
        if paper.pages:
            pages = _format_pages(paper.pages)
            parent.append(f", {'pages' if '–' in pages else 'page'} {pages}")
        if paper.address:
            parent.append(f", {paper.address}")
        if paper.publisher:
            parent.append(f". {paper.publisher}")
    elif paper.bibtype == "article":
        parent = [f"<i>{paper.journal_title}</i>"]
        if paper.journal_volume:
            parent.append(f", {paper.journal_volume}")
            if paper.journal_issue is not None:
                parent.append(f"({paper.journal_issue})")
            if paper.pages:
                parent.append(f":{_format_pages(paper.pages)}")
        elif paper.pages:
            parent.append(f", {_format_pages(paper.pages)}")
    return _assemble_acl_citation(names, paper.year, title, parent)


def _assemble_acl_citation(names: str, year: str, title: str, parent: list[str]) -> str:
    if names:
        citation = f"{names}. {year}. {title}."
    else:
        citation = f"{title}. {year}."
    if parent:
        citation = f"{citation} {''.join(parent)}."
    return citation
