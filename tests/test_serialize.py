from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

from serialize import iso


def test_utc_datetime_becomes_z():
    moment = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)
    assert iso(moment) == "2026-11-30T10:00:00Z"


def test_naive_datetime_is_assumed_utc():
    assert iso(datetime(2026, 11, 30, 10, 0)) == "2026-11-30T10:00:00Z"


def test_non_utc_offset_is_converted():
    moment = datetime(2026, 11, 30, 12, 0, tzinfo=timezone(timedelta(hours=2)))
    assert iso(moment) == "2026-11-30T10:00:00Z"


def test_iso_string_from_cache_is_normalised():
    assert iso("2026-11-30T10:00:00.784646+00:00") == "2026-11-30T10:00:00Z"
    assert iso("2026-11-30T10:00:00Z") == "2026-11-30T10:00:00Z"


def test_junk_string_passes_through():
    assert iso("not a date") == "not a date"


def test_mongo_and_cache_paths_agree():
    """The bug this module exists to prevent: same instant, two sources."""
    from_mongo = datetime(2026, 11, 30, 10, 0, 0, 500000, tzinfo=UTC)
    from_cache = from_mongo.isoformat()
    assert iso(from_mongo) == iso(from_cache)
