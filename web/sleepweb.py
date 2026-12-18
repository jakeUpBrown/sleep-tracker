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

def load_diary() -> dict:
    entries = read_json(DIARY)
    return entries if isinstance(entries, dict) else {}


def _yes_no(body: dict, key: str):
    value = body.get(key)
    if value is not None and not isinstance(value, bool):
        raise ValueError(f"{key} must be true, false or null")
    return value


def _diary_entry(body: dict) -> tuple[str, dict]:
    date = body.get("date")
    if not isinstance(date, str) or not DATE_RE.fullmatch(date):
        raise ValueError("date must look like 2026-10-13")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{date} is not a real date") from None
    rating = body.get("rating")
    if rating is not None and (isinstance(rating, bool) or not isinstance(rating, int) or not 1 <= rating <= 10):
        raise ValueError("rating must be a whole number from 1 to 10, or null")
    notes = body.get("notes")
    if notes is None:
        notes = ""
    elif not isinstance(notes, str):
        raise ValueError("notes must be text")
    notes = notes.strip()
    if len(notes) > NOTES_MAX_CHARS:
        raise ValueError(f"notes can be at most {NOTES_MAX_CHARS} characters")
    entry = {
        "melatonin": _yes_no(body, "melatonin"),
        "sober": _yes_no(body, "sober"),
        "rating": rating,
        "notes": notes,
        "updated": int(time.time()),
    }
    return date, entry


def save_diary(body: dict) -> tuple[str, dict]:
    date, entry = _diary_entry(body)
    with _diary_lock:
        entries = read_json(DIARY) if DIARY.exists() else {}
        if not isinstance(entries, dict):
            raise ValueError(f"{DIARY} can't be read, and saving would lose the other entries. Fix or move it first.")
        entries[date] = entry
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        write_atomic(DIARY, dict(sorted(entries.items())))
    return date, entry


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


def night_summary(path: Path, date: str, tuning: dict) -> dict | None:
    stat = path.stat()
    # keyed on the effective tuning, not settings "updated": changing the alarm time doesn't
    # re-analyse every night, while a hand-edited "tuning" (which doesn't bump "updated") does
    key = (stat.st_mtime_ns, stat.st_size, tuple(sorted(tuning.items())))
    cached = _summaries.get(path)
    if cached and cached[0] == key:
        return cached[1]
    rows = read_rows(path)
    summary = None
    if rows:
        hrs = confident_hrs(rows, tuning)
        summary = {
            "date": date,
            "start": rows[0].t,
            "end": rows[-1].t,
            "last_received": last_received(path, rows[-1].t),
            "rows": len(rows),
            "hr_avg": round(sum(hrs) / len(hrs)) if hrs else None,
            "hr_min": round(min(hrs)) if hrs else None,
            "asleep_minutes": analyze(rows, tuning)["asleep_minutes"],
        }
    _summaries[path] = (key, summary)
    return summary


def list_nights() -> list:
    tuning = tuning_from_settings(load_settings())
    diary = load_diary()
    nights = []
    for path in sorted(DATA_DIR.glob("watch-*.csv"), reverse=True):
        match = NIGHT_RE.search(path.name)
        if not match:
            continue
        summary = night_summary(path, match.group(1), tuning)
        if summary is None:
            continue
        entry = diary.get(summary["date"])
        nights.append({**summary, "rating": entry.get("rating") if isinstance(entry, dict) else None})
    return nights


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
    return {"date": date, "entry": entry}, f"diary saved for {date}"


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
            elif url.path == "/api/diary":
                self.send(200, {"entries": load_diary()})
            elif url.path == "/manifest.webmanifest":
                self.send(200, MANIFEST, "application/manifest+json")
            elif url.path == "/icon.svg":
                self.send(200, ICON, "image/svg+xml")
            else:
                self.send(404, {"error": "not found"})
        except FileNotFoundError:
            self.send(404, {"error": "no data for that night"})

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
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopped.")


if __name__ == "__main__":
    main()
