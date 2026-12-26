"""A small first-party client for GitLab's REST API v4, over an injectable transport.

Three rules hold for every request, because every request carries a credential:

1. **It only goes to the configured instance.** The base URL is validated once
   (https, no userinfo, no query, no dot segments) and every path is checked
   before it is appended, so neither a caller-supplied project name nor a
   server-supplied pagination link can point a token somewhere else.
2. **Redirects are never followed.** GitLab's `PRIVATE-TOKEN` and `JOB-TOKEN`
   headers are credentials that generic redirect handling does not know about.
3. **The token never appears in a message.** Errors are built from GitLab's
   answer, the token is removed from anything a server or the network echoes,
   and nothing is chained onto a raised error.
"""

from __future__ import annotations

import email.utils
import enum
import json
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from ipaddress import IPv6Address
from typing import Any, Final, NoReturn
from urllib.parse import quote, unquote

from fancy_git import GitError, GitErrorCode
from fancy_git.http import HttpRequest, HttpResponse, HttpTransport, UrllibTransport, scrub

from . import _php

GITLAB_COM: Final = "https://gitlab.com"

_API_ROOT: Final = "/api/v4/"
_USER_AGENT: Final = "particle-academy/fancy-git-gitlab"
_TOKEN_SHAPE = re.compile(r"[\x21-\x7E]+")
_UNSAFE_URL = re.compile(r"[\x00-\x20\x7F\\]")
_SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*)://")
_HOSTNAME = re.compile(r"[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?(?:\.[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?)*")
_IPV6 = re.compile(r"\[([0-9a-f:.]+)\]")
_ROOT_PATH = re.compile(r"(?:/[A-Za-z0-9._~-]+)+")
_API_URL = re.compile(r"/api/v[0-9]+\Z", re.IGNORECASE)
_SEGMENT = r"(?:[A-Za-z0-9._~-]|%[0-9A-Fa-f]{2})+"
_API_PATH = re.compile(_SEGMENT + r"(?:/" + _SEGMENT + r")*")
_PAGE_NUMBER = re.compile(r"[1-9][0-9]{0,9}")
_CONTROL_RUN = re.compile(r"[\x00-\x1F\x7F]+")
_ENDS = " \t\n\r\0\x0b"

# GitLab nests an error body a little; anything this deep is not one of its shapes.
_ERROR_BODY_DEPTH: Final = 32
_BODY_DEPTH: Final = 512
_MESSAGE_BYTES: Final = 500


class TokenType(enum.StrEnum):
    """How a GitLab credential is presented. GitLab rejects a token sent under the wrong header."""

    #: Personal, project and group access tokens (`glpat-...`). Sent as `PRIVATE-TOKEN`.
    ACCESS_TOKEN = "access_token"
    #: An OAuth 2.0 access token. Sent as `Authorization: Bearer`.
    OAUTH = "oauth"
    #: A CI/CD job token. Sent as `JOB-TOKEN`; GitLab accepts it on few endpoints.
    CI_JOB = "ci_job"

    def headers(self, token: str) -> dict[str, str]:
        if self is TokenType.OAUTH:
            return {"Authorization": f"Bearer {token}"}
        if self is TokenType.CI_JOB:
            return {"JOB-TOKEN": token}
        return {"PRIVATE-TOKEN": token}


@dataclass(frozen=True, slots=True)
class GitLabResponse:
    """One decoded GitLab REST response. Deliberately carries no URLs.

    Offset pagination is a page NUMBER a caller sends back through `get()`;
    keyset pagination is walked inside `get_all()`, where the link is checked.
    """

    status: int
    data: dict[str, Any] | list[Any]
    next_page: str | None = None
    total: int | None = None
    describe: str = field(default="the request", repr=False)

    def items(self) -> list[Any]:
        # PHP decodes `{}` and `[]` to the same empty array, which is a list.
        if isinstance(self.data, dict) and self.data:
            raise GitError(
                GitErrorCode.UNKNOWN,
                f"GitLab answered {self.describe} with a JSON object where a list was expected.",
                self.status,
            )
        return list(self.data) if isinstance(self.data, list) else []


@dataclass(frozen=True, slots=True)
class _Url:
    scheme: str
    host: str
    port: int | None
    userinfo: bool
    path: str
    query: str | None
    fragment: str | None


def _parse(url: str) -> _Url | None:
    """`parse_url()` for an absolute URL, or None where PHP gives false or no host."""
    scheme = _SCHEME.match(url)
    if scheme is None:
        return None
    rest = url[scheme.end() :]
    end = min((i for i in (rest.find("/"), rest.find("?"), rest.find("#")) if i >= 0), default=len(rest))
    authority, tail = rest[:end], rest[end:]
    _, at, hostport = authority.rpartition("@")
    if hostport.startswith("["):
        close = hostport.find("]")
        if close < 0:
            return None
        host, after = hostport[: close + 1], hostport[close + 1 :]
        if after and not after.startswith(":"):
            return None
        port_text = after[1:]
    elif ":" in hostport:
        host, _, port_text = hostport.rpartition(":")
    else:
        host, port_text = hostport, ""
    port = None
    if port_text:
        if not _php.ctype_digit(port_text) or _php.to_int(port_text) > 65535:
            return None
        port = _php.to_int(port_text)
    if host == "":
        return None
    tail, hashed, fragment = tail.partition("#")
    path, asked, query = tail.partition("?")
    return _Url(scheme.group(1), host, port, bool(at), path, query if asked else None, fragment if hashed else None)


def _invalid(message: str) -> GitError:
    return GitError(GitErrorCode.INVALID_ARGUMENT, message)


def _has_dot_segment(path: str) -> bool:
    return any(segment in (".", "..") for segment in path.split("/"))


def _is_api_path(path: str) -> bool:
    """Checked on the DECODED path too, so `%2e%2e` and `..%2F..` are caught."""
    return _API_PATH.fullmatch(path) is not None and not _has_dot_segment(unquote(path, errors="replace"))


def normalize_base_url(url: str) -> str:
    """Validate an instance URL and return its canonical form.

    The URL is deliberately NOT echoed in an error: a rejected one may carry a password.
    """
    if not isinstance(url, str) or url == "" or _UNSAFE_URL.search(url):
        raise _invalid("The GitLab base URL is empty or contains whitespace, control characters or a backslash.")
    parts = _parse(url)
    if parts is None:
        raise _invalid("The GitLab base URL must be an absolute https URL, such as https://gitlab.example.com.")
    if _php.lower(parts.scheme) != "https":
        raise _invalid(
            "The GitLab base URL must use https. Over plain http the access token is readable by anything on the "
            "network path."
        )
    if parts.userinfo:
        raise _invalid("The GitLab base URL must not contain credentials. Pass the token as the token argument.")
    if parts.query is not None or parts.fragment is not None or "?" in url or "#" in url:
        raise _invalid("The GitLab base URL must not contain a query string or fragment.")

    host = _php.lower(parts.host)
    ipv6 = _IPV6.fullmatch(host)
    if _HOSTNAME.fullmatch(host) is None and not (ipv6 is not None and _valid_ipv6(ipv6.group(1))):
        raise _invalid("The GitLab base URL does not have a valid host name.")

    path = parts.path.rstrip("/")
    if path:
        if _ROOT_PATH.fullmatch(path) is None or _has_dot_segment(path[1:]):
            raise _invalid(
                "The GitLab base URL path may only be a relative URL root made of plain segments, such as /gitlab."
            )
        if _API_URL.search(path):
            raise _invalid(
                "Pass the GitLab INSTANCE URL (https://gitlab.example.com), not its API URL; /api/v4 is added for you."
            )
    port = "" if parts.port is None or parts.port == 443 else f":{parts.port}"
    return f"https://{host}{port}{path}"


def _valid_ipv6(text: str) -> bool:
    try:
        IPv6Address(text)
    except ValueError:
        return False
    return True


def project_path(owner: str, name: str) -> str:
    """The API path of a project, its whole namespace encoded ONCE as one segment."""
    if _php.trim(owner) == "" or _php.trim(name) == "":
        raise _invalid("A GitLab project needs a non-empty owner (namespace) and name.")
    return "projects/" + quote(f"{owner}/{name}", safe="")


class GitLabClient:
    """The endpoints the provider needs, and nothing else.

    `base_url` is the INSTANCE URL (`https://gitlab.example.com`, or
    `https://example.com/gitlab` under a relative URL root), not the API URL.
    `token` None sends anonymous requests, which GitLab answers for public
    projects only. `transport` sends the requests (`UrllibTransport()` when left
    out, with its timeout and response limit); `sleep` waits between retries and
    `clock` reads the time for a `Retry-After` date.
    """

    #: GitLab's own ceiling; it silently serves 100 for anything larger.
    MAX_PER_PAGE: Final = 100
    #: Longest pagination `Link` header parsed. A longer one is refused.
    MAX_LINK_HEADER_LENGTH: Final = 8 * 1024
    #: How many times a GET that answered 5xx is sent again. Never a POST.
    GET_RETRIES: Final = 2
    #: The wait before retry n is n times this, in seconds.
    RETRY_DELAY: Final = 0.1

    __slots__ = (
        "_base_url",
        "_clock",
        "_host",
        "_origin",
        "_path",
        "_port",
        "_sleep",
        "_token",
        "_token_type",
        "_transport",
    )

    def __init__(
        self,
        base_url: str = GITLAB_COM,
        token: str | None = None,
        token_type: TokenType = TokenType.ACCESS_TOKEN,
        transport: HttpTransport | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._base_url = normalize_base_url(base_url)
        # Visible ASCII only: rules out a blank variable, which would send anonymous
        # requests a private project answers with a misleading 404, and a CR/LF.
        if token is not None and (not isinstance(token, str) or _TOKEN_SHAPE.fullmatch(token) is None):
            raise _invalid(
                "The GitLab token is blank or contains whitespace or control characters, which no GitLab token "
                "does. Nothing was sent."
            )
        self._token = token
        self._token_type = TokenType(token_type)
        self._transport: HttpTransport = UrllibTransport() if transport is None else transport
        self._sleep = sleep
        self._clock = clock
        parts = _parse(self._base_url)
        assert parts is not None
        self._host = parts.host
        self._port = parts.port
        self._path = parts.path
        self._origin = self._base_url[: len(self._base_url) - len(parts.path)]

    @property
    def base_url(self) -> str:
        return self._base_url

    def __repr__(self) -> str:
        token = None if self._token is None else "[REDACTED]"
        return f"GitLabClient(base_url={self._base_url!r}, token_type={self._token_type.value!r}, token={token!r})"

    def __reduce__(self) -> NoReturn:
        raise TypeError("GitLabClient holds a credential and is never pickled. Build it where it is used.")

    def __copy__(self) -> NoReturn:
        raise TypeError("GitLabClient holds a credential and is never copied.")

    def __deepcopy__(self, memo: object) -> NoReturn:
        raise TypeError("GitLabClient holds a credential and is never copied.")

    def get(self, path: str, query: Mapping[str, Any] | None = None) -> GitLabResponse:
        response, data = self._exchange("GET", self._url(path, query or {}))
        total = _php.trim(response.header("X-Total"))
        return GitLabResponse(
            response.status,
            data,
            _next_page_number(response),
            _php.to_int(total) if _php.ctype_digit(total) else None,
            f"GET {path}",
        )

    def post(self, path: str, body: Mapping[str, Any]) -> GitLabResponse:
        response, data = self._exchange("POST", self._url(path), dict(body))
        return GitLabResponse(response.status, data, describe=f"POST {path}")

    def get_all(self, path: str, query: Mapping[str, Any] | None = None, max_pages: int = 10) -> list[Any]:
        """Every item of a paginated collection, or an error past `max_pages`.

        Follows `X-Next-Page`, rebuilding the request against this instance from the
        page number; otherwise a `Link: rel="next"`, which must point back inside
        this instance's API before it is followed. Never a truncated list that
        reads as complete.
        """
        if max_pages < 1:
            raise _invalid("getAll needs a page limit of at least 1.")
        params = dict(query or {})
        params.setdefault("per_page", self.MAX_PER_PAGE)
        url = self._url(path, params)
        items: list[Any] = []
        page = 1
        while True:
            response, data = self._exchange("GET", url)
            items.extend(GitLabResponse(response.status, data, describe=f"GET {path}").items())
            following = _next_page_number(response)
            if following is not None:
                next_url = self._url(path, {**params, "page": following})
            else:
                link = _next_link(response)
                if link is None:
                    return items
                next_url = self._own_link(link, f"GET {path}")
            if page >= max_pages:
                raise GitError(
                    GitErrorCode.UNKNOWN,
                    f"GitLab has more than {max_pages} pages of GET {path}. Stopped there rather than return a "
                    "list that reads as complete.",
                )
            url = next_url
            page += 1

    # ------------------------------------------------------------------

    def _url(self, path: str, query: Mapping[str, Any] | None = None) -> str:
        if not isinstance(path, str) or not _is_api_path(path):
            raise _invalid(
                "A GitLab API path must be relative to /api/v4/, made of plain or percent-encoded segments, with "
                "no dot segments, query or fragment."
            )
        query_string = _php.build_query(dict(query or {}))
        return self._base_url + _API_ROOT + path + ("" if query_string == "" else "?" + query_string)

    def _describe(self, url: str) -> str:
        parts = _parse(url)
        path = "" if parts is None else parts.path
        prefix = self._path + _API_ROOT
        return path[len(prefix) :] if path.startswith(prefix) else path

    def _exchange(self, method: str, url: str, json_body: dict[str, Any] | None = None) -> tuple[HttpResponse, Any]:
        what = f"{method} {self._describe(url)}"
        headers = {"Accept": "application/json", "User-Agent": _USER_AGENT}
        body = None
        if json_body is not None:
            encoded = _encode(json_body)
            if encoded is None:
                raise _invalid(f"The body for {what} cannot be encoded as JSON.")
            body = encoded
            headers["Content-Type"] = "application/json"
        if self._token is not None:
            for name, value in self._token_type.headers(self._token).items():
                headers.setdefault(name, value)
        request = HttpRequest(method, url, headers, body)

        # A GET that answers 5xx is idempotent and retried; a POST never is,
        # because GitLab may already hold what it created.
        attempt = 0
        while True:
            failure = None
            try:
                response = self._transport.send(request)
            except Exception as error:
                # The message only, raised below and outside this handler, so the
                # exception (whose request may carry the header) is not chained.
                failure = scrub(str(error) or type(error).__name__, self._token)
            if failure is not None:
                raise GitError(GitErrorCode.UNKNOWN, f"GitLab request {what} could not be completed: {failure}")
            answered = response.status
            if method != "GET" or answered < 500 or answered > 599 or attempt >= self.GET_RETRIES:
                break
            attempt += 1
            self._sleep(self.RETRY_DELAY * attempt)

        status = response.status
        if 300 <= status < 400:
            raise GitError(
                GitErrorCode.UNKNOWN,
                f"GitLab answered {what} with a {status} redirect. It was not followed, because the request "
                "carries a credential and a redirect can lead anywhere. Set the base URL to the instance's "
                "canonical https address.",
                status,
            )
        if status >= 400:
            raise self._http_error(what, response)

        raw = response.body
        if raw.strip(_ENDS.encode()) == b"":
            return response, []
        data = _decode(raw, _BODY_DEPTH)
        if data is _NOT_JSON:
            kind = scrub(response.header("Content-Type") or "none", self._token)
            raise GitError(
                GitErrorCode.UNKNOWN,
                f"GitLab answered {what} with a {status} that is not JSON (Content-Type: {kind}). Check that the "
                "base URL is the GitLab instance itself, not a sign-in page or a proxy in front of it.",
                status,
            )
        if not isinstance(data, dict | list):
            raise GitError(
                GitErrorCode.UNKNOWN, f"GitLab answered {what} with JSON that is neither an object nor a list.", status
            )
        return response, data

    def _http_error(self, what: str, response: HttpResponse) -> GitError:
        status = response.status
        code = _STATUS_CODES.get(status, GitErrorCode.UNKNOWN)
        message = f"GitLab answered {what} with {status}: " + _error_message(response, self._token)
        if status == 429:
            retry = self._retry_after(response)
            message += ". GitLab did not say when to retry." if retry is None else f". Retry after {retry} seconds."
        return GitError(code, message, status)

    def _retry_after(self, response: HttpResponse) -> int | None:
        """Seconds, or an HTTP date. PHP's strtotime() reads far more; nothing else is a wait."""
        value = _php.trim(response.header("Retry-After"))
        if value == "":
            return None
        if _php.ctype_digit(value):
            return _php.to_int(value)
        try:
            at = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
        if at.tzinfo is None:
            return None
        return max(0, int(at.timestamp()) - int(self._clock()))

    def _own_link(self, link: str, what: str) -> str:
        """A server-supplied link, followed only if it points back inside this instance's API.

        What is sent is rebuilt from this instance's own origin and the link's path
        and query, so nothing of the server's spelling of the host reaches the wire.
        """
        theirs = None if _UNSAFE_URL.search(link) else _parse(link)
        prefix = self._path + _API_ROOT
        own = (
            theirs is not None
            and _php.lower(theirs.scheme) == "https"
            and not theirs.userinfo
            and theirs.fragment is None
            and _php.lower(theirs.host) == self._host
            and (theirs.port if theirs.port is not None else 443) == (self._port if self._port is not None else 443)
            and theirs.path.startswith(prefix)
            and _is_api_path(theirs.path[len(prefix) :])
        )
        if not own or theirs is None:
            raise GitError(
                GitErrorCode.UNKNOWN,
                f"GitLab's pagination link for {what} points outside {self._base_url}/api/v4/. It was not "
                "followed, because the request carries a credential.",
            )
        return self._origin + theirs.path + (f"?{theirs.query}" if theirs.query else "")


_STATUS_CODES: Final = {
    401: GitErrorCode.AUTH,
    403: GitErrorCode.AUTH,
    404: GitErrorCode.NOT_FOUND,
    405: GitErrorCode.UNSUPPORTED,
    409: GitErrorCode.CONFLICT,
    400: GitErrorCode.INVALID_ARGUMENT,
    422: GitErrorCode.INVALID_ARGUMENT,
    429: GitErrorCode.RATE_LIMITED,
}

_NOT_JSON: Final = object()


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(name)


def _decode(raw: bytes, limit: int) -> Any:
    """`json_decode($raw, true, $limit)`, or `_NOT_JSON` where PHP would throw."""
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _NOT_JSON
    return _NOT_JSON if _php.depth(data) >= limit else data


def _encode(body: dict[str, Any]) -> bytes | None:
    try:
        return json.dumps(body, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        return None


def _error_message(response: HttpResponse, token: str | None) -> str:
    """GitLab's error body, in the three shapes it uses; without the token, bounded and on one line."""
    fallback = scrub(response.reason or "no reason given", token)
    content = _decode(response.body, _ERROR_BODY_DEPTH)
    if not isinstance(content, dict | list):
        return fallback
    found = content.get("message") if isinstance(content, dict) else None
    if isinstance(found, str):
        message = found
    elif isinstance(found, dict | list):
        message = _flatten(found)
    elif isinstance(content, dict) and isinstance(content.get("error_description"), str):
        message = content["error_description"]
    elif isinstance(content, dict) and isinstance(content.get("error"), str):
        message = content["error"]
    else:
        message = fallback
    encoded = _CONTROL_RUN.sub(" ", scrub(message, token)).encode("utf-8", errors="replace")
    if len(encoded) > _MESSAGE_BYTES:
        return encoded[:_MESSAGE_BYTES].decode("utf-8", errors="replace") + "…"
    return encoded.decode("utf-8")


def _flatten(messages: dict[str, Any] | list[Any]) -> str:
    """`{"title": ["can't be blank"]}` becomes `"title" can't be blank`."""
    pairs = messages.items() if isinstance(messages, dict) else enumerate(messages)
    out: list[str] = []
    for key, value in pairs:
        texts = list(value.values()) if isinstance(value, dict) else value if isinstance(value, list) else [value]
        for text in texts:
            if isinstance(text, str | int | float | bool):
                line = _php.string(text) if _php.is_int_key(key) else f'"{key}" {_php.string(text)}'
                if line not in out:
                    out.append(line)
    return ", ".join(out)


def _next_page_number(response: HttpResponse) -> str | None:
    following = _php.trim(response.header("X-Next-Page"))
    return following if _PAGE_NUMBER.fullmatch(following) else None


def _next_link(response: HttpResponse) -> str | None:
    """The `rel="next"` target of a `Link` header (RFC 8288), or None.

    Linear by construction: find / slice / split only. A header longer than
    `MAX_LINK_HEADER_LENGTH` is refused with an error rather than ignored,
    because ignoring it would end the walk early.
    """
    header = response.header("Link")
    if header == "":
        return None
    if len(header) > GitLabClient.MAX_LINK_HEADER_LENGTH:
        raise GitError(
            GitErrorCode.UNKNOWN,
            f"GitLab sent a pagination Link header longer than {GitLabClient.MAX_LINK_HEADER_LENGTH} characters. "
            "It was not parsed, and the list was not returned, because it may be incomplete.",
            response.status,
        )
    length = len(header)
    start = 0
    while True:
        opening = header.find("<", start)
        if opening < 0:
            return None
        closing = header.find(">", opening + 1)
        if closing < 0:
            return None
        target = header[opening + 1 : closing]
        end = header.find(",", closing + 1)
        if end < 0:
            end = length
        params = header[closing + 1 : end]
        if not params.lstrip(_ENDS).startswith(";"):
            start = closing + 1
            continue
        for param in params.split(";")[1:]:
            equals = param.find("=")
            if equals < 0 or _php.lower(_php.trim(param[:equals])) != "rel":
                continue
            value = _php.trim(param[equals + 1 :])
            if value.startswith('"'):
                value = value[1:]
            quote_at = value.find('"')
            if quote_at >= 0:
                value = value[:quote_at]
            if "next" in _php.split_whitespace(_php.lower(_php.trim(value))):
                return target
            break
        start = end
