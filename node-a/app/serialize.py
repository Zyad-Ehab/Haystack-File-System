"""Output formatting shared by the API handlers.

One field caused a real bug here: `created_at` arrives as a datetime when the
document comes from Mongo and as an ISO string when it comes from the directory
cache. Without normalisation the same endpoint returned two different shapes
depending on cache state, which is exactly the kind of thing that only shows up
under load.
"""
from __future__ import annotations

from datetime import UTC, datetime


def iso(value) -> str:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
    return str(value)
