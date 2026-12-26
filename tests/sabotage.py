"""Mutation sweep: break one rule at a time and require the suite to notice.

A mutation that SURVIVES (the suite still passes) is a gap in the suite. Many
of these are what the PHP or Node adapter does, or what plain Python does,
which is where a port drifts when nobody is looking.

    python tests/sabotage.py

Each file is restored in a `finally`. The suite's output goes to a file and the
verdict is read from the exit code, never through a pipe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "fancy_git_gitlab"

# (name, file, find, replace). `find` must occur exactly once.
MUTATIONS = [
    (
        "a malformed token is sent",
        "client.py",
        "if token is not None and (not isinstance(token, str) or _TOKEN_SHAPE.fullmatch(token) is None):",
        "if False:",
    ),
    (
        "a base URL with a backslash or space is accepted",
        "client.py",
        'if not isinstance(url, str) or url == "" or _UNSAFE_URL.search(url):',
        'if not isinstance(url, str) or url == "":',
    ),
    ("an http base URL is accepted", "client.py", 'if _php.lower(parts.scheme) != "https":', "if False:"),
    ("a base URL with credentials is accepted", "client.py", "    if parts.userinfo:\n", "    if False:\n"),
    (
        "any host name is accepted",
        "client.py",
        "if _HOSTNAME.fullmatch(host) is None and not (ipv6 is not None and _valid_ipv6(ipv6.group(1))):",
        "if False:",
    ),
    (
        "a base URL path with dot segments is accepted",
        "client.py",
        "if _ROOT_PATH.fullmatch(path) is None or _has_dot_segment(path[1:]):",
        "if _ROOT_PATH.fullmatch(path) is None:",
    ),
    ("an API URL is accepted as the base", "client.py", "if _API_URL.search(path):", "if False:"),
    (
        "an encoded dot segment passes the path check",
        "client.py",
        'and not _has_dot_segment(unquote(path, errors="replace"))',
        "and not _has_dot_segment(path)",
    ),
    ("a ref from another instance is served", "provider.py", "if theirs != self._client.base_url:", "if False:"),
    ("a link with userinfo is followed", "client.py", "and not theirs.userinfo", "and True"),
    ("a link to another host is followed", "client.py", "and _php.lower(theirs.host) == self._host", "and True"),
    ("a link over http is followed", "client.py", 'and _php.lower(theirs.scheme) == "https"', "and True"),
    ("a link outside the API root is followed", "client.py", "and theirs.path.startswith(prefix)", "and True"),
    ("a link with dot segments is followed", "client.py", "and _is_api_path(theirs.path[len(prefix) :])", "and True"),
    ("a link with a fragment is followed", "client.py", "and theirs.fragment is None", "and True"),
    (
        "a followed link keeps the server's spelling",
        "client.py",
        'return self._origin + theirs.path + (f"?{theirs.query}" if theirs.query else "")',
        "return link",
    ),
    (
        "every token is sent as PRIVATE-TOKEN",
        "client.py",
        "self._token_type.headers(self._token).items()",
        "TokenType.ACCESS_TOKEN.headers(self._token).items()",
    ),
    (
        "a network failure may echo the token",
        "client.py",
        "failure = scrub(str(error) or type(error).__name__, self._token)",
        "failure = str(error) or type(error).__name__",
    ),
    (
        "a network failure is chained",
        "client.py",
        "failure = scrub(str(error) or type(error).__name__, self._token)",
        "raise GitError(GitErrorCode.UNKNOWN, scrub(str(error), self._token))",
    ),
    (
        "an error body may echo the token",
        "client.py",
        '_CONTROL_RUN.sub(" ", scrub(message, token))',
        '_CONTROL_RUN.sub(" ", message)',
    ),
    (
        "a Content-Type may echo the token",
        "client.py",
        'kind = scrub(response.header("Content-Type") or "none", self._token)',
        'kind = response.header("Content-Type") or "none"',
    ),
    ("an error message is unbounded", "client.py", "_MESSAGE_BYTES: Final = 500", "_MESSAGE_BYTES: Final = 5000000"),
    (
        "an error message keeps its line breaks",
        "client.py",
        '_CONTROL_RUN.sub(" ", scrub(message, token))',
        "scrub(message, token)",
    ),
    (
        "an error body of any depth is read",
        "client.py",
        "_ERROR_BODY_DEPTH: Final = 32",
        "_ERROR_BODY_DEPTH: Final = 10**9",
    ),
    ("flatten repeats a line", "client.py", "                if line not in out:\n", "                if True:\n"),
    (
        "flatten names a numeric key",
        "client.py",
        "_php.string(text) if _php.is_int_key(key) else",
        "_php.string(text) if False else",
    ),
    ("a redirect is followed through as data", "client.py", "if 300 <= status < 400:", "if 301 <= status < 304:"),
    ("a POST is replayed after a 5xx", "client.py", 'if method != "GET" or answered < 500', "if answered < 500"),
    ("a GET is retried forever", "client.py", "or attempt >= self.GET_RETRIES:", "or attempt >= 99:"),
    (
        "every retry waits the same",
        "client.py",
        "self._sleep(self.RETRY_DELAY * attempt)",
        "self._sleep(self.RETRY_DELAY)",
    ),
    ("a walk has no page limit", "client.py", "if page >= max_pages:", "if False:"),
    (
        "an oversized Link header is parsed",
        "client.py",
        "if len(header) > GitLabClient.MAX_LINK_HEADER_LENGTH:",
        "if False:",
    ),
    (
        "a next page may be any text",
        "client.py",
        '_PAGE_NUMBER = re.compile(r"[1-9][0-9]{0,9}")',
        '_PAGE_NUMBER = re.compile(r".+")',
    ),
    (
        "a cursor may be any text",
        "provider.py",
        '_CURSOR = re.compile(r"[1-9][0-9]{0,9}")',
        '_CURSOR = re.compile(r".+")',
    ),
    ("NaN is JSON", "client.py", "parse_constant=_reject_constant", "parse_constant=float"),
    (
        "a body of any depth is read",
        "client.py",
        "return _NOT_JSON if _php.depth(data) >= limit else data",
        "return data",
    ),
    ("a blank body is not an empty answer", "client.py", 'if raw.strip(_ENDS.encode()) == b"":', 'if raw == b"":'),
    (
        "an empty object is not an empty list",
        "client.py",
        "if isinstance(self.data, dict) and self.data:",
        "if isinstance(self.data, dict):",
    ),
    (
        "Retry-After reads a negative wait",
        "client.py",
        "return max(0, int(at.timestamp()) - int(self._clock()))",
        "return int(at.timestamp()) - int(self._clock())",
    ),
    (
        "Retry-After ignores the clock",
        "client.py",
        "return max(0, int(at.timestamp()) - int(self._clock()))",
        "return max(0, int(at.timestamp()) - int(time.time()))",
    ),
    (
        "identify accepts any host",
        "provider.py",
        "if match is None or match[1] != _host_of(base_url):",
        "if match is None:",
    ),
    (
        "identify keeps the relative root in the owner",
        "provider.py",
        'if not owner.startswith(root + "/"):\n                return None\n            owner = owner[len(root) + 1 :]',
        "pass",
    ),
    ("identify names gitlab.com as a base URL", "provider.py", "if base_url != GITLAB_COM:", "if True:"),
    (
        "a draft is listed as all",
        "provider.py",
        'params["state"] = state if state in ("merged", "closed") else "opened"',
        'params["state"] = state',
    ),
    ("no state lists the open ones", "provider.py", 'if state is not None and state != "":', "if True:"),
    ("a draft opens ready to merge", "provider.py", 'if fields.get("draft") is True and', "if False and"),
    (
        "any draft value marks the title",
        "provider.py",
        'if fields.get("draft") is True and',
        'if fields.get("draft") and',
    ),
    ("a draft title is marked twice", "provider.py", ' and _DRAFT_TITLE.match(body["title"]) is None:', ":"),
    (
        "a draft mark is read anywhere",
        "provider.py",
        '_DRAFT_TITLE.match(body["title"])',
        '_DRAFT_TITLE.search(body["title"])',
    ),
    ("a draft mark is case-sensitive", "provider.py", "re.IGNORECASE | re.ASCII", "re.ASCII"),
    ("review number 0 is requested", "provider.py", "if number < 1:", "if number < 0:"),
    (
        "compare accepts a blank base",
        "provider.py",
        '_php.trim(base) == "" or _php.trim(head) == ""',
        'base == "" or head == ""',
    ),
    (
        "a draft merge request reads as open",
        "provider.py",
        'state = "open" if _php.falsy(item.get("draft", False)) else "draft"',
        'state = "open"',
    ),
    (
        "a manual pipeline is queued",
        "provider.py",
        '_CHECK_STATES.get(_text(pipeline["status"]), "unknown")',
        '_CHECK_STATES.get(_text(pipeline["status"]), "queued")',
    ),
    (
        "mergeable is always true",
        "provider.py",
        '"mergeable": data.get("merge_status") == "can_be_merged"',
        '"mergeable": True',
    ),
    ("the ref's base URL is dropped", "provider.py", 'if their_base is not None and their_base != "":', "if False:"),
    ("trim strips every space", "_php.py", "return value.strip(_TRIM)", "return value.strip()"),
    ("a boolean limit is a number", "provider.py", "if isinstance(limit, bool) or not", "if not"),
    ("a NaN limit is a number", "provider.py", "int | float) or limit != limit:", "int | float):"),
    (
        "a numeric string is not a number",
        "provider.py",
        'if isinstance(limit, str) and re.fullmatch(r"-?[0-9]+", limit):',
        "if False:",
    ),
    (
        "a limit is read from the start of a text",
        "provider.py",
        're.fullmatch(r"-?[0-9]+", limit):\n        limit = float(limit)',
        're.match(r"-?[0-9]+", limit):\n        limit = float(re.match(r"-?[0-9]+", limit)[0])',
    ),
    ("a limit has no most", "provider.py", "min(_MAX_PAGE_LENGTH, limit)", "limit"),
    (
        "a limit has no least",
        "provider.py",
        "int(max(_MIN_PAGE_LENGTH, min(_MAX_PAGE_LENGTH, limit)))",
        "int(min(_MAX_PAGE_LENGTH, limit))",
    ),
]


def run_suite() -> int:
    with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as log:
        path = log.name
    with open(path, "w", encoding="utf-8") as out:
        code = subprocess.call(
            [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"],
            cwd=ROOT,
            stdout=out,
            stderr=subprocess.STDOUT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
        )
    os.unlink(path)
    return code


def main() -> int:
    if run_suite() != 0:
        print("The unmutated suite fails; fix that before reading any mutation result.")
        return 1
    survived = []
    for name, file, find, replace in MUTATIONS:
        target = SRC / file
        original = target.read_bytes()
        source = original.decode("utf-8")
        if source.count(find) != 1:
            print(f"STALE  {name}: the text to mutate occurs {source.count(find)} times in {file}")
            survived.append(name)
            continue
        try:
            target.write_bytes(source.replace(find, replace).encode("utf-8"))
            code = run_suite()
        finally:
            target.write_bytes(original)
        # 1 is "tests failed". Anything else (a collection error) proves nothing.
        caught = code == 1
        print(f"{'caught' if caught else f'SURVIVED ({code})':8} {name}", flush=True)
        if not caught:
            survived.append(name)
    print(f"\n{len(MUTATIONS) - len(survived)} of {len(MUTATIONS)} mutations caught")
    return 1 if survived else 0


if __name__ == "__main__":
    raise SystemExit(main())
