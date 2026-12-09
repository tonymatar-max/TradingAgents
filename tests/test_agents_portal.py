import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents_portal"))
import server  # noqa: E402

from xauusd_agents.data import synthetic_xauusd  # noqa: E402


def make_bot(root, name, updated):
    d = os.path.join(root, name)
    os.makedirs(d)
    with open(os.path.join(d, "status.json"), "w") as f:
        json.dump({"updated": updated, "mode": "DRY RUN", "symbol": "XAUUSD", "settings": {"timeframe": "H1", "votes": 9, "magic": 1}}, f)
    synthetic_xauusd(500).rename_axis("time").to_csv(os.path.join(d, "live_candles.csv"))
    with open(os.path.join(d, "events.jsonl"), "w") as f:
        f.write(json.dumps({"type": "candle", "votes": {"a": 1}}) + "\n")
        f.write(json.dumps({"type": "signal", "dir": "BUY", "entry": 1.0}) + "\nnot json\n")


class Portal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp()
        make_bot(cls.root, "bot_live", time.time())
        make_bot(cls.root, "bot_old", time.time() - 3 * 86400)
        os.makedirs(os.path.join(cls.root, "not_a_bot"))

    def test_find_and_running(self):
        self.assertEqual(server.find_bots(self.root), ["bot_live", "bot_old"])
        self.assertTrue(server.bot_summary(self.root, "bot_live")["running"])
        self.assertFalse(server.bot_summary(self.root, "bot_old")["running"])

    def test_detail_matches_committee(self):
        from xauusd_agents.committee import Committee
        from xauusd_agents.data import load_csv
        d = server.bot_detail(self.root, "bot_live", bars=100)
        self.assertEqual(len(d["candles"]), 100)
        self.assertEqual(len(d["agents"]), 10)
        self.assertTrue(all(len(a["votes"]) == 100 for a in d["agents"]))
        sig = Committee(threshold=0.9).signals(load_csv(os.path.join(self.root, "bot_live", "live_candles.csv")))
        self.assertEqual(d["signal"], sig.iloc[-100:].tolist())      # same rule as the bot (9 of 10)
        self.assertEqual([e["type"] for e in d["events"]], ["signal"])  # candles and bad lines are skipped

    def test_orb_detail(self):
        self.assertIsNone(server.orb_detail(self.root))           # no ORB status yet
        d = os.path.join(self.root, "orb_bot", "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "status_orb.json"), "w") as f:
            json.dump({"updated": time.time(), "mode": "DRY RUN", "symbols": [{"symbol": "NVDA", "bars": []}]}, f)
        with open(os.path.join(d, "orb_paper.jsonl"), "w") as f:
            for day, r in (("2026-11-20", 1.0), ("2026-11-20", -1.0), ("2026-11-21", 1.0)):
                f.write(json.dumps({"date": day, "symbol": "X", "R": r, "usd": 50 * r}) + "\n")
        o = server.orb_detail(self.root)
        self.assertTrue(o["running"])
        self.assertEqual(o["history_total"], {"days": 2, "trades": 3, "wins": 2, "R": 1.0, "usd": 50.0})

    def test_http_and_unknown_id(self):
        server.Handler.root = self.root
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        try:
            self.assertIn(b"Committee Agents", urllib.request.urlopen(base + "/").read())
            self.assertEqual(len(json.loads(urllib.request.urlopen(base + "/api/bots").read())), 2)
            self.assertEqual(json.loads(urllib.request.urlopen(base + "/api/bot?id=bot_live").read())["bot"]["id"], "bot_live")
            for bad in ("../etc", "not_a_bot", ""):
                with self.assertRaises(urllib.error.HTTPError) as c:
                    urllib.request.urlopen(base + "/api/bot?id=" + bad)
                self.assertEqual(c.exception.code, 404)
        finally:
            httpd.shutdown()


class Instruments(unittest.TestCase):
    def setUp(self):
        self.calls = []
        server.Handler.root = tempfile.mkdtemp()
        server.Handler.toggle = staticmethod(lambda root, args: self.calls.append(args) or {"bots": [], "live": True})
        server.Handler.check_symbol = staticmethod(lambda s: None if s != "NOPE" else "NOPE is not a symbol")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        server.Handler.toggle = staticmethod(server.run_toggle)
        server.Handler.check_symbol = staticmethod(server.symbol_check)

    def post(self, body, headers=None):
        h = {"Content-Type": "application/json", "X-Portal": "1"} if headers is None else headers
        req = urllib.request.Request(self.base + "/api/instruments", json.dumps(body).encode(), h, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_toggle_and_add_reach_the_script(self):
        self.assertEqual(self.post({"action": "toggle", "name": "NVDA", "on": False})[0], 200)
        self.assertEqual(self.post({"action": "add", "symbol": "EURJPY", "sl_atr": 1.2, "tp_atr": 3})[0], 200)
        self.assertEqual(self.calls, [["-Name", "NVDA", "-Off"], ["-Add", "-Symbol", "EURJPY", "-SlAtr", "1.2", "-TpAtr", "3.0"]])

    def test_lot_size_reaches_the_script(self):
        self.assertEqual(self.post({"action": "lots", "name": "VwapM3", "lots": 0.03})[0], 200)
        self.assertEqual(self.calls, [["-Name", "VwapM3", "-Lots", "0.03"]])
        for bad in (-0.1, 1.5, "x"):
            self.assertEqual(self.post({"action": "lots", "name": "VwapM3", "lots": bad})[0], 400)
        self.assertEqual(len(self.calls), 1)

    def test_trailing_stop_reaches_the_script(self):
        self.assertEqual(self.post({"action": "trail", "name": "GoldV2", "trail": "100, 50,20"})[0], 200)
        self.assertEqual(self.post({"action": "trail", "name": "GoldV2", "trail": "20,50@200,100@400"})[0], 200)
        self.calls.pop()
        self.assertEqual(self.post({"action": "trail", "name": "GoldV2", "trail": ""})[0], 200)
        self.assertEqual(self.calls, [["-Name", "GoldV2", "-Trail", "100,50,20"], ["-Name", "GoldV2", "-Trail", ""]])
        for bad in ("100;rm", "-5", "1,2,3,4,5,6"):
            self.assertEqual(self.post({"action": "trail", "name": "GoldV2", "trail": bad})[0], 400)
        self.assertEqual(len(self.calls), 2)

    def test_pause_writes_the_pause_file(self):
        import tempfile
        from xauusd_agents import pause
        with tempfile.TemporaryDirectory() as root:
            server.Handler.root = root
            view = {"bots": [{"name": "VwapM5", "on": True, "logdir": "logs_vwap_m5"}, {"name": "NVDA", "on": False, "logdir": "logs_nvda"}]}
            server.Handler.toggle = staticmethod(lambda r, args: dict(bots=[dict(b) for b in view["bots"]]))
            code, body = self.post({"action": "pause", "name": "ALL", "minutes": 60})
            self.assertEqual(code, 200)
            self.assertIsNotNone(pause.status(os.path.join(root, "logs_vwap_m5")))
            self.assertIsNone(pause.status(os.path.join(root, "logs_nvda")))        # switched off: untouched
            self.assertEqual(self.post({"action": "pause", "name": "VwapM5", "minutes": 0})[0], 200)
            self.assertIsNone(pause.status(os.path.join(root, "logs_vwap_m5")))
            pause.set_pause(os.path.join(root, "logs_nvda"), 60)                     # paused, then switched off
            self.assertEqual(self.post({"action": "pause", "name": "ALL", "minutes": 0})[0], 200)
            self.assertIsNone(pause.status(os.path.join(root, "logs_nvda")))        # resume all clears it too
            for bad in ({"name": "x;y", "minutes": 5}, {"name": "VwapM5", "minutes": -1}, {"name": "VwapM5", "minutes": 99999}, {"name": "Nope", "minutes": 5}):
                self.assertEqual(self.post({"action": "pause", **bad})[0], 400)

    def test_rejects_bad_input_without_calling_the_script(self):
        for body in ({"action": "toggle", "name": "x;rm"}, {"action": "add", "symbol": "a b"},
                     {"action": "add", "symbol": "EURJPY", "sl_atr": 0}, {"action": "add", "symbol": "NOPE"}, {"action": "x"}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.calls, [])

    def test_coach_endpoints(self):
        with self.assertRaises(urllib.error.HTTPError) as c:
            urllib.request.urlopen(self.base + "/api/coach")
        self.assertEqual(c.exception.code, 404)                    # no run yet
        from xauusd_agents import coach
        coach.save(server.Handler.root, {"created": 1, "model": "m", "items": [{"id": "1-0", "passed": False, "applied": None}]})
        self.assertEqual(json.loads(urllib.request.urlopen(self.base + "/api/coach").read())["model"], "m")
        req = urllib.request.Request(self.base + "/api/coach", json.dumps({"action": "apply", "id": "1-0"}).encode(),
                                     {"Content-Type": "application/json", "X-Portal": "1"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as c:
            urllib.request.urlopen(req)
        self.assertEqual(c.exception.code, 400)                    # failed suggestions cannot be applied
        req.remove_header("X-portal")
        with self.assertRaises(urllib.error.HTTPError) as c:
            urllib.request.urlopen(req)
        self.assertEqual(c.exception.code, 403)

    def test_other_websites_cannot_change_anything(self):
        self.assertEqual(self.post({"action": "toggle", "name": "NVDA", "on": False}, {"Content-Type": "application/json"})[0], 403)
        self.assertEqual(self.post({"action": "toggle", "name": "NVDA", "on": False},
                                   {"Content-Type": "application/json", "X-Portal": "1", "Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()


class HideOff(unittest.TestCase):
    def test_switched_off_bots_are_hidden(self):
        import json, os, tempfile
        from agents_portal import server
        with tempfile.TemporaryDirectory() as d:
            json.dump({"bots": [{"name": "A", "logdir": "logs_a", "enabled": True}, {"name": "B", "logdir": "logs_b", "enabled": True}],
                       "paper_bots": [{"name": "M3", "logdir": "logs_m3", "enabled": True}]}, open(os.path.join(d, "bots.json"), "w"))
            with open(os.path.join(d, "bots.local.json"), "w", encoding="utf-8-sig") as f:      # PowerShell writes a BOM
                json.dump({"enabled": {"M3": False, "B": False}}, f)
            self.assertEqual(server.switched_off(d), {"logs_m3", "logs_b"})
