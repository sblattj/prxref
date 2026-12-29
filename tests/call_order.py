"""Recorded model calls in review order, whatever order the pool made them in."""
from __future__ import annotations

from typing import Any


def _user(call: Any) -> str:
    return call["user"] if isinstance(call, dict) else call[1]


def sweep_last(calls: list) -> list:
    """The chunk prompts in the order they arrived, then the sweep's.

    The sweep runs beside the chunks, so its call can land anywhere. Only a
    chunk prompt has a ``### Diff`` section.
    """
    return sorted(calls, key=lambda call: "### Diff" not in _user(call))
