import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "web"))

import notify  # noqa: E402
import sleepweb  # noqa: E402

RATED = int(datetime(2026, 12, 21, 6, 40).timestamp())  # "Rested right now", the morning after the 20th
NIGHT = "2026-12-20"
HOUR = 3600


def entry(rested_at=RATED, later=None) -> dict:
    wake = {"rating": 7, "rested": 6, "rested_at": rested_at}
    return {"wake": wake, **({"later": later} if later is not None else {})}


class LaterDueTest(unittest.TestCase):
    def test_due_from_an_hour_after_the_first_rating(self):
        self.assertFalse(notify.later_due(entry(), RATED))
        self.assertFalse(notify.later_due(entry(), RATED + HOUR - 1))
        self.assertTrue(notify.later_due(entry(), RATED + HOUR))
        self.assertTrue(notify.later_due(entry(), RATED + 3 * HOUR))

    def test_not_due_once_the_page_stops_asking(self):
        self.assertTrue(notify.later_due(entry(), RATED + 8 * HOUR - 1))
        self.assertFalse(notify.later_due(entry(), RATED + 8 * HOUR))
        self.assertFalse(notify.later_due(entry(), RATED + 30 * 24 * HOUR))

    def test_not_due_once_the_later_rating_is_given(self):
        self.assertFalse(notify.later_due(entry(later={"rested": 8, "rested_at": RATED + 10}), RATED + HOUR))
        self.assertTrue(notify.later_due(entry(later={"rested": None}), RATED + HOUR))

    def test_not_due_without_a_first_rating(self):
        entries = (None, {}, "x", {"wake": None}, {"wake": {"rating": 7, "rested": None, "rested_at": None}},
                   {"rating": 7, "notes": ""}, {"wake": {"rested": 6, "rested_at": True}},
                   {"wake": {"rested": 6, "rested_at": "soon"}}, {"bedtime": {"logged_at": RATED}})
        for e in entries:
            with self.subTest(entry=e):
                self.assertFalse(notify.later_due(e, RATED + HOUR))


class Home(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sent = []

    def tearDown(self):
        self._tmp.cleanup()

    def configure(self, **config):
        (self.base / notify.CONFIG).write_text(json.dumps({"topic": "sleep-abc", **config}))

    def send(self, config, body):
        self.sent.append(body)

    def check(self, now, e=None, send=None):
        return notify.check_later(self.base, NIGHT, entry() if e is None else e, now, send or self.send)

    def failing(self, error):
        def send(config, body):
            self.sent.append(body)
            raise error
        return send


class CheckLaterTest(Home):
    def test_sends_once_when_due(self):
        self.configure(url="http://192.168.1.42:8000")
        self.assertIsNone(self.check(RATED + HOUR - 30))
        self.assertEqual(self.sent, [])
        self.assertIn("sent for 2026-12-20", self.check(RATED + HOUR))
        for later in (30, 60, 600, 2 * HOUR, 7 * HOUR):
            self.assertIsNone(self.check(RATED + HOUR + later))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0], {"topic": "sleep-abc", "title": notify.TITLE, "message": notify.LATER_TEXT,
                                        "click": "http://192.168.1.42:8000/#sleep"})

    def test_a_restart_does_not_send_again(self):
        self.configure()
        self.check(RATED + HOUR)
        # nothing is kept in memory: the next call is all a restarted web app would do
        self.assertEqual(json.loads((self.base / notify.STATE).read_text()),
                         {NIGHT: {"tries": 1, "tried_at": RATED + HOUR, "done": True}})
        self.assertIsNone(self.check(RATED + HOUR + 5))
        self.assertEqual(len(self.sent), 1)

    def test_a_changed_first_rating_does_not_send_again(self):
        self.configure()
        self.check(RATED + HOUR)
        self.assertIsNone(self.check(RATED + 3 * HOUR, entry(rested_at=RATED + 2 * HOUR - 60)))
        self.assertEqual(len(self.sent), 1)

    def test_sent_late_if_the_pi_was_off_at_the_hour(self):
        self.configure()
        self.assertIn("sent", self.check(RATED + 2 * HOUR))
        self.assertEqual(len(self.sent), 1)

    def test_nothing_after_the_page_stops_asking_or_once_answered(self):
        self.configure()
        self.assertIsNone(self.check(RATED + 9 * HOUR))
        self.assertIsNone(self.check(RATED + HOUR, entry(later={"rested": 7, "rested_at": RATED + 1800})))
        self.assertEqual(self.sent, [])
        self.assertFalse((self.base / notify.STATE).exists())

    def test_nothing_without_a_config_and_set_up_later_still_sends(self):
        self.assertIsNone(self.check(RATED + HOUR))
        self.assertFalse((self.base / notify.STATE).exists())
        self.configure()
        self.assertIn("sent", self.check(RATED + HOUR + 60))
        self.assertEqual(len(self.sent), 1)

    def test_a_send_that_never_left_is_tried_again_after_a_wait(self):
        self.configure()
        down = self.failing(notify.NotSent("can't reach the ntfy server"))
        self.assertIn("will try again", self.check(RATED + HOUR, send=down))
        self.assertIsNone(self.check(RATED + HOUR + notify.RETRY_SECONDS - 1, send=down))
        self.assertEqual(len(self.sent), 1)
        self.assertIn("sent for", self.check(RATED + HOUR + notify.RETRY_SECONDS))
        self.assertIsNone(self.check(RATED + HOUR + 2 * notify.RETRY_SECONDS))
        self.assertEqual(len(self.sent), 2)

    def test_gives_up_after_max_tries(self):
        self.configure()
        down = self.failing(notify.NotSent("can't reach the ntfy server"))
        notes = [self.check(RATED + HOUR + i * notify.RETRY_SECONDS, send=down) for i in range(notify.MAX_TRIES + 3)]
        self.assertEqual(len(self.sent), notify.MAX_TRIES)
        self.assertIn("giving up", notes[notify.MAX_TRIES - 1])
        self.assertEqual(notes[notify.MAX_TRIES:], [None] * 3)

    def test_a_send_that_may_have_arrived_is_not_repeated(self):
        self.configure()
        self.assertIn("may not have arrived", self.check(RATED + HOUR, send=self.failing(TimeoutError("timed out"))))
        self.assertIsNone(self.check(RATED + HOUR + notify.RETRY_SECONDS))
        self.assertEqual(len(self.sent), 1)

    def test_a_bad_config_is_reported_and_sends_nothing(self):
        (self.base / notify.CONFIG).write_text(json.dumps({"topic": "has spaces"}))
        self.assertIn("needs a topic", self.check(RATED + HOUR))
        self.assertIsNone(self.check(RATED + HOUR + 30))
        self.assertEqual(self.sent, [])

    def test_an_unreadable_record_counts_as_sent(self):
        self.configure()
        for record in ("yes", {}, {"done": False}, {"done": False, "tries": "1", "tried_at": RATED}, []):
            (self.base / notify.STATE).write_text(json.dumps({NIGHT: record}))
            with self.subTest(record=record):
                self.assertIsNone(self.check(RATED + 2 * HOUR))
        self.assertEqual(self.sent, [])

    def test_only_recent_nights_are_kept(self):
        self.configure()
        old = {f"2026-11-{day:02d}": {"tries": 1, "tried_at": 1, "done": True} for day in range(1, 31)}
        (self.base / notify.STATE).write_text(json.dumps(old))
        self.check(RATED + HOUR)
        kept = json.loads((self.base / notify.STATE).read_text())
        self.assertEqual(len(kept), notify.KEPT_NIGHTS)
        self.assertIn(NIGHT, kept)


class ConfigTest(Home):
    def test_defaults(self):
        self.assertIsNone(notify.read_config(self.base))
        self.configure()
        self.assertEqual(notify.read_config(self.base),
                         {"server": "https://ntfy.sh/", "topic": "sleep-abc", "click": None})

    def test_the_click_address_opens_the_sleep_tab(self):
        for address in ("http://192.168.1.42:8000", "http://192.168.1.42:8000/", "https://pi.example.ts.net"):
            self.configure(url=address)
            with self.subTest(address=address):
                self.assertEqual(notify.read_config(self.base)["click"], address.rstrip("/") + "/#sleep")

    def test_bad_files_raise(self):
        bad = ([], {"topic": ""}, {"topic": 5}, {"topic": "a/b"}, {"topic": "ok", "server": "ntfy.sh"},
               {"topic": "ok", "url": "192.168.1.42:8000"}, {"topic": "ok", "url": 8000},
               {"topic": "ok", "url": "http://pi:8000/#snooz"})
        for stored in bad:
            (self.base / notify.CONFIG).write_text(json.dumps(stored))
            with self.subTest(stored=stored), self.assertRaises(ValueError):
                notify.read_config(self.base)
        (self.base / notify.CONFIG).write_text("{not json")
        with self.assertRaises(ValueError):
            notify.read_config(self.base)

    def test_setup_makes_a_topic_and_keeps_it(self):
        first = notify.setup(self.base, "http://192.168.1.42:8000/")
        self.assertRegex(first["topic"], r"^sleep-[a-z2-9]{20}$")
        self.assertEqual(first["url"], "http://192.168.1.42:8000")
        again = notify.setup(self.base)
        self.assertEqual(again, first)
        moved = notify.setup(self.base, "https://pi.example.ts.net")
        self.assertEqual(moved["topic"], first["topic"])
        self.assertEqual(notify.read_config(self.base)["click"], "https://pi.example.ts.net/#sleep")
        self.assertNotEqual(notify.new_topic(), notify.new_topic())

    def test_setup_refuses_a_bad_address(self):
        with self.assertRaises(ValueError):
            notify.setup(self.base, "192.168.1.42:8000")
        self.assertFalse((self.base / notify.CONFIG).exists())


class PublishTest(unittest.TestCase):
    CONFIG = {"server": "https://ntfy.sh/", "topic": "sleep-abc", "click": None}

    def publish(self, error=None):
        with mock.patch("urllib.request.urlopen", side_effect=error) as urlopen:
            notify.publish(self.CONFIG, notify.message(self.CONFIG, "hello"))
        return urlopen.call_args.args[0]

    def test_posts_json_to_the_server_root(self):
        request = self.publish()
        self.assertEqual(request.full_url, "https://ntfy.sh/")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(json.loads(request.data), {"topic": "sleep-abc", "title": notify.TITLE, "message": "hello"})

    def test_a_refusal_or_no_connection_is_not_sent(self):
        refused = urllib.error.HTTPError("https://ntfy.sh/", 429, "Too Many Requests", None, io.BytesIO())
        self.addCleanup(refused.close)
        for error in (refused, urllib.error.URLError(ConnectionRefusedError("refused")),
                      urllib.error.URLError(OSError("no route"))):
            with self.subTest(error=error), self.assertRaises(notify.NotSent):
                self.publish(error)

    def test_a_timeout_is_not_called_not_sent(self):
        for error in (TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.publish(error)


class WebAppTest(unittest.TestCase):
    """check_later_rating() looks only at the night the clock says it is."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self._saved = {name: getattr(sleepweb, name) for name in ("BASE", "DATA_DIR", "DIARY")}
        sleepweb.BASE, sleepweb.DATA_DIR, sleepweb.DIARY = base, base / "data", base / "data" / "diary.json"
        (base / notify.CONFIG).write_text(json.dumps({"topic": "sleep-abc"}))
        self.sent = []

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(sleepweb, name, value)
        self._tmp.cleanup()

    def check(self, now):
        return sleepweb.check_later_rating(now, lambda config, body: self.sent.append(body))

    def test_last_nights_rating_is_asked_for_once(self):
        sleepweb.save_diary({"date": NIGHT, "wake": {"rating": 7, "rested": 6}}, now=RATED)
        self.assertIsNone(self.check(RATED + HOUR - 30))
        self.assertIn("sent for 2026-12-20", self.check(RATED + HOUR))
        self.assertIsNone(self.check(RATED + HOUR + 30))
        self.assertEqual(len(self.sent), 1)

    def test_answering_first_means_no_notification(self):
        sleepweb.save_diary({"date": NIGHT, "wake": {"rating": 7, "rested": 6}}, now=RATED)
        sleepweb.save_diary({"date": NIGHT, "later": {"rested": 8}}, now=RATED + 1800)
        self.assertIsNone(self.check(RATED + HOUR))
        self.assertEqual(self.sent, [])

    def test_a_rating_added_to_an_old_night_is_ignored(self):
        sleepweb.save_diary({"date": "2026-12-01", "wake": {"rating": 7, "rested": 6}}, now=RATED)
        self.assertIsNone(self.check(RATED + HOUR))
        self.assertIsNone(self.check(RATED + 2 * HOUR))
        self.assertEqual(self.sent, [])

    def test_nothing_with_an_empty_diary(self):
        self.assertIsNone(self.check(RATED + HOUR))
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
