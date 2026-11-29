"""Review round 1 (data M-12; DONT-DO #87's sibling): look for a secret VALUE in payloads without false alarms — a
value only counts when it is not part of a longer number or word, and timestamps and ids are never scanned (a
timestamp ``…:13.5xxxxx`` once failed a scan for the value ``13.5``; an upper-case short ref can hold ``CBC``)."""

from __future__ import annotations

import re

_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_ID = re.compile(r"^[0-9A-Fa-f]{4,}(-[0-9A-Fa-f]{4,})+$")


def _leaves(value):
    if isinstance(value, dict):
        for v in value.values():
            yield from _leaves(v)
    elif isinstance(value, list | tuple):
        for v in value:
            yield from _leaves(v)
    elif value is not None and not isinstance(value, bool):
        yield str(value)


def leaked(payload, secret: str) -> bool:
    pattern = re.compile(rf"(?<![0-9A-Za-z.]){re.escape(secret)}(?![0-9A-Za-z])")
    return any(pattern.search(v) for v in _leaves(payload) if not _TIMESTAMP.match(v) and not _ID.match(v))
