import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control import mailbox  # noqa: E402
from sunrise.lamp import BUSY, Lamp, hex_levels, lamp_frame  # noqa: E402
from sunrise.sunrise import DEFAULT_STRIP, Light, estimate_amps, frame, ramp_color  # noqa: E402

NOW = 1_792_000_000


def lit(pixels) -> bool:
    return any(any(p) for p in pixels)


class Strip:
    def __init__(self):
        self.shown = []

    def show(self, pixels):
        self.shown.append(pixels)


class LampTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.now = float(NOW)
        self.strip = Strip()
        self.broken = None
        self.lamp = self.make()

    def make(self) -> Lamp:
        def open_light(config):
            if self.broken:
                raise self.broken
            return Light(self.strip, config)
        return Lamp(self.base, open_light, clock=lambda: self.now, log=lambda line: None)

    def send(self, cmd="set", **values) -> int:
        return mailbox.send(self.base / mailbox.LAMP_COMMANDS, {"cmd": cmd, **values}, self.now)

    def status(self) -> dict:
        return mailbox.read_json(self.base / mailbox.LAMP_STATUS)

    def run_for(self, seconds, step=1.0):
        end = self.now + seconds
        while self.now < end:
            self.now += step
            self.lamp.tick()

    def claim(self):
        mailbox.claim(self.base / mailbox.LAMP_CLAIM, 600, self.now)

    def test_nothing_touches_the_strip_until_asked(self):
        self.run_for(5)
        self.assertEqual(self.strip.shown, [])

    def test_on_then_off(self):
        self.send(on=True, brightness=60, mode="tone", tone=100)
        self.lamp.tick()
        self.assertTrue(lit(self.strip.shown[-1]))
        last = self.send("off")
        self.lamp.tick()
        self.assertFalse(lit(self.strip.shown[-1]))
        self.assertEqual((self.status()["on"], self.status()["last_id"]), (False, last))

    def test_changing_a_value_doesn_t_switch_it_on(self):
        self.send(brightness=80)
        self.lamp.tick()
        self.assertFalse(lit(self.strip.shown[-1]))
        self.assertEqual(self.status()["brightness"], 80)

    def test_a_dragged_slider_is_drawn_once(self):
        self.send(on=True)
        for brightness in range(20, 60):
            self.send(brightness=brightness)
        self.lamp.tick()
        self.assertEqual(len(self.strip.shown), 1)

    def test_bad_values_are_ignored(self):
        self.send(on=True, brightness=400, tone="x", color="red", mode="disco")
        self.lamp.tick()
        status = self.status()
        self.assertEqual((status["brightness"], status["tone"], status["mode"]), (50, 100, "tone"))

    def test_every_colour_stays_within_the_current_limit(self):
        config = {**DEFAULT_STRIP, "max_amps": 1.0}
        for color in ("#ffffff", "#ffff00", "#ff0000", "#00ffff"):
            with self.subTest(color=color):
                self.assertLessEqual(estimate_amps(lamp_frame(hex_levels(color, True), 1.0, config)), 1.0)

    def test_full_warm_white_matches_the_sunrise_peak(self):
        self.assertEqual(lamp_frame(ramp_color(1.0, True), 1.0, DEFAULT_STRIP), frame(1.0, 100, DEFAULT_STRIP))

    def test_lowest_brightness_still_lights_something(self):
        self.assertTrue(lit(lamp_frame(ramp_color(1.0, True), 0.05 ** 2.2, DEFAULT_STRIP)))

    def test_white_uses_the_white_led(self):
        self.assertEqual([round(v) for v in hex_levels("#ffffff", True)], [0, 0, 0, 255])
        self.assertEqual([round(v) for v in hex_levels("#ff0000", True)], [255, 0, 0, 0])
        self.assertEqual(len(hex_levels("#ffffff", False)), 3)

    def test_auto_off(self):
        self.send(on=True)
        self.send("auto_off", minutes=15)
        self.lamp.tick()
        self.run_for(899)
        self.assertTrue(lit(self.strip.shown[-1]))
        self.run_for(2)
        self.assertFalse(lit(self.strip.shown[-1]))
        self.assertEqual((self.status()["on"], self.status()["off_at"]), (False, None))

    def test_sunrise_brightens_then_stays_on(self):
        self.send("sunrise", minutes=1)
        self.lamp.tick()
        self.assertFalse(lit(self.strip.shown[-1]))
        self.run_for(30)
        halfway = estimate_amps(self.strip.shown[-1])
        self.run_for(35)
        self.assertGreater(estimate_amps(self.strip.shown[-1]), halfway)
        self.assertEqual((self.status()["on"], self.status()["sunrise_full"]), (True, None))
        drawn = len(self.strip.shown)
        self.run_for(10)
        self.assertEqual(len(self.strip.shown), drawn)

    def test_the_alarm_s_sunrise_takes_the_strip_and_the_lamp_stays_off_after(self):
        self.send(on=True)
        self.lamp.tick()
        drawn = len(self.strip.shown)
        self.claim()
        self.lamp.tick()
        command = self.send(on=True)
        self.run_for(5)
        self.assertEqual(len(self.strip.shown), drawn)  # not even an "off": sunrise.py is drawing
        status = self.status()
        self.assertEqual((status["busy"], status["on"], status["problem"], status["last_id"]),
                         (True, False, BUSY, command))
        mailbox.release(self.base / mailbox.LAMP_CLAIM)
        self.run_for(5)
        self.assertEqual(len(self.strip.shown), drawn)
        self.assertEqual((self.status()["busy"], self.status()["problem"]), (False, None))

    def test_a_lamp_left_lit_by_a_crash_is_turned_off_at_start(self):
        self.send(on=True, brightness=70)
        self.lamp.tick()
        self.lamp = self.make()
        self.assertFalse(lit(self.strip.shown[-1]))
        self.lamp.tick()
        self.assertEqual((self.status()["on"], self.status()["brightness"]), (False, 70))

    def test_a_restart_during_the_alarm_s_sunrise_writes_nothing(self):
        self.send(on=True)
        self.lamp.tick()
        drawn = len(self.strip.shown)
        self.claim()
        self.lamp = self.make()
        self.lamp.stop()
        self.assertEqual(len(self.strip.shown), drawn)

    def test_stop_turns_the_lamp_off(self):
        self.send(on=True)
        self.lamp.tick()
        self.lamp.stop()
        self.assertFalse(lit(self.strip.shown[-1]))
        self.assertFalse(self.status()["on"])

    def test_a_strip_that_can_t_be_opened_is_reported_then_retried(self):
        self.broken = OSError("no SPI")
        self.send(on=True)
        self.lamp.tick()
        self.assertIn("no SPI", self.status()["problem"])
        self.assertFalse(self.status()["on"])
        self.broken = None
        self.send(on=True)
        self.lamp.tick()
        self.assertTrue(lit(self.strip.shown[-1]))
        self.assertIsNone(self.status()["problem"])


if __name__ == "__main__":
    unittest.main()
