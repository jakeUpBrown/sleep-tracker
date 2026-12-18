"""The SNOOZ's on and off times: checking what the web app saves, and working out which are due.

A schedule is {"id", "enabled", "days" (0 is Monday, the day of the on time), "on", "off" (24-hour HH:MM or
null), "volume" (1 to 10), "fade_seconds"}. An off time that isn't later than the on time is on the next day.
Standard library only: the web app runs under the system python3.
"""
import re
from datetime import datetime, time as dtime, timedelta
from typing import NamedTuple

MAX_SCHEDULES = 7
FADE_CHOICES = (0, 30, 60, 120, 180, 300)  # the SNOOZ app fades for 30 s to 5 min
GRACE_SECONDS = 300  # a due time is tried for this long, e.g. while the SNOOZ can't be found
TIME_RE = re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9]")


class Event(NamedTuple):
    t: int
    kind: str  # "on" or "off"
    volume: int
    fade_seconds: int
    key: str  # the same event always has the same key, so it runs once


def _whole(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def check_schedule(raw, schedule_id: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each schedule must be an object")
    enabled, days, on, off = raw.get("enabled", True), raw.get("days"), raw.get("on"), raw.get("off")
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    if not isinstance(days, list) or not days or not all(_whole(day, 0, 6) for day in days):
        raise ValueError("pick at least one day")
    for value in (on, off):
        if value is not None and not (isinstance(value, str) and TIME_RE.fullmatch(value)):
            raise ValueError("on and off times must look like 21:30")
    if on is None and off is None:
        raise ValueError("a schedule needs an on time or an off time")
    if on == off:
        raise ValueError("the on and off times must be different")
    if not _whole(raw.get("volume"), 1, 10):
        raise ValueError("volume must be a whole number from 1 to 10")
    fade = raw.get("fade_seconds")
    if not _whole(fade, 0, max(FADE_CHOICES)) or fade not in FADE_CHOICES:
        raise ValueError(f"fade must be one of {', '.join(map(str, FADE_CHOICES))} seconds")
    return {"id": schedule_id, "enabled": enabled, "days": sorted(set(days)), "on": on, "off": off,
            "volume": raw["volume"], "fade_seconds": fade}


def check_schedules(raw) -> list[dict]:
    """The schedules as saved, or ValueError with a message for the page."""
    if not isinstance(raw, list):
        raise ValueError("schedules must be a list")
    if len(raw) > MAX_SCHEDULES:
        raise ValueError(f"there can be at most {MAX_SCHEDULES} schedules")
    return [check_schedule(item, i) for i, item in enumerate(raw, 1)]


def stored_schedules(settings: dict | None) -> list[dict]:
    """The usable schedules in snooz-settings.json: one broken by hand doesn't stop the others."""
    raw = (settings or {}).get("schedules")
    schedules = []
    for i, item in enumerate(raw if isinstance(raw, list) else [], 1):
        try:
            schedules.append(check_schedule(item, i))
        except ValueError:
            continue
    return schedules[:MAX_SCHEDULES]


def _unix(day, hhmm: str) -> int:
    hour, minute = map(int, hhmm.split(":"))
    return int(datetime.combine(day, dtime(hour, minute)).timestamp())


def _events(schedules: list[dict], now: float, days) -> list[Event]:
    today = datetime.fromtimestamp(now).date()
    events = []
    for s in schedules:
        if not s["enabled"]:
            continue
        overnight = bool(s["on"] and s["off"] and s["off"] < s["on"])
        for shift in days:
            day = today + timedelta(days=shift)
            if day.weekday() not in s["days"]:
                continue
            for kind, when in (("on", day), ("off", day + timedelta(days=1) if overnight else day)):
                if s[kind]:
                    t = _unix(when, s[kind])
                    events.append(Event(t, kind, s["volume"], s["fade_seconds"], f"{s['id']}:{kind}:{t}"))
    return sorted(events)


def due_events(schedules: list[dict], now: float, saved: float = 0) -> list[Event]:
    """Events whose time came in the last few minutes, oldest first. A time that had already passed when
    the schedules were saved isn't due until its next day."""
    return [e for e in _events(schedules, now, (-2, -1, 0)) if now - GRACE_SECONDS < e.t <= now and e.t >= saved]


def next_event(schedules: list[dict], now: float) -> Event | None:
    return next((e for e in _events(schedules, now, range(-1, 8)) if e.t > now), None)
