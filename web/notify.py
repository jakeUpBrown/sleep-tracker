#!/usr/bin/env python3
"""Phone notification for the diary's hour-later rating, sent through ntfy (https://ntfy.sh).

Usage:
  python3 notify.py --setup http://192.168.1.42:8000   make ~/sleeptracker/notify.json; the address is what a tap opens
  python3 notify.py --test                             send a test notification now
  python3 notify.py                                    show what is set up

sleepweb.py calls check_later() every CHECK_SECONDS. Anyone who knows the topic can read or send the
notification, so it lives in notify.json, outside the repo. Without that file nothing is ever sent.
Uses only the Python standard library, like the web app.
"""
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE = Path.home() / "sleeptracker"
CONFIG = "notify.json"
STATE = "later-notified.json"  # night -> the tries made, so a restart never sends a second one
# as LATER_SECONDS and LATER_GIVE_UP_SECONDS in sleepweb.html, so a notification always finds its card
LATER_SECONDS = 3600
GIVE_UP_SECONDS = 8 * 3600
CHECK_SECONDS = 30
RETRY_SECONDS = 300
MAX_TRIES = 5
KEPT_NIGHTS = 14
DEFAULT_SERVER = "https://ntfy.sh"
TIMEOUT_SECONDS = 15
TOPIC_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
ADDRESS_RE = re.compile(r"https?://[^\s/#]+[^\s#]*")
TOPIC_LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"  # none that look alike: it is typed into the phone once
TOPIC_LENGTH = 20
TITLE = "Sleep tracker"
LATER_TEXT = "An hour on: how rested do you feel now? Tap to answer."
TEST_TEXT = "Test from the sleep tracker. Tap to open the app."


class NotSent(Exception):
    """The message certainly never reached the server, so sending it again can't make a second notification."""


def _whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _read(path: Path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return None


def _write(path: Path, data, private: bool = False) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# ---------- when to send ----------

def later_due(entry, now: float) -> bool:
    """True while this night's hour-later rating is wanted: an hour after "Rested right now" was saved,
    until it is given or the page stops asking."""
    if not isinstance(entry, dict):
        return False
    wake, later = entry.get("wake"), entry.get("later")
    first = wake.get("rested_at") if isinstance(wake, dict) else None
    if not _whole(first):
        return False
    if isinstance(later, dict) and later.get("rested") is not None:
        return False
    return first + LATER_SECONDS <= now < first + GIVE_UP_SECONDS


def may_try(record, now: float) -> bool:
    """Whether this night's notification may be sent now, given what STATE holds for the night."""
    if record is None:
        return True
    if not isinstance(record, dict) or record.get("done") is not False:
        return False
    tries, tried_at = record.get("tries"), record.get("tried_at")
    if not _whole(tries) or not _whole(tried_at):
        return False
    return tries < MAX_TRIES and now >= tried_at + RETRY_SECONDS


def read_state(base: Path) -> dict:
    state = _read(base / STATE)
    return state if isinstance(state, dict) else {}


def write_state(base: Path, state: dict) -> None:
    _write(base / STATE, {night: state[night] for night in sorted(state)[-KEPT_NIGHTS:]})


def check_later(base: Path, date: str, entry, now: float, send=None) -> str | None:
    """Send the hour-later notification for the night `date` if it is due and hasn't gone out yet.
    Returns a line for the log when it did something."""
    if not later_due(entry, now):
        return None
    try:
        config = read_config(base)
    except ValueError as e:
        config = e
    if config is None:
        return None
    state = read_state(base)
    record = state.get(date)
    if not may_try(record, now):
        return None
    tries = (record["tries"] if record else 0) + 1
    # saved as done before sending: if the Pi dies mid-send, the restart must not send a second one
    state[date] = {"tries": tries, "tried_at": int(now), "done": True}
    write_state(base, state)
    try:
        if isinstance(config, ValueError):
            raise NotSent(str(config))
        (send or publish)(config, message(config, LATER_TEXT))
    except NotSent as e:
        state[date]["done"] = False
        write_state(base, state)
        return f"hour-later notification not sent ({e}), {'will try again' if tries < MAX_TRIES else 'giving up'}"
    except Exception as e:  # a timeout, say: it may have arrived, so no second try
        return f"hour-later notification may not have arrived ({e!r}), not sending it again"
    return f"hour-later notification sent for {date}"


# ---------- ntfy ----------

def read_config(base: Path) -> dict | None:
    """notify.json as {"server", "topic", "click"}, or None when there is none. ValueError says what is wrong with it."""
    path = base / CONFIG
    if not path.exists():
        return None
    stored = _read(path)
    if not isinstance(stored, dict):
        raise ValueError(f"{CONFIG} can't be read")
    topic, server, address = stored.get("topic"), stored.get("server", DEFAULT_SERVER), stored.get("url")
    if not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic):
        raise ValueError(f"{CONFIG} needs a topic of letters, digits, - and _")
    if not isinstance(server, str) or not ADDRESS_RE.fullmatch(server):
        raise ValueError(f"{CONFIG}: server must look like {DEFAULT_SERVER}")
    if address is not None and (not isinstance(address, str) or not ADDRESS_RE.fullmatch(address)):
        raise ValueError(f"{CONFIG}: url must look like http://192.168.1.42:8000")
    return {"server": server.rstrip("/") + "/", "topic": topic,
            "click": address.rstrip("/") + "/#sleep" if address else None}


def message(config: dict, text: str) -> dict:
    body = {"topic": config["topic"], "title": TITLE, "message": text}
    if config["click"]:
        body["click"] = config["click"]
    return body


def publish(config: dict, body: dict) -> None:
    request = urllib.request.Request(config["server"], data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            response.read()
    except urllib.error.HTTPError as e:
        raise NotSent(f"the ntfy server answered {e.code}") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise
        raise NotSent(f"can't reach the ntfy server: {e.reason}") from None


# ---------- setting up ----------

def new_topic() -> str:
    return "sleep-" + "".join(secrets.choice(TOPIC_LETTERS) for _ in range(TOPIC_LENGTH))


def setup(base: Path, address: str | None = None) -> dict:
    """Make notify.json, or change its address. An existing topic is kept, so the phone stays subscribed."""
    stored = _read(base / CONFIG)
    stored = stored if isinstance(stored, dict) else {}
    topic = stored.get("topic")
    config = {"server": stored.get("server", DEFAULT_SERVER),
              "topic": topic if isinstance(topic, str) and TOPIC_RE.fullmatch(topic) else new_topic()}
    address = address or stored.get("url")
    if address:
        if not isinstance(address, str) or not ADDRESS_RE.fullmatch(address):
            raise ValueError("the address must look like http://192.168.1.42:8000")
        config["url"] = address.rstrip("/")
    base.mkdir(parents=True, exist_ok=True)
    _write(base / CONFIG, config, private=True)
    return config


def main() -> None:
    args = sys.argv[1:]
    try:
        if args[:1] == ["--setup"]:
            config = setup(BASE, args[1] if len(args) > 1 else None)
            print(f"Saved {BASE / CONFIG}")
            print(f"Topic:  {config['topic']}")
            print(f"Server: {config['server']}")
            print(f"A tap opens: {config['url'] + '/#sleep' if 'url' in config else 'nothing (no address given)'}")
            print("In the ntfy app on your phone: + > Subscribe to topic, and type the topic exactly.")
            print(f"Then try it: python3 {Path(__file__).resolve()} --test")
            return
        config = read_config(BASE)
        if config is None:
            print(f"Not set up: there is no {BASE / CONFIG}. Run this with --setup and the web app's address.")
            sys.exit(1 if args else 0)
        if args[:1] == ["--test"]:
            publish(config, message(config, TEST_TEXT))
            print(f"Sent at {time.strftime('%I:%M:%S %p').lstrip('0')}. It should be on your phone within seconds.")
            return
        print(f"Topic:  {config['topic']}")
        print(f"Server: {config['server']}")
        print(f"A tap opens: {config['click'] or 'nothing (no address given)'}")
        for night, record in sorted(read_state(BASE).items())[-3:]:
            if not isinstance(record, dict) or not _whole(record.get("tried_at")):
                continue
            at = time.strftime("%I:%M %p", time.localtime(record["tried_at"])).lstrip("0")
            print(f"Night of {night}: " + (f"sent at {at}" if record.get("done") is not False
                                           else f"not sent, {record.get('tries')} tries, the last at {at}"))
    except (ValueError, NotSent, OSError) as e:
        print(f"Problem: {e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
