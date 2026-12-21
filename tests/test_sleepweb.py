import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

import sleepweb  # noqa: E402
from analysis.make_test_night import generate, write_csv  # noqa: E402  (sleepweb puts the repo root on the path)

MORNING = datetime(2026, 10, 23, 6, 45).timestamp()  # before noon: belongs to the night of the 22nd


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self._saved = {name: getattr(sleepweb, name) for name in ("BASE", "DATA_DIR", "SETTINGS", "DIARY", "WATCH_CHARGE", "WATCH_STATUS")}
        sleepweb.BASE = base
        sleepweb.DATA_DIR = base / "data"
        sleepweb.SETTINGS = base / "settings.json"
        sleepweb.DIARY = base / "data" / "diary.json"
        sleepweb.WATCH_CHARGE = base / "watch-charge.json"
        sleepweb.WATCH_STATUS = base / "watch-status.json"

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(sleepweb, name, value)
        self._tmp.cleanup()

    def stored(self) -> dict:
        return json.loads(sleepweb.SETTINGS.read_text())


class SunriseSettingsTest(TempHome):
    def test_good_values_are_saved(self):
        sleepweb.save_settings({"sunrise_enabled": False, "sunrise_brightness": 55})
        self.assertIs(self.stored()["sunrise_enabled"], False)
        self.assertEqual(self.stored()["sunrise_brightness"], 55)
        for value in (10, 100, 40.0):
            sleepweb.save_settings({"sunrise_brightness": value})
            self.assertEqual(self.stored()["sunrise_brightness"], int(value))

    def test_bad_values_raise_and_save_nothing(self):
        sleepweb.save_settings({"sunrise_enabled": True, "sunrise_brightness": 70})
        bad = [{"sunrise_enabled": value} for value in ("yes", 1, 0, None, "false")]
        bad += [{"sunrise_brightness": value} for value in (9, 5, 101, 0, -10, 50.5, True, "abc", None, [50])]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                sleepweb.save_settings(body)
        self.assertIs(self.stored()["sunrise_enabled"], True)
        self.assertEqual(self.stored()["sunrise_brightness"], 70)

    def test_brightness_message_names_the_range(self):
        with self.assertRaisesRegex(ValueError, "peak brightness .* 10 to 100"):
            sleepweb.save_settings({"sunrise_brightness": 150})

    def test_unknown_keys_are_kept(self):
        sleepweb.BASE.mkdir(parents=True, exist_ok=True)
        sleepweb.SETTINGS.write_text(json.dumps({"alarm_time": "07:00", "tuning": {"active_floor": 0.4},
                                                 "sunrise": {"leds": 30}}))
        sleepweb.save_settings({"sunrise_brightness": 25})
        stored = self.stored()
        self.assertEqual(stored["tuning"], {"active_floor": 0.4})
        self.assertEqual(stored["sunrise"], {"leds": 30})
        self.assertEqual(stored["alarm_time"], "07:00")
        self.assertEqual(stored["sunrise_brightness"], 25)

    def test_page_settings_carry_the_sunrise_timings(self):
        settings = sleepweb.page_settings()
        self.assertEqual(settings["sunrise_ramp_minutes"], 30)
        self.assertEqual(settings["sunrise_hold_minutes"], 60)
        self.assertIs(settings["sunrise_enabled"], True)
        self.assertEqual(settings["sunrise_brightness"], 100)


class ChargeSettingsTest(TempHome):
    def test_good_values_are_saved(self):
        for value in (50, 80, 100, 75.0):
            sleepweb.save_settings({"charge_max": value})
            self.assertEqual(self.stored()["charge_max"], int(value))

    def test_bad_values_raise_and_save_nothing(self):
        sleepweb.save_settings({"charge_max": 85})
        for value in (49, 101, 80.5, True, "abc", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                sleepweb.save_settings({"charge_max": value})
        self.assertEqual(self.stored()["charge_max"], 85)

    def test_message_names_the_range(self):
        with self.assertRaisesRegex(ValueError, "charge the watch to .* 50 to 100"):
            sleepweb.save_settings({"charge_max": 20})

    def test_page_settings_carry_the_default(self):
        self.assertEqual(sleepweb.page_settings()["charge_max"], 80)


class WatchChargeTest(TempHome):
    NOW = 1792025300
    UNKNOWN = {"battery": None, "charging": None, "power": "unknown", "source": None,
               "read_at": None, "updated": None, "problem": None, "stale": True}

    def write(self, **fields):
        status = {"battery": 78, "charging": True, "power": "on", "source": "advert",
                  "read_at": self.NOW - 77, "updated": self.NOW - 70, "problem": None, **fields}
        sleepweb.BASE.mkdir(parents=True, exist_ok=True)
        sleepweb.WATCH_CHARGE.write_text(json.dumps(status))
        return status

    def test_missing_file(self):
        self.assertEqual(sleepweb.watch_charge_state(self.NOW), self.UNKNOWN)

    def test_malformed_file(self):
        sleepweb.BASE.mkdir(parents=True, exist_ok=True)
        for text in ("{not json", "[1, 2]", "null", ""):
            with self.subTest(text=text):
                sleepweb.WATCH_CHARGE.write_text(text)
                self.assertEqual(sleepweb.watch_charge_state(self.NOW), self.UNKNOWN)

    def test_fresh_file(self):
        status = self.write()
        self.assertEqual(sleepweb.watch_charge_state(self.NOW), {**status, "stale": False})

    def test_stale_file(self):
        status = self.write(updated=self.NOW - 600, problem="uhubctl failed")
        self.assertEqual(sleepweb.watch_charge_state(self.NOW), {**status, "stale": True})

    def test_stale_without_updated(self):
        self.write(updated=None)
        self.assertTrue(sleepweb.watch_charge_state(self.NOW)["stale"])

    def test_bad_fields_are_normalised(self):
        self.write(battery=150, charging="yes", power="maybe", source=3, read_at="soon", problem=["x"])
        state = sleepweb.watch_charge_state(self.NOW)
        self.assertEqual(state, {"battery": None, "charging": None, "power": "unknown", "source": None,
                                 "read_at": None, "updated": self.NOW - 70, "problem": None, "stale": False})
        self.write(battery=True, charging=None, power="off")
        state = sleepweb.watch_charge_state(self.NOW)
        self.assertIsNone(state["battery"])
        self.assertEqual(state["power"], "off")


class LoggerStateTest(TempHome):
    NOW = 1792025223

    def write(self, **status):
        sleepweb.WATCH_STATUS.write_text(json.dumps(status))

    def test_no_status_file_means_not_running(self):
        state = sleepweb.logger_state(self.NOW)
        self.assertEqual((state["running"], state["state"], state["seen"]), (False, "searching", None))

    def test_fresh_status_is_passed_on(self):
        self.write(connected=True, state="connected", recording=True, hold=False, seen=self.NOW - 5,
                   last_row=self.NOW - 8, updated=self.NOW - 5)
        self.assertEqual(sleepweb.logger_state(self.NOW), {
            "running": True, "state": "connected", "recording": True, "hold": False,
            "seen": self.NOW - 5, "last_row": self.NOW - 8, "updated": self.NOW - 5})

    def test_old_status_means_the_logger_has_stopped(self):
        self.write(connected=False, state="waiting", updated=self.NOW - sleepweb.WATCH_STATUS_STALE_SECONDS - 1)
        state = sleepweb.logger_state(self.NOW)
        self.assertEqual((state["running"], state["state"]), (False, "waiting"))

    def test_status_without_a_state_falls_back_to_connected(self):
        self.write(connected=True, updated=self.NOW)
        self.assertEqual(sleepweb.logger_state(self.NOW)["state"], "connected")
        self.write(connected=False, state="napping", updated=self.NOW)
        self.assertEqual(sleepweb.logger_state(self.NOW)["state"], "searching")

    def test_junk_file_does_not_raise(self):
        sleepweb.WATCH_STATUS.write_text("[1, 2]")
        self.assertFalse(sleepweb.logger_state(self.NOW)["running"])


class DiaryTest(TempHome):
    NIGHT = "2026-10-22"
    BEDTIME = int(datetime(2026, 10, 22, 22, 40).timestamp())
    BED = {"melatonin_mg": 3, "melatonin_minutes_before": 30, "weed": True, "still_high": False, "beers": 2,
           "last_beer_hours": "1-2", "caffeine_after_noon": False, "work_day_next": True}
    WAKE = {"rating": 7, "fall_asleep": 7, "fall_asleep_adjusted": False, "woke_by": "kids", "kid_wakes": 2,
            "kid_wake_times": [1792000000, 1791990000], "rested": 5, "notes": " Up at 3. "}

    def save(self, now=MORNING, **sections):
        return sleepweb.save_diary({"date": self.NIGHT, **sections}, now)[1]

    def stored_entry(self) -> dict:
        return json.loads(sleepweb.DIARY.read_text())[self.NIGHT]

    def test_bedtime_form_is_stamped_as_bedtime(self):
        entry = self.save(self.BEDTIME, bedtime={**self.BED, "at_bedtime": True})
        self.assertEqual(entry, {"bedtime": {**self.BED, "logged_at": self.BEDTIME}, "updated": self.BEDTIME})
        self.assertEqual(self.stored_entry(), entry)

    def test_morning_answers_keep_the_bedtime_stamp_or_have_none(self):
        self.assertIsNone(self.save(bedtime=self.BED)["bedtime"]["logged_at"])
        self.save(self.BEDTIME, bedtime={**self.BED, "at_bedtime": True})
        entry = self.save(bedtime={**self.BED, "beers": 3})
        self.assertEqual((entry["bedtime"]["beers"], entry["bedtime"]["logged_at"]), (3, self.BEDTIME))

    def test_bedtime_with_nothing_answered_is_not_logged(self):
        entry = self.save(bedtime={}, wake={"rating": 6})
        self.assertNotIn("bedtime", entry)
        self.assertEqual(entry["wake"]["rating"], 6)
        self.assertIn("bedtime", self.save(self.BEDTIME, bedtime={"at_bedtime": True}))

    def test_follow_up_answers_go_with_their_question(self):
        bed = self.save(bedtime={**self.BED, "melatonin_mg": 0, "weed": False, "beers": 0})["bedtime"]
        self.assertEqual((bed["melatonin_minutes_before"], bed["still_high"], bed["last_beer_hours"]), (None, None, None))
        wake = self.save(wake={**self.WAKE, "kid_wakes": 0})["wake"]
        self.assertEqual(wake["kid_wake_times"], [])

    def test_other_melatonin_doses(self):
        for sent, kept in ((1.5, 1.5), (10.0, 10), (0.333, 0.33)):
            bed = self.save(bedtime={"melatonin_mg": sent})["bedtime"]
            self.assertEqual(bed["melatonin_mg"], kept)
            self.assertIs(type(bed["melatonin_mg"]), type(kept))

    def test_wake_section(self):
        wake = self.save(wake=self.WAKE)["wake"]
        self.assertEqual(wake, {**self.WAKE, "kid_wake_times": [1791990000, 1792000000], "rested_at": int(MORNING),
                                "notes": "Up at 3."})

    def test_fall_asleep_follows_the_sleep_rating_until_adjusted(self):
        wake = self.save(wake={"rating": 8, "fall_asleep": 3, "fall_asleep_adjusted": False})["wake"]
        self.assertEqual((wake["fall_asleep"], wake["fall_asleep_adjusted"]), (8, False))
        wake = self.save(wake={"rating": 8, "fall_asleep": 3, "fall_asleep_adjusted": True})["wake"]
        self.assertEqual((wake["fall_asleep"], wake["fall_asleep_adjusted"]), (3, True))
        wake = self.save(wake={"rating": 8, "fall_asleep": 8, "fall_asleep_adjusted": True})["wake"]
        self.assertEqual((wake["fall_asleep"], wake["fall_asleep_adjusted"]), (8, True))

    def test_rating_times_move_only_when_the_rating_changes(self):
        self.save(wake={"rested": 5}, later={"rested": 6})
        entry = self.save(MORNING + 600, wake={"rested": 5, "notes": "more"}, later={"rested": 6})
        self.assertEqual((entry["wake"]["rested_at"], entry["later"]["rested_at"]), (int(MORNING), int(MORNING)))
        entry = self.save(MORNING + 900, wake={"rested": 4}, later={"rested": 7})
        self.assertEqual(entry["wake"]["rested_at"], int(MORNING) + 900)
        self.assertEqual(entry["later"], {"rested": 7, "rested_at": int(MORNING) + 900})

    def test_sections_are_saved_one_at_a_time(self):
        self.save(self.BEDTIME, bedtime={**self.BED, "at_bedtime": True})
        self.save(wake=self.WAKE)
        entry = self.save(MORNING + 3600, later={"rested": 8})
        self.assertEqual(sorted(entry), ["bedtime", "later", "updated", "wake"])
        self.assertEqual(entry["bedtime"]["logged_at"], self.BEDTIME)
        self.assertEqual(entry["wake"]["rating"], 7)
        self.assertNotIn("later", self.save(later={"rested": None}))
        self.assertNotIn("wake", self.save(wake={}))

    def test_entries_from_before_the_sections_stay_readable(self):
        old = {"melatonin": True, "sober": False, "rating": 6, "notes": "fine", "updated": 5}
        sleepweb.DATA_DIR.mkdir(parents=True)
        sleepweb.DIARY.write_text(json.dumps({self.NIGHT: old, "2026-10-21": old}))
        self.assertEqual(sleepweb.diary_rating(old), 6)
        entry = self.save(later={"rested": 4})
        self.assertEqual({key: entry.get(key) for key in ("melatonin", "sober", "rating", "notes")},
                         {"melatonin": True, "sober": False, "rating": 6, "notes": "fine"})
        entry = self.save(wake={"rating": 7, "notes": "fine"})
        self.assertEqual((entry["melatonin"], entry["sober"]), (True, False))
        self.assertFalse({"rating", "notes"} & set(entry))
        self.assertEqual(sleepweb.diary_rating(entry), 7)
        entry = self.save(bedtime={"melatonin_mg": 3})
        self.assertFalse({"melatonin", "sober"} & set(entry))
        self.assertEqual(sleepweb.load_diary()["2026-10-21"], old)

    def test_bad_values_raise_and_save_nothing(self):
        self.save(wake={"rating": 5})
        bad = [{}, {"wake": None}, {"wake": [1]}, {"bedtime": "x"}]
        bad += [{"wake": {key: value}} for key in ("rating", "fall_asleep", "rested") for value in (0, 11, 5.5, True, "x")]
        bad += [{"wake": wake} for wake in ({"woke_by": "dog"}, {"woke_by": True}, {"kid_wakes": 4}, {"kid_wakes": -1},
                                           {"kid_wake_times": [1.5]}, {"kid_wake_times": "3"}, {"kid_wake_times": [True]},
                                           {"kid_wake_times": list(range(31))}, {"notes": 5}, {"notes": "x" * 2001},
                                           {"fall_asleep_adjusted": "yes"})]
        bad += [{"bedtime": bed} for bed in ({"melatonin_mg": -1}, {"melatonin_mg": 31}, {"melatonin_mg": True},
                                            {"melatonin_mg": "3"}, {"melatonin_mg": float("nan")},
                                            {"melatonin_mg": 3, "melatonin_minutes_before": 45},
                                            {"melatonin_minutes_before": False}, {"weed": "yes"}, {"still_high": 1},
                                            {"beers": 31}, {"beers": 1.5}, {"last_beer_hours": "3"}, {"last_beer_hours": 1},
                                            {"caffeine_after_noon": 0}, {"work_day_next": "no"}, {"at_bedtime": 1})]
        bad += [{"later": {"rested": value}} for value in (0, 11, True)]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ValueError):
                self.save(**body)
        for date in ("2026-13-01", "20261022", None, 5):
            with self.subTest(date=date), self.assertRaises(ValueError):
                sleepweb.save_diary({"date": date, "wake": {"rating": 5}}, MORNING)
        self.assertEqual(list(sleepweb.load_diary()), [self.NIGHT])
        self.assertEqual(self.stored_entry()["wake"]["rating"], 5)

    def test_unreadable_diary_is_not_overwritten(self):
        sleepweb.DATA_DIR.mkdir(parents=True)
        sleepweb.DIARY.write_text("{broken")
        with self.assertRaisesRegex(ValueError, "can't be read"):
            self.save(wake={"rating": 5})
        self.assertEqual(sleepweb.DIARY.read_text(), "{broken")

    def test_entries_for_one_night(self):
        self.save(wake={"rating": 5})
        self.assertEqual(list(sleepweb.diary_entries(self.NIGHT)), [self.NIGHT])
        self.assertEqual(sleepweb.diary_entries("2026-10-01"), {})
        self.assertEqual(list(sleepweb.diary_entries(None)), [self.NIGHT])


class LightTest(TempHome):
    def write_light(self, date: str = "2026-10-22", **light):
        block = {"start": int(MORNING) - 900, "full": int(MORNING) + 900, "off_at": int(MORNING) + 4500,
                 "brightness": 80, "started": int(MORNING) - 900, "finished": None, "stopped": None,
                 "ok": None, "returncode": None, "output": [], "attempts": 1, **light}
        sleepweb.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (sleepweb.DATA_DIR / f"wake-{date}.json").write_text(json.dumps({"date": date, "light": block}))
        return block

    def test_on_while_started_and_not_finished(self):
        block = self.write_light()
        self.assertEqual(sleepweb.light_state(MORNING), {"on": True, "off_at": block["off_at"]})

    def test_off_once_finished(self):
        self.write_light(finished=int(MORNING) - 60, stopped="web", ok=True, returncode=0)
        self.assertFalse(sleepweb.light_state(MORNING)["on"])

    def test_off_before_it_started(self):
        self.write_light(started=None)
        self.assertFalse(sleepweb.light_state(MORNING)["on"])

    def test_off_past_off_at(self):
        block = self.write_light()
        self.assertFalse(sleepweb.light_state(block["off_at"])["on"])
        self.assertFalse(sleepweb.light_state(block["off_at"] + 60)["on"])

    def test_off_without_a_wake_log(self):
        self.assertEqual(sleepweb.light_state(MORNING), {"on": False, "off_at": None})

    def test_off_with_a_log_but_no_light_block(self):
        sleepweb.DATA_DIR.mkdir(parents=True, exist_ok=True)
        (sleepweb.DATA_DIR / "wake-2026-10-22.json").write_text(json.dumps({"date": "2026-10-22"}))
        self.assertEqual(sleepweb.light_state(MORNING), {"on": False, "off_at": None})

    def test_reads_last_nights_log_in_the_morning(self):
        self.write_light(date="2026-10-23")  # tonight's log, not this morning's
        self.assertFalse(sleepweb.light_state(MORNING)["on"])

    def test_light_from_a_late_morning_alarm_is_still_found_after_noon(self):
        afternoon = datetime(2026, 10, 23, 12, 20).timestamp()
        self.write_light(off_at=int(afternoon) + 600)
        self.assertEqual(sleepweb.light_state(afternoon), {"on": True, "off_at": int(afternoon) + 600})

    def test_light_off_command_file(self):
        result = sleepweb.send_light_off(MORNING + 0.7)
        command = json.loads((sleepweb.BASE / "light-cmd.json").read_text())
        self.assertEqual(command, {"cmd": "off", "sent": int(MORNING)})
        self.assertEqual(result, command)
        self.assertEqual(sorted(p.name for p in sleepweb.BASE.iterdir()), ["light-cmd.json"])


class ControlTabsTest(TempHome):
    SCHEDULE = {"enabled": True, "days": [4], "on": "21:00", "off": "07:00", "volume": 5, "fade_seconds": 60}

    def test_commands_are_queued_for_the_services(self):
        answer, _ = sleepweb.post_snooz({"cmd": "volume", "value": 7, "extra": 1})
        folder = sleepweb.BASE / "snooz-cmd"
        self.assertEqual(json.loads((folder / f"{answer['id']}.json").read_text()), {"cmd": "volume", "value": 7})
        answer, _ = sleepweb.post_lamp({"cmd": "set", "on": True, "brightness": 40, "color": "#ff0000"})
        self.assertEqual(json.loads((sleepweb.BASE / "lamp-cmd" / f"{answer['id']}.json").read_text()),
                         {"cmd": "set", "on": True, "brightness": 40, "color": "#ff0000"})

    def test_bad_commands_queue_nothing(self):
        for body in ({}, {"cmd": "reboot"}, {"cmd": "power", "value": 1}, {"cmd": "volume", "value": 0},
                     {"cmd": "volume", "value": 11}, {"cmd": "light", "value": 101}, {"cmd": "timer", "value": 721},
                     {"cmd": "timer"}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                sleepweb.post_snooz(body)
        for body in ({}, {"cmd": "set", "brightness": 4}, {"cmd": "set", "tone": 101}, {"cmd": "set", "color": "red"},
                     {"cmd": "set", "mode": "x"}, {"cmd": "set", "on": "yes"}, {"cmd": "sunrise", "minutes": 0},
                     {"cmd": "auto_off"}):
            with self.subTest(body=body), self.assertRaises(ValueError):
                sleepweb.post_lamp(body)
        self.assertEqual(list(sleepweb.BASE.iterdir()), [])

    def test_lamp_minimum_brightness_matches_the_service(self):
        from sunrise.lamp import MIN_BRIGHTNESS
        self.assertEqual(sleepweb.LAMP_MIN_BRIGHTNESS, MIN_BRIGHTNESS)

    def test_schedules_are_saved_and_come_back_with_the_next_one(self):
        friday_8pm = datetime(2026, 12, 18, 20, 0).timestamp()
        sleepweb.save_schedules({"schedules": [self.SCHEDULE]}, friday_8pm)
        state = sleepweb.snooz_state(friday_8pm)
        self.assertEqual(state["schedules"], [{**self.SCHEDULE, "id": 1}])
        self.assertEqual(state["next"], {"t": int(friday_8pm) + 3600, "kind": "on"})
        with self.assertRaises(ValueError):
            sleepweb.save_schedules({"schedules": [{**self.SCHEDULE, "days": []}]}, friday_8pm)
        self.assertEqual(len(sleepweb.snooz_state(friday_8pm)["schedules"]), 1)

    def test_service_status_says_whether_it_is_running(self):
        self.assertFalse(sleepweb.service_status("lamp-status.json", MORNING)["running"])
        (sleepweb.BASE / "lamp-status.json").write_text(json.dumps({"on": True, "updated": MORNING - 30}))
        status = sleepweb.service_status("lamp-status.json", MORNING)
        self.assertEqual((status["running"], status["on"]), (True, True))
        self.assertFalse(sleepweb.service_status("lamp-status.json", MORNING + 300)["running"])

    def test_tab_marker_is_touched_only_when_it_is_getting_old(self):
        now = datetime.now().timestamp()
        sleepweb.mark_snooz_tab_open(now)
        marker = sleepweb.BASE / "snooz-tab-open"
        os.utime(marker, (now - 5, now - 5))
        sleepweb.mark_snooz_tab_open(now)
        self.assertAlmostEqual(marker.stat().st_mtime, now - 5, delta=1)
        os.utime(marker, (now - 20, now - 20))
        sleepweb.mark_snooz_tab_open(now)
        self.assertGreater(marker.stat().st_mtime, now - 5)


class HistoryTest(TempHome):
    DATES = ("2026-10-11", "2026-10-12", "2026-10-13")

    def setUp(self):
        super().setUp()
        sleepweb._summaries.clear()
        sleepweb.DATA_DIR.mkdir(parents=True)
        for date in self.DATES:
            write_csv(generate(date)[0], sleepweb.DATA_DIR / f"watch-{date}.csv")

    def test_nights_come_newest_first_with_their_graph_and_rating(self):
        sleepweb.save_diary({"date": "2026-10-12", "wake": {"rating": 7}}, now=MORNING)
        page = sleepweb.history()
        self.assertEqual([n["date"] for n in page["nights"]], sorted(self.DATES, reverse=True))
        self.assertFalse(page["more"])
        self.assertEqual([n["rating"] for n in page["nights"]], [None, 7, None])
        night = page["nights"][0]
        self.assertIsNotNone(night["graph"]["onset"])
        self.assertGreater(night["asleep_minutes"], 0)

    def test_graph_is_the_depth_line_of_the_sleep_tab(self):
        graph = sleepweb.history(limit=1)["nights"][0]["graph"]
        detail = sleepweb.night_detail("2026-10-13")
        self.assertEqual(graph["depth"], [[m["t"], m["depth"]] for m in detail["minutes"]])
        self.assertEqual((graph["onset"], graph["final_wake"]),
                         (detail["analysis"]["onset"], detail["analysis"]["final_wake"]))

    def test_pages_follow_on_from_the_oldest_night_listed(self):
        first = sleepweb.history(limit=2)
        self.assertEqual([n["date"] for n in first["nights"]], ["2026-10-13", "2026-10-12"])
        self.assertTrue(first["more"])
        rest = sleepweb.history(before="2026-10-12", limit=2)
        self.assertEqual([n["date"] for n in rest["nights"]], ["2026-10-11"])
        self.assertFalse(rest["more"])
        self.assertEqual(sleepweb.history(before="2026-10-11"), {"nights": [], "more": False})

    def test_empty_and_stray_files_are_left_out(self):
        (sleepweb.DATA_DIR / "watch-2026-10-14.csv").write_text("")
        (sleepweb.DATA_DIR / "watch-2026-10-13.csv.bak").write_text("")
        self.assertEqual([n["date"] for n in sleepweb.history()["nights"]], sorted(self.DATES, reverse=True))

    def test_query(self):
        self.assertEqual(sleepweb.history_query({}), (None, sleepweb.HISTORY_PAGE))
        self.assertEqual(sleepweb.history_query({"before": ["2026-10-12"], "limit": ["5"]}), ("2026-10-12", 5))
        for bad in ({"before": ["yesterday"]}, {"limit": ["0"]}, {"limit": ["many"]},
                    {"limit": [str(sleepweb.HISTORY_PAGE_MAX + 1)]}):
            with self.assertRaises(ValueError, msg=bad):
                sleepweb.history_query(bad)


if __name__ == "__main__":
    unittest.main()
