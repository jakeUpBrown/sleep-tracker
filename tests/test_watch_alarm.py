"""The watch's alarm screen and the logger's command for it, run in Node on a fake watch (alarm_screen_sim.js).

Skipped where Node isn't installed (the Pi): nothing here runs on the Pi, it checks the watch's JavaScript.
"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from wake.wake import BUZZ_GIVE_UP_SECONDS, BUZZ_HEAD_START_SECONDS, BUZZ_RAMP_SECONDS, POLL_SECONDS  # noqa: E402
from watch.watch_logger import POLL_SECONDS as LOGGER_POLL_SECONDS, Command, command_js  # noqa: E402

NODE = shutil.which("node")
SIM = Path(__file__).with_name("alarm_screen_sim.js")
WATCH_SRC = Path(__file__).resolve().parents[1] / "watch" / "src"
ALARM_UNIX = 1800000600  # ALARM in alarm_screen_sim.js
RAMP = [[-300, 0.3, 400], [-240, 0.3, 1000], [-180, 0.7, 500], [-120, 1, 150], [-60, 1, 400], [0, 1, 1000]]
OLD_APP = 'var PLA=1;\nvar BUZZ_EVERY=30000,GIVE_UP=600000;\nvar S=require("Storage");\n'  # before the ramp


def simulate(*args) -> dict:
    done = subprocess.run([NODE, str(SIM), *args], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise AssertionError(done.stderr)
    return json.loads(done.stdout)


@unittest.skipUnless(NODE, "Node is not installed")
class AlarmScreenTests(unittest.TestCase):
    def screen(self, **scenario) -> dict:
        scenario.setdefault("alarmFile", 0)
        out = simulate("screen", str(WATCH_SRC / "pilog.alarm.js"), json.dumps(scenario))
        self.assertFalse(out["motorLeftOn"])
        self.assertTrue(out["othersTimerKept"])
        return out

    def test_the_whole_ramp_plays_however_late_the_pis_command_arrives(self):
        asked = -(BUZZ_RAMP_SECONDS + BUZZ_HEAD_START_SECONDS)
        slowest = POLL_SECONDS + LOGGER_POLL_SECONDS + 5  # wake.py's tick, the logger's poll, the Bluetooth write
        self.assertLess(asked + slowest, RAMP[0][0])
        for load in (asked, asked + slowest):
            with self.subTest(load=load):
                out = self.screen(load=load)
                self.assertEqual(out["pulses"], RAMP)
                self.assertEqual(out["pla"], ALARM_UNIX)

    def test_after_the_ramp_three_buzzes_every_30_s_until_ten_minutes_past(self):
        out = self.screen(load=-320)
        self.assertEqual([round(t) for t in out["buzzes"][:6]], [30, 31, 31, 60, 61, 61])
        self.assertEqual(len(out["buzzes"]), 3 * (BUZZ_GIVE_UP_SECONDS // 30 - 1))
        self.assertEqual((out["left"], out["sent"]), (BUZZ_GIVE_UP_SECONDS, []))

    def test_loaded_part_way_through_it_plays_only_the_steps_to_come(self):
        self.assertEqual(self.screen(load=-150)["pulses"], RAMP[3:])

    def test_loaded_after_the_alarm_it_buzzes_at_once_and_still_gives_up_on_time(self):
        out = self.screen(load=120)
        self.assertEqual((out["pulses"], out["buzzes"][0], out["left"]), ([], 120, BUZZ_GIVE_UP_SECONDS))

    def test_without_a_believable_alarm_time_the_alarm_is_now(self):
        for alarm_file in (None, -86400, 3600):
            with self.subTest(alarm_file=alarm_file):
                out = self.screen(load=0, alarmFile=alarm_file)
                self.assertEqual(out["pulses"], [RAMP[-1]])
                self.assertEqual((out["buzzes"][0], out["left"]), (30, BUZZ_GIVE_UP_SECONDS))

    def test_the_button_stops_it_and_tells_the_pi(self):
        for press in (-90, -239.6, 0.4, 30.2, 200):
            with self.subTest(press=press):
                out = self.screen(load=-320, press=press)
                t = ALARM_UNIX + round(press)
                self.assertEqual(out["sent"], [f"PL,AWAKE,{t}"])
                self.assertEqual(out["awakeFile"], {"t": t, "at": ALARM_UNIX})
                self.assertTrue(all(start <= press for start, _, _ in out["pulses"]))
                self.assertTrue(all(start <= press for start in out["buzzes"]))
                self.assertAlmostEqual(out["left"], press + 0.6)

    def test_the_button_works_with_storage_full(self):
        out = self.screen(load=-320, press=-90, fullStorage=True)
        self.assertEqual((out["sent"], out["pulses"]), ([f"PL,AWAKE,{ALARM_UNIX - 90}"], RAMP[:4]))

    def test_a_resend_after_a_press_for_this_alarm_reports_it_again_and_stays_quiet(self):
        out = self.screen(load=200, awakeFile={"t": -240, "at": 0})
        self.assertEqual((out["sent"], out["pulses"], out["buzzes"]), ([f"PL,AWAKE,{ALARM_UNIX - 240}"], [], []))

    def test_a_press_for_another_alarm_does_not_silence_this_one(self):
        # 6:30 alarm, button at 6:27, then the alarm is set to 6:32: the Pi ignores that press, so must the watch
        for awake_file in ({"t": -300, "at": -120}, {"t": -300}, {"t": -86400, "at": -86400}):
            with self.subTest(awake_file=awake_file):
                out = self.screen(load=-200, awakeFile=awake_file)
                self.assertEqual((out["sent"], out["pulses"]), ([], RAMP[2:]))

    def test_without_an_alarm_time_a_recent_press_still_counts(self):
        out = self.screen(load=30, alarmFile=None, awakeFile={"t": -60})
        self.assertEqual((out["sent"], out["pulses"], out["buzzes"]), ([f"PL,AWAKE,{ALARM_UNIX - 60}"], [], []))
        out = self.screen(load=30, alarmFile=None, awakeFile={"t": -3600})
        self.assertEqual(out["sent"], [])
        self.assertEqual(len(out["pulses"]), 1)

    def test_a_stop_from_the_pi_mid_pulse_leaves_the_motor_off(self):
        out = self.screen(load=-320, stop=-239.5)
        self.assertEqual(out["pulses"], [RAMP[0], [-240, 0.3, 500]])
        self.assertEqual(out["buzzes"], [])

    def test_the_ramp_is_as_long_as_wake_py_thinks(self):
        self.assertEqual(-RAMP[0][0], BUZZ_RAMP_SECONDS)


@unittest.skipUnless(NODE, "Node is not installed")
class AlarmCommandTests(unittest.TestCase):
    """The line the logger sends, run as the watch's console would run it."""

    def run_command(self, now, pla=None, source=None, full=False, at=ALARM_UNIX):
        source = (WATCH_SRC / "pilog.alarm.js").read_text() if source is None else source
        scenario = {"js": command_js(Command("alarm", at)), "now": now, "source": source, "fullStorage": full}
        if pla is not None:
            scenario["pla"] = pla
        return simulate("command", json.dumps(scenario))

    def test_loads_the_screen_and_leaves_it_the_alarm_time(self):
        out = self.run_command(-330)
        self.assertEqual(out, {"loaded": "pilog.alarm.js", "wrote": {"at": ALARM_UNIX}})

    def test_a_resend_leaves_the_running_screen_alone_but_a_moved_alarm_reloads_it(self):
        self.assertIsNone(self.run_command(-210, pla=ALARM_UNIX)["loaded"])
        self.assertEqual(self.run_command(-210, pla=ALARM_UNIX - 600)["loaded"], "pilog.alarm.js")

    def test_a_full_storage_still_loads_the_screen(self):
        self.assertEqual(self.run_command(-330, full=True), {"loaded": "pilog.alarm.js", "wrote": None})

    def test_a_watch_app_from_before_the_ramp_is_not_loaded_early(self):
        for source in (OLD_APP, ""):
            with self.subTest(source=source):
                self.assertIsNone(self.run_command(-330, source=source)["loaded"])
                self.assertEqual(self.run_command(0, source=source)["loaded"], "pilog.alarm.js")

    def test_stop_only_closes_an_alarm_screen(self):
        js = command_js(Command("stop"))
        self.assertIsNone(simulate("command", json.dumps({"js": js, "now": 0, "source": ""}))["loaded"])
        out = simulate("command", json.dumps({"js": js, "now": 0, "source": "", "pla": ALARM_UNIX}))
        self.assertEqual(out["loaded"], "clock")


if __name__ == "__main__":
    unittest.main()
