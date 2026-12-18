#!/usr/bin/env python3
"""Runs the web app's Lamp tab: the LED strip as an ordinary lamp, outside the alarm's sunrise.

Usage:
  python -u lamp.py         run it (the sleeplamp service does this)
  python -u lamp.py --fake  print the colours instead of driving the strip, to try the web app on a laptop

The web app queues commands in ~/sleeptracker/lamp-cmd/ and reads ~/sleeptracker/lamp-status.json.

The alarm comes first: sunrise.py puts a claim on the strip while it runs, and for as long as that lasts this
writes nothing to the strip and refuses commands. A lamp that was on is forgotten, so it doesn't come back
after the sunrise.
"""
import re
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from control import mailbox  # noqa: E402
from sunrise.sunrise import (  # noqa: E402
    Light, cap_scale, channel_budget, clock12, dither, frame, intensity, is_rgbw, load_settings, open_strip,
    ramp_color, strip_config,
)

TICK_SECONDS = 0.2
RAMP_STEP_SECONDS = 1
STATUS_SECONDS = 20      # lamp-status.json is written at least this often
MIN_BRIGHTNESS = 5       # below this hardly any LED gets a whole step
MAX_MINUTES = 12 * 60
GAMMA = 2.2              # screen colours are gamma-encoded, LED levels are linear
COLOR_RE = re.compile(r"#[0-9a-fA-F]{6}")

BUSY = "The alarm's sunrise or a script is using the light."


def hex_levels(color: str, rgbw: bool) -> tuple:
    """A screen colour as strip levels, with the part common to red, green and blue moved to the W LED."""
    r, g, b = ((int(color[i:i + 2], 16) / 255) ** GAMMA * 255 for i in (1, 3, 5))
    if not rgbw:
        return r, g, b
    white = min(r, g, b)
    return r - white, g - white, b - white, white


def lamp_frame(color: tuple, gain: float, config: dict) -> list:
    """Every LED in this colour; gain 1.0 is the sunrise's own peak, and max_amps always holds."""
    peak = cap_scale(ramp_color(1.0, is_rgbw(config)), config)
    levels = [c * gain * peak for c in color]
    scale = cap_scale(levels, config)
    return dither([min(255.0, c * scale) for c in levels], config["leds"])


def _between(value, low: float, high: float) -> bool:
    return mailbox.number(value) and low <= value <= high


class Lamp:
    def __init__(self, base: Path, open_light, clock=time.time, log=print) -> None:
        """open_light(config) returns a Light, or raises when the strip can't be opened."""
        self.base = base
        self.open_light = open_light
        self.clock = clock
        self.log = log
        self.on = False
        self.brightness = 50
        self.mode = "tone"      # "tone" is a colour from the sunrise, "color" any colour
        self.tone = 100         # 0 is the sunrise's deep red, 100 its warm white
        self.color = "#ffb060"
        self.off_at: int | None = None
        self.sunrise: dict | None = None  # {"start", "full"} while a sunrise is playing
        self.problem: str | None = None
        self.busy = False
        self.last_id = 0
        self.light: Light | None = None
        self._next_step = 0.0
        self._written: dict | None = None
        self._written_at = 0.0
        self._restore(mailbox.read_json(base / mailbox.LAMP_STATUS) or {})

    def say(self, text: str) -> None:
        self.log(f"{clock12(self.clock(), seconds=True)} {text}")

    def _restore(self, saved: dict) -> None:
        self._set(saved)
        if isinstance(saved.get("last_id"), int):
            self.last_id = saved["last_id"]
        if saved.get("on") is True and not self._claimed():
            self.say("the lamp was on when this stopped: turning it off")  # the strip holds its last frame
            self._render()

    # ----- one step -----

    def tick(self) -> None:
        now = self.clock()
        commands = mailbox.take(self.base / mailbox.LAMP_COMMANDS, now)
        if self._claimed():
            self._yield(bool(commands))
        else:
            if self.busy:
                self.busy, self.problem = False, None
            self._work([command for _, command in commands], now)
        if commands:
            self.last_id = commands[-1][0]
        self._write_status()

    def _work(self, commands: list[dict], now: float) -> None:
        for command in commands:
            self._run(command, now)
        expired = self.on and self.off_at is not None and now >= self.off_at
        if expired:
            self.say("auto-off")
            self._turn_off()
        if commands or expired or (self.sunrise and now >= self._next_step):
            self._next_step = now + RAMP_STEP_SECONDS
            self._render()

    def _claimed(self) -> bool:
        return mailbox.claimed(self.base / mailbox.LAMP_CLAIM, self.clock())

    def _yield(self, refused: bool) -> None:
        if not self.busy:
            self.say("leaving the strip to sunrise.py")
            self.problem = None
        self.busy = True
        self._turn_off()
        if self.light is not None:
            self.light.last = None  # sunrise.py is drawing now, so what is showing is unknown
        if refused:
            self.problem = BUSY

    def stop(self) -> None:
        if self.on and not self._claimed():
            self._turn_off()
            self._render()
        self._write_status()

    # ----- commands -----

    def _run(self, command: dict, now: float) -> None:
        name = command.get("cmd")
        if name == "off":
            self._turn_off()
        elif name == "set":
            self._set(command)
            if self.sunrise and ("tone" in command or "color" in command):
                self.sunrise = None
            if command.get("on") is True:
                self.on = True
        elif name == "sunrise" and _between(command.get("minutes"), 1, 60):
            self.on, self.mode, self.tone = True, "tone", 100  # where it ends up
            self.sunrise = {"start": now, "full": now + command["minutes"] * 60}
            self.off_at = None
        elif name == "auto_off":
            minutes = command.get("minutes")
            self.off_at = int(now + minutes * 60) if self.on and _between(minutes, 1, MAX_MINUTES) else None
        else:
            self.say(f"ignored an unknown command: {command}")
            return
        self.say(f"from the app: {command}")

    def _set(self, values: dict) -> None:
        if _between(values.get("brightness"), MIN_BRIGHTNESS, 100):
            self.brightness = int(values["brightness"])
        if _between(values.get("tone"), 0, 100):
            self.tone = int(values["tone"])
        if isinstance(values.get("color"), str) and COLOR_RE.fullmatch(values["color"]):
            self.color = values["color"].lower()
        if values.get("mode") in ("tone", "color"):
            self.mode = values["mode"]

    def _turn_off(self) -> None:
        self.on, self.off_at, self.sunrise = False, None, None

    # ----- the strip -----

    def pixels(self, config: dict) -> list:
        if not self.on:
            return frame(None, 0, config)
        rgbw, gain = is_rgbw(config), intensity(self.brightness / 100)
        if self.sunrise:
            start, full = self.sunrise["start"], self.sunrise["full"]
            progress = min(1.0, max(0.0, (self.clock() - start) / (full - start)))
            return lamp_frame(ramp_color(progress, rgbw), gain * intensity(progress), config)
        color = hex_levels(self.color, rgbw) if self.mode == "color" else ramp_color(self.tone / 100, rgbw)
        return lamp_frame(color, gain, config)

    def _render(self) -> None:
        if self.sunrise and self.clock() >= self.sunrise["full"]:
            self.say("the sunrise has reached full")
            self.sunrise = None
        config = strip_config(load_settings(self.base / "settings.json"))
        try:
            if channel_budget(config) <= 0:
                raise ValueError(f"max_amps {config['max_amps']:g} is too low for {config['leds']} LEDs")
            if self.light is None or self.light.config != config:
                self.light = self.open_light(config)
            self.light.show(self.pixels(config))
            self.problem = None
        except Exception as e:  # ImportError off the Pi, OSError/RuntimeError/ValueError from SPI
            problem = f"Can't drive the LED strip: {type(e).__name__}: {e}"
            if problem != self.problem:
                self.say(problem)
            self.problem, self.light = problem, None
            self._turn_off()

    # ----- status -----

    def status(self) -> dict:
        return {"on": self.on, "brightness": self.brightness, "mode": self.mode, "tone": self.tone,
                "color": self.color, "off_at": self.off_at,
                "sunrise_full": int(self.sunrise["full"]) if self.sunrise else None,
                "busy": self.busy, "problem": self.problem, "last_id": self.last_id}

    def _write_status(self) -> None:
        now, status = self.clock(), self.status()
        if status == self._written and 0 <= now - self._written_at < STATUS_SECONDS:
            return
        try:
            mailbox.write_json(self.base / mailbox.LAMP_STATUS, {**status, "updated": int(now)})
        except OSError as e:
            self.say(f"could not write {mailbox.LAMP_STATUS}: {e}")
        self._written, self._written_at = status, now


def main() -> None:
    fake = "--fake" in sys.argv[1:]
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    lamp = Lamp(mailbox.BASE, lambda config: Light(open_strip(config, fake), config),
                log=lambda line: print(line, flush=True))
    lamp.say(f"lamp.py started{', printing the colours' if fake else ''}")
    last_error = None
    while not stop.wait(TICK_SECONDS):
        try:
            lamp.tick()
            last_error = None
        except Exception as e:  # print each new error once
            error = f"{type(e).__name__}: {e}"
            if error != last_error:
                lamp.say(f"error: {error}")
            last_error = error
    lamp.stop()


if __name__ == "__main__":
    main()
