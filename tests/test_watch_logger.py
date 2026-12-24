import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from watch import watch_logger  # noqa: E402
from watch.watch_logger import Command, Recorder, clock12, command_js, read_command, write_status  # noqa: E402

GOOD_LINE = "PL,1792025223,125,1.234,0.050,0.01,-0.70,0.71,55,80,90"


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def quietly(self, fn, *args):
        out = io.StringIO()
        with redirect_stdout(out):
            result = fn(*args)
        return result, out.getvalue()


class ReadCommandTest(TempDirTest):
    def write_cmd(self, content):
        path = self.dir / "watch-cmd.json"
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def test_returns_cmd_and_deletes_file(self):
        now = time.time()
        path = self.write_cmd({"cmd": "alarm", "sent": int(now) - 10})
        self.assertEqual(read_command(path, now), Command("alarm", None))
        self.assertFalse(path.exists())

    def test_alarm_time_comes_with_the_command_when_it_is_a_number(self):
        now = time.time()
        for at, expected in ((1792025400, 1792025400), (1792025400.7, 1792025400), ("soon", None), (True, None),
                             (float("nan"), None), (None, None)):
            with self.subTest(at=at):
                path = self.write_cmd({"cmd": "alarm", "sent": int(now), "at": at})
                self.assertEqual(read_command(path, now), Command("alarm", expected))

    def test_missing_file_is_none(self):
        self.assertIsNone(read_command(self.dir / "watch-cmd.json", time.time()))

    def test_stale_command_is_dropped_and_deleted(self):
        now = time.time()
        path = self.write_cmd({"cmd": "alarm", "sent": int(now) - 6 * 60})
        result, out = self.quietly(read_command, path, now)
        self.assertIsNone(result)
        self.assertFalse(path.exists())
        self.assertIn("stale", out)

    def test_malformed_json_is_dropped_and_deleted(self):
        for content in ['{"cmd": "alarm", "sent"', '["alarm"]', '{"cmd": "alarm"}', '{"cmd": "buzz", "sent": "soon"}']:
            with self.subTest(content=content):
                path = self.write_cmd(content)
                result, out = self.quietly(read_command, path, time.time())
                self.assertIsNone(result)
                self.assertFalse(path.exists())
                self.assertIn("bad command file", out)

    def test_undecodable_file_is_dropped_and_deleted(self):
        path = self.dir / "watch-cmd.json"
        path.write_bytes(b'{"cmd": "\x81\x8d\x8f\x90\x9d"}')  # invalid in UTF-8 and in cp1252
        result, out = self.quietly(read_command, path, time.time())
        self.assertIsNone(result)
        self.assertFalse(path.exists())
        self.assertIn("unreadable command file", out)

    def test_unreadable_undeletable_path_does_not_raise(self):
        path = self.dir / "watch-cmd.json"
        path.mkdir()  # read_text and unlink both fail with OSError
        result, out = self.quietly(read_command, path, time.time())
        self.assertIsNone(result)
        self.assertIn("unreadable command file", out)
        self.assertIn("could not delete", out)

    def test_command_that_cannot_be_deleted_is_not_sent(self):
        now = time.time()
        path = self.write_cmd({"cmd": "alarm", "sent": int(now)})
        with mock.patch.object(type(path), "unlink", side_effect=PermissionError("denied")):
            result, out = self.quietly(read_command, path, now)
        self.assertIsNone(result)
        self.assertIn("could not delete", out)


class CommandJsTest(unittest.TestCase):
    def test_mapping(self):
        self.assertEqual(command_js(Command("alarm")), '\x10if(!global.PLA)load("pilog.alarm.js")\n')
        self.assertEqual(command_js(Command("stop")), "\x10if(global.PLA)load()\n")
        self.assertEqual(command_js(Command("buzz")), "\x10Bangle.buzz(1000)\n")
        self.assertIsNone(command_js(Command("reboot")))

    def test_alarm_with_its_time_reloads_the_screen_only_for_a_different_time(self):
        self.assertEqual(command_js(Command("alarm", 1792025400)),
                         '\x10if(global.PLA!=1792025400&&(Date.now()>=1792025400000||'
                         '(require("Storage").read("pilog.alarm.js",0,1500)||"").indexOf("RAMP")>0)){'
                         'try{require("Storage").writeJSON("pilog.alarm.json",{at:1792025400})}catch(e){}'
                         'load("pilog.alarm.js")}\n')
        self.assertEqual(command_js(Command("stop", 1792025400)), "\x10if(global.PLA)load()\n")

    def test_the_ramp_check_finds_the_marker_in_the_watch_app(self):
        source = (Path(watch_logger.__file__).parent / "src" / "pilog.alarm.js").read_text()
        self.assertGreater(source[:1500].find("RAMP"), 0)


class WriteStatusTest(TempDirTest):
    def test_writes_ten_keys_atomically(self):
        path = self.dir / "watch-status.json"
        before = int(time.time())
        write_status(path, True, 1792025223, None, 78, True, False, True)
        status = json.loads(path.read_text())
        self.assertEqual(set(status), {"connected", "last_row", "awake", "battery", "charging", "recording",
                                       "hold", "state", "seen", "updated"})
        self.assertIs(status["connected"], True)
        self.assertEqual(status["state"], "connected")
        self.assertIsNone(status["seen"])
        self.assertEqual(status["last_row"], 1792025223)
        self.assertIsNone(status["awake"])
        self.assertEqual(status["battery"], 78)
        self.assertIs(status["charging"], True)
        self.assertIs(status["recording"], False)
        self.assertIs(status["hold"], True)
        self.assertIsInstance(status["updated"], int)
        self.assertGreaterEqual(status["updated"], before)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["watch-status.json"])

    def test_overwrites_previous_status(self):
        path = self.dir / "watch-status.json"
        write_status(path, True, 1, None)
        write_status(path, False, 1, 2)
        status = json.loads(path.read_text())
        self.assertEqual((status["connected"], status["awake"]), (False, 2))
        self.assertIsNone(status["battery"])
        self.assertIsNone(status["charging"])
        self.assertIsNone(status["recording"])
        self.assertIsNone(status["hold"])
        self.assertEqual([p.name for p in self.dir.iterdir()], ["watch-status.json"])


class RecorderTest(TempDirTest):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(watch_logger, "DATA_DIR", self.dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.status_path = self.dir / "watch-status.json"
        self.recorder = Recorder(self.status_path)

    def csv_lines(self):
        path = watch_logger.night_file(datetime.now())
        return path.read_text().splitlines() if path.exists() else []

    def status(self):
        return json.loads(self.status_path.read_text())

    def test_good_line_writes_a_row_and_status(self):
        self.quietly(self.recorder.handle_line, GOOD_LINE)
        lines = self.csv_lines()
        self.assertEqual(lines[0], ",".join(watch_logger.HEADER))
        self.assertEqual(len(lines), 2)
        fields = lines[1].split(",")
        self.assertEqual(len(fields), len(watch_logger.HEADER))
        self.assertEqual(fields[1:-1], GOOD_LINE[3:].split(","))
        self.assertEqual(self.recorder.rows, 1)
        self.assertEqual(self.status()["last_row"], int(fields[-1]))

    def test_garbled_line_is_skipped(self):
        _, out = self.quietly(self.recorder.handle_line, "PL,1792025223,125,1.2")
        self.assertEqual(self.csv_lines(), [])
        self.assertEqual(self.recorder.rows, 0)
        self.assertIn("garbled", out)

    def test_console_chatter_is_ignored(self):
        _, out = self.quietly(self.recorder.handle_line, "=undefined")
        self.assertEqual(self.csv_lines(), [])
        self.assertEqual(out, "")

    def test_awake_line_marks_awake(self):
        self.quietly(self.recorder.handle_line, GOOD_LINE)
        _, out = self.quietly(self.recorder.handle_line, "PL,AWAKE,1792025460")
        self.assertEqual(self.recorder.awake, 1792025460)
        self.assertEqual(self.status()["awake"], 1792025460)
        self.assertEqual(len(self.csv_lines()), 2)  # no data row for it
        self.assertNotIn("garbled", out)
        self.assertIn("watch button pressed: awake at " + clock12(datetime.fromtimestamp(1792025460)), out)

    def test_awake_with_garbled_time_uses_pi_time(self):
        before = int(time.time())
        self.quietly(self.recorder.handle_line, "PL,AWAKE,")
        self.assertGreaterEqual(self.recorder.awake, before)

    def flags(self):
        status = self.status()
        return status["battery"], status["charging"], status["recording"], status["hold"]

    def test_battery_line_sets_battery_and_the_flags(self):
        _, out = self.quietly(self.recorder.handle_line, "PB,78,1")
        self.assertEqual(self.flags(), (78, True, False, False))
        self.quietly(self.recorder.handle_line, "PB,77,0")
        self.assertEqual(self.flags(), (77, False, False, False))
        self.quietly(self.recorder.handle_line, "PB,77,2")  # recording, off the charger
        self.assertEqual(self.flags(), (77, False, True, False))
        self.quietly(self.recorder.handle_line, "PB,77,5")  # stopped by hand, charger live
        self.assertEqual(self.flags(), (77, True, False, True))
        self.assertEqual(self.csv_lines(), [])  # no data row for it
        self.assertEqual(out, "")

    def test_garbled_battery_line_is_skipped(self):
        for line in ["PB,abc", "PB,80", "PB,abc,1"]:
            with self.subTest(line=line):
                _, out = self.quietly(self.recorder.handle_line, line)
                self.assertIn("garbled", out)
                self.assertIsNone(self.recorder.battery)
                self.assertIsNone(self.recorder.charging)
                self.assertFalse(self.status_path.exists())
                self.assertEqual(self.csv_lines(), [])

    def test_data_row_updates_battery_and_means_recording(self):
        self.quietly(self.recorder.handle_line, "PB,78,1")
        self.quietly(self.recorder.handle_line, GOOD_LINE)
        self.assertEqual(self.flags(), (90, True, True, False))

    def test_a_new_connection_forgets_the_old_reading(self):
        self.quietly(self.recorder.handle_line, "PB,78,3")
        self.recorder.set_connected(False)
        self.recorder.set_connected(True)
        self.assertEqual(self.flags(), (None, None, None, None))

    def test_connected_flag_is_saved(self):
        self.recorder.set_connected(True)
        self.assertIs(self.status()["connected"], True)
        self.recorder.set_connected(False)
        self.assertIs(self.status()["connected"], False)


class AdvertTest(unittest.TestCase):
    def test_flags_come_from_the_espruino_manufacturer_data(self):
        self.assertEqual(watch_logger.advert_flags({0x0590: bytes([3])}), 3)
        self.assertIsNone(watch_logger.advert_flags({0x004C: bytes([2])}))
        self.assertIsNone(watch_logger.advert_flags({0x0590: b""}))
        self.assertIsNone(watch_logger.advert_flags(None))

    def test_connects_only_while_recording_or_when_the_watch_cannot_say(self):
        self.assertTrue(watch_logger.wants_logger(2))
        self.assertTrue(watch_logger.wants_logger(3))
        self.assertTrue(watch_logger.wants_logger(None))  # an old watch app without the flags
        self.assertFalse(watch_logger.wants_logger(0))
        self.assertFalse(watch_logger.wants_logger(1))    # on a live charger
        self.assertFalse(watch_logger.wants_logger(4))    # stopped by hand


class LoggerStateTest(TempDirTest):
    def setUp(self):
        super().setUp()
        self.status_path = self.dir / "watch-status.json"
        self.recorder = Recorder(self.status_path)

    def status(self):
        return json.loads(self.status_path.read_text())

    def test_waiting_is_not_connected_and_keeps_when_the_watch_was_heard(self):
        self.recorder.seen = 1792025000
        self.recorder.set_state("waiting")
        status = self.status()
        self.assertEqual((status["state"], status["connected"], status["seen"]), ("waiting", False, 1792025000))

    def test_connected_refreshes_seen_and_leaving_forgets_the_reading(self):
        self.recorder.set_state("connected")
        self.recorder.handle_line("PB,64,2")
        status = self.status()
        self.assertEqual((status["state"], status["connected"], status["battery"]), ("connected", True, 64))
        self.assertGreaterEqual(status["seen"], int(time.time()) - 2)
        self.recorder.set_state("waiting")
        self.assertIsNone(self.status()["battery"])

    def test_waiting_to_searching_keeps_nothing_stale_and_stays_disconnected(self):
        self.recorder.set_state("waiting")
        self.recorder.set_state("searching")
        self.assertEqual((self.status()["state"], self.status()["connected"]), ("searching", False))

    def test_say_once_prints_a_repeated_message_once(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.recorder.say_once("watch not found")
            self.recorder.say_once("watch not found")
            self.recorder.say_once("watch found")
        self.assertEqual(len(out.getvalue().splitlines()), 2)


class Clock12Test(unittest.TestCase):
    def test_twelve_hour_times(self):
        self.assertEqual(clock12(datetime(2026, 10, 14, 6, 31)), "6:31 AM")
        self.assertEqual(clock12(datetime(2026, 10, 14, 0, 5)), "12:05 AM")
        self.assertEqual(clock12(datetime(2026, 10, 14, 12, 0)), "12:00 PM")
        self.assertEqual(clock12(datetime(2026, 10, 14, 18, 7, 9), seconds=True), "6:07:09 PM")


if __name__ == "__main__":
    unittest.main()
