"""Stored datetimes as aware UTC: SQLite drops tzinfo, so a read-back column
comes back naive and would be emitted without an offset."""
from datetime import datetime, timezone


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
