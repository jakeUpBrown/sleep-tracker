import asyncio
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from control import mailbox  # noqa: E402
from snooz import snooz_service  # noqa: E402
from snooz.snooz_schedule import check_schedules, due_events, next_event, stored_schedules  # noqa: E402
from snooz.snooz_service import (  # noqa: E402
    BUSY, NO_CLOCK, FakeLink, PysnoozLink, SnoozController, merge_drags,
)

FRIDAY_9PM = int(datetime(2026, 12, 18, 21, 0).timestamp())
EVERY_DAY = [0, 1, 2, 3, 4, 5, 6]


def schedule(**changes) -> dict:
    return {"enabled": True, "days": EVERY_DAY, "on": "21:00", "off": "07:00", "volume": 5, "fade_seconds": 0, **changes}


class MailboxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_commands_keep_their_order_and_are_taken_once(self):
        ids = [mailbox.send(self.base / "q", {"n": n}, FRIDAY_9PM) for n in range(12)]
        taken = mailbox.take(self.base / "q", FRIDAY_9PM)
        self.assertEqual([command["n"] for _, command in taken], list(range(12)))
        self.assertEqual([i for i, _ in taken], ids)
        self.assertEqual(mailbox.take(self.base / "q", FRIDAY_9PM), [])

    def test_commands_still_work_after_the_clock_is_set_back(self):
        mailbox.send(self.base / "q", {"n": 1}, FRIDAY_9PM + 86400)
        mailbox.send(self.base / "q", {"n": 2}, FRIDAY_9PM)
        self.assertEqual([command["n"] for _, command in mailbox.take(self.base / "q", FRIDAY_9PM)], [2])

    def test_stale_and_broken_commands_are_dropped(self):
        folder = self.base / "q"
        folder.mkdir()
        (folder / f"{FRIDAY_9PM * 1000}.json").write_text("{half")
        (folder / f"{(FRIDAY_9PM - 3600) * 1000}.json").write_text('{"cmd": "power", "value": true}')
        self.assertEqual(mailbox.take(folder, FRIDAY_9PM), [])
        self.assertEqual(list(folder.iterdir()), [])

    def test_claim_ends_when_released_or_out_of_time(self):
        path = self.base / "claim.json"
        self.assertFalse(mailbox.claimed(path, FRIDAY_9PM))
        mailbox.claim(path, 60, FRIDAY_9PM)
        self.assertTrue(mailbox.claimed(path, FRIDAY_9PM + 59))
        self.assertFalse(mailbox.claimed(path, FRIDAY_9PM + 61))
        mailbox.release(path)
        self.assertFalse(path.exists())

    def test_another_process_s_claim_is_not_released(self):
        path = self.base / "claim.json"
        mailbox.write_json(path, {"pid": os.getpid() + 1, "until": FRIDAY_9PM})
        mailbox.release(path)
        self.assertTrue(path.exists())

    def test_claim_from_before_a_reboot_doesn_t_count(self):
        path = self.base / "claim.json"
        mailbox.claim(path, 60, FRIDAY_9PM)
        mailbox.write_json(path, {**mailbox.read_json(path), "boot": "an earlier boot"})
        self.assertFalse(mailbox.claimed(path, FRIDAY_9PM))

    @unittest.skipUnless(Path("/proc/self").exists(), "needs /proc")
    def test_claim_of_a_dead_process_doesn_t_count(self):
        path = self.base / "claim.json"
        mailbox.write_json(path, {"pid": 2 ** 30, "boot": mailbox._boot_id(), "until": FRIDAY_9PM + 60})
        self.assertFalse(mailbox.claimed(path, FRIDAY_9PM))


class ScheduleTest(unittest.TestCase):
    def test_bad_schedules_are_refused(self):
        for bad in (schedule(days=[]), schedule(days=[7]), schedule(days=[True]), schedule(on="9:00"),
                    schedule(on=None, off=None), schedule(off="21:00"), schedule(volume=0), schedule(volume=11),
                    schedule(volume=True), schedule(fade_seconds=45), schedule(fade_seconds=False),
                    schedule(enabled=1), "x"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_schedules([bad])
        with self.assertRaises(ValueError):
            check_schedules([schedule()] * 8)

    def test_one_broken_schedule_doesn_t_stop_the_others(self):
        self.assertEqual(len(stored_schedules({"schedules": [schedule(), {"on": "x"}, schedule(on="22:00")]})), 2)
        self.assertEqual(stored_schedules(None), [])

    def test_off_time_belongs_to_the_next_morning(self):
        friday_only = check_schedules([schedule(days=[4])])
        saturday_7am = datetime(2026, 12, 19, 7, 0).timestamp()
        self.assertEqual([e.kind for e in due_events(friday_only, FRIDAY_9PM)], ["on"])
        self.assertEqual([e.kind for e in due_events(friday_only, saturday_7am)], ["off"])
        self.assertEqual(due_events(friday_only, saturday_7am - 86400), [])  # Friday morning belongs to Thursday

    def test_a_nap_turns_off_the_same_day(self):
        nap = check_schedules([schedule(days=[4], on="13:00", off="14:00")])
        self.assertEqual([e.kind for e in due_events(nap, datetime(2026, 12, 18, 14, 1).timestamp())], ["off"])

    def test_due_only_for_the_grace_period_and_not_if_saved_later(self):
        schedules = check_schedules([schedule()])
        self.assertEqual(due_events(schedules, FRIDAY_9PM - 1), [])
        self.assertEqual(len(due_events(schedules, FRIDAY_9PM + 299)), 1)
        self.assertEqual(due_events(schedules, FRIDAY_9PM + 300), [])
        self.assertEqual(due_events(schedules, FRIDAY_9PM + 60, saved=FRIDAY_9PM + 30), [])

    def test_next_event(self):
        schedules = check_schedules([schedule(days=[4], off=None)])
        self.assertEqual(next_event(schedules, FRIDAY_9PM - 5).t, FRIDAY_9PM)
        self.assertEqual(datetime.fromtimestamp(next_event(schedules, FRIDAY_9PM).t), datetime(2026, 12, 25, 21, 0))
        self.assertIsNone(next_event(check_schedules([schedule(enabled=False)]), FRIDAY_9PM))


class ControllerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.now = float(FRIDAY_9PM - 3600)
        self.link = FakeLink()
        self.clock_set = True
        self.snooz = self.controller()

    def controller(self) -> SnoozController:
        return SnoozController(self.base, self.link, clock=lambda: self.now, log=lambda line: None,
                               clock_set=lambda: self.clock_set)

    def send(self, cmd, value) -> int:
        return mailbox.send(self.base / mailbox.SNOOZ_COMMANDS, {"cmd": cmd, "value": value}, self.now)

    def open_tab(self):
        marker = self.base / mailbox.SNOOZ_OPEN
        marker.touch()
        os.utime(marker, (self.now, self.now))

    def save(self, *schedules):
        mailbox.write_json(self.base / mailbox.SNOOZ_SETTINGS,
                           {"schedules": check_schedules(list(schedules)), "updated": int(self.now)})

    def claim(self):
        mailbox.claim(self.base / mailbox.SNOOZ_CLAIM, 600, self.now)

    def status(self) -> dict:
        return mailbox.read_json(self.base / mailbox.SNOOZ_STATUS)

    async def run_for(self, seconds, step=1.0):
        end = self.now + seconds
        while self.now < end:
            self.now += step
            await self.snooz.tick()

    async def test_connects_only_while_the_tab_is_open(self):
        await self.snooz.tick()
        self.assertEqual(self.link.calls, [])
        self.open_tab()
        await self.snooz.tick()
        self.assertTrue(self.link.connected)
        self.assertEqual((self.status()["state"], self.status()["volume"]), ("connected", 40))
        await self.run_for(40)
        self.assertFalse(self.link.connected)
        self.assertEqual(self.status()["state"], "idle")

    async def test_a_command_connects_runs_and_is_acknowledged(self):
        self.send("volume", 7)
        last = self.send("power", True)
        await self.snooz.tick()
        self.assertEqual(self.link.calls[1:], [("connect",), ("volume", 70), ("power", True)][1:])
        self.assertEqual(self.status()["last_id"], last)
        self.assertIs(self.status()["on"], True)

    async def test_a_dragged_slider_is_sent_once(self):
        for level in range(1, 9):
            self.send("volume", level)
        self.send("power", True)
        await self.snooz.tick()
        self.assertEqual(self.link.calls, [("connect",), ("volume", 80), ("power", True)])

    async def test_unreachable_snooz_reports_why_and_drops_the_command(self):
        self.link.problem = "Can't find the SNOOZ."
        command_id = self.send("power", True)
        await self.snooz.tick()
        self.assertEqual(self.status()["problem"], "Can't find the SNOOZ.")
        self.assertEqual(self.status()["last_id"], command_id)
        self.link.problem = None
        self.open_tab()
        await self.run_for(12)
        self.assertNotIn(("power", True), self.link.calls)
        self.assertIsNone(self.status()["problem"])

    async def test_an_unexpected_bluetooth_error_is_reported(self):
        async def broken():
            raise OSError("adapter gone")
        self.link.connect = broken
        self.send("power", True)
        await self.snooz.tick()
        self.assertIn("adapter gone", self.status()["problem"])

    # ----- giving way to the alarm -----

    async def test_lets_go_for_the_alarm_and_refuses_commands(self):
        self.open_tab()
        await self.snooz.tick()
        self.claim()
        self.send("power", True)
        await self.snooz.tick()
        self.assertFalse(self.link.connected)
        self.assertEqual((self.status()["state"], self.status()["problem"]), ("busy", BUSY))
        self.assertNotIn(("power", True), self.link.calls)
        mailbox.release(self.base / mailbox.SNOOZ_CLAIM)
        self.open_tab()
        await self.snooz.tick()
        self.assertTrue(self.link.connected)
        self.assertIsNone(self.status()["problem"])

    async def test_a_claim_interrupts_a_slow_connection(self):
        self.link.delay = 30
        self.open_tab()
        tick = asyncio.ensure_future(self.snooz.tick())
        await asyncio.sleep(0.1)
        self.assertEqual(self.status()["state"], "connecting")
        self.claim()
        await asyncio.wait_for(tick, 3)
        self.assertEqual(self.status()["state"], "busy")

    async def test_a_command_interrupted_by_a_claim_is_refused_aloud(self):
        self.link.delay = 30
        command_id = self.send("power", True)
        tick = asyncio.ensure_future(self.snooz.tick())
        await asyncio.sleep(0.1)
        self.claim()
        await asyncio.wait_for(tick, 3)
        self.assertEqual((self.status()["last_id"], self.status()["problem"]), (command_id, BUSY))

    async def test_a_fade_ends_when_the_alarm_has_turned_the_snooz_off(self):
        await self.start_fade_then_claim()
        self.link.values.update(on=False, volume=self.link.values["volume"])
        mailbox.release(self.base / mailbox.SNOOZ_CLAIM)
        await self.run_for(5)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (False, 40))
        self.assertIsNone(self.status()["fade"])

    async def test_a_fade_carries_on_after_a_script_s_claim(self):
        await self.start_fade_then_claim()
        mailbox.release(self.base / mailbox.SNOOZ_CLAIM)
        await self.run_for(300)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (False, 40))

    async def test_a_fade_held_up_too_long_is_dropped(self):
        await self.start_fade_then_claim()
        mailbox.release(self.base / mailbox.SNOOZ_CLAIM)
        self.now += 3600
        await self.run_for(5)
        self.assertTrue(self.link.values["on"])
        self.assertIsNone(self.status()["fade"])

    async def test_a_restart_part_way_still_finishes_the_fade(self):
        await self.start_fade_then_claim()
        mailbox.release(self.base / mailbox.SNOOZ_CLAIM)
        self.snooz = self.controller()
        await self.run_for(300)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (False, 40))

    async def start_fade_then_claim(self):
        self.link.values["on"] = True
        self.save(schedule(on=None, off="21:00", fade_seconds=300))
        self.now = FRIDAY_9PM
        await self.snooz.tick()
        await self.run_for(60)
        self.assertLess(self.link.values["volume"], 40)
        self.claim()
        await self.snooz.tick()
        self.assertFalse(self.link.connected)

    # ----- the timer -----

    async def test_timer_fades_out_by_its_end_and_keeps_the_volume(self):
        self.link.values["on"] = True
        self.send("timer", 15)
        await self.snooz.tick()
        end = self.status()["timer_end"]
        self.assertEqual(end, int(self.now) + 900)
        await self.run_for(865)
        self.assertNotIn(("volume", 39), self.link.calls)
        self.assertFalse(self.link.connected)  # nothing to do until the fade
        await self.run_for(20)
        self.assertLess(self.link.values["volume"], 40)
        self.assertTrue(self.link.values["on"])
        await self.run_for(20)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (False, 40))
        self.assertIsNone(self.status()["timer_end"])

    async def test_timer_survives_a_restart(self):
        self.send("timer", 15)
        await self.snooz.tick()
        self.link.values["on"] = True
        self.snooz = self.controller()
        await self.run_for(905)
        self.assertFalse(self.link.values["on"])

    async def test_timer_can_be_set_and_cancelled_out_of_reach(self):
        self.link.problem = "Can't find the SNOOZ."
        self.send("timer", 15)
        await self.snooz.tick()
        self.assertIsNotNone(self.status()["timer_end"])
        self.send("timer", 0)
        await self.snooz.tick()
        self.assertIsNone(self.status()["timer_end"])

    async def test_turning_off_by_hand_cancels_the_timer(self):
        self.send("timer", 15)
        self.send("power", False)
        await self.snooz.tick()
        self.assertIsNone(self.status()["timer_end"])

    async def test_a_missed_timer_is_dropped(self):
        self.send("timer", 1)
        await self.snooz.tick()
        self.link.values["on"] = True
        self.now += 3600
        await self.snooz.tick()
        await self.snooz.tick()
        self.assertIsNone(self.status()["timer_end"])
        self.assertTrue(self.link.values["on"])

    # ----- schedules and fades -----

    async def test_schedule_fades_in_once(self):
        self.save(schedule(off=None, volume=6, fade_seconds=60))
        self.now = FRIDAY_9PM - 1.0
        await self.run_for(1)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (True, 10))
        await self.run_for(62)
        self.assertEqual(self.link.values["volume"], 60)
        self.assertIsNone(self.status()["fade"])
        self.send("power", False)
        self.snooz = self.controller()  # a restart in the grace period must not turn it back on
        await self.run_for(200)
        self.assertFalse(self.link.values["on"])

    async def test_schedules_wait_for_the_clock_after_a_power_cut(self):
        self.save(schedule(off=None))
        self.clock_set = False
        self.now = float(FRIDAY_9PM)
        await self.snooz.tick()
        self.assertFalse(self.link.values["on"])
        self.assertEqual(self.status()["schedule_problem"], NO_CLOCK)
        self.clock_set = True
        self.now += 4 * 3600  # the real time arrives: 9:00 PM was long ago
        await self.snooz.tick()
        self.assertFalse(self.link.values["on"])
        self.assertIsNone(self.status()["schedule_problem"])

    async def test_schedule_retries_until_the_snooz_is_found(self):
        self.save(schedule(off=None))
        self.link.problem = "Can't find the SNOOZ."
        self.now = float(FRIDAY_9PM)
        await self.snooz.tick()
        self.assertIn("9:00 PM schedule couldn't turn the SNOOZ on", self.status()["schedule_problem"])
        self.link.problem = None
        await self.run_for(15)
        self.assertTrue(self.link.values["on"])
        self.assertIsNone(self.status()["schedule_problem"])

    async def test_scheduled_off_leaves_a_snooz_the_alarm_faded_alone(self):
        self.save(schedule(on=None, off="21:00", fade_seconds=60))
        self.now = float(FRIDAY_9PM)
        await self.run_for(5)
        self.assertEqual(self.link.calls, [("connect",), ("disconnect",)])

    async def test_turning_on_during_a_fade_out_brings_the_volume_back(self):
        self.link.values["on"] = True
        self.save(schedule(on=None, off="21:00", fade_seconds=60))
        self.now = float(FRIDAY_9PM)
        await self.run_for(30)
        self.assertLess(self.link.values["volume"], 40)
        self.send("power", True)
        await self.snooz.tick()
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (True, 40))
        self.assertIsNone(self.status()["fade"])

    async def test_switching_off_on_the_snooz_itself_ends_a_fade(self):
        self.link.values["on"] = True
        self.save(schedule(on=None, off="21:00", fade_seconds=60))
        self.now = float(FRIDAY_9PM)
        await self.run_for(30)
        self.link.values["on"] = False
        await self.run_for(2)
        self.assertEqual((self.link.values["on"], self.link.values["volume"]), (False, 40))
        self.assertIsNone(self.status()["fade"])

    async def test_lights_and_night_mode(self):
        self.send("light", 30)
        self.send("night_mode", True)
        await self.snooz.tick()
        self.assertEqual(self.link.calls[1:], [("light", 30), ("night_mode", True)])
        self.assertIs(self.status()["night_mode"], True)

    async def test_status_is_refreshed_for_the_web_app(self):
        await self.snooz.tick()
        first = self.status()["updated"]
        await self.run_for(25)
        self.assertGreater(self.status()["updated"], first)


class PysnoozLinkTest(unittest.IsolatedAsyncioTestCase):
    async def test_disconnect_closes_a_connection_pysnooz_has_forgotten(self):
        """What pysnooz leaves when it is cancelled while logging in: DISCONNECTED, with its client still connected."""
        class Client:
            is_connected = True

            async def disconnect(self):
                self.is_connected = False

        class Device:
            _reconnection_task = None
            is_connected = False

            async def _async_create_api(self):
                return types.SimpleNamespace(_client=client)

            async def async_disconnect(self):
                pass

        client, link = Client(), PysnoozLink()
        link.device = Device()
        link._keep_client(link.device)
        await link.device._async_create_api()
        await link.disconnect()
        self.assertFalse(client.is_connected)


class MergeTest(unittest.TestCase):
    def test_only_neighbours_of_the_same_kind_merge(self):
        kinds = [("volume", 1), ("volume", 2), ("power", True), ("volume", 3), ("light", 5), ("light", 6)]
        merged = merge_drags([(i, {"cmd": cmd, "value": value}) for i, (cmd, value) in enumerate(kinds)])
        self.assertEqual([i for i, _ in merged], [1, 2, 3, 5])


class ImportTest(unittest.TestCase):
    def test_service_module_doesn_t_need_pysnooz(self):
        self.assertNotIn("pysnooz", vars(snooz_service))


if __name__ == "__main__":
    unittest.main()
