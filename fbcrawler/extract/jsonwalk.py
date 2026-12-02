"""Generic helpers to search Facebook's deeply nested JSON without hard-coding paths.

Facebook's response shapes change often; searching by __typename / key is far more robust.
"""
from __future__ import annotations

from typing import Any, Iterator


def iter_dicts(obj: Any) -> Iterator[dict]:
    """Yield every dict inside obj in document order (depth-first, iterative so huge payloads
    don't hit recursion limits)."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))


def find_by_typename(obj: Any, typename: str) -> list[dict]:
    return [d for d in iter_dicts(obj) if d.get("__typename") == typename]


def find_values(obj: Any, key: str) -> Iterator[Any]:
    for d in iter_dicts(obj):
        if key in d:
            yield d[key]


def first_value(obj: Any, key: str, default: Any = None) -> Any:
    return next(find_values(obj, key), default)


def get_path(obj: Any, *path: Any, default: Any = None) -> Any:
    """Safe nested lookup: get_path(x, 'a', 0, 'b')."""
    cur = obj
    for p in path:
        try:
            cur = cur[p]
        except (KeyError, IndexError, TypeError):
            return default
    return cur


def iter_dicts_excluding(obj: Any, skip_keys: set[str]) -> Iterator[dict]:
    """Like iter_dicts, but don't descend into the given keys (e.g. comments inside a post)."""
    stack = [obj]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            yield cur
            stack.extend(reversed([v for k, v in cur.items() if k not in skip_keys]))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
