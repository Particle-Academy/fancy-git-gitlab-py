"""The GitLab.com and Self-Managed adapter for fancy-git."""

from __future__ import annotations

import operator
import re
from collections.abc import Callable
from typing import Any, Final, cast

from fancy_git import (
    CheckState,
    CheckSummary,
    ComparedCommit,
    Comparison,
    CreateReviewInput,
    GitError,
    GitErrorCode,
    GitRemote,
    HostedRepository,
    ProviderRepositoryRef,
    Review,
    ReviewDetails,
    ReviewPage,
    ReviewQuery,
    ReviewState,
)
from fancy_git.http import HttpTransport

from . import _php
from .client import GITLAB_COM, GitLabClient, TokenType, normalize_base_url, project_path

_REMOTE = re.compile(r"^(?:https?://|ssh://git@|git@)([^/:]+)[:/](.+?)/([^/]+?)(?:\.git)?$")
_HTTP_REMOTE = re.compile(r"^https?://", re.IGNORECASE)
_CURSOR = re.compile(r"[1-9][0-9]{0,9}")
# GitLab marks a merge request as a draft by its title, and only by its title.
_DRAFT_TITLE = re.compile(r"[ \t\n\r\f\v]*(?:\[draft\]|\(draft\)|draft:)", re.IGNORECASE | re.ASCII)
_DEFAULT_PAGE_LENGTH = 30
_MIN_PAGE_LENGTH = 1
_MAX_PAGE_LENGTH = GitLabClient.MAX_PER_PAGE
_CHECK_STATES: Final[dict[str, CheckState]] = {
    "created": "queued",
    "pending": "queued",
    "waiting_for_resource": "queued",
    "preparing": "queued",
    "running": "running",
    "success": "passed",
    "canceled": "cancelled",
    "skipped": "skipped",
    "failed": "failed",
}
# A body of the wrong shape surfaces as one of these while it is mapped.
_SHAPE_ERRORS = (KeyError, TypeError, AttributeError, IndexError, ValueError)


class GitLabProvider:
    """`GitProvider` for GitLab.com and Self-Managed. Issues are not part of it, as in PHP and Node."""

    def __init__(self, client: GitLabClient) -> None:
        self._client = client

    @classmethod
    def with_token(
        cls,
        token: str,
        base_url: str = GITLAB_COM,
        *,
        token_type: TokenType = TokenType.ACCESS_TOKEN,
        transport: HttpTransport | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> GitLabProvider:
        if sleep is None:
            return cls(GitLabClient(base_url, token, token_type, transport))
        return cls(GitLabClient(base_url, token, token_type, transport, sleep=sleep))

    def __repr__(self) -> str:
        return f"GitLabProvider(base_url={self._client.base_url!r})"

    @property
    def kind(self) -> str:
        return "gitlab"

    def identify(self, remote: GitRemote) -> ProviderRepositoryRef | None:
        base_url = self._client.base_url
        fetch_url = remote.get("fetchUrl")
        if not isinstance(fetch_url, str):
            return None
        match = _REMOTE.match(fetch_url)
        if match is None or match[1] != _host_of(base_url):
            return None
        owner = match[2]
        # Under a relative URL root an https remote carries the root in its path and
        # an ssh remote does not. The root is part of the instance, not the namespace.
        root = base_url[len(f"https://{_authority_of(base_url)}") :].lstrip("/")
        if root != "" and _HTTP_REMOTE.match(fetch_url):
            if not owner.startswith(root + "/"):
                return None
            owner = owner[len(root) + 1 :]
        ref: dict[str, Any] = {"provider": "gitlab", "owner": owner, "name": match[3]}
        if base_url != GITLAB_COM:
            ref["baseUrl"] = base_url
        return cast(ProviderRepositoryRef, ref)

    def repository(self, ref: ProviderRepositoryRef) -> HostedRepository:
        path = self._project(ref)
        data = self._client.get(path).data
        try:
            if isinstance(data, dict) and data:
                repository: dict[str, Any] = {
                    "provider": "gitlab",
                    "owner": ref["owner"],
                    "name": ref["name"],
                    "id": _id(data["id"]),
                    "webUrl": data["web_url"],
                    "defaultBranch": data["default_branch"],
                    "private": data["visibility"] != "public",
                    "description": data.get("description"),
                }
                their_base = ref.get("baseUrl")
                if their_base is not None and their_base != "":
                    repository["baseUrl"] = their_base
                return cast(HostedRepository, repository)
        except _SHAPE_ERRORS:
            pass
        raise _unrecognised(f"GET {path}")

    def list_reviews(self, ref: ProviderRepositoryRef, query: ReviewQuery | None = None) -> ReviewPage:
        asked: dict[str, Any] = dict(query or {})
        state = asked.get("state")
        # GitLab has no "draft" state to filter on; drafts are opened merge requests.
        # No state means no filter, which GitLab reads as `all`.
        params: dict[str, Any] = {}
        if state is not None and state != "":
            params["state"] = state if state in ("merged", "closed") else "opened"
        params["per_page"] = _page_length(asked.get("limit"))
        if asked.get("cursor") is not None:
            params["page"] = _cursor(asked["cursor"])
        path = self._project(ref) + "/merge_requests"
        response = self._client.get(path, params)
        items = response.items()
        try:
            page: dict[str, Any] = {"items": [_map_review(item) for item in items]}
        except _SHAPE_ERRORS:
            raise _unrecognised(f"GET {path}") from None
        if response.next_page is not None:
            page["nextCursor"] = response.next_page
        if response.total is not None:
            page["total"] = response.total
        return cast(ReviewPage, page)

    def get_review(self, ref: ProviderRepositoryRef, number: int) -> ReviewDetails:
        number = _number(number)
        if number < 1:
            raise _invalid(f"A merge request number is a positive integer; got {number}.")
        path = f"{self._project(ref)}/merge_requests/{number}"
        data = self._client.get(path).data
        try:
            if isinstance(data, dict):
                details: dict[str, Any] = {
                    **_map_review(data),
                    "body": data.get("description"),
                    "mergeable": data.get("merge_status") == "can_be_merged",
                    "createdAt": data["created_at"],
                    "updatedAt": data["updated_at"],
                }
                return cast(ReviewDetails, details)
        except _SHAPE_ERRORS:
            pass
        raise _unrecognised(f"GET {path}")

    def create_review(self, ref: ProviderRepositoryRef, input: CreateReviewInput) -> Review:
        fields = cast(dict[str, Any], input)
        body: dict[str, Any] = {
            "source_branch": _required(fields, "sourceBranch"),
            "target_branch": _required(fields, "targetBranch"),
            "title": _required(fields, "title"),
        }
        # The create endpoint has no `draft` attribute: GitLab decides draft status
        # from the title alone, so without this the merge request opens ready to merge.
        if fields.get("draft") is True and _DRAFT_TITLE.match(body["title"]) is None:
            body["title"] = f"Draft: {body['title']}"
        if fields.get("body") is not None:
            text = fields["body"]
            if not isinstance(text, str | int | float | bool):
                raise _invalid("createReview needs body to be text.")
            body["description"] = _php.string(text)
        path = self._project(ref) + "/merge_requests"
        data = self._client.post(path, body).data
        try:
            if isinstance(data, dict):
                return _map_review(data)
        except _SHAPE_ERRORS:
            pass
        raise _unrecognised(f"POST {path}")

    def compare(self, ref: ProviderRepositoryRef, base: str, head: str) -> Comparison:
        if not isinstance(base, str) or not isinstance(head, str) or _php.trim(base) == "" or _php.trim(head) == "":
            raise _invalid("compare needs a non-empty base and head.")
        path = self._project(ref) + "/repository/compare"
        data = self._client.get(path, {"from": base, "to": head, "straight": "false"}).data
        try:
            if isinstance(data, dict | list):
                listed = data.get("commits") if isinstance(data, dict) else None
                commits: list[Any] = [] if listed is None else listed
                if isinstance(commits, dict) and not commits:
                    commits = []
                if isinstance(commits, list):
                    mapped = [_map_commit(commit) for commit in commits]
                    return {"aheadBy": len(commits), "behindBy": 0, "commits": mapped}
        except _SHAPE_ERRORS:
            pass
        raise _unrecognised(f"GET {path}")

    def checks(self, ref: ProviderRepositoryRef, revision: str) -> list[CheckSummary]:
        if not isinstance(revision, str) or _php.trim(revision) == "":
            raise _invalid("checks needs a non-empty revision.")
        path = self._project(ref) + "/pipelines"
        items = self._client.get_all(path, {"sha": revision})
        try:
            return [_map_pipeline(pipeline) for pipeline in items]
        except _SHAPE_ERRORS:
            raise _unrecognised(f"GET {path}") from None

    def _project(self, ref: ProviderRepositoryRef) -> str:
        """The project path for a ref, refusing a ref that belongs to another instance.

        Without that check a ref identified against gitlab.example.com and handed to
        the gitlab.com provider would send THIS instance's credential to whatever
        project has the same path here.
        """
        fields = cast(dict[str, Any], ref)
        theirs = fields.get("baseUrl")
        if theirs is not None and theirs != "":
            theirs = normalize_base_url(theirs if isinstance(theirs, str) else "")
            if theirs != self._client.base_url:
                raise _invalid(
                    f"This ref belongs to {theirs}, but this GitLabProvider talks to {self._client.base_url}. Use "
                    "a provider configured for that instance."
                )
        owner = fields.get("owner")
        name = fields.get("name")
        return project_path(owner if isinstance(owner, str) else "", name if isinstance(name, str) else "")


def _authority_of(base_url: str) -> str:
    return base_url[len("https://") :].split("/", 1)[0]


def _host_of(base_url: str) -> str:
    authority = _authority_of(base_url)
    if authority.startswith("["):
        return authority[: authority.index("]") + 1]
    return authority.rsplit(":", 1)[0] if ":" in authority else authority


def _invalid(message: str) -> GitError:
    return GitError(GitErrorCode.INVALID_ARGUMENT, message)


def _unrecognised(what: str) -> GitError:
    return GitError(GitErrorCode.UNKNOWN, f"GitLab answered {what} with a body this adapter does not recognise.")


def _number(number: object) -> int:
    if isinstance(number, bool):
        raise _invalid(f"A merge request number is a positive integer; got {number}.")
    try:
        return operator.index(cast(Any, number))
    except TypeError:
        raise _invalid("A merge request number is a positive integer.") from None


def _page_length(limit: object) -> int:
    """The `per_page` for a list call, held to what GitLab serves.

    A whole number written as a string counts as a number, because a limit often
    comes from a query string; anything else that is not a number is the default.
    """
    if isinstance(limit, str) and re.fullmatch(r"-?[0-9]+", limit):
        limit = float(limit)
    if isinstance(limit, bool) or not isinstance(limit, int | float) or limit != limit:
        return _DEFAULT_PAGE_LENGTH
    return int(max(_MIN_PAGE_LENGTH, min(_MAX_PAGE_LENGTH, limit)))


def _cursor(cursor: object) -> str:
    if isinstance(cursor, bool) or not isinstance(cursor, str | int) or _CURSOR.fullmatch(str(cursor)) is None:
        raise _invalid("A GitLab review cursor is the page number returned as nextCursor.")
    return str(cursor)


def _required(fields: dict[str, Any], key: str) -> str:
    value = fields.get(key)
    if not isinstance(value, str) or _php.trim(value) == "":
        raise _invalid(f"createReview needs a non-empty {key}.")
    return value


def _id(value: object) -> str:
    if not isinstance(value, str | int) or isinstance(value, bool):
        raise TypeError("id")
    return str(value)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("text")
    return value


def _map_review(item: object) -> Review:
    if not isinstance(item, dict):
        raise TypeError("review")
    state_name = item["state"]
    state: ReviewState
    if state_name == "merged":
        state = "merged"
    elif state_name == "opened":
        state = "open" if _php.falsy(item.get("draft", False)) else "draft"
    else:
        state = "closed"
    author = item.get("author")
    username = author.get("username") if isinstance(author, dict) else None
    number = item["iid"]
    if not isinstance(number, int) or isinstance(number, bool):
        raise TypeError("iid")
    return {
        "id": _id(item["id"]),
        "number": number,
        "title": _text(item["title"]),
        "state": state,
        "webUrl": _text(item["web_url"]),
        "sourceBranch": _text(item["source_branch"]),
        "targetBranch": _text(item["target_branch"]),
        "author": "unknown" if username is None else _text(username),
    }


def _map_commit(commit: object) -> ComparedCommit:
    if not isinstance(commit, dict):
        raise TypeError("commit")
    parents = commit.get("parent_ids")
    parents = [] if parents is None else parents
    if not isinstance(parents, list) or not all(isinstance(parent, str) for parent in parents):
        raise TypeError("parents")
    return {
        "id": _text(commit["id"]),
        "shortId": _text(commit["short_id"]),
        "parents": parents,
        "authorName": _text(commit["author_name"]),
        "authorEmail": _text(commit["author_email"]),
        "authoredAt": _text(commit["authored_date"]),
        "subject": _text(commit["title"]),
    }


def _map_pipeline(pipeline: object) -> CheckSummary:
    if not isinstance(pipeline, dict):
        raise TypeError("pipeline")
    identifier = _id(pipeline["id"])
    return {
        "id": identifier,
        "name": f"Pipeline #{identifier}",
        "state": _CHECK_STATES.get(_text(pipeline["status"]), "unknown"),
        "webUrl": pipeline.get("web_url"),
        "startedAt": pipeline.get("created_at"),
        "completedAt": pipeline.get("updated_at"),
    }
