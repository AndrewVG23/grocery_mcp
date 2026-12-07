"""Weekly grocery schedule times. A run refreshes product links and does not check out."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

WEEKDAYS = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}


def weekday_index(name: str) -> int:
    index = WEEKDAYS.get(name.strip().lower())
    if index is None:
        raise ValueError("weekday must be a day name, such as sunday")
    return index


def parse_clock(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        raise ValueError("time must be HH:MM on a 24-hour clock")
    hour, minute = int(parts[0]), int(parts[1])
    if hour > 23 or minute > 59:
        raise ValueError("time must be HH:MM on a 24-hour clock")
    return hour, minute


def require_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name.strip())
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"unknown timezone: {name}") from exc


def next_occurrence(
    weekday: str,
    time_text: str,
    timezone: str,
    now: datetime | None = None,
) -> datetime:
    """Return the next local weekday and clock time as UTC."""
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    zone = require_zone(timezone)
    hour, minute = parse_clock(time_text)
    local = current.astimezone(zone)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    days = (weekday_index(weekday) - candidate.weekday()) % 7
    candidate += timedelta(days=days)
    if candidate <= local:
        candidate += timedelta(days=7)
    return candidate.astimezone(UTC)


def following_week(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC) + timedelta(days=7)
