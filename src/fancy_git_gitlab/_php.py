"""The PHP conversions that reach the output. Python's own versions differ."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

_TRIM = " \t\n\r\0\x0b"
_INT_KEY = re.compile(r"0|-?[1-9][0-9]*")
_WHITESPACE = re.compile(r"[ \t\n\x0b\f\r]+")


def falsy(value: object) -> bool:
    """PHP's truthiness, negated: null, false, 0, 0.0, "", "0" and an empty array."""
    if value is None or value is False:
        return True
    if isinstance(value, int | float):
        return value == 0
    if isinstance(value, str):
        return value in ("", "0")
    if isinstance(value, list | dict):
        return len(value) == 0
    return False


def trim(value: str) -> str:
    """`trim()` with PHP's default characters."""
    return value.strip(_TRIM)


def lower(value: str) -> str:
    """`strtolower()`: ASCII letters only."""
    return value.translate(_LOWER)


_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def split_whitespace(value: str) -> list[str]:
    """`preg_split('/\\s+/', $value)`, which keeps empty ends."""
    return _WHITESPACE.split(value)


def ctype_digit(value: str) -> bool:
    """`ctype_digit()` on a string: one or more ASCII digits, nothing else."""
    return value != "" and value.isascii() and value.isdigit()


def to_int(digits: str) -> int:
    """`(int)` on a run of digits: held at PHP's largest integer, and 0 for one past every float."""
    value = float(digits)
    if value == float("inf"):
        return 0
    if value >= 2**63:
        return 2**63 - 1
    return int(digits.lstrip("0") or "0")


def string(value: object) -> str:
    """`(string)` for a scalar."""
    if isinstance(value, bool):
        return "1" if value else ""
    if value is None:
        return ""
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    return str(value)


def is_int_key(key: object) -> bool:
    """Whether PHP holds this array key as an int: `"0"` and `"12"` are, `"012"` is not."""
    if isinstance(key, int) and not isinstance(key, bool):
        return True
    return isinstance(key, str) and _INT_KEY.fullmatch(key) is not None and -(2**63) <= int(key) < 2**63


def depth(value: object) -> int:
    """How deeply arrays nest, as `json_decode`'s depth counts it, less one.

    `json_decode($json, true, $limit)` fails when this is `$limit` or more.
    Iterative, so a hostile body cannot exhaust the stack.
    """
    deepest = 0
    stack: list[tuple[object, int]] = [(value, 0)]
    while stack:
        item, level = stack.pop()
        if isinstance(item, dict):
            children: list[object] = list(item.values())
        elif isinstance(item, list):
            children = list(item)
        else:
            continue
        deepest = max(deepest, level + 1)
        stack.extend((child, level + 1) for child in children)
    return deepest


def build_query(query: dict[str, Any]) -> str:
    """`http_build_query($query, '', '&', PHP_QUERY_RFC3986)` for scalar values."""
    pairs = []
    for key, value in query.items():
        if value is None:
            continue
        text = str(int(value)) if isinstance(value, bool) else str(value)
        pairs.append(f"{quote(key, safe='')}={quote(text, safe='')}")
    return "&".join(pairs)
