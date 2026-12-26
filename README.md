# fancy-git-gitlab

**GitLab.com and Self-Managed adapter for [fancy-git](https://github.com/Particle-Academy/fancy-git-py).**
Merge requests, comparisons and pipelines behind fancy-git's normalized
`GitProvider` contract, so the same code works against GitHub, GitLab and
Bitbucket.

Python twin of `particle-academy/fancy-git-gitlab` (PHP) and
`@particle-academy/fancy-git-gitlab` (Node). Standard library only, fully typed,
with the HTTP transport injectable.

```python
from fancy_git_gitlab import GitLabProvider

gitlab = GitLabProvider.with_token(token, "https://gitlab.example.com")

ref = gitlab.identify({"name": "origin", "fetchUrl": "git@gitlab.example.com:group/app.git"})
page = gitlab.list_reviews(ref, {"state": "open", "limit": 20})
gitlab.checks(ref, "a1b2c3d")  # every pipeline for the commit, all pages
```

<!-- fancy-agents-note:start -->
> **For agents.** This package is not listed on the Fancy MCP catalog server
> yet. The server, `https://ui.particle.academy/mcp` (streamable HTTP, no API key; MCP id
> `fancy-ui`), lists the released Fancy packages with install commands and
> docs. How an agent installs and uses this package is in [AGENTS.md](https://github.com/Particle-Academy/fancy-git-gitlab-py/blob/main/AGENTS.md).
<!-- fancy-agents-note:end -->

## Install

```bash
pip install fancy-git-gitlab
```

Python 3.11 or newer. The only dependency is `fancy-git-core`, which is what
PyPI calls fancy-git; the import is `fancy_git`.

## Where the token can go

Every request carries a credential, so:

| Route away from the instance | What happens here |
|---|---|
| A base URL over http, with userinfo, a query, a backslash, dot segments or an `/api/v4` suffix | refused, and the URL is not echoed |
| A project path with `.` or `..` segments, encoded or not | refused before a request |
| A ref whose `baseUrl` names another instance | refused before a request |
| Any 3xx answer | never followed |
| A pagination `Link` to another host, port, scheme, userinfo or outside `/api/v4/` | never followed; a followed link is rebuilt on this instance's own origin |
| A `Link` header over 8 KiB | an error, not a short list; parsing is linear |
| A token with whitespace or control characters | refused before anything is sent |
| A server, proxy or network error that echoes the token | the token is removed; nothing is chained |

A GET answering 5xx is retried twice (0.1 s, then 0.2 s); a POST is never
replayed. The default transport (`fancy_git.http.UrllibTransport`) has a
timeout and a response limit, both configurable.

## Parity

The suite replays 378 cases written by running the PHP adapter (318 provider
calls, 48 base URLs, 12 project paths) and asserts the same requests, results,
error codes and messages. Where this port departs from PHP, the departure is a
named row in the test, not a skipped one.

MIT.
