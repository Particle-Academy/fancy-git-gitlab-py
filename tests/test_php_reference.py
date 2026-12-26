"""Replays tests/fixtures/php-reference.json, written by running the PHP adapter.

Every expected value came out of `particle-academy/fancy-git-gitlab`. The rows
where this port departs from PHP on purpose are listed here, each mapping
written out by hand, never computed and never silently skipped.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from fancy_git import GitError
from fancy_git.http import HttpRequest, HttpResponse, TransportError
from fancy_git.testing import FakeTransport

from fancy_git_gitlab import GitLabClient, GitLabProvider, TokenType, normalize_base_url, project_path

REFERENCE = json.loads((Path(__file__).parent / "fixtures" / "php-reference.json").read_text(encoding="utf-8"))
ROWS: list[dict[str, Any]] = REFERENCE["rows"]
TOKEN: str = REFERENCE["token"]
WHAT = "GitLab answered GET projects/group%2Fteam%2Fapp with"

METHODS = {
    "identify": "identify",
    "repository": "repository",
    "listReviews": "list_reviews",
    "getReview": "get_review",
    "createReview": "create_review",
    "compare": "compare",
    "checks": "checks",
}
HEADERS = ("Accept", "Authorization", "Content-Type", "PRIVATE-TOKEN", "JOB-TOKEN", "User-Agent")


def answers(row: dict[str, Any]) -> list[HttpResponse | Exception]:
    queue: list[HttpResponse | Exception] = []
    for answer in row["responses"]:
        if "connect" in answer:
            queue.append(TransportError(answer["connect"]))
        else:
            # PHP writes headers [] when there are none. The reason phrase is the one
            # PHP's Response gave this status: an input, not an output.
            headers = answer["headers"] or {}
            queue.append(HttpResponse(answer["status"], headers, answer["body"].encode(), answer["reason"]))
    return queue


def replay(row: dict[str, Any]) -> tuple[Any, BaseException | None, list[HttpRequest], list[float]]:
    transport = FakeTransport(answers(row))
    waits: list[float] = []
    try:
        client = GitLabClient(
            row.get("baseUrl", "https://gitlab.com"),
            row.get("token", TOKEN),
            TokenType(row.get("tokenType", "access_token")),
            transport,
            sleep=waits.append,
        )
        result = getattr(GitLabProvider(client), METHODS[row["call"]])(*row["args"])
    except GitError as error:
        return None, error, transport.requests, waits
    return result, None, transport.requests, waits


def sent(request: HttpRequest) -> dict[str, Any]:
    return {
        "method": request.method,
        "url": request.url,
        "headers": {name: value for name, value in request.headers.items() if name in HEADERS},
        "json": None if request.body is None else json.loads(request.body),
    }


# PHP's error message -> this port's, where they differ on purpose.
MESSAGES = {
    # PHP's strtotime() reads "-1" as a time zone and "1.5" as 01:05 today. Neither is
    # a Retry-After value (RFC 9110: seconds, or an HTTP date), so the port says it
    # was not told. The "1.5" row depends on the hour the generator ran at.
    f"{WHAT} 429: slow. Retry after 3600 seconds.": f"{WHAT} 429: slow. GitLab did not say when to retry.",
    f"{WHAT} 429: slow. Retry after 0 seconds.|1.5": f"{WHAT} 429: slow. GitLab did not say when to retry.",
}


def message_key(row: dict[str, Any]) -> str:
    message: str = row["error"]["message"]
    after = row["responses"][0].get("headers") if row["responses"] else None
    if isinstance(after, dict) and after.get("Retry-After") == "1.5":
        return message + "|1.5"
    return message


def php_result(row: dict[str, Any]) -> Any:
    """PHP's answer, where array_filter() drops a "0" owner or name that the port keeps."""
    result = copy.deepcopy(row["result"])
    if row["call"] == "identify" and result is not None:
        match = row["args"][0]["fetchUrl"]
        if "owner" not in result and ":0/" in match:
            result = {"provider": "gitlab", "owner": "0", **{k: v for k, v in result.items() if k != "provider"}}
        if "name" not in result and match.endswith("/0"):
            result = {**result, "name": "0"}
    return result


def is_empty_body_repository(row: dict[str, Any]) -> bool:
    return (
        row["call"] == "repository"
        and "result" in row
        and row["result"].get("id") == ""
        and row["responses"][0]["body"].strip() == ""
    )


def test_the_reference_is_the_expected_size() -> None:
    assert len(ROWS) == 318
    assert len(REFERENCE["baseUrls"]) == 48
    assert len(REFERENCE["projectPaths"]) == 12
    assert len(REFERENCE["_source"]) == 40
    assert REFERENCE["_fancyGit"] == "v0.5.1"


@pytest.mark.parametrize("row", ROWS, ids=lambda row: f"{row['call']}")
def test_the_same_requests_and_answers_as_php(row: dict[str, Any]) -> None:
    result, error, requests, waits = replay(row)

    assert [sent(request) for request in requests] == row["requests"]
    retried = len(requests) - 1 if row["call"] != "checks" and len(requests) > 1 else 0
    assert waits == [0.1 * n for n in range(1, retried + 1)]
    if is_empty_body_repository(row):
        assert isinstance(error, GitError)
        assert error.code.value == "unknown"
        assert (
            error.message
            == "GitLab answered GET projects/group%2Fteam%2Fapp with a body this adapter does not recognise."
        )
    elif "result" in row:
        assert error is None
        assert result == php_result(row)
    else:
        assert row["error"]["class"] == "GitException"
        assert isinstance(error, GitError)
        assert error.code.value == row["error"]["code"]
        assert error.exit_code == row["error"]["exitCode"]
        assert error.message == MESSAGES.get(message_key(row), row["error"]["message"])


def test_the_rows_where_the_port_departs_from_php_are_the_known_ones() -> None:
    departures = []
    for row in ROWS:
        result, error, _, _ = replay(row)
        if "error" in row and (error is None or error.message != row["error"]["message"]):
            departures.append(message_key(row))
        if "result" in row and (error is not None or result != row["result"]):
            departures.append("empty body" if is_empty_body_repository(row) else "array_filter")
    expected = [
        f"{WHAT} 429: slow. Retry after 3600 seconds.",
        f"{WHAT} 429: slow. Retry after 0 seconds.|1.5",
        *["empty body"] * 2,
        *["array_filter"] * 2,
    ]
    assert sorted(departures) == sorted(expected)


@pytest.mark.parametrize("case", REFERENCE["baseUrls"], ids=lambda case: repr(case["url"]))
def test_base_urls_normalise_as_in_php(case: dict[str, Any]) -> None:
    if "result" in case:
        assert normalize_base_url(case["url"]) == case["result"]
    else:
        with pytest.raises(GitError) as caught:
            normalize_base_url(case["url"])
        assert caught.value.code.value == case["error"]["code"]
        assert caught.value.message == case["error"]["message"]


@pytest.mark.parametrize("case", REFERENCE["projectPaths"], ids=lambda case: repr((case["owner"], case["name"])))
def test_project_paths_encode_as_in_php(case: dict[str, Any]) -> None:
    if "result" in case:
        assert project_path(case["owner"], case["name"]) == case["result"]
    else:
        with pytest.raises(GitError) as caught:
            project_path(case["owner"], case["name"])
        assert caught.value.message == case["error"]["message"]
