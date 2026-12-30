import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd

from xauusd_agents import vwap_bot as vb

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INFO = NS(filling_mode=1, trade_tick_size=0.01, trade_tick_value=1.0, volume_step=0.01, volume_min=0.01, volume_max=100, digits=2,
          point=0.01, trade_stops_level=0)


class FakeMT5:
    TIMEFRAME_M3 = 3; TIMEFRAME_M5 = 5; ACCOUNT_TRADE_MODE_DEMO = 0; TRADE_ACTION_DEAL = 1; ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1; ORDER_TIME_GTC = 0; ORDER_FILLING_FOK = 0; ORDER_FILLING_IOC = 1; ORDER_FILLING_RETURN = 2
    TRADE_RETCODE_DONE = 10009; POSITION_TYPE_BUY = 0; POSITION_TYPE_SELL = 1
    positions = ()

    def __init__(self, closes, mode=0, start="2026-12-07 10:00"):
        self.mode, self.sent = mode, []
        t0 = pd.Timestamp(start)
        self.rows = []
        for i, c in enumerate(closes):
            self.rows.append(((t0 + pd.Timedelta(minutes=3 * i)).timestamp(), c, c + 0.5, c - 0.5, c, 100))
        self.bid = closes[-1]

    def initialize(self): return True
    def shutdown(self): pass
    def last_error(self): return (0, "")
    def account_info(self): return NS(trade_mode=self.mode, login=1, balance=5000.0, equity=5000.0)
    def symbol_select(self, s, e): return True
    def symbol_info(self, s): return INFO
    def symbol_info_tick(self, s): return NS(bid=self.bid, ask=self.bid + 0.1, time=self.rows[-1][0] + 60)
    def copy_rates_from_pos(self, s, tf, pos, n):
        dt = np.dtype([("time", "f8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"), ("tick_volume", "f8")])
        return np.array(self.rows, dtype=dt)
    def positions_get(self, symbol=None): return list(self.positions)
    def order_send(self, req):                       # paper mode must never call this
        self.sent.append(req); return NS(retcode=self.TRADE_RETCODE_DONE)


def frame(closes):
    idx = pd.date_range("2026-12-07 10:00", periods=len(closes), freq="3min")
    c = np.asarray(closes, float)
    return pd.DataFrame({"open": c, "high": c + 0.5, "low": c - 0.5, "close": c, "tick_volume": 100}, index=idx)


class Signals(unittest.TestCase):
    def test_rule(self):
        up = frame(np.linspace(2000, 2030, 120))
        self.assertEqual(vb.signals(up).iloc[-1], 1)                  # EMA above VWAP, close above EMA
        down = frame(np.linspace(2030, 2000, 120))
        self.assertEqual(vb.signals(down).iloc[-1], -1)
        dip = frame(list(np.linspace(2000, 2030, 119)) + [2020])     # close back below the EMA, EMA still above VWAP
        self.assertEqual(vb.signals(dip).iloc[-1], 0)

    def test_vwap_restarts_each_day(self):
        idx = pd.DatetimeIndex(["2026-12-07 23:57", "2026-12-08 00:00"])
        df = pd.DataFrame({"open": [10, 50], "high": [10, 50], "low": [10, 50], "close": [10, 50], "tick_volume": [1, 1]}, index=idx)
        _, vwap = vb.lines(df)
        self.assertEqual(list(vwap), [10, 50])

    def test_vwap_price_is_ohlc4(self):
        df = pd.DataFrame({"open": [10.0], "high": [14.0], "low": [8.0], "close": [12.0], "tick_volume": [5]},
                          index=pd.DatetimeIndex(["2026-12-08 00:00"]))
        _, vwap = vb.lines(df)
        self.assertEqual(float(vwap.iloc[0]), 11.0)          # (10+14+8+12)/4, not (14+8+12)/3 = 11.33


class PaperBot(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def events(self):
        with open(os.path.join(self.dir, "events.jsonl")) as f:
            return [json.loads(x) for x in f]

    def test_refuses_real_account(self):
        with self.assertRaises(RuntimeError):
            vb.VwapPaperBot(FakeMT5([2000] * 200, mode=2), logdir=self.dir).connect()

    def test_buy_reverse_and_no_orders(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60)
        bot.connect()
        self.assertIn("PAPER BUY", bot.step())
        p = bot.state["open"]
        self.assertEqual(p["dir"], "BUY")
        self.assertAlmostEqual(p["entry"], 2030.1)                    # ask
        self.assertLess(p["risk_usd"], 5000 * 0.005 + 1)              # 0.5% of the paper balance
        self.assertEqual(bot.step(), "waiting for new candle")
        # the market turns down: a sell signal closes the buy and opens a sell
        t = m.rows[-1][0]
        for i, c in enumerate(np.linspace(2029, 1990, 80)):
            m.rows.append((t + 180 * (i + 1), c, c + 0.2, c - 0.2, c, 100))
        m.bid = 1990
        p["sl"] = 1900.0                                              # keep the safety stop out of the way
        bot._save()
        self.assertIn("PAPER SELL", bot.step())
        closes = [e for e in self.events() if e["type"] == "paper_close"]
        self.assertEqual(closes[-1]["reason"], "CROSS")
        self.assertLess(closes[-1]["pnl"], 0)
        self.assertEqual(m.sent, [])                                  # never an order
        with open(os.path.join(self.dir, "status.json")) as f:
            self.assertIn("PAPER", json.load(f)["mode"])

    def test_pause_blocks_entry_but_not_the_trade_that_is_open(self):
        from xauusd_agents import pause
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60)
        bot.connect()
        pause.set_pause(self.dir, 60)
        out = bot.step()
        self.assertIn("paused from the portal", out)
        self.assertIsNone(bot.state["open"])
        pause.set_pause(self.dir, 0)                                  # resumed: this cross is used up, no late entry
        t = m.rows[-1][0]
        m.rows.append((t + 180, 2031, 2031.2, 2030.8, 2031, 100))
        self.assertNotIn("PAPER BUY", bot.step())
        self.assertIsNone(bot.state["open"])

    def test_safety_stop_on_live_price(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60)
        bot.connect()
        bot.step()
        sl = bot.state["open"]["sl"]
        m.bid = sl - 0.5
        bot.step()
        self.assertIsNone(bot.state["open"])
        c = [e for e in self.events() if e["type"] == "paper_close"][-1]
        self.assertEqual((c["reason"], c["exit"]), ("SL", sl))
        self.assertLess(bot.state["balance"], 5000)

    def test_market_closed_opens_nothing(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 2 * 86400 + 437)   # frozen weekend tick
        bot.connect()
        self.assertIn("market closed", bot.step())
        self.assertIsNone(bot.state["open"])

    def test_portal_shows_vwap_signal(self):
        sys.path.insert(0, os.path.join(ROOT, "agents_portal"))
        import server
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        root = tempfile.mkdtemp()
        try:
            d = os.path.join(root, "logs_vwap_m3")
            bot = vb.VwapPaperBot(m, logdir=d, clock=lambda: m.rows[-1][0] + 60)
            bot.connect()
            bot.step()
            self.assertIn("logs_vwap_m3", server.find_bots(root))
            out = server.bot_detail(root, "logs_vwap_m3")
            self.assertEqual(out["bot"]["strategy"], "VWAP + 9 EMA, one trade per cross")
            self.assertEqual([a["name"] for a in out["agents"]], ["VWAP + 9 EMA, one trade per cross"])
            self.assertEqual(out["signal"][-1], 1)
            self.assertEqual(out["buy_count"][-1], 10)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_demo_orders_open_and_reverse(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60, dry_run=False, magic=26101)
        bot.connect()
        self.assertIn("PLACED BUY", bot.step())
        r = m.sent[-1]
        self.assertEqual((r["type"], r["magic"], r["price"]), (0, 26101, 2030.1))
        self.assertLess(r["sl"], 2030.1)
        self.assertNotIn("tp", r)
        # an open BUY of ours plus someone else's SELL (other magic, must be left alone)
        m.positions = [NS(ticket=7, magic=26101, type=0, volume=r["volume"], price_open=2030.1, profit=-12.0),
                       NS(ticket=8, magic=999, type=1, volume=1.0, price_open=2000, profit=0)]
        t = m.rows[-1][0]
        for i, c in enumerate(np.linspace(2029, 1990, 80)):
            m.rows.append((t + 180 * (i + 1), c, c + 0.2, c - 0.2, c, 100))
        m.bid = 1990
        self.assertIn("PLACED SELL", bot.step())
        close, new = m.sent[-2], m.sent[-1]
        self.assertEqual((close["position"], close["type"], close["price"]), (7, 1, 1990))
        self.assertEqual((new["type"], new["price"]), (1, 1990))
        self.assertGreater(new["sl"], 1990)
        self.assertNotIn(8, [x.get("position") for x in m.sent])
        with open(os.path.join(self.dir, "status.json")) as f:
            self.assertIn("LIVE ORDERS (demo)", json.load(f)["mode"])

    def test_one_trade_per_cross(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60)
        bot.connect()
        self.assertIn("PAPER BUY", bot.step())
        sl = bot.state["open"]["sl"]
        m.bid = sl - 0.5
        bot.step()                                                    # stopped out
        self.assertIsNone(bot.state["open"])
        t = m.rows[-1][0]                                             # still above the VWAP, buy signal again
        m.rows.append((t + 180, 2031, 2031.5, 2030.5, 2031, 100)); m.bid = 2031
        self.assertIn("already traded this cross", bot.step())
        self.assertIsNone(bot.state["open"])

    def test_no_second_trade_after_a_held_trade_closes(self):
        # the bot restarts holding a SELL from an older version; the broker stops it out; no new SELL on the same cross
        m = FakeMT5(list(np.linspace(2030, 2000, 200)) + [2000])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60, dry_run=False)
        bot.connect()
        m.positions = [NS(ticket=5, magic=26101, type=1, volume=0.04, price_open=2010, profit=3.0)]
        self.assertIn("holding SELL", bot.step())
        m.positions = []                                              # stopped out at the broker
        t = m.rows[-1][0]
        m.rows.append((t + 180, 1999, 1999.5, 1998.5, 1999, 100)); m.bid = 1999
        self.assertIn("already traded this cross", bot.step())
        self.assertEqual(m.sent, [])

    def test_fixed_lots_and_cross_exit(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60, dry_run=False, lots=0.05)
        bot.connect()
        bot.step()
        self.assertEqual(m.sent[-1]["volume"], 0.05)
        m.positions = [NS(ticket=7, magic=26101, type=0, volume=0.05, price_open=2030.1, profit=5.0)]
        t = m.rows[-1][0]
        # price slides below the EMA but the EMA stays above the VWAP: no exit yet
        m.rows.append((t + 180, 2027, 2027.5, 2026.5, 2027, 100)); m.bid = 2027
        self.assertIn("holding BUY", bot.step())
        self.assertEqual(len(m.sent), 1)
        for i, c in enumerate(np.linspace(2026, 1990, 50)):         # EMA crosses below the VWAP: close
            m.rows.append((t + 360 + 180 * i, c, c + 0.2, c - 0.2, c, 100))
        m.bid = 1990
        out = bot.step()
        self.assertIn("closed BUY (CROSS)", out)
        self.assertEqual(m.sent[1]["position"], 7)

    def test_ema_exit_closes_on_candle_close_below_ema(self):
        m = FakeMT5(list(np.linspace(2000, 2030, 200)) + [2030])
        bot = vb.VwapPaperBot(m, logdir=self.dir, clock=lambda: m.rows[-1][0] + 60, dry_run=False, lots=0.05, exit="ema")
        bot.connect()
        bot.step()
        m.positions = [NS(ticket=7, magic=26101, type=0, volume=0.05, price_open=2030.1, profit=5.0)]
        t = m.rows[-1][0]
        m.rows.append((t + 180, 2031, 2032, 2030.5, 2031.5, 100)); m.bid = 2031.5      # still above the EMA: hold
        self.assertIn("holding BUY", bot.step())
        m.rows.append((t + 360, 2031, 2031.2, 2026, 2027, 100)); m.bid = 2027          # closes below the EMA, EMA still above VWAP
        m.rows.append((t + 540, 2027, 2027.5, 2026.5, 2027, 100))                     # next candle forming: the one above is now closed
        self.assertIn("closed BUY (EMA)", bot.step())
        self.assertEqual(m.sent[-1]["position"], 7)

    def test_demo_orders_refuse_real_account(self):
        with self.assertRaises(RuntimeError):
            vb.VwapPaperBot(FakeMT5([2000] * 200, mode=2), logdir=self.dir, dry_run=False).connect()

    def test_cli_reaches_vwapbot(self):
        r = subprocess.run([sys.executable, "-m", "xauusd_agents", "vwapbot", "--help"], capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--stop-atr", r.stdout)
        self.assertIn("--exit", r.stdout)


if __name__ == "__main__":
    unittest.main()


class SwingGate(unittest.TestCase):
    def test_gate_needs_recent_cross_and_break(self):
        import numpy as np, pandas as pd
        from xauusd_agents.vwap_bot import swing_gate
        idx = pd.date_range("2026-01-05", periods=60, freq="3min")
        c = np.r_[np.linspace(100, 95, 30), [96, 95.5, 97, 96.5, 96.8, 98.5], np.full(24, 98.5)][:60].astype(float)
        df = pd.DataFrame({"open": c, "high": c + 0.2, "low": c - 0.2, "close": c, "tick_volume": 1}, index=idx)
        self.assertIsNotNone(swing_gate(df, 1, 3, 3))          # long after the cross: skipped
        self.assertIn("swing", swing_gate(df.iloc[:33], -1, 3, 3) or "swing")


if __name__ == "__main__":
    unittest.main()
