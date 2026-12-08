import json, os, tempfile, unittest
from unittest import mock
from xauusd_agents import notify
from xauusd_agents.events import EventLog

ENV = {"NOTIFY_SMTP_HOST": "smtp.example.test", "NOTIFY_SMTP_USER": "bot@example.test", "NOTIFY_SMTP_PASSWORD": "x"}


class Notify(unittest.TestCase):
    def test_off_without_settings(self):
        self.assertIsNone(notify.config({}))
        self.assertFalse(notify.on_event("b", {"type": "signal", "mode": "live"}, cfg=None, sender=lambda *a: None) and notify.config())

    def test_only_trade_opens_and_paper_switch(self):
        cfg = notify.config(ENV); sent = []
        snd = lambda c, s, b: sent.append(s)
        self.assertFalse(notify.on_event("b", {"type": "candle"}, cfg, snd))
        self.assertTrue(notify.on_event("logs_vwap_m3", {"type": "signal", "mode": "live", "dir": "BUY", "lots": 0.2, "entry": 4200.5, "sl": 4190}, cfg, snd))
        self.assertIn("[logs_vwap_m3] DEMO ORDER: BUY 0.2 @ 4200.5", sent[0])
        cfg2 = notify.config({**ENV, "NOTIFY_PAPER": "0"})
        self.assertFalse(notify.on_event("b", {"type": "signal", "mode": "dry"}, cfg2, snd))
        self.assertEqual(cfg["to"], ["bot@example.test"])

    def test_eventlog_hook_and_fail_open(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(notify, "on_event", side_effect=RuntimeError("boom")) as m:
            EventLog(d).append(type="signal", mode="dry", dir="SELL")      # must not raise
            EventLog(d).append(type="candle")
            self.assertEqual(m.call_count, 1)
            self.assertEqual(len(open(os.path.join(d, "events.jsonl")).readlines()), 2)

    def test_send_failure_is_swallowed(self):
        with mock.patch("smtplib.SMTP", side_effect=OSError("no network")):
            notify._send(notify.config(ENV), "s", "b")


if __name__ == "__main__":
    unittest.main()


class Settings(unittest.TestCase):
    def test_save_mask_and_use(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=False):
            for k in ENV: os.environ.pop(k, None)
            notify.save_settings(d, enabled=True, host="smtp.gmail.com", port=587, user="bot@example.test",
                                 to="a@example.test, b@example.test", paper=False, password="abcd efgh")
            pub = notify.public_settings(d)
            self.assertTrue(pub["pw_saved"]); self.assertNotIn("abcd", json.dumps(pub))
            self.assertNotIn("abcd", open(os.path.join(d, notify.SETTINGS)).read())
            cfg = notify.config(root=d)
            self.assertEqual((cfg["password"], cfg["to"], cfg["paper"]), ("abcd efgh", ["a@example.test", "b@example.test"], False))
            notify.save_settings(d, enabled=False)
            self.assertIsNone(notify.config(root=d))
            self.assertRaises(ValueError, notify.save_settings, d, to="not-an-email")
