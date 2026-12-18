"""How the web app, the SNOOZ and lamp services and the alarm talk to each other: small files in ~/sleeptracker.

send() and take() are a queue of commands, one file each in a folder, so a quick second press never overwrites
the first. claim() marks a device as taken by a script that must have it to itself (the alarm's fade, the
sunrise); the service that normally holds the device checks claimed() several times a second and lets go.
Standard library only: the web app runs under the system python3.
"""
import json
import math
import os
import threading
import time
from pathlib import Path

BASE = Path.home() / "sleeptracker"
COMMAND_MAX_AGE_SECONDS = 60  # an older command is dropped: a stale "on" must not fire in the night

SNOOZ_COMMANDS, SNOOZ_STATUS, SNOOZ_CLAIM = "snooz-cmd", "snooz-status.json", "snooz-claim.json"
SNOOZ_SETTINGS = "snooz-settings.json"
SNOOZ_OPEN = "snooz-tab-open"  # touched by the web app while the SNOOZ tab is on screen
LAMP_COMMANDS, LAMP_STATUS, LAMP_CLAIM = "lamp-cmd", "lamp-status.json", "lamp-claim.json"

_send_lock = threading.Lock()
_last_id = 0


def read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)  # readers never see a half-written file


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# ---------- commands ----------

def send(folder: Path, command: dict, now: float) -> int:
    """Queue a command and return its id: milliseconds since 1970, nudged so that every id is new."""
    global _last_id
    with _send_lock:
        command_id = int(now * 1000)
        if 0 <= _last_id - command_id < 1000:  # further ahead means the Pi's clock was set back
            command_id = _last_id + 1
        _last_id = command_id
        write_json(folder / f"{command_id}.json", command)
    return command_id


def take(folder: Path, now: float) -> list[tuple[int, dict]]:
    """Every queued (id, command), oldest first. All the files are deleted, stale and unreadable ones too."""
    waiting = sorted((int(path.stem), path) for path in folder.glob("*.json") if path.stem.isdecimal())
    commands = []
    for command_id, path in waiting:
        command = read_json(path)
        path.unlink(missing_ok=True)
        if command is not None and abs(now - command_id / 1000) <= COMMAND_MAX_AGE_SECONDS:
            commands.append((command_id, command))
    return commands


# ---------- claims ----------

def claim(path: Path, seconds: float, now: float | None = None) -> None:
    """Take the device for at most this long. It also ends when this process does, however it dies."""
    write_json(path, {"pid": os.getpid(), "boot": _boot_id(), "until": int((time.time() if now is None else now) + seconds)})


def release(path: Path) -> None:
    held = read_json(path)
    if held and held.get("pid") == os.getpid():
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # it ends with this process anyway


def claimed(path: Path, now: float) -> bool:
    held = read_json(path)
    if not held or not isinstance(held.get("pid"), int) or not number(held.get("until")):
        return False
    return now < held["until"] and held.get("boot") == _boot_id() and _alive(held["pid"])


def _boot_id() -> str | None:
    """Changes at every boot, so a claim left by a power cut can't pass for a new process with the same pid."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def _alive(pid: int) -> bool:
    # not os.kill(pid, 0): on Windows that ends the process
    return not Path("/proc/self").exists() or Path(f"/proc/{pid}").exists()
