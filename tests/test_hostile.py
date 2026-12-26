"""What a hostile server, remote or caller gets out of the adapter: never the token, never another host."""

from __future__ import annotations

import copy
import json
import pickle
import time
import traceback
from typing import Any

import pytest
from fancy_git import GitError, GitProvider, ProviderRegistry, supports_issues
from fancy_git.http import HttpResponse, TransportError
from fancy_git.testing import FakeTransport, UnexpectedRequest, json_response

from fancy_git_gitlab import GitLabClient, GitLabProvider, TokenType, normalize_base_url

# No recognisable shape, so fancy-git's generic redaction cannot stand in for the
# adapter's own removal of the exact token it holds.
TOKEN = "Zq7Lm2Vx9Pw4-opaque"
REF: Any = {"provider": "gitlab", "owner": "group/team", "name": "app"}
PROJECT = {"id": 42, "web_url": "https://gitlab.com/group/team/app", "default_branch": "main", "visibility": "private"}
MR = {
    "id": 9001,
    "iid": 7,
    "title": "T",
    "state": "opened",
    "web_url": "https://gitlab.com/group/team/app/-/merge_requests/7",
    "source_branch": "f",
    "target_branch": "main",
    "author": {"username": "ada"},
}
NEW_MR: Any = {"title": "T", "sourceBranch": "f", "targetBranch": "main"}
API = "https://gitlab.com/api/v4/projects/group%2Fteam%2Fapp/pipelines"


def pipeline(number: int) -> dict[str, Any]:
    return {"id": number, "status": "success"}


def provider(
    *answers: HttpResponse | Exception,
    token: Any = TOKEN,
    base_url: str = "https://gitlab.com",
    token_type: TokenType = TokenType.ACCESS_TOKEN,
    waits: list[float] | None = None,
    clock: Any = time.time,
) -> tuple[GitLabProvider, FakeTransport]:
    transport = FakeTransport(answers)
    sleep = (lambda _: None) if waits is None else waits.append
    client = GitLabClient(base_url, token, token_type, transport, sleep=sleep, clock=clock)
    return GitLabProvider(client), transport


def every_text(error: BaseException) -> str:
    """Everything an error can show: message, repr, args, chain, traceback and pickle."""
    parts = [str(error), repr(error), repr(error.args), "".join(traceback.format_exception(error))]
    parts += [repr(error.__cause__), repr(error.__context__), repr(pickle.loads(pickle.dumps(error)).__dict__)]
    return "\n".join(parts)


def caught(call: Any) -> GitError:
    with pytest.raises(GitError) as info:
        call()
    return info.value


def test_it_is_a_git_provider_without_issues() -> None:
    gitlab, _ = provider()
    assert isinstance(gitlab, GitProvider)
    assert not supports_issues(gitlab)
    assert ProviderRegistry().register(gitlab).get("gitlab") is gitlab


@pytest.mark.parametrize(
    ("token_type", "header", "value"),
    [
        (TokenType.ACCESS_TOKEN, "PRIVATE-TOKEN", TOKEN),
        (TokenType.OAUTH, "Authorization", f"Bearer {TOKEN}"),
        (TokenType.CI_JOB, "JOB-TOKEN", TOKEN),
    ],
)
def test_the_token_goes_in_its_own_header_and_nowhere_else(token_type: TokenType, header: str, value: str) -> None:
    gitlab, transport = provider(json_response(PROJECT), token_type=token_type)
    gitlab.repository(REF)
    [request] = transport.requests
    assert request.headers[header] == value
    assert [name for name, sent in request.headers.items() if TOKEN in sent] == [header]
    assert TOKEN not in request.url
    assert TOKEN not in repr(request) and TOKEN not in repr(gitlab)


def test_anonymous_sends_no_credential_header() -> None:
    gitlab, transport = provider(json_response(PROJECT), token=None)
    gitlab.repository(REF)
    assert set(transport.requests[0].headers) == {"Accept", "User-Agent"}


def test_the_client_is_never_pickled_or_copied_and_its_repr_hides_the_token() -> None:
    client = GitLabClient("https://gitlab.com", TOKEN, transport=FakeTransport())
    assert TOKEN not in repr(client) and "[REDACTED]" in repr(client)
    for attempt in (lambda: pickle.dumps(client), lambda: copy.copy(client), lambda: copy.deepcopy(client)):
        with pytest.raises(TypeError):
            attempt()


@pytest.mark.parametrize("token", ["", " ", "tok en", "tok\nen", "token\n", "\ttoken", "tök", "tok\x7f", 5])
def test_a_malformed_token_is_refused_before_anything_is_sent(token: Any) -> None:
    error = caught(lambda: provider(json_response(PROJECT), token=token))
    assert error.code.value == "invalid_argument"
    assert "Nothing was sent" in error.message


@pytest.mark.parametrize(
    "url",
    [
        "http://gitlab.com",
        "https://u:p@gitlab.com",
        f"https://{TOKEN}@gitlab.com",
        "https://gitlab.com?private_token=x",
        "https://gitlab.com#x",
        "https://gitlab.com\\@evil.example",
        "https://gitlab.com/%2e%2e",
        "https://gitlab.com/a/../b",
        "https://gitlab.com/api/v4",
        "https://gitlab.com\r\nX-Injected: 1",
        "https://evil.example。com",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "https://[::1",
        "https://gitlab.com:65536",
    ],
)
def test_a_base_url_that_could_send_the_token_elsewhere_is_refused_without_echoing_it(url: str) -> None:
    error = caught(lambda: normalize_base_url(url))
    assert error.code.value == "invalid_argument"
    assert TOKEN not in every_text(error)
    assert "u:p" not in error.message and "private_token" not in error.message


@pytest.mark.parametrize(
    ("owner", "name"),
    [("..", "app"), ("group", ".."), (".", "app"), ("group/..", "app"), ("", "app"), (" ", "app"), (None, "app")],
)
def test_a_project_that_would_leave_the_api_is_refused_before_a_request(owner: Any, name: str) -> None:
    gitlab, transport = provider(json_response(PROJECT))
    error = caught(lambda: gitlab.repository({"provider": "gitlab", "owner": owner, "name": name}))
    assert error.code.value == "invalid_argument"
    assert transport.requests == []


def test_an_encoded_dot_segment_is_encoded_again_and_stays_one_segment() -> None:
    gitlab, transport = provider(json_response(PROJECT))
    gitlab.repository({"provider": "gitlab", "owner": "%2e%2e", "name": "%2e%2e"})
    assert transport.requests[0].url == "https://gitlab.com/api/v4/projects/%252e%252e%2F%252e%252e"


@pytest.mark.parametrize("theirs", ["https://gitlab.example.com", "https://gitlab.com:8443", "https://gitlab.com/x"])
def test_a_ref_from_another_instance_never_gets_this_instances_token(theirs: str) -> None:
    gitlab, transport = provider(json_response(MR, 201))
    error = caught(lambda: gitlab.create_review({**REF, "baseUrl": theirs}, NEW_MR))
    assert error.code.value == "invalid_argument"
    assert transport.requests == []


@pytest.mark.parametrize("status", [301, 302, 303, 304, 307, 308])
def test_a_redirect_is_never_followed(status: int) -> None:
    gitlab, transport = provider(HttpResponse(status, {"Location": "https://evil.example/"}), json_response(PROJECT))
    error = caught(lambda: gitlab.repository(REF))
    assert error.exit_code == status
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "link",
    [
        "<https://evil.example/api/v4/projects/x/pipelines>; rel=next",
        "<http://gitlab.com/api/v4/x>; rel=next",
        "<https://gitlab.com:444/api/v4/x>; rel=next",
        "<https://gitlab.com.evil.example/api/v4/x>; rel=next",
        "<https://evil.example@gitlab.com/api/v4/x>; rel=next",
        "<https://gitlab.com@evil.example/api/v4/x>; rel=next",
        "<https://gitlab.com\\@evil.example/api/v4/x>; rel=next",
        "<https://gitlab.com/api/v4/x/..%2F..%2Fsecret>; rel=next",
        "<https://gitlab.com/api/v4/%2E%2E/x>; rel=next",
        "<https://gitlab.com/api/v4/x\t>; rel=next",
        "<//evil.example/api/v4/x>; rel=next",
        "</api/v4/x>; rel=next",
    ],
)
def test_a_pagination_link_outside_the_instance_api_is_never_followed(link: str) -> None:
    gitlab, transport = provider(json_response([pipeline(1)], headers={"Link": link}), json_response([pipeline(2)]))
    error = caught(lambda: gitlab.checks(REF, "abc"))
    assert "points outside https://gitlab.com/api/v4/" in error.message
    assert len(transport.requests) == 1


def test_a_followed_link_is_sent_to_this_instances_own_origin() -> None:
    gitlab, transport = provider(
        json_response([pipeline(1)], headers={"Link": "<https://GITLAB.COM:443/api/v4/x?cursor=b>; rel=next"}),
        json_response([pipeline(2)]),
    )
    assert len(gitlab.checks(REF, "abc")) == 2
    assert transport.requests[1].url == "https://gitlab.com/api/v4/x?cursor=b"
    assert transport.requests[1].headers["PRIVATE-TOKEN"] == TOKEN


def test_under_a_relative_root_a_link_must_stay_under_that_root() -> None:
    gitlab, transport = provider(
        json_response([pipeline(1)], headers={"Link": "<https://example.com/other/api/v4/x>; rel=next"}),
        base_url="https://example.com/gitlab",
    )
    caught(lambda: gitlab.checks(REF, "abc"))
    assert len(transport.requests) == 1


def test_an_oversized_link_header_is_an_error_not_a_short_list() -> None:
    gitlab, _ = provider(json_response([pipeline(1)], headers={"Link": "a" * 8193}))
    assert "longer than 8192" in caught(lambda: gitlab.checks(REF, "abc")).message


@pytest.mark.parametrize("link", ["<" * 8192, "<>" * 4096, "<a>;" * 2048, "<a>; rel" + ";" * 8184])
def test_the_link_parser_is_linear(link: str) -> None:
    gitlab, _ = provider(json_response([pipeline(1)], headers={"Link": link}))
    started = time.perf_counter()
    assert len(gitlab.checks(REF, "abc")) == 1
    assert time.perf_counter() - started < 0.5


def test_a_walk_stops_with_an_error_past_the_page_limit() -> None:
    pages = [json_response([pipeline(n)], headers={"X-Next-Page": str(n + 1)}) for n in range(1, 12)]
    gitlab, transport = provider(*pages)
    assert "more than 10 pages" in caught(lambda: gitlab.checks(REF, "abc")).message
    assert len(transport.requests) == 10
    client = GitLabClient("https://gitlab.com", TOKEN, transport=FakeTransport())
    assert caught(lambda: client.get_all("projects/x", max_pages=0)).code.value == "invalid_argument"


@pytest.mark.parametrize(
    "path", ["../x", "projects/../../x", "projects/%2e%2e/x", "x?y=1", "x#y", "/x", "x//y", "", "x\n"]
)
def test_the_client_refuses_a_path_that_is_not_plain_api_segments(path: str) -> None:
    client = GitLabClient("https://gitlab.com", TOKEN, transport=FakeTransport())
    assert caught(lambda: client.get(path)).code.value == "invalid_argument"


def test_a_network_failure_never_carries_the_token_or_a_chain() -> None:
    gitlab, _ = provider(TransportError(f"proxy said PRIVATE-TOKEN: {TOKEN} and {TOKEN}"))
    error = caught(lambda: gitlab.create_review(REF, NEW_MR))
    assert error.__cause__ is None and error.__context__ is None and error.__suppress_context__ is False
    assert TOKEN not in every_text(error)
    assert "[REDACTED]" in error.message


def test_a_network_failure_is_not_retried() -> None:
    gitlab, transport = provider(TransportError("down"), json_response(PROJECT))
    caught(lambda: gitlab.repository(REF))
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    "body",
    [
        {"message": f"echo {TOKEN}"},
        {"message": {"token": [TOKEN]}},
        {"error_description": f"bad {TOKEN}"},
        {"error": TOKEN},
    ],
)
def test_an_error_body_that_echoes_the_token_is_scrubbed(body: dict[str, Any]) -> None:
    gitlab, _ = provider(json_response(body, 422))
    error = caught(lambda: gitlab.repository(REF))
    assert TOKEN not in every_text(error)


def test_a_content_type_that_echoes_the_token_is_scrubbed() -> None:
    gitlab, _ = provider(HttpResponse(200, {"Content-Type": f"text/html; {TOKEN}"}, b"<html>"))
    assert TOKEN not in every_text(caught(lambda: gitlab.repository(REF)))


def test_an_error_message_is_bounded_and_on_one_line() -> None:
    gitlab, _ = provider(json_response({"message": "a\r\nb" + "x" * 5000}, 422))
    message = caught(lambda: gitlab.repository(REF)).message
    assert "\n" not in message and "\r" not in message
    assert message.endswith("…")
    assert len(message.split(": ", 1)[1].encode()) == 500 + len("…".encode())


def test_a_deeply_nested_body_is_handled_without_recursion() -> None:
    deep = b"[" * 200_000 + b"]" * 200_000
    gitlab, _ = provider(HttpResponse(200, {}, deep))
    assert "not JSON" in caught(lambda: gitlab.repository(REF)).message
    gitlab, _ = provider(HttpResponse(400, {}, deep))
    assert caught(lambda: gitlab.repository(REF)).message.endswith("400: Bad Request")


@pytest.mark.parametrize("body", [b"NaN", b'{"id": Infinity}', b"\xff\xfe", b'{"a":1,}'])
def test_what_php_cannot_decode_is_not_json_here_either(body: bytes) -> None:
    gitlab, _ = provider(HttpResponse(200, {}, body))
    assert "not JSON" in caught(lambda: gitlab.repository(REF)).message


def test_a_get_that_answers_5xx_is_retried_twice_with_growing_waits() -> None:
    waits: list[float] = []
    gitlab, transport = provider(*[json_response({}, 503)] * 3, json_response(PROJECT), waits=waits)
    caught(lambda: gitlab.repository(REF))
    assert len(transport.requests) == 3
    assert waits == [0.1, 0.2]


def test_a_post_is_never_replayed() -> None:
    waits: list[float] = []
    gitlab, transport = provider(json_response({}, 502), json_response(MR, 201), waits=waits)
    caught(lambda: gitlab.create_review(REF, NEW_MR))
    assert len(transport.requests) == 1 and waits == []


def test_a_retry_after_date_is_read_against_the_clock() -> None:
    gitlab, _ = provider(
        json_response({"message": "slow"}, 429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:30 GMT"}),
        clock=lambda: 1445412480.0,
    )
    assert caught(lambda: gitlab.repository(REF)).message.endswith("Retry after 30 seconds.")


@pytest.mark.parametrize("value", ["-1", "1.5", "tomorrow", "1e3", "١٢"])
def test_a_retry_after_that_is_neither_seconds_nor_a_date_is_not_a_wait(value: str) -> None:
    gitlab, _ = provider(json_response({"message": "slow"}, 429, headers={"Retry-After": value}))
    assert caught(lambda: gitlab.repository(REF)).message.endswith("GitLab did not say when to retry.")


@pytest.mark.parametrize("cursor", ["2\n", "٢", " 2", "2.0", True, 2.0, ["2"]])
def test_a_cursor_is_exactly_a_page_number(cursor: Any) -> None:
    gitlab, transport = provider(json_response([MR]))
    assert caught(lambda: gitlab.list_reviews(REF, {"cursor": cursor})).code.value == "invalid_argument"
    assert transport.requests == []


@pytest.mark.parametrize("header", ["2\x0c", "٢", "02", "12345678901", "-1"])
def test_a_next_page_header_that_is_not_a_page_number_is_dropped(header: str) -> None:
    gitlab, _ = provider(json_response([MR], headers={"X-Next-Page": header}))
    assert "nextCursor" not in gitlab.list_reviews(REF)


def test_values_are_query_encoded_and_cannot_add_parameters() -> None:
    gitlab, transport = provider(json_response({"commits": []}), json_response([]))
    gitlab.compare(REF, "a&private_token=x", "b#c")
    gitlab.checks(REF, "s&per_page=1")
    assert transport.requests[0].url.endswith("compare?from=a%26private_token%3Dx&to=b%23c&straight=false")
    assert transport.requests[1].url.endswith("pipelines?sha=s%26per_page%3D1&per_page=100")


@pytest.mark.parametrize(
    "body",
    [{"id": 1}, [1], {"id": [], "web_url": 1, "default_branch": None, "visibility": None}, {"web_url": "x"}],
)
def test_a_body_of_the_wrong_shape_is_an_error_not_a_crash(body: Any) -> None:
    gitlab, _ = provider(json_response(body))
    error = caught(lambda: gitlab.repository(REF))
    assert "does not recognise" in error.message


@pytest.mark.parametrize("items", [[{"state": "opened"}], ["x"], [None], [{**MR, "iid": "7"}]])
def test_a_review_list_of_the_wrong_shape_is_an_error(items: list[Any]) -> None:
    gitlab, _ = provider(json_response(items))
    assert "does not recognise" in caught(lambda: gitlab.list_reviews(REF)).message


@pytest.mark.parametrize("number", [0, -1, True, "7", 7.0, None])
def test_a_review_number_is_a_positive_integer(number: Any) -> None:
    gitlab, transport = provider(json_response(MR))
    assert caught(lambda: gitlab.get_review(REF, number)).code.value == "invalid_argument"
    assert transport.requests == []


def test_an_unplanned_request_is_not_swallowed() -> None:
    gitlab, _ = provider()
    with pytest.raises(UnexpectedRequest):
        gitlab.repository(REF)


def test_identify_never_claims_a_remote_on_another_host() -> None:
    gitlab, _ = provider(base_url="https://gitlab.example.com")
    for url in [
        "git@gitlab.example.com.evil.example:g/a.git",
        "https://evil.example/gitlab.example.com/g/a.git",
        "https://gitlab.example.com@evil.example/g/a.git",
        "git@GITLAB.EXAMPLE.COM:g/a.git",
    ]:
        assert gitlab.identify({"name": "origin", "fetchUrl": url}) is None
    assert gitlab.identify({"name": "origin", "fetchUrl": "git@gitlab.example.com:g/a.git"}) == {
        "provider": "gitlab",
        "owner": "g",
        "name": "a",
        "baseUrl": "https://gitlab.example.com",
    }


def test_a_create_body_is_json_with_only_the_fields_given() -> None:
    gitlab, transport = provider(json_response(MR, 201))
    gitlab.create_review(REF, {**NEW_MR, "draft": True})
    assert json.loads(transport.requests[0].body or b"") == {
        "source_branch": "f",
        "target_branch": "main",
        "title": "Draft: T",
    }
    assert transport.requests[0].headers["Content-Type"] == "application/json"


def test_an_empty_object_reads_as_an_empty_list_as_in_php() -> None:
    gitlab, _ = provider(json_response({}), json_response({}))
    assert gitlab.list_reviews(REF) == {"items": []}
    assert gitlab.checks(REF, "abc") == []


@pytest.mark.parametrize("before", range(500 - len(TOKEN), 501))
def test_the_cut_of_a_long_error_never_leaves_part_of_the_token(before: int) -> None:
    gitlab, _ = provider(json_response({"message": "." * before + TOKEN}, 404))
    assert TOKEN[:3] not in every_text(caught(lambda: gitlab.repository(REF)))


def test_an_absurd_number_in_a_header_is_not_a_crash() -> None:
    huge = "9" * 5000
    gitlab, _ = provider(json_response({}, 429, {"Retry-After": huge}))
    assert caught(lambda: gitlab.repository(REF)).code == "rate_limited"
    gitlab, _ = provider(json_response([], 200, {"X-Total": huge}))
    assert gitlab.list_reviews(REF)["items"] == []
    gitlab, _ = provider(json_response([], 200, {"Link": f'<https://gitlab.com:{huge}/api/v4/x>; rel="next"'}))
    caught(lambda: gitlab.checks(REF, "abc"))


def test_a_message_that_is_not_text_is_a_git_error() -> None:
    gitlab, _ = provider(json_response({"message": chr(0xD800)}, 404))
    caught(lambda: gitlab.repository(REF))


@pytest.mark.parametrize(
    ("limit", "sent"), [(float("inf"), 100), (float("-inf"), 1), (float("nan"), 30), (10**400, 100), ("9" * 5000, 100)]
)
def test_a_limit_json_cannot_write_is_still_held(limit: Any, sent: int) -> None:
    gitlab, transport = provider(json_response([]))
    gitlab.list_reviews(REF, {"limit": limit})
    assert transport.requests[0].url.endswith(f"per_page={sent}")
