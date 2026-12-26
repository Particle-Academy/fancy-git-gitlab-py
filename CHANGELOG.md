# Changelog

All notable changes to `fancy-git-gitlab` (the Python twin) are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Pre-1.0: breaking changes land in MINOR releases.** Read this file before
> upgrading a minor.

## [Unreleased]

## [0.1.0] - 2026-12-26

First release.

### Added

- **`GitLabProvider`**, fancy-git's `GitProvider` for GitLab.com and
  Self-Managed: `identify`, `repository`, `list_reviews`, `get_review`,
  `create_review`, `compare` and `checks`.
- **`GitLabClient`** over an injectable `fancy_git.http` transport, with
  `TokenType` (access token, OAuth, CI job token), `normalize_base_url()` and
  `project_path()`.
- **Lists:** `list_reviews` with no `state` lists every state; `open` and `draft` list
  the open ones. `limit` is held to 1 to 100; one that is not a number is the
  default, 30.
- **Drafts:** `create_review` with `"draft": True` prefixes the title with `Draft: `,
  which is where GitLab reads it, unless the title is already marked.
- **Parity as a test:** 378 cases written by running
  `particle-academy/fancy-git-gitlab` 0.4.0, and a 63-mutation sweep.

### Security

The rules of the PHP and Node adapters:

- The token goes only to the configured instance: no redirect is followed, and a
  pagination link is followed only inside this instance's API.
- A ref identified against another instance is refused.
- A base URL must use `https`, with no credentials, query or fragment. Anything else
  raises `invalid_argument` before a request, and the message does not repeat the URL.
- The token is removed from every message, and nothing is chained onto an error.

### Dependencies

- **Runtime:** `fancy-git-core` `>=0.1.0,<2.0` (fancy-git's name on PyPI, imported as
  `fancy_git`). Nothing else; the HTTP client is the standard library's.
- **Development:** `pytest`, `ruff` and `mypy`, as in every Python package of the
  kit.
