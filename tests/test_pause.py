import os, tempfile, unittest
from datetime import datetime, timedelta, timezone
from xauusd_agents import pause


class Pause(unittest.TestCase):
    def test_timed_untimed_and_resume(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(pause.status(d))
            now = datetime(2026, 12, 9, 18, 0, tzinfo=timezone.utc)
            pause.set_pause(d, 60, now)
            self.assertEqual(pause.reason(d, now), "paused from the portal until 19:00 UTC")
            self.assertIsNotNone(pause.status(d, now + timedelta(minutes=59)))
            self.assertIsNone(pause.status(d, now + timedelta(minutes=61)))       # ends by itself
            pause.set_pause(d, None)
            self.assertEqual(pause.reason(d), "paused from the portal until resumed")
            pause.set_pause(d, 0)                                                   # resume
            self.assertIsNone(pause.status(d))
            pause.set_pause(d, 0)                                                   # resume twice is fine

    def test_garbage_file_does_not_block(self):
        with tempfile.TemporaryDirectory() as d:
            open(os.path.join(d, pause.FILE), "w").write("not json")
            self.assertIsNone(pause.status(d))


if __name__ == "__main__":
    unittest.main()
