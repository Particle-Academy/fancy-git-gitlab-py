# Contributing to fancy-git-gitlab (Python)

Notes for anyone, human or agent, working ON this package's code. How to USE the
package is in [AGENTS.md](./AGENTS.md); what it is, is in [README.md](./README.md).
`CLAUDE.md` is a symlink to this file, so Claude Code reads these notes when it
works in this repo.

The Python twin of `particle-academy/fancy-git-gitlab` (PHP, the reference) and
`@particle-academy/fancy-git-gitlab` (Node). Process rules live in the
envelope's `RULES.md` and are not repeated here.

## Where things are

- `src/fancy_git_gitlab/client.py`: `GitLabClient`, `GitLabResponse`,
  `TokenType`, `normalize_base_url()` and `project_path()`. Every request, every
  URL check, the retry, the error messages and the `Link` parser.
- `provider.py`: `GitLabProvider`, the mapping onto fancy-git's contract.
- `_php.py`: `trim()`, `(int)`, `(string)`, `ctype_digit()`, PHP array keys
  and `json_decode` depth, for the places they reach the output.
- `scripts/generate_fixtures.php` writes `tests/fixtures/php-reference.json`.

## Commands

```bash
pip install -e . --group dev
python -m pytest
python -m ruff check . && python -m ruff format --check .
python -m mypy
python tests/sabotage.py
```

This installs the published `fancy-git-core`, which is what CI and a consumer get.
Test against that, not a checkout of fancy-git-py.

## Invariants a change must keep

- **PHP is the reference.** Where the Node twin disagrees, follow PHP.
- **Never write an expected value of `php-reference.json` by hand or from this
  port.** Add the input to the generator, run it against a PHP checkout with
  `vendor/`, and commit both files:

  ```bash
  php scripts/generate_fixtures.php ../fancy-git-gitlab-php
  ```

  The file records the PHP commit and the fancy-git version it ran with.
- **The token goes to the configured instance and nowhere else.** No redirect is
  followed, a pagination link is checked and then rebuilt on this instance's
  origin, and every message that can carry server or network text goes through
  `scrub()` before `GitError` redacts it again.
- **Nothing is chained.** Errors are raised outside `except` blocks, so
  `__cause__` and `__context__` stay empty.
- **Parsers of server text are linear.** The `Link` parser uses `find` and
  slices only; the body depth check is iterative.

## Where this port leaves PHP, on purpose

Each one is a named row in `tests/test_php_reference.py`, or a test in
`tests/test_hostile.py`.

- `Retry-After` is seconds or an HTTP date. PHP's `strtotime()` also reads
  `-1` (as a time zone: "retry after 3600 seconds") and `1.5` (as 01:05 today).
- An empty 200 body for a project is an error. PHP returns a repository with
  an empty id and null fields.
- `identify` keeps an owner or name of `"0"`, which PHP's `array_filter()`
  drops.
- Patterns anchor at the true end of the string. PHP's `$` also matches before a
  final newline, so it accepts a cursor ending in `\n`.
- A body of the wrong shape raises `GitError`. PHP emits warnings and returns
  nulls, or throws a `TypeError`.

Where Node differs from PHP, this port has PHP's answer: Node leaves out keys that
are null.

## Mutations

`tests/sabotage.py` applies 63 mutations to the rules that matter (where the
token goes, what errors carry, retries, pagination, decoding and the mapping)
and runs the suite against each. Every one must be caught. Add a mutation with
every new rule.
