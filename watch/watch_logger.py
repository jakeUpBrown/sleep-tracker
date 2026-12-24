#!/usr/bin/env python3
"""Record the Bangle.js 2 "Pi Sleep Log" stream to a CSV, one file per night.

Usage:
  python -u watch_logger.py            run until Ctrl+C (install.sh runs it as the sleeplog service)
  python -u watch_logger.py --forget   forget the saved watch and search again

It listens for the watch's advertisement and connects only while the watch says it is recording
(off its charger and moved), then lets go once the watch is back on its charger, so a docked watch
is free for the phone and the Web IDE. The first run saves the watch's address to ~/bangle.json.
Data goes to ~/sleeptracker/data/watch-YYYY-MM-DD.csv, named for the evening the night started.
It reconnects on its own if the watch drops off, and sets the watch's clock each time.

It also passes commands from wake.py to the watch: ~/sleeptracker/watch-cmd.json is
sent on and deleted, and ~/sleeptracker/watch-status.json says whether the watch is
connected, what the logger is doing (searching, waiting for the watch to record, connected), when
the watch was last heard, when data last arrived, when the alarm screen's button was pressed, and from the
watch's PB lines its battery level, whether the charger is live, whether it is recording and
whether it was stopped by hand (charge.py powers the dock for those last two).
"""
import asyncio
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import NamedTuple

try:
    from bleak import BleakClient, BleakScanner
except ImportError:  # lets the tests import this module without bleak; main() explains
    BleakClient = BleakScanner = None

CONFIG = Path.home() / "bangle.json"
DATA_DIR = Path.home() / "sleeptracker" / "data"
CMD = Path.home() / "sleeptracker" / "watch-cmd.json"
STATUS = Path.home() / "sleeptracker" / "watch-status.json"
UART_RX = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"  # Pi writes to the watch here
UART_TX = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"  # watch sends to the Pi here
WATCH_FIELDS = ["watch_unix", "samples", "mov_sum", "mov_max", "ax", "ay", "az", "hr", "hr_conf", "battery"]
HEADER = ["time"] + WATCH_FIELDS + ["pi_unix"]
NO_DATA_WARNING_SECONDS = 60
POLL_SECONDS = 2
COMMAND_MAX_AGE = 5 * 60  # an older command missed its moment, so it is dropped unsent
STATUS_REFRESH_SECONDS = 30  # wake.py treats a status older than 60 s as disconnected
ESPRUINO_MANUFACTURER = 0x0590  # the advert's manufacturer data is [flags], as pilog.boot.js builds it
FLAG_RECORDING = 2
SCAN_SECONDS = 6    # short scans with pauses leave the Pi's one radio free for Wi-Fi and the SNOOZ
PAUSE_SECONDS = 14
IDLE_DISCONNECT_SECONDS = 30  # connected, the watch says it stopped recording, and no row for this long
SEARCHING, WAITING, CONNECTED = "searching", "waiting", "connected"
# \x10 stops the watch echoing these back. "alarm" leaves a running alarm screen for the same alarm time alone
# (it sets PLA to that time): reloading it would start the screen's buzz ramp again. The screen reads the time
# from the file; if that can't be written (Storage full) it still loads, and takes the alarm to be now.
# A watch app from before the ramp (no RAMP in it) would buzz at full strength at once, so it is only
# loaded from the alarm time on. Without a time the alarm is now, and any running alarm screen is left alone.
ALARM_JS = ('\x10if(global.PLA!={at}&&(Date.now()>={at}000||'
            '(require("Storage").read("pilog.alarm.js",0,1500)||"").indexOf("RAMP")>0)){{'
            'try{{require("Storage").writeJSON("pilog.alarm.json",{{at:{at}}})}}catch(e){{}}'
            'load("pilog.alarm.js")}}\n')
WATCH_JS = {
    "alarm": '\x10if(!global.PLA)load("pilog.alarm.js")\n',
    "stop": "\x10if(global.PLA)load()\n",  # only an alarm screen: not whatever else the watch is showing
    "buzz": "\x10Bangle.buzz(1000)\n",
}


class Command(NamedTuple):
    cmd: str
    at: int | None = None  # "alarm" only: the alarm time, which the watch's buzz ramp leads up to


def clock12(t: datetime, seconds: bool = False) -> str:
    text = f"{t.hour % 12 or 12}:{t.minute:02d}" + (f":{t.second:02d}" if seconds else "")
    return f"{text} {'AM' if t.hour < 12 else 'PM'}"


def stamp() -> str:
    return clock12(datetime.now(), seconds=True)


def night_file(now: datetime) -> Path:
    # Anything before noon belongs to the previous evening's night
    return DATA_DIR / f"watch-{(now - timedelta(hours=12)):%Y-%m-%d}.csv"


def discard(path: Path) -> bool:
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as e:
        print(f"{stamp()} could not delete {path.name}: {e}")
        return False


def read_command(path: Path, now: float) -> Command | None:
    """The command waiting in `path`, or None. The file is deleted whatever it held."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        # Raising here would end the session at every 2 s poll and lose the night's rows
        discard(path)
        print(f"{stamp()} dropped an unreadable command file: {e}")
        return None
    if not discard(path):
        return None  # sending it anyway would repeat the command every 2 s
    try:
        message = json.loads(text)
        cmd, sent = str(message["cmd"]), float(message["sent"])
    except (ValueError, KeyError, TypeError):
        print(f"{stamp()} deleted a bad command file: {text[:80]!r}")
        return None
    if now - sent > COMMAND_MAX_AGE:
        print(f"{stamp()} dropped a stale '{cmd}' command, sent {int(now - sent) // 60} min ago")
        return None
    at = message.get("at")
    usable = isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
    return Command(cmd, int(at) if usable else None)


def command_js(command: Command) -> str | None:
    if command.cmd == "alarm" and command.at is not None:
        return ALARM_JS.format(at=command.at)
    return WATCH_JS.get(command.cmd)


def advert_flags(manufacturer_data: dict | None) -> int | None:
    data = (manufacturer_data or {}).get(ESPRUINO_MANUFACTURER)
    return int(data[0]) if data else None


def wants_logger(flags: int | None) -> bool:
    # A watch app too old to broadcast flags gets a connection, as it did before the flags existed
    return flags is None or bool(flags & FLAG_RECORDING)


def write_status(path: Path, connected: bool, last_row: int | None, awake: int | None,
                 battery: int | None = None, charging: bool | None = None,
                 recording: bool | None = None, hold: bool | None = None,
                 state: str | None = None, seen: int | None = None) -> None:
    status = {"connected": connected, "last_row": last_row, "awake": awake, "battery": battery,
              "charging": charging, "recording": recording, "hold": hold,
              "state": state or (CONNECTED if connected else SEARCHING), "seen": seen,
              "updated": int(time.time())}
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(status))
    os.replace(tmp, path)  # readers never see a half-written file


class Recorder:
    def __init__(self, status_path: Path = STATUS) -> None:
        self.rows = 0
        self.last_row = time.monotonic()
        self.status_path = status_path
        self.connected = False
        self.last_row_unix = None  # Pi time of the last saved row
        self.awake = None  # watch time the alarm screen's button was pressed
        self.battery = None    # from the watch's PB lines and data rows
        self.charging = None   # from the PB lines: is the charger live
        self.recording = None  # from the PB lines (a data row means yes)
        self.hold = None       # from the PB lines: stopped by hand
        self.state = SEARCHING
        self.seen = None       # Pi time the watch was last heard (advert or connection)
        self.said = None

    def save_status(self) -> None:
        if self.connected:
            self.seen = int(time.time())
        write_status(self.status_path, self.connected, self.last_row_unix, self.awake,
                     self.battery, self.charging, self.recording, self.hold, self.state, self.seen)

    def set_state(self, state: str) -> None:
        connected = state == CONNECTED
        if connected != self.connected:
            # What the watch said last time is not current now: charge.py must wait for a fresh line
            self.battery = self.charging = self.recording = self.hold = None
        self.connected, self.state = connected, state
        self.save_status()

    def set_connected(self, connected: bool) -> None:
        self.set_state(CONNECTED if connected else SEARCHING)

    def say_once(self, message: str) -> None:
        """Print when the message changes, so hours of waiting don't fill the log."""
        if message != self.said:
            self.said = message
            print(f"{stamp()} {message}")

    def handle_line(self, line: str) -> None:
        if line.startswith("PB,"):
            self.mark_battery(line)
            return
        if not line.startswith("PL,"):
            return  # watch console chatter, ignore
        values = line[3:].split(",")
        if values[0] == "AWAKE":
            self.mark_awake(values[1:])
            return
        if len(values) != len(WATCH_FIELDS):
            print(f"{stamp()} skipped a garbled line: {line!r}")
            return
        watch_time = datetime.fromtimestamp(int(values[0]))
        path = night_file(datetime.now())
        new = not path.exists()
        pi_unix = int(time.time())
        with path.open("a") as f:
            if new:
                f.write(",".join(HEADER) + "\n")
            f.write(",".join([watch_time.isoformat(timespec="seconds"), *values, str(pi_unix)]) + "\n")
        self.rows += 1
        self.last_row = time.monotonic()
        self.last_row_unix = pi_unix
        try:
            self.battery = int(values[-1])
        except ValueError:
            pass
        self.recording = True
        self.save_status()
        if self.rows % 6 == 1:  # print about once a minute
            row = dict(zip(WATCH_FIELDS, values))
            print(f"{stamp()} saved {self.rows} rows to {path.name}: movement {row['mov_sum']}, "
                  f"heart rate {row['hr'] or '-'} (confidence {row['hr_conf']}), battery {row['battery']}%")

    def mark_battery(self, line: str) -> None:
        # PB,<battery %>,<flags>: flags bit 0 charger live, bit 1 recording, bit 2 stopped by hand
        try:
            battery, flags = line[3:].split(",")
            self.battery, flags = int(battery), int(flags)
        except ValueError:
            print(f"{stamp()} skipped a garbled line: {line!r}")
            return
        self.charging, self.recording, self.hold = bool(flags & 1), bool(flags & 2), bool(flags & 4)
        self.save_status()

    def mark_awake(self, values: list[str]) -> None:
        try:
            self.awake = int(values[0])
        except (IndexError, ValueError):
            self.awake = int(time.time())  # the press is real even if its time got garbled
        self.save_status()
        print(f"{stamp()} watch button pressed: awake at {clock12(datetime.fromtimestamp(self.awake))}")


async def find_watch(timeout: float = SCAN_SECONDS):
    """(device, flags byte or None) from the watch's newest advertisement in this scan, or None."""
    address = json.loads(CONFIG.read_text())["address"].upper() if CONFIG.exists() else None
    latest = None

    def on_advert(device, adv) -> None:
        nonlocal latest
        if address:
            if device.address.upper() != address:
                return
        elif not (adv.local_name or device.name or "").startswith("Bangle.js"):
            return
        latest = (device, advert_flags(adv.manufacturer_data))  # the newest wins: BlueZ may replay an old one first

    async with BleakScanner(on_advert):
        await asyncio.sleep(timeout)
    if latest and not address:
        device = latest[0]
        CONFIG.write_text(json.dumps({"address": device.address, "name": device.name}, indent=2))
        print(f"{stamp()} found {device.name} ({device.address}), saved to {CONFIG}")
    return latest


async def send(client: BleakClient, text: str) -> None:
    data = text.encode()
    for i in range(0, len(data), 20):
        await client.write_gatt_char(UART_RX, data[i:i + 20], response=True)


async def send_waiting_command(client: BleakClient) -> None:
    command = read_command(CMD, time.time())
    if command is None:
        return
    js = command_js(command)
    if js is None:
        print(f"{stamp()} ignored an unknown watch command: {command.cmd!r}")
        return
    await send(client, js)
    print(f"{stamp()} sent '{command.cmd}' to the watch")


async def run_session(device, recorder: Recorder) -> bool:
    """Log until the watch drops off (False) or says it has stopped recording (True)."""
    buffer = bytearray()
    disconnected = asyncio.Event()

    def on_data(_, data: bytearray) -> None:
        buffer.extend(data)
        while b"\n" in buffer:
            line, _, rest = bytes(buffer).partition(b"\n")
            buffer[:] = rest
            recorder.handle_line(line.decode(errors="replace").strip())

    async with BleakClient(device, disconnected_callback=lambda _: disconnected.set()) as client:
        await client.start_notify(UART_TX, on_data)
        # \x10 stops the watch echoing the command back
        await send(client, f"\x10setTime({time.time():.3f})\n")
        print(f"{stamp()} connected to the watch and set its clock")
        recorder.set_state(CONNECTED)
        recorder.last_row = time.monotonic()
        warned = status_saved = time.monotonic()
        while not disconnected.is_set():
            try:
                await asyncio.wait_for(disconnected.wait(), POLL_SECONDS)
            except TimeoutError:
                await send_waiting_command(client)
                now = time.monotonic()
                if now - recorder.last_row > NO_DATA_WARNING_SECONDS and now - warned > NO_DATA_WARNING_SECONDS:
                    warned = now
                    print(f"{stamp()} connected but no data for a minute. "
                          "Is Pi Sleep Log switched ON on the watch?")
                # Rows refresh the status every 10 s; this keeps it fresh when the watch isn't recording
                if now - recorder.last_row > STATUS_REFRESH_SECONDS and now - status_saved > STATUS_REFRESH_SECONDS:
                    status_saved = now
                    recorder.save_status()
                if recorder.recording is False and now - recorder.last_row > IDLE_DISCONNECT_SECONDS:
                    print(f"{stamp()} the watch stopped recording: letting go of it until it records again")
                    return True
    print(f"{stamp()} watch disconnected")
    return False


async def main() -> None:
    if BleakClient is None:
        sys.exit("bleak is not installed. Run this with ~/snooz-env/bin/python (install.sh sets it up).")
    if "--forget" in sys.argv:
        CONFIG.unlink(missing_ok=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    recorder = Recorder()
    recorder.set_state(SEARCHING)
    delay = 5
    while True:
        try:
            found = await find_watch()
        except Exception as e:  # the Bluetooth adapter can be busy or still coming up
            recorder.say_once(f"could not scan for the watch: {e}")
            found = None
        if found is None:
            recorder.set_state(SEARCHING)
            recorder.say_once("watch not found. Is it nearby, and is your phone or laptop disconnected from it?")
            await asyncio.sleep(PAUSE_SECONDS)
            continue
        device, flags = found
        recorder.seen = int(time.time())
        if not wants_logger(flags):
            recorder.set_state(WAITING)
            recorder.say_once("watch found, not recording: waiting for it to be put on")
            await asyncio.sleep(PAUSE_SECONDS)
            continue
        recorder.said = None
        rows_before = recorder.rows
        idle = False
        try:
            idle = await run_session(device, recorder)
        except Exception as e:  # BlueZ errors vary a lot; just retry
            print(f"{stamp()} connection problem: {e}")
        recorder.set_state(WAITING if idle else SEARCHING)
        if idle or recorder.rows > rows_before:
            delay = 5
        if idle:
            await asyncio.sleep(PAUSE_SECONDS)  # the watch's advert needs a moment to say it stopped
            continue
        print(f"{stamp()} reconnecting in {delay} s")
        await asyncio.sleep(delay)
        delay = min(delay * 2, 60)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Stopped.")
