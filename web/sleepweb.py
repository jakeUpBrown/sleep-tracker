#!/usr/bin/env python3
"""Small web app on the Pi: set the alarm, keep a sleep diary, look at each night's watch data, and control
the SNOOZ and the lamp.

Usage:
  python3 sleepweb.py              serve on port 8000
  python3 sleepweb.py --port 8080  serve on another port

Open http://<pi-address>:8000 on your phone and add it to the home screen.
Settings are saved to ~/sleeptracker/settings.json, which wake.py reads; the "Turn light off"
button writes ~/sleeptracker/light-cmd.json, which wake.py acts on within a few seconds.
The watch's battery and dock power come from ~/sleeptracker/watch-charge.json, which charge.py
writes every minute.
Sleep data comes from the watch logger's ~/sleeptracker/data/watch-YYYY-MM-DD.csv files,
diary entries go to ~/sleeptracker/data/diary.json.
The SNOOZ and Lamp tabs queue commands for snooz_service.py and lamp.py (see control/mailbox.py).
A thread sends a phone notification when the diary's hour-later rating is due (see notify.py).
Uses only the Python standard library, so it runs with the system python3.
"""
import json
import os
import re
import sys
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis.sleep_analysis import (  # noqa: E402
    ALARM_TIME_RE, CHARGE_MIN_MAX, DEFAULT_SETTINGS, SUNRISE_HOLD_MINUTES, SUNRISE_MIN_BRIGHTNESS, SUNRISE_RAMP_MINUTES,
    alarm_unix_for_night, analyze, clean_settings, read_rows, simulate_wake, tuning_from_settings,
)
from control import mailbox  # noqa: E402
from snooz.snooz_schedule import (  # noqa: E402
    FADE_CHOICES, MAX_SCHEDULES, check_schedules, next_event, stored_schedules,
)
import notify  # noqa: E402  (beside this file)

BASE = Path.home() / "sleeptracker"
DATA_DIR = BASE / "data"
SETTINGS = BASE / "settings.json"
DIARY = DATA_DIR / "diary.json"
WATCH_CHARGE = BASE / "watch-charge.json"
WATCH_CHARGE_STALE_SECONDS = 180  # charge.py writes every 60 s
WATCH_STATUS = BASE / "watch-status.json"
WATCH_STATUS_STALE_SECONDS = 90  # watch_logger.py writes at least every 30 s
LOGGER_STATES = ("searching", "waiting", "connected")
LIGHT_CMD = "light-cmd.json"  # in BASE; wake.py reads it each tick
SERVICE_STALE_SECONDS = 90  # snooz_service.py and lamp.py write every 20 s, but one connection try can take 60 s
TAB_MARKER_SECONDS = 10
PAGE = Path(__file__).with_name("sleepweb.html")
# [0-9], not \d: \d also matches other scripts' digits, such as full-width ２０２６
NIGHT_RE = re.compile(r"watch-([0-9]{4}-[0-9]{2}-[0-9]{2})\.csv$")
DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
NOTES_MAX_CHARS = 2000
HISTORY_PAGE = 14  # nights the History tab loads at a time
HISTORY_PAGE_MAX = 60
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")
LAMP_MIN_BRIGHTNESS = 5  # as lamp.py

_diary_lock = threading.Lock()
# path -> (key, summary). The page polls every minute, so only files that changed are re-read.
_summaries: dict = {}


def log(message: str) -> None:
    print(f"{time.strftime('%I:%M:%S %p').lstrip('0')} {message}", flush=True)


def load_settings() -> dict:
    """settings.json as stored, for saving: keys the page doesn't know, like "tuning", are kept."""
    try:
        stored = json.loads(SETTINGS.read_text())
    except (FileNotFoundError, ValueError):
        return dict(DEFAULT_SETTINGS)
    return {**DEFAULT_SETTINGS, **stored} if isinstance(stored, dict) else dict(DEFAULT_SETTINGS)


def effective_settings() -> dict:
    """settings.json as wake.py reads it, so the page and the chart show what the alarm will really do."""
    return clean_settings(load_settings())


def page_settings() -> dict:
    """The effective settings plus the sunrise timings, so the page never hard-codes them."""
    return {**effective_settings(), "sunrise_ramp_minutes": SUNRISE_RAMP_MINUTES,
            "sunrise_hold_minutes": SUNRISE_HOLD_MINUTES}


def save_settings(new: dict) -> dict:
    settings = load_settings()  # keys the page doesn't know, like "tuning", are kept
    if "enabled" in new:
        if not isinstance(new["enabled"], bool):
            raise ValueError("enabled must be true or false")
        settings["enabled"] = new["enabled"]
    if "alarm_time" in new:
        if not ALARM_TIME_RE.fullmatch(str(new["alarm_time"])):
            raise ValueError("alarm time must look like 06:30")
        settings["alarm_time"] = new["alarm_time"]
    if "window_minutes" in new:
        settings["window_minutes"] = whole_minutes(new["window_minutes"], 0, 90, "wake window")
    if "fade_minutes" in new:
        settings["fade_minutes"] = whole_minutes(new["fade_minutes"], 1, 30, "fade length")
    if "sunrise_enabled" in new:
        if not isinstance(new["sunrise_enabled"], bool):
            raise ValueError("sunrise_enabled must be true or false")
        settings["sunrise_enabled"] = new["sunrise_enabled"]
    if "sunrise_brightness" in new:
        settings["sunrise_brightness"] = whole_number(
            new["sunrise_brightness"], SUNRISE_MIN_BRIGHTNESS, 100,
            f"peak brightness must be a whole percent from {SUNRISE_MIN_BRIGHTNESS} to 100")
    if "charge_max" in new:
        settings["charge_max"] = whole_number(
            new["charge_max"], CHARGE_MIN_MAX, 100,
            f"charge the watch to must be a whole percent from {CHARGE_MIN_MAX} to 100")
    settings["updated"] = int(time.time())
    BASE.mkdir(parents=True, exist_ok=True)
    write_atomic(SETTINGS, settings)  # wake.py never sees a half-written file
    return settings


def whole_minutes(value, low: int, high: int, what: str) -> int:
    return whole_number(value, low, high, f"{what} must be a whole number of minutes from {low} to {high}")


def whole_number(value, low: int, high: int, message: str) -> int:
    # int() would quietly turn true into 1 and 7.9 into 7
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError(message)
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(message) from None
    if not low <= number <= high:
        raise ValueError(message)
    return number


def write_atomic(path: Path, data) -> None:
    # requests run in parallel threads, so each write needs its own tmp file
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


def read_json(path: Path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return None


# ---------- diary ----------
# One entry per night, in up to three sections: "bedtime" (what was taken before bed), "wake" (the
# ratings on waking) and "later" (the rating an hour on). Entries from before the sections existed are
# flat: melatonin and sober as yes/no, rating, notes.

DIARY_SECTIONS = ("bedtime", "wake", "later")
MELATONIN_MAX_MG = 30
MELATONIN_TIMINGS = (0, 30, 60, 120)  # minutes before bed; 120 means two hours or more
BEERS_MAX = 30
LAST_BEER_CHOICES = ("<1", "1-2", "2-4", "4+")  # hours before bed
WOKE_BY = ("alarm", "own", "kids")
KID_WAKES_MAX = 3  # means three or more
KID_WAKE_TIMES_MAX = 30
BEDTIME_ANSWERS = ("melatonin_mg", "melatonin_minutes_before", "weed", "still_high", "beers", "last_beer_hours",
                   "caffeine_after_noon", "work_day_next")


def load_diary() -> dict:
    entries = read_json(DIARY)
    return entries if isinstance(entries, dict) else {}


def diary_entries(date: str | None) -> dict:
    entries = load_diary()
    if date is None:
        return entries
    return {date: entries[date]} if date in entries else {}


def diary_rating(entry) -> int | None:
    if not isinstance(entry, dict):
        return None
    wake = entry.get("wake")
    return wake.get("rating") if isinstance(wake, dict) else entry.get("rating")


def _yes_no(body: dict, key: str):
    value = body.get(key)
    if value is not None and not isinstance(value, bool):
        raise ValueError(f"{key} must be true, false or null")
    return value


def _optional_whole(body: dict, key: str, low: int, high: int) -> int | None:
    if body.get(key) is None:
        return None
    return whole_number(body[key], low, high, f"{key} must be a whole number from {low} to {high}, or null")


def _choice(body: dict, key: str, choices: tuple):
    value = body.get(key)
    # True == 1 and False == 0, so a bool would pass for a number in the choices
    if value is not None and (isinstance(value, bool) or not isinstance(value, (int, str)) or value not in choices):
        raise ValueError(f"{key} must be one of {', '.join(str(c) for c in choices)}, or null")
    return value


def _melatonin_mg(body: dict):
    value = body.get("melatonin_mg")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MELATONIN_MAX_MG:
        raise ValueError(f"melatonin_mg must be a number from 0 to {MELATONIN_MAX_MG}, or null")
    value = round(value, 2)
    return int(value) if value == int(value) else value


def _notes(body: dict) -> str:
    notes = body.get("notes")
    if notes is None:
        return ""
    if not isinstance(notes, str):
        raise ValueError("notes must be text")
    notes = notes.strip()
    if len(notes) > NOTES_MAX_CHARS:
        raise ValueError(f"notes can be at most {NOTES_MAX_CHARS} characters")
    return notes


def _kid_wake_times(body: dict) -> list[int]:
    times = body.get("kid_wake_times")
    if times is None:
        return []
    if (not isinstance(times, list) or len(times) > KID_WAKE_TIMES_MAX
            or any(isinstance(t, bool) or not isinstance(t, int) or t < 0 for t in times)):
        raise ValueError(f"kid_wake_times must be a list of at most {KID_WAKE_TIMES_MAX} times")
    return sorted(set(times))


def _answered_at(value, old: dict, key: str, now: int) -> int | None:
    """When a rating was given: kept while the rating stays the same, so re-saving the form doesn't move it."""
    if value is None:
        return None
    kept = _int_or_none(old.get(f"{key}_at"))
    return kept if kept is not None and old.get(key) == value else now


def _bedtime_section(body: dict, old: dict, now: int) -> dict | None:
    mg = _melatonin_mg(body)
    timing = _choice(body, "melatonin_minutes_before", MELATONIN_TIMINGS)
    weed = _yes_no(body, "weed")
    still_high = _yes_no(body, "still_high")
    beers = _optional_whole(body, "beers", 0, BEERS_MAX)
    last_beer = _choice(body, "last_beer_hours", LAST_BEER_CHOICES)
    section = {
        "melatonin_mg": mg,
        "melatonin_minutes_before": timing if mg else None,
        "weed": weed,
        "still_high": still_high if weed else None,
        "beers": beers,
        "last_beer_hours": last_beer if beers else None,
        "caffeine_after_noon": _yes_no(body, "caffeine_after_noon"),
        "work_day_next": _yes_no(body, "work_day_next"),
        # when the bedtime form was saved, so roughly bedtime; null when the answers came the next morning
        "logged_at": now if _yes_no(body, "at_bedtime") else _int_or_none(old.get("logged_at")),
    }
    if section["logged_at"] is None and all(section[key] is None for key in BEDTIME_ANSWERS):
        return None  # nothing answered: the morning form goes on asking
    return section


def _wake_section(body: dict, old: dict, now: int) -> dict | None:
    rating = _optional_whole(body, "rating", 1, 10)
    fall_asleep = _optional_whole(body, "fall_asleep", 1, 10)
    adjusted = _yes_no(body, "fall_asleep_adjusted") is True and fall_asleep is not None
    kid_wakes = _optional_whole(body, "kid_wakes", 0, KID_WAKES_MAX)
    kid_wake_times = _kid_wake_times(body)
    rested = _optional_whole(body, "rested", 1, 10)
    section = {
        "rating": rating,
        # the page fills this in from the sleep rating; "adjusted" says the owner then set it himself
        "fall_asleep": fall_asleep if adjusted else rating,
        "fall_asleep_adjusted": adjusted,
        "woke_by": _choice(body, "woke_by", WOKE_BY),
        "kid_wakes": kid_wakes,
        "kid_wake_times": kid_wake_times if kid_wakes else [],
        "rested": rested,
        "rested_at": _answered_at(rested, old, "rested", now),
        "notes": _notes(body),
    }
    answered = any(section[key] is not None for key in ("rating", "woke_by", "kid_wakes", "rested"))
    return section if answered or section["notes"] else None


def _later_section(body: dict, old: dict, now: int) -> dict | None:
    rested = _optional_whole(body, "rested", 1, 10)
    if rested is None:
        return None
    return {"rested": rested, "rested_at": _answered_at(rested, old, "rested", now)}


_SECTION_BUILDERS = {"bedtime": _bedtime_section, "wake": _wake_section, "later": _later_section}
# what a section replaces in an entry from before the sections existed
_LEGACY_KEYS = {"bedtime": ("melatonin", "sober"), "wake": ("rating", "notes"), "later": ()}


def _diary_date(body: dict) -> str:
    date = body.get("date")
    if not isinstance(date, str) or not DATE_RE.fullmatch(date):
        raise ValueError("date must look like 2026-10-13")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{date} is not a real date") from None
    return date


def save_diary(body: dict, now: float | None = None) -> tuple[str, dict]:
    """Save the sections the request carries; the night's other sections are left as they are."""
    date = _diary_date(body)
    now = int(time.time() if now is None else now)
    given = [name for name in DIARY_SECTIONS if name in body]
    if not given:
        raise ValueError("nothing to save: send bedtime, wake or later")
    for name in given:
        if not isinstance(body[name], dict):
            raise ValueError(f"{name} must be an object")
    with _diary_lock:
        entries = read_json(DIARY) if DIARY.exists() else {}
        if not isinstance(entries, dict):
            raise ValueError(f"{DIARY} can't be read, and saving would lose the other entries. Fix or move it first.")
        entry = dict(entries[date]) if isinstance(entries.get(date), dict) else {}
        for name in given:
            old = entry.get(name) if isinstance(entry.get(name), dict) else {}
            section = _SECTION_BUILDERS[name](body[name], old, now)
            if section is None:
                entry.pop(name, None)
                continue
            entry[name] = section
            for key in _LEGACY_KEYS[name]:
                entry.pop(key, None)
        entry["updated"] = now
        entries[date] = entry
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        write_atomic(DIARY, dict(sorted(entries.items())))
    return date, entry


def check_later_rating(now: float, send=None) -> str | None:
    """Notify the phone when the hour-later rating is due. Only for the night the clock says it is, as the
    page's "An hour on" card, so a rating added to an old night never sets one off."""
    date = night_date(now)
    return notify.check_later(BASE, date, load_diary().get(date), now, send)


def watch_later_rating() -> None:
    while True:
        try:
            note = check_later_rating(time.time())
            if note:
                log(note)
        except Exception as e:  # the thread has to outlive a full disk or a bad file
            log(f"hour-later notification check failed: {e!r}")
        time.sleep(notify.CHECK_SECONDS)


# ---------- sunrise light ----------

def night_date(unix: float) -> str:
    # as wake.py: anything before noon belongs to the previous evening, so the morning's light is in last night's log
    return f"{datetime.fromtimestamp(unix) - timedelta(hours=12):%Y-%m-%d}"


def _unix(value) -> int | None:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def light_state(now: float) -> dict:
    # an alarm near noon keeps its light on into the afternoon, when night_date(now) has moved on a day
    state = {"on": False, "off_at": None}
    for date in dict.fromkeys((night_date(now), night_date(now - 12 * 3600))):
        log = read_json(DATA_DIR / f"wake-{date}.json")
        light = log.get("light") if isinstance(log, dict) else None
        if not isinstance(light, dict):
            continue
        off_at = _unix(light.get("off_at"))
        on = (_unix(light.get("started")) is not None and light.get("finished") is None
              and off_at is not None and now < off_at)
        if on:
            return {"on": True, "off_at": off_at}
        if state["off_at"] is None:
            state["off_at"] = off_at
    return state


def send_light_off(now: float) -> dict:
    command = {"cmd": "off", "sent": int(now)}
    BASE.mkdir(parents=True, exist_ok=True)
    write_atomic(BASE / LIGHT_CMD, command)
    return command


# ---------- watch charging ----------

WATCH_POWER = ("on", "off", "unknown")


def _int_or_none(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def watch_charge_state(now: float) -> dict:
    status = read_json(WATCH_CHARGE)
    if not isinstance(status, dict):
        return {"battery": None, "charging": None, "power": "unknown", "source": None,
                "read_at": None, "updated": None, "problem": None, "stale": True}
    battery = _int_or_none(status.get("battery"))
    charging = status.get("charging")
    source = status.get("source")
    problem = status.get("problem")
    updated = _int_or_none(status.get("updated"))
    return {
        "battery": battery if battery is not None and 0 <= battery <= 100 else None,
        "charging": charging if isinstance(charging, bool) else None,
        "power": status.get("power") if status.get("power") in WATCH_POWER else "unknown",
        "source": source if isinstance(source, str) else None,
        "read_at": _int_or_none(status.get("read_at")),
        "updated": updated,
        "problem": problem if isinstance(problem, str) else None,
        "stale": updated is None or now - updated > WATCH_CHARGE_STALE_SECONDS,
    }


def logger_state(now: float) -> dict:
    """What watch_logger.py (the sleeplog service) is doing, from its watch-status.json."""
    status = read_json(WATCH_STATUS)
    if not isinstance(status, dict):
        status = {}
    updated = _int_or_none(status.get("updated"))
    state = status.get("state")
    if state not in LOGGER_STATES:  # a logger from before the state was written
        state = "connected" if status.get("connected") is True else "searching"
    return {
        "running": updated is not None and now - updated <= WATCH_STATUS_STALE_SECONDS,
        "state": state,
        "recording": status.get("recording") is True,
        "hold": status.get("hold") is True,
        "seen": _int_or_none(status.get("seen")),
        "last_row": _int_or_none(status.get("last_row")),
        "updated": updated,
    }


# ---------- SNOOZ and lamp tabs ----------

def service_status(name: str, now: float) -> dict:
    status = mailbox.read_json(BASE / name) or {}
    updated = status.get("updated")
    running = mailbox.number(updated) and abs(now - updated) <= SERVICE_STALE_SECONDS
    return {**status, "running": running, "now": int(now)}


def mark_snooz_tab_open(now: float) -> None:
    """snooz_service.py holds the SNOOZ's one Bluetooth connection only while this marker is fresh."""
    marker = BASE / mailbox.SNOOZ_OPEN
    try:
        if abs(now - marker.stat().st_mtime) < TAB_MARKER_SECONDS:
            return
    except OSError:
        pass
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()


def snooz_state(now: float) -> dict:
    schedules = stored_schedules(mailbox.read_json(BASE / mailbox.SNOOZ_SETTINGS))
    upcoming = next_event(schedules, now)
    return {**service_status(mailbox.SNOOZ_STATUS, now), "schedules": schedules,
            "next": {"t": upcoming.t, "kind": upcoming.kind} if upcoming else None,
            "fade_choices": FADE_CHOICES, "max_schedules": MAX_SCHEDULES}


def save_schedules(body: dict, now: float) -> dict:
    settings = {"schedules": check_schedules(body.get("schedules")), "updated": int(now)}
    BASE.mkdir(parents=True, exist_ok=True)
    write_atomic(BASE / mailbox.SNOOZ_SETTINGS, settings)
    return settings


def _flag(body: dict, key: str) -> bool:
    if not isinstance(body.get(key), bool):
        raise ValueError(f"{key} must be true or false")
    return body[key]


def _percent(body: dict, key: str, low: int, high: int) -> int:
    return whole_number(body.get(key), low, high, f"{key} must be a whole number from {low} to {high}")


def snooz_command(body: dict) -> dict:
    name = body.get("cmd")
    if name in ("power", "night_mode"):
        value = _flag(body, "value")
    elif name == "volume":
        value = _percent(body, "value", 1, 10)
    elif name == "light":
        value = _percent(body, "value", 0, 100)
    elif name == "timer":
        value = _percent(body, "value", 0, 720)
    else:
        raise ValueError("unknown SNOOZ command")
    return {"cmd": name, "value": value}


def lamp_command(body: dict) -> dict:
    name = body.get("cmd")
    if name == "off":
        return {"cmd": name}
    if name == "sunrise":
        return {"cmd": name, "minutes": _percent(body, "minutes", 1, 60)}
    if name == "auto_off":
        return {"cmd": name, "minutes": _percent(body, "minutes", 0, 720)}
    if name != "set":
        raise ValueError("unknown lamp command")
    command = {"cmd": name}
    if "on" in body:
        command["on"] = _flag(body, "on")
    if "brightness" in body:
        command["brightness"] = _percent(body, "brightness", LAMP_MIN_BRIGHTNESS, 100)
    if "tone" in body:
        command["tone"] = _percent(body, "tone", 0, 100)
    if "color" in body:
        if not isinstance(body["color"], str) or not COLOR_RE.fullmatch(body["color"]):
            raise ValueError("color must look like #ffb060")
        command["color"] = body["color"]
    if "mode" in body:
        if body["mode"] not in ("tone", "color"):
            raise ValueError("mode must be tone or color")
        command["mode"] = body["mode"]
    return command


# ---------- nights ----------

def night_path(date: str) -> Path:
    if not DATE_RE.fullmatch(date or ""):
        raise FileNotFoundError(date)
    path = DATA_DIR / f"watch-{date}.csv"
    if not path.exists():
        raise FileNotFoundError(date)
    return path


def last_received(path: Path, fallback: int) -> int:
    """pi_unix of the file's last complete line: when the Pi last got data from the watch."""
    with path.open("rb") as f:
        header = f.readline().decode(errors="replace").strip().split(",")
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 4096))
        tail = f.read().decode(errors="replace").splitlines()
    if "pi_unix" not in header:
        return fallback
    column = header.index("pi_unix")
    for line in reversed(tail):
        parts = line.strip().split(",")
        if len(parts) == len(header) and parts[column].isdigit():
            return int(parts[column])
    return fallback


def confident_hrs(rows, tuning: dict) -> list[float]:
    return [r.hr for r in rows if r.hr is not None and r.hr_conf >= tuning["hr_min_confidence"]]


def night_record(path: Path, date: str, tuning: dict) -> dict | None:
    """The night's summary and its History graph, from one analysis."""
    stat = path.stat()
    # keyed on the effective tuning, not settings "updated": changing the alarm time doesn't
    # re-analyse every night, while a hand-edited "tuning" (which doesn't bump "updated") does
    key = (stat.st_mtime_ns, stat.st_size, tuple(sorted(tuning.items())))
    cached = _summaries.get(path)
    if cached and cached[0] == key:
        return cached[1]
    rows = read_rows(path)
    record = None
    if rows:
        hrs = confident_hrs(rows, tuning)
        analysis = analyze(rows, tuning)
        record = {
            "summary": {
                "date": date,
                "start": rows[0].t,
                "end": rows[-1].t,
                "last_received": last_received(path, rows[-1].t),
                "rows": len(rows),
                "hr_avg": round(sum(hrs) / len(hrs)) if hrs else None,
                "hr_min": round(min(hrs)) if hrs else None,
                "asleep_minutes": analysis["asleep_minutes"],
            },
            "graph": {
                "onset": analysis["onset"],
                "final_wake": analysis["final_wake"],
                "depth": [[m["t"], depth] for m, depth in zip(analysis["minutes"], analysis["depth"])],
            },
        }
    _summaries[path] = (key, record)
    return record


def night_files() -> list[tuple[str, Path]]:
    """(date, file) of every night, newest first."""
    found = ((NIGHT_RE.search(path.name), path) for path in DATA_DIR.glob("watch-*.csv"))
    return sorted(((match.group(1), path) for match, path in found if match), reverse=True)


def list_nights() -> list:
    tuning = tuning_from_settings(load_settings())
    diary = load_diary()
    nights = []
    for date, path in night_files():
        record = night_record(path, date, tuning)
        if record is None:
            continue
        nights.append({**record["summary"], "rating": diary_rating(diary.get(date))})
    return nights


def history_query(query: dict) -> tuple[str | None, int]:
    before = query.get("before", [None])[0]
    if before is not None and not DATE_RE.fullmatch(before):
        raise ValueError("before must look like 2026-10-13")
    limit = whole_number(query.get("limit", [HISTORY_PAGE])[0], 1, HISTORY_PAGE_MAX,
                         f"limit must be a whole number from 1 to {HISTORY_PAGE_MAX}")
    return before, limit


def history(before: str | None = None, limit: int = HISTORY_PAGE) -> dict:
    """One page of the History tab: the nights before a date, newest first, each with its depth graph."""
    tuning = tuning_from_settings(load_settings())
    diary = load_diary()
    nights, more = [], False
    for date, path in night_files():
        if before is not None and date >= before:
            continue
        if len(nights) == limit:
            more = True
            break
        record = night_record(path, date, tuning)
        if record is None:
            continue
        nights.append({**record["summary"], "rating": diary_rating(diary.get(date)), "graph": record["graph"]})
    return {"nights": nights, "more": more}


def chart_minutes(rows, analysis: dict) -> list:
    battery = {}
    for r in rows:
        if r.battery is not None:
            battery[r.t - r.t % 60] = r.battery
    return [{"t": m["t"], "mov": m["mov"], "hr": m["hr"], "bat": battery.get(m["t"]), "depth": depth}
            for m, depth in zip(analysis["minutes"], analysis["depth"])]


def simulation(date: str, rows, settings: dict) -> dict | None:
    if settings["alarm_time"] is None:
        return None  # not a time wake.py can use, so the alarm is off
    alarm = alarm_unix_for_night(date, settings["alarm_time"], rows)
    return simulate_wake(rows, alarm, settings["window_minutes"], settings["fade_minutes"], settings["tuning"])


def night_detail(date: str) -> dict:
    path = night_path(date)
    settings = effective_settings()
    tuning = settings["tuning"]
    rows = read_rows(path)
    analysis = analyze(rows, tuning)
    actual = read_json(DATA_DIR / f"wake-{date}.json")
    entry = load_diary().get(date)
    return {
        "date": date,
        "minutes": chart_minutes(rows, analysis),
        "analysis": analysis,
        "simulation": simulation(date, rows, settings),
        "settings_used": {key: settings[key] for key in ("alarm_time", "window_minutes", "fade_minutes", "enabled")},
        "actual": actual if isinstance(actual, dict) else None,
        "diary": entry if isinstance(entry, dict) else None,
    }


MANIFEST = {
    "name": "Sleep Tracker",
    "short_name": "Sleep",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#11131a",
    "theme_color": "#11131a",
    "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
}
ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 96 96">
<rect width="96" height="96" rx="20" fill="#11131a"/>
<path d="M60 20a30 30 0 1 0 16 46A26 26 0 0 1 60 20z" fill="#f2c46d"/></svg>"""


# ---------- saving ----------
# each takes the request's JSON object and returns (response, line for the log)

def post_settings(body: dict) -> tuple[dict, str]:
    result = save_settings(body)
    return result, f"settings changed: {json.dumps(result)}"


def post_diary(body: dict) -> tuple[dict, str]:
    date, entry = save_diary(body)
    saved = ", ".join(name for name in DIARY_SECTIONS if name in body)
    return {"date": date, "entry": entry}, f"diary saved for {date} ({saved})"


def post_light_off(_body: dict) -> tuple[dict, str]:
    return send_light_off(time.time()), "sunrise light off requested from the app"


def post_snooz(body: dict) -> tuple[dict, str]:
    command = snooz_command(body)
    return {"id": mailbox.send(BASE / mailbox.SNOOZ_COMMANDS, command, time.time())}, f"SNOOZ: {command}"


def post_schedules(body: dict) -> tuple[dict, str]:
    result = save_schedules(body, time.time())
    return result, f"SNOOZ schedules saved: {len(result['schedules'])}"


def post_lamp(body: dict) -> tuple[dict, str]:
    command = lamp_command(body)
    return {"id": mailbox.send(BASE / mailbox.LAMP_COMMANDS, command, time.time())}, f"lamp: {command}"


POSTS = {"/api/settings": post_settings, "/api/diary": post_diary, "/api/light-off": post_light_off,
         "/api/snooz": post_snooz, "/api/snooz-schedules": post_schedules, "/api/lamp": post_lamp}


class Handler(BaseHTTPRequestHandler):
    def send(self, status: int, body, ctype: str = "application/json") -> None:
        if not isinstance(body, (bytes, str)):
            body = json.dumps(body)
        data = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        try:
            if url.path == "/":
                self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif url.path == "/api/settings":
                self.send(200, page_settings())
            elif url.path == "/api/light":
                self.send(200, light_state(time.time()))
            elif url.path == "/api/watch":
                self.send(200, {**watch_charge_state(time.time()), "now": int(time.time())})
            elif url.path == "/api/logger":
                self.send(200, {**logger_state(time.time()), "now": int(time.time())})
            elif url.path == "/api/snooz":
                mark_snooz_tab_open(time.time())
                self.send(200, snooz_state(time.time()))
            elif url.path == "/api/lamp":
                self.send(200, service_status(mailbox.LAMP_STATUS, time.time()))
            elif url.path == "/api/nights":
                self.send(200, {"now": int(time.time()), "nights": list_nights()})
            elif url.path == "/api/night":
                self.send(200, night_detail(parse_qs(url.query).get("date", [""])[0]))
            elif url.path == "/api/history":
                self.send(200, history(*history_query(parse_qs(url.query))))
            elif url.path == "/api/diary":
                self.send(200, {"entries": diary_entries(parse_qs(url.query).get("date", [None])[0])})
            elif url.path == "/manifest.webmanifest":
                self.send(200, MANIFEST, "application/manifest+json")
            elif url.path == "/icon.svg":
                self.send(200, ICON, "image/svg+xml")
            else:
                self.send(404, {"error": "not found"})
        except FileNotFoundError:
            self.send(404, {"error": "no data for that night"})
        except ValueError as e:
            self.send(400, {"error": str(e)})

    def do_POST(self) -> None:
        post = POSTS.get(urlparse(self.path).path)
        if post is None:
            self.send(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            result, note = post(body)
        except (ValueError, TypeError) as e:
            self.send(400, {"error": str(e)})
            return
        except OSError as e:
            self.send(500, {"error": f"could not save: {e}"})
            return
        self.send(200, result)
        log(note)

    def log_message(self, fmt, *args) -> None:
        pass  # only saves are logged, from do_POST


def main() -> None:
    port = int(sys.argv[sys.argv.index("--port") + 1]) if "--port" in sys.argv else 8000
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"Sleep web app on port {port}. Settings file: {SETTINGS}", flush=True)
    threading.Thread(target=watch_later_rating, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
