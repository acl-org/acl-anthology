#!/usr/bin/env python3
# -*- coding: utf-8 -*-
#
# Copyright 2026 Nathan Schneider (@nschneid)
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

"""
Creates bulk pull request to process approved author page issues filed with the
new-style issue forms:

- 02a-verify-author.yml ("Verify Author Page", label "verify-author"):
  Links an author page without an ORCID iD to an ORCID iD, as the author
  correction dialog on the website allows. For an unverified page:
   * all papers on the page (verify_by_author_id)
   * all papers except those listed as "not mine" (verify_by_author_id with
     exclusions)
   * only the papers listed as "mine", which are moved to a new verified author
     (verify_by_paper)
  For a legacy-verified page (verified ID, no ORCID iD), with all its papers
  (verify_by_author_id). If the ORCID iD already has another verified page
  ("Merge with author page"), the two are merged.
  The script refuses
   * a merge requested for an unverified page: that is a "Move Papers Between
     Author Pages" request instead (which is where the dialog sends it);
   * excluding papers from a legacy-verified page, which needs manual processing.
- 02d-split-verified-author.yml ("Split My Papers Off a Verified Author Page",
  label "split-verified-author"):
  Moves the listed papers from someone else's verified page to a new verified
  page for the requester (verify_by_paper).
   * If the requester's ORCID iD already belongs to a verified author, the script
     refuses: that is a "Move Papers Between Author Pages" request instead.
   * The script will refuse to move a paper that specifies the current author ID
     explicitly. unlink_items.py should be used for such cases.

If a new author ID is created and the plain name slug is already taken, the script
prompts for a disambiguating suffix (usually abbreviated from the degree institution).
Entering a blank suffix skips the issue.

The legacy "Correction to Author Page" form is not handled here; see
bulk_process_simple_verifications.py.

In detail:
Queries the Github API for all issues in the acl-org/acl-anthology repository.
It then goes through them, looking for ones that
- have the "author-page" and "correction" labels and either the "verify-author"
  or the "split-verified-author" label,
- were filed with the corresponding form (fields are parsed from the issue body),
- are approved by at least one member of the Anthology group.
  "Additional notes" are not read by this script, so the reviewer should check them
  before approving.
It then creates a new PR on a branch labeled bulk-verifications-YYYY-MM-DD,
where it makes a single PR from changes from all matching issues.

Usage: bulk_process_verifications.py [options] [<issue_id>...]

Arguments:
    <issue_id>               Specific issue IDs to process (default: all)

Options:
    -q, --quiet              Suppress output
    --skip-validation        Skip requirement of "approved" tag
    --dry-run                Dry run (do not create PRs)
    --no-branch              Stay on the current branch
    -h, --help               Show this help message
"""

from docopt import docopt
import os
import logging as log
from datetime import datetime
from typing import Iterable, Optional

from github import Github
import git
import re

from acl_anthology.anthology import Anthology
from acl_anthology.collections import Paper, Volume
from acl_anthology.people import Name, Person
from acl_anthology.utils.ids import is_verified_person_id
from acl_anthology.utils.logging import setup_rich_logging

from verify_author import verify_by_author_id, verify_by_paper


VERIFY_LABEL = "verify-author"
SPLIT_LABEL = "split-verified-author"


class SkipIssue(Exception):
    """Raised when the user chooses to skip an issue."""


class AnthologyMetadataUpdater:
    def __init__(self, github_token):
        """Initialize with GitHub token."""
        self.github = Github(github_token)
        self.github_repo = self.github.get_repo("acl-org/acl-anthology")
        self.local_repo = git.Repo(__file__, search_parent_directories=True)
        self.stats = {
            "visited_issues": 0,
            "relevant_issues": 0,
            "approved_issues": 0,
            "unapproved_issues": 0,
            "error_issues": 0,
            "skipped_issues": 0,
        }
        self.load_anthology()

    def _is_approved(self, issue):
        """Check if issue has approval from anthology team member."""
        return "approved" in [label.name for label in issue.get_labels()]

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------

    @staticmethod
    def _form_field(issue_body: str, heading: str) -> None | str:
        """Get the answer under a "### heading" in an issue form, or None if left empty."""
        m = re.search(
            rf"### {re.escape(heading)}\n\n(.*?)(?:\n\n###|\Z)", issue_body, re.DOTALL
        )
        if m is None or m.group(1).strip() in ("", "_No response_"):
            return None
        return m.group(1).strip()

    @staticmethod
    def _parse_author_url(url: str, verified_only: bool = False) -> None | str:
        """Extract the author ID from an author page URL."""
        if verified_only:
            pattern = r"^https://aclanthology.org/people/([A-Za-z0-9-]+)/?$"
        else:
            pattern = (
                r"^https://aclanthology.org/people/([A-Za-z0-9-]+(?:/unverified)?)/?$"
            )
        m = re.match(pattern, url.strip())
        return m.group(1) if m else None

    @staticmethod
    def _parse_paper_urls(text: str) -> None | list[str]:
        """Extract paper IDs from a list of paper URLs, one per line."""
        paper_ids = []
        for line in text.split("\n"):
            line = line.strip().removeprefix("- ").strip()
            if not line:
                continue
            m = re.match(r"^https://aclanthology.org/([A-Za-z0-9\.-]+)/?$", line)
            if m is None:
                log.error(f"Not an Anthology paper URL: {line}")
                return None
            paper_ids.append(m.group(1))
        if len(set(paper_ids)) != len(paper_ids):
            log.error("Listed paper IDs are not unique")
            return None
        return paper_ids or None

    @staticmethod
    def _parse_name(value: Optional[str]) -> None | Name:
        """Parse a preferred name.

        The author correction panel sends it as "Last, First", or just "Last" for a
        person with a single name.
        """
        if value is None:
            return None
        last, _, first = value.partition(", ")
        return Name(first.strip() or None, last.strip())

    def _parse_common(self, issue_body: str) -> None | dict:
        """Parse the ORCID, degree, and preferred name fields shared by both forms."""
        orcid_url = self._form_field(issue_body, "Author ORCID")
        degree = self._form_field(
            issue_body, "Institution of highest (anticipated) degree"
        )
        if not (orcid_url and degree):
            return None
        m = re.match(
            r"^https://orcid.org/([0-9]{4}-[0-9]{4}-[0-9]{4}-[0-9]{3}[0-9X])/?$",
            orcid_url,
        )
        if m is None:
            log.error(f"Bad ORCID URL (an 'X' must be uppercase): {orcid_url}")
            return None
        return {
            "orcid": m.group(1),
            "degree": degree,
            "preferred_name": self._parse_name(
                self._form_field(issue_body, "Preferred author name")
            ),
        }

    def _parse_verify_request(self, issue_body: str) -> None | dict:
        """Parse a "Verify Author Page" issue.

        Expected fields (see .github/ISSUE_TEMPLATE/02a-verify-author.yml):
        "Author Page", "Merge with author page" (optional), "Author ORCID",
        "Institution of highest (anticipated) degree",
        "Papers on this page that are not mine" (optional),
        "Papers on this page that are mine (if only some)" (optional),
        "Preferred author name" (optional).

        The issue body must already have "\n" line endings.
        """
        data = self._parse_common(issue_body)
        if data is None:
            return None

        page = self._form_field(issue_body, "Author Page")
        if page is None or (author_id := self._parse_author_url(page)) is None:
            return None
        data["author_id"] = author_id

        merge = self._form_field(issue_body, "Merge with author page")
        data["merge_id"] = None
        if merge is not None:
            data["merge_id"] = self._parse_author_url(merge, verified_only=True)
            if data["merge_id"] is None:
                log.error(f"Merge target must be a verified author page: {merge}")
                return None

        data["not_mine"] = None
        data["only_mine"] = None
        for key, heading in (
            ("not_mine", "Papers on this page that are not mine"),
            ("only_mine", "Papers on this page that are mine (if only some)"),
        ):
            if (text := self._form_field(issue_body, heading)) is not None:
                if (paper_ids := self._parse_paper_urls(text)) is None:
                    return None
                data[key] = paper_ids
        if data["not_mine"] and data["only_mine"]:
            log.error("Both 'not mine' and 'mine' paper lists are filled in")
            return None

        return data

    def _parse_split_request(self, issue_body: str) -> None | dict:
        """Parse a "Split My Papers Off a Verified Author Page" issue.

        Expected fields (see .github/ISSUE_TEMPLATE/02d-split-verified-author.yml):
        "Current author page", "My papers on this page", "Author ORCID",
        "Institution of highest (anticipated) degree",
        "Preferred author name" (optional).

        The issue body must already have "\n" line endings.
        """
        data = self._parse_common(issue_body)
        if data is None:
            return None

        page = self._form_field(issue_body, "Current author page")
        if page is None:
            return None
        data["author_id"] = self._parse_author_url(page, verified_only=True)
        if data["author_id"] is None:
            log.error(f"Current author page must be a verified author page: {page}")
            return None

        papers = self._form_field(issue_body, "My papers on this page")
        if papers is None or (paper_ids := self._parse_paper_urls(papers)) is None:
            return None
        data["paper_ids"] = paper_ids

        return data

    # ------------------------------------------------------------------
    # Helpers for applying changes
    # ------------------------------------------------------------------

    def _get_item(self, item_id: str) -> Paper | Volume:
        item = self.anthology.get(item_id)
        if (
            item is None
            or not isinstance(item, (Paper, Volume))
            or (isinstance(item, Paper) and item.is_deleted)
        ):
            raise ValueError(f"Bad paper ID: {item_id}")
        return item

    def _papers_with_nameslug(
        self, paper_ids: Iterable[str], person: Person
    ) -> list[str]:
        """Format paper IDs as PAPERID:NAMESLUG for verify_by_paper(), checking that
        each paper is currently on the given person's page."""
        result = []
        for paper_id in paper_ids:
            item = self._get_item(paper_id)
            try:
                ns = item.get_namespec_for(person)
            except ValueError:
                raise ValueError(f"Paper {paper_id} is not on the page of {person.id}")
            result.append(f"{paper_id}:{ns.name.slugify()}")
        return result

    def _check_on_page(self, paper_ids: Iterable[str], person: Person):
        """Check that each listed paper is on the given person's page."""
        self._papers_with_nameslug(paper_ids, person)

    def _move_papers(
        self,
        orcid: str,
        paper_ids: list[str],
        source: Person,
        degree: Optional[str],
        canonical_name: Optional[Name],
        issue,
    ) -> str:
        """Move the listed papers from the source person's page to a new verified
        author with this ORCID with verify_by_paper(), leaving the source person's
        other papers where they are."""
        if (existing := self.anthology.people.get_by_orcid(orcid)) is not None:
            raise ValueError(f"This ORCID already has a verified page: {existing.id}")
        papers_with_nameslug = self._papers_with_nameslug(paper_ids, source)
        # verify_by_paper() will create a new author named after the first paper
        suffix = self._ask_suffix(issue, papers_with_nameslug[0].split(":", 1)[1], degree)
        return verify_by_paper(
            orcid,
            papers_with_nameslug,
            degree=degree,
            suffix=suffix,
            canonical_name=canonical_name,
            # The new author shares a name with the papers left behind, so it must
            # not match them by name
            only_these_papers=True,
            anthology=self.anthology,
        )

    def _ask_suffix(self, issue, slug: str, degree: Optional[str]) -> Optional[str]:
        """If a new author ID based on this name slug would clash with an existing ID,
        prompt the user for a disambiguating suffix. Returns None if no suffix is needed.

        Must be called before any changes are made for the issue, as answering with a
        blank suffix skips the issue without reloading the Anthology.

        Raises:
            SkipIssue: If the user enters a blank suffix.
        """
        taken = self.anthology.get_person(slug)
        if taken is None:
            return None
        print(
            f"\n#{issue.number}: author ID '{slug}' is already taken by "
            f"{taken.canonical_name.as_first_last()} "
            f"(ORCID: {taken.orcid or 'none'}, degree: {taken.degree or 'unknown'}).\n"
            f"Degree institution of the new author: {degree or 'unknown'}"
        )
        while True:
            suffix = (
                input(
                    f"Suffix for new author ID {slug}-<suffix> (blank to skip #{issue.number}): "
                )
                .strip()
                .lower()
            )
            if not suffix:
                raise SkipIssue(f"No suffix given for new author ID based on '{slug}'")
            pid = f"{slug}-{suffix}"
            if not is_verified_person_id(pid):
                print(f"Not a valid author ID: {pid}")
            elif self.anthology.get_person(pid) is not None:
                print(f"Author ID is also taken: {pid}")
            else:
                return suffix

    @staticmethod
    def _degree_for(degree: str, people: Iterable[Optional[Person]]) -> Optional[str]:
        """Return the degree to pass on, or None if an existing verified person
        already has a different degree (which would cause an assertion error)."""
        for person in people:
            if person is not None and person.degree and person.degree != degree:
                log.warning(
                    f"Keeping existing degree institution for {person.id} "
                    f'("{person.degree}"; request says "{degree}")'
                )
                return None
        return degree

    @staticmethod
    def _check_preferred_name(
        preferred_name: Optional[Name], names: list[Name]
    ) -> Optional[Name]:
        if preferred_name is not None and preferred_name not in set(names):
            log.warning(
                f"Preferred name is not one of this author's names: {preferred_name.as_last_first()}. Using {names[0].as_last_first()} instead."
            )
            return names[0]
        return preferred_name

    def _warn_deleted(self, issue, person: Person):
        """The request form doesn't list retracted or removed papers, but
        they are verified along with the rest of the page."""
        deleted = [paper for paper in person.papers() if paper.is_deleted]
        if deleted:
            log.warning(
                f"#{issue.number}: {person.id} includes papers not listed in the request form: "
                + ", ".join(
                    f"{paper.full_id} ({paper.deletion.type.value})" for paper in deleted
                )
            )

    # ------------------------------------------------------------------
    # Applying changes
    # ------------------------------------------------------------------

    def _apply_verify(self, issue, data: dict) -> tuple[str, str]:
        """Apply a "Verify Author Page" request. Returns (changes, summary)."""
        author_id = data["author_id"]
        orcid = data["orcid"]
        not_mine = data["not_mine"]
        only_mine = data["only_mine"]

        person = self.anthology.get_person(author_id)
        if person is None:
            raise ValueError(
                f"Author ID not found (was the verification already applied?): {author_id}"
            )
        if person.orcid is not None:
            raise ValueError(f"{author_id} already has an ORCID: {person.orcid}")
        if person.is_explicit:
            return self._verify_legacy(issue, data, person)

        # Unverified page (the usual case)
        if data["merge_id"] is not None:
            raise ValueError(
                f"{author_id} is unverified: moving its papers to {data['merge_id']} should be a Move Papers request"
            )
        if (orcid_person := self.anthology.people.get_by_orcid(orcid)) is not None:
            raise ValueError(
                f"This ORCID already has a verified page, {orcid_person.id}: should be a Move Papers request"
            )
        canonical_name = self._check_preferred_name(data["preferred_name"], person.names)
        degree = data["degree"]

        if only_mine:
            # Move these papers to a new verified author; the rest stay put
            changes = self._move_papers(
                orcid, only_mine, person, degree, canonical_name, issue
            )
            return changes, f"{len(only_mine)} papers of {author_id}"

        if not_mine:
            self._check_on_page(not_mine, person)
        self._warn_deleted(issue, person)
        # verify_by_author_id() will create a new author ID from the page's name
        suffix = self._ask_suffix(issue, person.canonical_name.slugify(), degree)
        changes = verify_by_author_id(
            orcid,
            [author_id],
            degree=degree,
            suffix=suffix,
            canonical_name=canonical_name,
            except_paper_ids=not_mine,
            anthology=self.anthology,
        )
        summary = author_id + (f" except {len(not_mine)} papers" if not_mine else "")
        return changes, summary

    def _verify_legacy(self, issue, data: dict, person: Person) -> tuple[str, str]:
        """Apply a "Verify Author Page" request for a legacy-verified page (verified ID,
        no ORCID iD), keeping all its papers. Returns (changes, summary)."""
        merge_id = data["merge_id"]
        orcid = data["orcid"]
        if data["not_mine"] or data["only_mine"]:
            raise ValueError(
                f"Excluding papers from legacy-verified page {person.id} is not supported (process manually)"
            )

        # The dialog asks for a merge exactly when the ORCID already has a page
        orcid_person = self.anthology.people.get_by_orcid(orcid)
        if merge_id is None and orcid_person is not None:
            raise ValueError(
                f"This ORCID already has a verified page, {orcid_person.id}, but no merge requested"
            )
        if merge_id is not None and (
            orcid_person is None
            or self.anthology.get_person(merge_id) is not orcid_person
        ):
            raise ValueError(f"Merge target {merge_id} is not the page with this ORCID")

        names = person.names + (orcid_person.names if orcid_person else [])
        canonical_name = self._check_preferred_name(data["preferred_name"], names)
        self._warn_deleted(issue, person)
        # With a merge, list the ORCID's page first so that its canonical name is
        # used unless a preferred name was given; verify_by_author_id() keeps the
        # legacy-verified ID.
        changes = verify_by_author_id(
            orcid,
            [merge_id, person.id] if merge_id else [person.id],
            degree=self._degree_for(data["degree"], [orcid_person, person]),
            canonical_name=canonical_name,
            anthology=self.anthology,
        )
        return changes, person.id + (f" (merge with {merge_id})" if merge_id else "")

    def _apply_split(self, issue, data: dict) -> tuple[str, str]:
        """Apply a "Split My Papers Off a Verified Author Page" request.
        Returns (changes, summary)."""
        author_id = data["author_id"]
        orcid = data["orcid"]
        paper_ids = data["paper_ids"]

        person = self.anthology.get_person(author_id)
        if person is None or not person.is_explicit:
            raise ValueError(f"{author_id} must correspond to a verified author")
        orcid_person = self.anthology.people.get_by_orcid(orcid)
        if orcid_person is person:
            raise ValueError(
                f"{author_id} already has this ORCID: removing papers from one's own page should be a Move Papers request"
            )
        if orcid_person is not None:
            raise ValueError(
                f"This ORCID already has a verified page, {orcid_person.id}: should be a Move Papers request"
            )

        names = []
        for paper_id in paper_ids:
            item = self._get_item(paper_id)
            try:
                ns = item.get_namespec_for(person)
            except ValueError:
                raise ValueError(f"Paper {paper_id} is not on the page of {author_id}")
            if ns.id is not None:
                raise ValueError(
                    f"Paper specifies explicit author ID: {paper_id}, {ns.id} (if this is an error use unlink_items.py)"
                )
            names.append(ns.name)
            names.extend(ns.variants)

        canonical_name = self._check_preferred_name(data["preferred_name"], names)

        changes = self._move_papers(
            orcid, paper_ids, person, data["degree"], canonical_name, issue
        )
        return changes, f"{len(paper_ids)} papers of {author_id}"

    # ------------------------------------------------------------------

    def load_anthology(self):
        log.info("Loading anthology")
        self.anthology = Anthology.from_within_repo(
            suppress_warnings=("NameSpecResolutionWarning",)
        )

    def process_verification_issues(
        self,
        issue_ids: list[int] = [],
        verbose=False,
        skip_validation=False,
        dry_run=False,
        no_branch=False,
    ):
        """Process all verification issues from the new forms and create PR with changes."""
        # Get all open issues with required labels
        if issue_ids and len(issue_ids) < 100:
            issues = [self.github_repo.get_issue(num) for num in issue_ids]
        else:
            required_labels = ["author-page", "correction"]
            if not skip_validation:
                required_labels.append("approved")
            issues = self.github_repo.get_issues(state="open", labels=required_labels)

        current_branch, new_branch_name, today = self.prepare_and_switch_branch(
            no_branch=no_branch
        )

        # record which issues were successfully processed and need closing
        closed_issues = []

        for issue in issues:
            issuelabels = {label.name for label in issue.get_labels()}
            if VERIFY_LABEL in issuelabels and SPLIT_LABEL in issuelabels:
                log.error(
                    f"#{issue.number} has both the {VERIFY_LABEL} and {SPLIT_LABEL} labels (choose one)"
                )
                continue
            elif VERIFY_LABEL in issuelabels:
                kind = VERIFY_LABEL
            elif SPLIT_LABEL in issuelabels:
                kind = SPLIT_LABEL
            else:
                if issue_ids and issue.number in issue_ids:
                    log.error(
                        f"#{issue.number} has neither the {VERIFY_LABEL} nor the {SPLIT_LABEL} label"
                    )
                continue

            body = (issue.body or "").replace("\r\n", "\n").replace("\r", "\n")

            # Process the issue if consistent with command line args
            self.stats["visited_issues"] += 1
            try:
                if issue_ids and issue.number not in issue_ids:
                    if self.stats["relevant_issues"] == len(issue_ids):
                        # we've already visited all the specified issues
                        break
                    else:
                        continue
                opened_at = issue.created_at.strftime("%Y-%m-%d")
                if verbose:
                    log.info(
                        f"ISSUE {issue.number} ({opened_at}) [{kind}]: {issue.title} {issue.html_url}"
                    )

                # Parse request from issue
                if kind == VERIFY_LABEL:
                    data = self._parse_verify_request(body)
                else:
                    data = self._parse_split_request(body)
                if data is None:
                    log.error(f"Failed to parse verification data in #{issue.number}")
                    continue

                self.stats["relevant_issues"] += 1

                # Skip issues that are not approved by team member
                if not skip_validation and not self._is_approved(issue):
                    if verbose:
                        log.info("-> Skipping (not approved yet)")
                    self.stats["unapproved_issues"] += 1
                    continue

                self.stats["approved_issues"] += 1

                # XML file path relative to repo root (for reading current state)
                data_repo_path = "data/"
                if verbose:
                    log.info("-> Applying changes to database")

                try:
                    # update the database!
                    if kind == VERIFY_LABEL:
                        changes, summary = self._apply_verify(issue, data)
                    else:
                        changes, summary = self._apply_split(issue, data)

                    if verbose:
                        log.info(f"-> {changes}")
                    if changes.startswith("No changes"):
                        log.warning(
                            f"No changes for #{issue.number} (was it already processed?)"
                        )
                        continue
                except SkipIssue as e:
                    # raised before any changes were made for this issue
                    log.warning(f"Skipping #{issue.number}: {e}")
                    self.stats["skipped_issues"] += 1
                    continue
                except Exception as e:
                    log.error(
                        f"Failed to apply changes to #{issue.number}: {e}",
                    )
                    log.exception(e)
                    self.stats["error_issues"] += 1
                    self.load_anthology()
                    continue

                # Commit changes
                verb = "verification" if kind == VERIFY_LABEL else "split"
                self.local_repo.git.add(data_repo_path, update=True)
                self.local_repo.index.commit(
                    f"Process {verb} for {summary}: {changes} (closes #{issue.number})"
                )

                closed_issues.append(issue)

            except Exception as e:
                log.error(f"Error processing issue {issue.number}: {type(e)}: {e}")
                log.exception(e)
                self.stats["error_issues"] += 1
                self.load_anthology()
                continue

        if len(closed_issues) > 0:
            closed_issues_str = "\n".join(
                [f"- closes #{issue.number}" for issue in closed_issues]
            )

            # Create pull request
            if not dry_run:
                title = f"Bulk verifications {today}"

                # push the local branch to github
                self.local_repo.remotes.origin.push(
                    refspec=f"refs/heads/{new_branch_name}"
                )

                pr = self.github_repo.create_pull(
                    title=title,
                    body=closed_issues_str,
                    head=new_branch_name,
                    base="master",
                )
                log.info(f"Created PR: {pr.html_url}")

        # Switch back to original branch
        self.local_repo.head.reference = current_branch
        self.stats["closed_issues"] = len(closed_issues)

    def prepare_and_switch_branch(self, no_branch: bool = False):
        # Create new branch off "master"
        # base_branch = self.local_repo.head.reference
        base_branch = self.local_repo.heads.master

        today = datetime.now().strftime("%Y-%m-%d")
        new_branch_name = f"bulk-verifications-{today}"

        # store the current branch
        current_branch = self.local_repo.head.reference

        # If the branch exists, use it, else create it
        if no_branch:
            # Do not create or change to a new branch
            log.info(f"Staying on branch {current_branch}")
            new_branch_name = current_branch
        elif new_branch_name in self.local_repo.heads:
            ref = self.local_repo.heads[new_branch_name]
            log.info(f"Using existing branch {new_branch_name}")
            ref.checkout()
        else:
            # Create new branch
            log.info(f"Creating branch {new_branch_name} from {base_branch}")
            ref = current_branch.checkout(b=new_branch_name)

        return current_branch, new_branch_name, today


if __name__ == "__main__":
    github_token = os.getenv("GITHUB_TOKEN")

    assert __doc__ is not None
    args = docopt(__doc__)
    issue_ids = [int(issue_id) for issue_id in args["<issue_id>"]]

    log_level = log.DEBUG if not args["--quiet"] else log.INFO
    tracker = setup_rich_logging(level=log_level)
    log.getLogger("acl-anthology").setLevel(log.WARNING)
    log.getLogger("git.cmd").setLevel(log.WARNING)
    log.getLogger("urllib3.connectionpool").setLevel(log.WARNING)

    if not github_token:
        raise ValueError("Please set GITHUB_TOKEN environment variable")

    updater = AnthologyMetadataUpdater(github_token)
    updater.process_verification_issues(
        issue_ids=issue_ids,
        verbose=not args["--quiet"],
        skip_validation=args["--skip-validation"],
        dry_run=args["--dry-run"],
        no_branch=args["--no-branch"],
    )

    for stat in updater.stats:
        log.info(f"{stat}: {updater.stats[stat]}")
