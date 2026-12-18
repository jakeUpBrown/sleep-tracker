#!/usr/bin/env python3
"""Runs the web app's SNOOZ tab: live control, the sleep timer and the schedules.

Usage:
  python -u snooz_service.py         run it (the sleepsnooz service does this)
  python -u snooz_service.py --fake  the same with a pretend SNOOZ, to try the web app on a laptop

The web app queues commands in ~/sleeptracker/snooz-cmd/ and reads ~/sleeptracker/snooz-status.json.
Schedules are in ~/sleeptracker/snooz-settings.json, written by the web app.

The SNOOZ takes one Bluetooth connection at a time, so this holds it only while the tab is on screen or there
is something to do. The alarm comes first: snooz_ctl.py, which wake.py runs for its fade, puts a claim on the
SNOOZ, and this lets go within a second or so, whatever it was doing, and refuses commands until the claim ends.
"""
import asyncio
import json
import signal
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from control import mailbox  # noqa: E402
from snooz.snooz_schedule import GRACE_SECONDS, due_events, stored_schedules  # noqa: E402

CONFIG = Path.home() / "snooz.json"
TICK_SECONDS = 0.3
CLAIM_CHECK_SECONDS = 0.25
SCAN_SECONDS = 15
CONNECT_TIMEOUT_SECONDS = 60
WRITE_TIMEOUT_SECONDS = 20
RECONNECT_SECONDS = 10     # between tries while the SNOOZ can't be found
TAB_OPEN_SECONDS = 30      # the web app touches its marker every 10 s while the tab is on screen
STATUS_SECONDS = 20        # snooz-status.json is written at least this often
SETTLE_SECONDS = 3         # a state report sent just before a command can arrive just after it
MIN_VOLUME = 10            # lower values have no effect on the SNOOZ
TIMER_FADE_SECONDS = 30
TIMER_MAX_MINUTES = 12 * 60

BUSY = "The alarm or a script is using the SNOOZ. Try again in a moment."
NO_CLOCK = "Schedules are waiting for the Pi to get the time from the internet."


class LinkError(Exception):
    """The SNOOZ couldn't be reached or refused a command; the message is for the web page."""


class Claimed(Exception):
    """snooz_ctl.py wants the SNOOZ: let go now."""


def clock_is_set() -> bool:
    """False after a boot until the time is fetched: the Pi has no clock battery, so after a power cut it carries
    on from the time it went off, and a schedule would run hours late."""
    synced = Path("/run/systemd/timesync/synchronized")
    return synced.exists() or not synced.parent.exists() or Path("/dev/rtc0").exists()


def clock12(unix: float, seconds: bool = False) -> str:
    return time.strftime("%I:%M:%S %p" if seconds else "%I:%M %p", time.localtime(unix)).lstrip("0")


# ---------- the SNOOZ ----------

class PysnoozLink:
    """The real SNOOZ. pysnooz is imported here so that the tests and --fake don't need it.

    It uses a few of pysnooz's private parts, which is safe only because requirements.txt pins 0.10.0."""

    def __init__(self, config: Path = CONFIG) -> None:
        self.config = config
        self.device = None
        self.client = None  # the Bluetooth connection itself, see disconnect()

    @property
    def connected(self) -> bool:
        return self.device is not None and self.device.is_connected

    def state(self) -> dict:
        s = self.device.state
        return {"on": s.on, "volume": s.volume, "light_on": s.light_on, "light_brightness": s.light_brightness,
                "night_mode": s.night_mode_enabled}

    async def connect(self) -> None:
        import pysnooz
        from bleak import BleakScanner
        from bleak_retry_connector import close_stale_connections_by_address
        from pysnooz.commands import get_device_info

        await self.disconnect()
        try:
            saved = json.loads(self.config.read_text())
            address = saved["address"]
            adv = pysnooz.SnoozAdvertisementData(pysnooz.SnoozDeviceModel(saved["model"]),
                                                 pysnooz.SnoozFirmwareVersion(saved["firmware"]), saved["password"])
        except FileNotFoundError:
            raise LinkError("The SNOOZ isn't paired yet. Run snooz_pair.py on the Pi first.") from None
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise LinkError(f"snooz.json can't be used ({type(e).__name__}). Run snooz_pair.py again.") from None
        await close_stale_connections_by_address(address)  # one left by a killed process hides it from the scan
        found = await BleakScanner.find_device_by_address(address, timeout=SCAN_SECONDS)
        if found is None:
            raise LinkError("Can't find the SNOOZ. Is it plugged in, and the SNOOZ phone app closed?")
        self.device = pysnooz.SnoozDevice(found, adv)
        self._keep_client(self.device)
        await self._run(get_device_info())
        # pysnooz only learns the state from the SNOOZ's next change, so read it once
        self.device._store.patch(await self.device._api.async_read_state())

    def _keep_client(self, device) -> None:
        create_api = device._async_create_api

        async def create_and_keep():
            api = await create_api()
            self.client = api._client
            return api
        device._async_create_api = create_and_keep

    async def disconnect(self) -> None:
        """Interrupted while it is still logging in, pysnooz forgets its Bluetooth client without closing it. The
        SNOOZ would stay connected and the alarm's fade couldn't find it, so the client is always closed here."""
        device, self.device = self.device, None
        if device is None:
            return
        try:
            await device.async_disconnect()
        except Exception as e:  # e.g. pysnooz asserts when the SNOOZ has already gone
            print(f"while disconnecting: {type(e).__name__}: {e}", flush=True)
        finally:
            # async_disconnect leaves this running if the connection had just dropped, and it would reconnect
            if device._reconnection_task is not None:
                device._reconnection_task.cancel()
            client, self.client = self.client, None
            if client is not None and client.is_connected:
                try:
                    await client.disconnect()
                except Exception as e:
                    print(f"while closing the connection: {type(e).__name__}: {e}", flush=True)

    async def set_power(self, on: bool) -> None:
        import pysnooz
        await self._run(pysnooz.turn_on() if on else pysnooz.turn_off(), on=on)

    async def set_volume(self, percent: int) -> None:
        import pysnooz
        await self._run(pysnooz.set_volume(percent), volume=percent)

    async def set_light(self, brightness: int) -> None:
        import pysnooz
        await self._run(pysnooz.set_light_brightness(brightness), light_on=brightness > 0,
                        light_brightness=brightness, night_mode_enabled=False)

    async def set_night_mode(self, on: bool) -> None:
        import pysnooz
        await self._run(pysnooz.enable_night_mode() if on else pysnooz.disable_night_mode(), night_mode_enabled=on)

    async def _run(self, command, **expected) -> None:
        from pysnooz.model import SnoozDeviceState
        device = self.device
        if device is None:
            raise LinkError("The SNOOZ isn't connected.")
        result = await device.async_execute_command(command)
        if result.status.name != "SUCCESSFUL":
            raise LinkError(f"The SNOOZ didn't take the command ({result.status.name.replace('_', ' ').lower()}).")
        device._store.patch(SnoozDeviceState(**expected))  # its own report of the change comes a moment later


class FakeLink:
    """A pretend SNOOZ for --fake and the tests."""

    def __init__(self, delay: float = 0.0) -> None:
        self.delay = delay
        self.connected = False
        self.values = {"on": False, "volume": 40, "light_on": True, "light_brightness": 50, "night_mode": False}
        self.problem: str | None = None
        self.calls: list[tuple] = []

    def state(self) -> dict:
        return dict(self.values)

    async def connect(self) -> None:
        self.calls.append(("connect",))
        await asyncio.sleep(self.delay)
        if self.problem:
            raise LinkError(self.problem)
        self.connected = True

    async def disconnect(self) -> None:
        self.calls.append(("disconnect",))
        self.connected = False

    async def _set(self, name: str, value, **values) -> None:
        self.calls.append((name, value))
        if self.problem:
            raise LinkError(self.problem)
        self.values.update(values)

    async def set_power(self, on: bool) -> None:
        await self._set("power", on, on=on)

    async def set_volume(self, percent: int) -> None:
        await self._set("volume", percent, volume=percent)

    async def set_light(self, brightness: int) -> None:
        await self._set("light", brightness, light_on=brightness > 0, light_brightness=brightness, night_mode=False)

    async def set_night_mode(self, on: bool) -> None:
        await self._set("night_mode", on, night_mode=on, light_on=False, light_brightness=0)


# ---------- the controller ----------

@dataclass
class Fade:
    """A volume ramp, stepped by tick(): pysnooz's own fades can't be interrupted cleanly by another command."""
    kind: str  # "in" or "out"
    start: float
    end: float
    high: int  # fading out, also the volume to leave set for next time

    def volume(self, now: float) -> int:
        done = 1.0 if now >= self.end else max(0.0, (now - self.start) / (self.end - self.start))
        return round(MIN_VOLUME + (self.high - MIN_VOLUME) * (done if self.kind == "in" else 1 - done))


def saved_fade(saved) -> Fade | None:
    if not isinstance(saved, dict) or saved.get("kind") not in ("in", "out"):
        return None
    if not all(mailbox.number(saved.get(key)) for key in ("start", "end", "high")) or saved["start"] >= saved["end"]:
        return None
    return Fade(saved["kind"], saved["start"], saved["end"], min(100, max(MIN_VOLUME, int(saved["high"]))))


class SnoozController:
    def __init__(self, base: Path, link, clock=time.time, log=print, clock_set=clock_is_set) -> None:
        self.base = base
        self.link = link
        self.clock = clock
        self.log = log
        self.clock_set = clock_set
        saved = mailbox.read_json(base / mailbox.SNOOZ_STATUS) or {}
        self.timer_end: int | None = saved.get("timer_end") if mailbox.number(saved.get("timer_end")) else None
        done = saved.get("done")
        self.done: list[str] = [key for key in done if isinstance(key, str)] if isinstance(done, list) else []
        self.last_id: int = saved.get("last_id") if isinstance(saved.get("last_id"), int) else 0
        self.state = "idle"  # idle, connecting, connected, not_found or busy
        self.problem: str | None = None           # why the SNOOZ can't be used right now
        self.schedule_problem: str | None = None  # stays until a later schedule works
        self.known: dict = {}
        self.read_at: int | None = None
        self.fade: Fade | None = saved_fade(saved.get("fade"))  # a restart part way must still finish it
        self.taken: list = []  # commands read from the queue and not yet dealt with
        self.next_connect = 0.0
        self._written: dict | None = None
        self._written_at = 0.0

    def say(self, text: str) -> None:
        self.log(f"{clock12(self.clock(), seconds=True)} {text}")

    async def tick(self) -> None:
        try:
            if self._claimed():
                raise Claimed
            await self._work(self.clock())
        except Claimed:
            await self._let_go()
        self._write_status()

    async def _work(self, now: float) -> None:
        if self.fade and now > self.fade.end + GRACE_SECONDS:
            self.say("gave up on a fade: the SNOOZ stayed out of reach")
            self.fade = None
        self.taken = commands = self._take()
        if commands:
            self.next_connect = 0.0  # a press is worth a try straight away
        events = self._due(now)
        if not (commands or events or self._tab_open(now) or self.fade or self._timer_due(now)):
            if self.link.connected or self.state != "idle":
                await self.link.disconnect()
                self.state, self.problem = "idle", None
            return
        if not self.link.connected:
            self.taken = commands = self._timers_first(commands)
            if now < self.next_connect or not await self._connect():
                self._could_not(commands, events)
                return
            commands += self._take()
        self._read_state()
        self.taken = merge_drags(commands)
        try:
            while self.taken:
                command_id, command = self.taken[0]
                await self._run_command(command)
                self.last_id = command_id
                self.taken.pop(0)
            for event in events:
                await self._run_event(event)
            await self._run_timer()
            await self._step_fade()
        except LinkError as e:
            self.state, self.problem = "not_found", str(e)
            self.say(self.problem)
            self._could_not(self.taken, events)
            self.next_connect = self.clock() + RECONNECT_SECONDS
            await self.link.disconnect()
            return
        self._read_state()

    async def _let_go(self) -> None:
        if self.state != "busy":
            self.say("letting go of the SNOOZ for the alarm or a script")
        self.next_connect = 0.0  # a fade carries on after, or ends if the alarm has turned the SNOOZ off
        refused = self.taken + self._take()
        self.taken = []
        self._refuse(refused)
        if refused:
            self.problem = BUSY
        elif self.problem != BUSY:
            self.problem = None
        await self.link.disconnect()
        self.state = "busy"  # snooz_ctl.py waits for this before it scans, so only once the SNOOZ is free

    def _take(self) -> list:
        return mailbox.take(self.base / mailbox.SNOOZ_COMMANDS, self.clock())

    def _refuse(self, commands: list) -> None:
        if commands:
            self.last_id = commands[-1][0]

    def _could_not(self, commands: list, events: list) -> None:
        self._refuse(commands)
        if events:
            event = events[-1]
            self.schedule_problem = (f"The {clock12(event.t)} schedule couldn't turn the SNOOZ {event.kind}: "
                                     f"{self.problem}")
        self._expire_timer()

    # ----- the connection -----

    def _claimed(self) -> bool:
        return mailbox.claimed(self.base / mailbox.SNOOZ_CLAIM, self.clock())

    async def _guard(self, coroutine, timeout: float = WRITE_TIMEOUT_SECONDS) -> None:
        """Await it, but give up the moment the SNOOZ is claimed or the time is up."""
        task = asyncio.ensure_future(coroutine)
        waited = 0.0
        try:
            while not (await asyncio.wait({task}, timeout=CLAIM_CHECK_SECONDS))[0]:
                waited += CLAIM_CHECK_SECONDS
                if self._claimed():
                    raise Claimed
                if waited >= timeout:
                    raise LinkError("The SNOOZ stopped answering.")
            if task.cancelled():  # pysnooz cancels its own commands when the connection goes
                raise LinkError("The connection to the SNOOZ was lost.")
            error = task.exception()
            if isinstance(error, LinkError):
                raise error
            if error is not None:  # bleak and pysnooz raise all sorts
                raise LinkError(f"Bluetooth problem: {error or type(error).__name__}") from error
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=2)

    async def _connect(self) -> bool:
        self.state = "connecting"
        self._write_status()
        try:
            await self._guard(self.link.connect(), CONNECT_TIMEOUT_SECONDS)
        except LinkError as e:
            if str(e) != self.problem:
                self.say(str(e))
            self.state, self.problem = "not_found", str(e)
            self.next_connect = self.clock() + RECONNECT_SECONDS
            await self.link.disconnect()
            return False
        self.state, self.problem = "connected", None
        self.say("connected to the SNOOZ")
        return True

    def _read_state(self) -> None:
        if self.link.connected:
            self.state, self.known, self.read_at = "connected", self.link.state(), int(self.clock())

    def _tab_open(self, now: float) -> bool:
        try:
            return abs(now - (self.base / mailbox.SNOOZ_OPEN).stat().st_mtime) <= TAB_OPEN_SECONDS
        except OSError:
            return False

    # ----- commands -----

    def _timers_first(self, commands: list) -> list:
        """Setting or cancelling the timer doesn't need the SNOOZ, so those work while it is out of reach."""
        rest = []
        for command_id, command in commands:
            if command.get("cmd") == "timer":
                self._set_timer(command.get("value"))
                self.last_id = command_id
            else:
                rest.append((command_id, command))
        return rest

    async def _run_command(self, command: dict) -> None:
        name, value = command.get("cmd"), command.get("value")
        if name == "power":
            await self._power(value is True)
        elif name == "volume" and mailbox.number(value):
            self.fade = None
            await self._guard(self.link.set_volume(min(100, max(MIN_VOLUME, int(value) * 10))))
        elif name == "light" and mailbox.number(value):
            await self._guard(self.link.set_light(min(100, max(0, int(value)))))
        elif name == "night_mode":
            await self._guard(self.link.set_night_mode(value is True))
        elif name == "timer":
            self._set_timer(value)
        else:
            self.say(f"ignored an unknown command: {command}")
            return
        self.problem = None
        self.say(f"from the app: {name} {value}")

    async def _power(self, on: bool) -> None:
        fade, self.fade = self.fade, None
        if not on:
            self.timer_end = None
            await self._guard(self.link.set_power(False))
        if fade:  # it was part way: put the volume back
            await self._guard(self.link.set_volume(fade.high))
        if on:
            await self._guard(self.link.set_power(True))

    # ----- the sleep timer -----

    def _set_timer(self, minutes) -> None:
        if mailbox.number(minutes) and minutes > 0:
            self.timer_end = int(self.clock() + min(minutes, TIMER_MAX_MINUTES) * 60)
        else:
            self.timer_end = None

    def _timer_due(self, now: float) -> bool:
        return self.timer_end is not None and self.timer_end - TIMER_FADE_SECONDS <= now

    def _expire_timer(self) -> bool:
        if self.timer_end is None or self.clock() <= self.timer_end + GRACE_SECONDS:
            return False
        self.say(f"the {clock12(self.timer_end)} sleep timer didn't run")
        self.timer_end = None
        return True

    async def _run_timer(self) -> None:
        now = self.clock()
        if not self._timer_due(now) or self._expire_timer():
            return
        self.say("sleep timer: turning the SNOOZ off")
        await self._start_off(max(0, self.timer_end - now))
        self.timer_end = None

    # ----- schedules -----

    def _due(self, now: float) -> list:
        settings = mailbox.read_json(self.base / mailbox.SNOOZ_SETTINGS)
        saved = (settings or {}).get("updated")
        events = due_events(stored_schedules(settings), now, saved if mailbox.number(saved) else 0)
        events = [event for event in events if event.key not in self.done]
        if self.clock_set():
            if self.schedule_problem == NO_CLOCK:
                self.schedule_problem = None
            return events
        if events:
            self.schedule_problem = NO_CLOCK
        return []

    async def _run_event(self, event) -> None:
        self.say(f"schedule: {event.kind} at {clock12(event.t)}")
        if event.kind == "on":
            await self._start_on(event.volume * 10, event.fade_seconds)
        else:
            await self._start_off(event.fade_seconds)
        self.done = (self.done + [event.key])[-20:]
        self.schedule_problem = None

    # ----- fades -----

    async def _start_on(self, volume: int, seconds: float) -> None:
        self.fade = None
        if self.link.state()["on"]:
            seconds = 0  # already on: just go to the scheduled volume
        await self._guard(self.link.set_volume(MIN_VOLUME if seconds else volume))
        await self._guard(self.link.set_power(True))
        if seconds:
            now = self.clock()
            self.fade = Fade("in", now, now + seconds, volume)

    async def _start_off(self, seconds: float) -> None:
        state = self.link.state()
        if not state["on"]:
            self.fade = None  # e.g. the alarm's fade already turned it off
            return
        high = self.fade.high if self.fade else state["volume"]
        if not seconds or high is None:
            await self._power(False)
            return
        now = self.clock()
        self.fade = Fade("out", now, now + seconds, max(high, MIN_VOLUME))

    async def _step_fade(self) -> None:
        fade = self.fade
        if fade is None:
            return
        now, state = self.clock(), self.link.state()
        if not state["on"] and now >= fade.start + SETTLE_SECONDS:  # switched off on the SNOOZ itself
            await self._guard(self.link.set_volume(fade.high))
            self.fade = None
            return
        volume = fade.volume(now)
        if volume != state["volume"]:
            await self._guard(self.link.set_volume(volume))
        if now < fade.end:
            return
        if fade.kind == "out":
            await self._guard(self.link.set_power(False))
            await self._guard(self.link.set_volume(fade.high))
        self.fade = None
        self.say(f"fade {fade.kind} finished")

    # ----- status -----

    def status(self) -> dict:
        return {"state": self.state, "problem": self.problem, "schedule_problem": self.schedule_problem,
                **self.known, "read_at": self.read_at,
                "fade": asdict(self.fade) if self.fade else None,
                "timer_end": self.timer_end, "last_id": self.last_id, "done": self.done}

    def _write_status(self) -> None:
        now, status = self.clock(), self.status()
        content = {key: value for key, value in status.items() if key != "read_at"}
        if content == self._written and 0 <= now - self._written_at < STATUS_SECONDS:
            return
        try:
            mailbox.write_json(self.base / mailbox.SNOOZ_STATUS, {**status, "updated": int(now)})
        except OSError as e:
            self.say(f"could not write {mailbox.SNOOZ_STATUS}: {e}")
        self._written, self._written_at = content, now


def merge_drags(commands: list) -> list:
    """Dragging a slider queues many values: keep only the last of each run of the same kind."""
    return [item for i, item in enumerate(commands)
            if i + 1 == len(commands) or item[1].get("cmd") not in ("volume", "light")
            or commands[i + 1][1].get("cmd") != item[1].get("cmd")]


async def run_forever(controller: SnoozController) -> None:
    last_error = None
    while True:
        try:
            await controller.tick()
            last_error = None
        except Exception as e:  # keep the schedules alive; print each new error once
            error = f"{type(e).__name__}: {e}"
            if error != last_error:
                controller.say(f"error: {error}")
            last_error = error
        await asyncio.sleep(TICK_SECONDS)


async def serve(controller: SnoozController) -> None:
    stop = asyncio.Event()
    for name in ("SIGTERM", "SIGINT"):
        try:
            asyncio.get_running_loop().add_signal_handler(getattr(signal, name), stop.set)
        except NotImplementedError:  # Windows
            pass
    running = asyncio.create_task(run_forever(controller))
    try:
        await stop.wait()
    finally:
        running.cancel()
        await asyncio.wait({running}, timeout=5)
        await controller.link.disconnect()


def main() -> None:
    fake = "--fake" in sys.argv[1:]
    link = FakeLink(delay=1.0) if fake else PysnoozLink()
    controller = SnoozController(mailbox.BASE, link, log=lambda line: print(line, flush=True))
    controller.say(f"snooz_service.py started{' with a pretend SNOOZ' if fake else ''}")
    try:
        asyncio.run(serve(controller))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
