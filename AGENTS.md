# Using fancy-git-gitlab (Python) — guide for agents

How an agent installs and uses this package in a consumer app. What the package
is, is in [README.md](./README.md). Notes for working ON this repo's code are in
[CONTRIBUTING.md](./CONTRIBUTING.md).

## Install

```bash
pip install fancy-git-gitlab
```

- Python `>=3.11`. Import name: `fancy_git_gitlab`.
- One dependency, `fancy-git-core` (`>=0.1.0,<2.0`): the PyPI name of fancy-git,
  imported as `fancy_git`. There is no `fancy-git` on PyPI.
- The twins are `particle-academy/fancy-git-gitlab` (Composer) and
  `@particle-academy/fancy-git-gitlab` (npm).

## Find it on the Fancy MCP server

Not listed on the Fancy MCP catalog server
(`https://ui.particle.academy/mcp`, MCP id `fancy-ui`) yet; it appears there
once published. Look for it later with `search-backend-packages` (stack
`python`).

## API essentials

- `GitLabProvider.with_token(token, base_url="https://gitlab.com", *,
  token_type=TokenType.ACCESS_TOKEN, transport=None, sleep=None)`, or
  `GitLabProvider(GitLabClient(base_url, token, token_type, transport, *,
  sleep=time.sleep, clock=time.time))`.
- `base_url` is the INSTANCE URL (`https://gitlab.example.com`, or
  `https://example.com/gitlab` under a relative URL root), never the `/api/v4`
  URL. `token=None` is anonymous: public projects only.
- `TokenType.ACCESS_TOKEN` sends `PRIVATE-TOKEN`, `OAUTH` sends
  `Authorization: Bearer`, `CI_JOB` sends `JOB-TOKEN` (GitLab accepts a job
  token on few endpoints).
- The `GitProvider` methods: `identify(remote)`, `repository(ref)`,
  `list_reviews(ref, query)`, `get_review(ref, number)`,
  `create_review(ref, input)`, `compare(ref, base, head)`,
  `checks(ref, revision)`. Results are the TypedDicts in `fancy_git`, with
  camelCase keys. Issues are not part of this adapter.
- Failures raise `fancy_git.GitError` with `code` (`auth`, `not_found`,
  `rate_limited`, `invalid_argument`, `conflict`, `unsupported`, `unknown`) and
  `exit_code` (the HTTP status, or 0).
- Tests: pass `fancy_git.testing.FakeTransport([...])` as the transport and
  `sleep=lambda _: None`.

## Traps

- `list_reviews` cursors are page numbers as strings (`nextCursor`). Anything
  else is refused, not ignored.
- `list_reviews` with no `state` lists every state; `open` and `draft` list the open
  ones. `limit` is held to 1 to 100 (default 30).
- `create_review` with `"draft": True` marks the merge request as a draft by
  prefixing its title with `Draft: `.
- `checks` walks every page (10 at most) and raises rather than return a list
  that may be incomplete.
- A ref keeps the instance it was identified against in `baseUrl`. Hand it to a
  provider for another instance and it is refused, so a token never reaches a
  project of the same name elsewhere.
- `compare` reports `behindBy` as 0: GitLab's compare endpoint does not say.
