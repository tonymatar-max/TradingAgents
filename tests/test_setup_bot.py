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

from xauusd_agents import strategies as S
from xauusd_agents.setup_bot import SetupBot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INFO = NS(filling_mode=1, trade_tick_size=0.01, trade_tick_value=1.0, volume_step=0.01, volume_min=0.01, volume_max=100, digits=2,
          point=0.01, trade_stops_level=0)


def walk(n=3000, seed=3, freq="15min"):
    rng = np.random.default_rng(seed)
    c = 100 + np.cumsum(rng.normal(0, 0.3, n))
    o = np.concatenate([[c[0]], c[:-1]])
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 0.1, "low": np.minimum(o, c) - 0.1, "close": c, "tick_volume": 100},
                        index=pd.date_range("2026-01-05", periods=n, freq=freq))


def bars(rows, start="2026-12-07 10:00", freq="15min"):
    """rows of (open, high, low, close)."""
    a = np.asarray(rows, float)
    return pd.DataFrame({"open": a[:, 0], "high": a[:, 1], "low": a[:, 2], "close": a[:, 3], "tick_volume": 100},
                        index=pd.date_range(start, periods=len(a), freq=freq))


class Backtest(unittest.TestCase):
    def test_market_fill_next_open_and_stop_first(self):
        df = bars([(10, 10, 10, 10), (11, 11, 11, 11), (11, 13, 8, 12), (12, 12, 12, 12)])
        x = S.backtest_setup(df, lambda i: S.Setup(1, None, 9, 12.5) if i == 0 else None, start=0)
        self.assertEqual(x.entry.tolist(), [11])          # next open
        self.assertEqual(x.exit.tolist(), [9])            # stop and target in one candle: stop first

    def test_time_exit_after_max_bars(self):
        df = bars([(10, 10.2, 9.8, 10)] * 10)
        x = S.backtest_setup(df, lambda i: S.Setup(1, None, 5, 20, max_bars=3) if i == 0 else None, start=0)
        self.assertEqual(df.index.get_loc(x.time[0]), 3)  # entry candle 1, held 1,2,3 -> closed at candle 3

    def test_limit_fills_on_touch_or_expires(self):
        df = bars([(10, 10, 10, 10), (10, 10.4, 9.9, 10.2), (10.2, 10.6, 10.1, 10.5), (10.5, 10.5, 8, 8)])
        x = S.backtest_setup(df, lambda i: S.Setup(-1, 10.5, 11, 8.5, expire_bars=3) if i == 0 else None, start=0)
        self.assertEqual((x.entry[0], x.exit[0]), (10.5, 8.5))
        y = S.backtest_setup(df, lambda i: S.Setup(-1, 10.7, 11, 8.5, expire_bars=3) if i == 0 else None, start=0)
        self.assertTrue(y.empty)                          # price never reached the limit


class NoLookAhead(unittest.TestCase):
    def test_opt64_uses_only_closed_candles(self):
        df = walk(2500)
        full = S.opt64_frame(df)
        for i in (900, 1500, 2400):
            self.assertEqual(bool(S.opt64_frame(df.iloc[:i + 1])["sig"].iloc[-1]), bool(full["sig"].iloc[i]))

    def test_opt64_setup_levels(self):
        df = walk(1500)
        f = S.opt64_frame(df)
        self.assertTrue(f["sig"].dtype == bool)
        i = int(np.flatnonzero(f["sig"].to_numpy())[0])
        s = S.opt64_setup(df, i, f)                        # long only, stop 3 ATR below, target 10.5 ATR above the close
        c = df.close.iloc[i]
        self.assertEqual((s.dir, s.entry, s.max_bars), (1, None, 50))
        self.assertAlmostEqual((s.tp - c) / (c - s.sl), 3.5)

    def test_sr_uses_only_closed_candles(self):
        m30 = walk(1600, seed=5, freq="30min")
        h4 = m30.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        found = 0
        for i in range(200, 1600, 7):
            s_full = S.sr_setup(m30, h4, i)
            cut = m30.iloc[:i + 1]
            h4c = h4[h4.index + pd.Timedelta(hours=4) <= cut.index[-1] + pd.Timedelta(minutes=30)]
            s_cut = S.sr_setup(cut, h4c, -1)
            self.assertEqual(s_full, s_cut, f"candle {i}")
            if s_full:
                found += 1
                self.assertEqual(s_full.expire_bars, 12)
                self.assertGreaterEqual(s_full.dir * (s_full.tp - s_full.entry), s_full.dir * (s_full.entry - s_full.sl))
        self.assertGreater(found, 0)


class FakeMT5:
    TIMEFRAME_M15 = 15; TIMEFRAME_M30 = 30; TIMEFRAME_H4 = 240; ACCOUNT_TRADE_MODE_DEMO = 0; TRADE_ACTION_DEAL = 1
    TRADE_ACTION_PENDING = 5; TRADE_ACTION_REMOVE = 8; ORDER_TYPE_BUY = 0; ORDER_TYPE_SELL = 1; ORDER_TYPE_BUY_LIMIT = 2
    ORDER_TYPE_SELL_LIMIT = 3; ORDER_TIME_GTC = 0; ORDER_FILLING_FOK = 0; ORDER_FILLING_IOC = 1; ORDER_FILLING_RETURN = 2
    TRADE_RETCODE_DONE = 10009; POSITION_TYPE_BUY = 0; POSITION_TYPE_SELL = 1

    def __init__(self, df, mode=0):
        self.mode, self.sent, self.positions, self.orders = mode, [], [], []
        self.set(df)

    def set(self, df):
        self.df = df
        self.bid = float(df.close.iloc[-1])

    def initialize(self): return True
    def shutdown(self): pass
    def last_error(self): return (0, "")
    def account_info(self): return NS(trade_mode=self.mode, login=1, balance=5000.0, equity=5000.0)
    def symbol_select(self, s, e): return True
    def symbol_info(self, s): return INFO
    def symbol_info_tick(self, s): return NS(bid=self.bid, ask=self.bid + 0.1, time=self.df.index[-1].timestamp() + 60)
    def copy_rates_from_pos(self, s, tf, pos, n):
        d = self.df.reset_index().rename(columns={"index": "time"})
        dt = np.dtype([("time", "f8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"), ("tick_volume", "f8")])
        rows = [(t.timestamp(), o, h, l, c, v) for t, o, h, l, c, v in d[["time", "open", "high", "low", "close", "tick_volume"]].itertuples(index=False)]
        rows.append((rows[-1][0] + 900, rows[-1][4], rows[-1][4], rows[-1][4], rows[-1][4], 1))      # forming candle
        return np.array(rows, dtype=dt)
    def positions_get(self, symbol=None): return list(self.positions)
    def orders_get(self, symbol=None): return list(self.orders)
    def order_send(self, req):
        self.sent.append(req); return NS(retcode=self.TRADE_RETCODE_DONE)


class Bot(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def make(self, df, setups, dry=True, mode=0):
        m = FakeMT5(df, mode)
        bot = SetupBot(m, "opt64", "USTEC", "M15", lots=0.1, logdir=self.dir, dry_run=dry, clock=lambda: m.df.index[-1].timestamp() + 60)
        bot.setup = lambda d: setups.pop(0) if setups else None
        return m, bot

    def grow(self, m, rows):
        add = bars(rows, start=m.df.index[-1] + pd.Timedelta(minutes=15))
        m.set(pd.concat([m.df, add]))

    def events(self):
        with open(os.path.join(self.dir, "events.jsonl")) as f:
            return [json.loads(x) for x in f]

    def test_refuses_real_account(self):
        m, bot = self.make(bars([(10, 10, 10, 10)] * 150), [], mode=2)
        with self.assertRaises(RuntimeError):
            bot.connect()

    def test_paper_market_trade_hits_target_no_orders(self):
        m, bot = self.make(bars([(100, 100.2, 99.8, 100)] * 150), [S.Setup(1, None, 95, 103)])
        bot.connect()
        self.assertIn("PAPER BUY", bot.step())
        self.grow(m, [(100, 101, 99.5, 100.5)])
        self.assertEqual(bot.step(), "holding BUY")
        self.grow(m, [(100.5, 103.5, 100, 103)])
        self.assertIn("(TP)", bot.step())
        c = [e for e in self.events() if e["type"] == "paper_close"][-1]
        self.assertAlmostEqual(c["pnl"], (103 - 100.1) * 0.1 * 100, places=2)
        self.assertEqual(m.sent, [])

    def test_paper_time_exit(self):
        m, bot = self.make(bars([(100, 100.2, 99.8, 100)] * 150), [S.Setup(1, None, 90, 110, max_bars=3)])
        bot.connect(); bot.step()
        for _ in range(2):
            self.grow(m, [(100, 100.2, 99.8, 100)]); self.assertEqual(bot.step(), "holding BUY")
        self.grow(m, [(100, 100.2, 99.8, 101)])
        self.assertIn("(TIME)", bot.step())

    def test_paper_limit_fill_and_expiry(self):
        m, bot = self.make(bars([(100, 100.2, 99.8, 100)] * 150), [S.Setup(-1, 101, 102, 97, expire_bars=2), S.Setup(-1, 105, 106, 97, expire_bars=2)])
        bot.connect()
        self.assertIn("PAPER LIMIT SELL", bot.step())
        self.grow(m, [(100, 101.2, 99.9, 100.5)])         # touches 101: filled, then holding
        self.assertIn("holding SELL", bot.step())
        self.grow(m, [(100.5, 100.6, 96.5, 97)])
        out = bot.step()
        self.assertIn("(TP)", out)
        self.assertIn("PAPER LIMIT SELL @ 105", out)       # flat again: the next setup is placed at once
        self.grow(m, [(97, 97.5, 96.5, 97)])
        self.assertEqual(bot.step(), "limit order waiting")
        self.grow(m, [(97, 97.5, 96.5, 97)])
        self.assertIn("limit expired", bot.step())

    def test_live_limit_order_and_market_order(self):
        m, bot = self.make(bars([(100, 100.2, 99.8, 100)] * 150), [S.Setup(-1, 101, 102, 97, expire_bars=2)], dry=False)
        bot.connect()
        self.assertIn("PLACED LIMIT SELL", bot.step())
        r = m.sent[-1]
        self.assertEqual((r["action"], r["type"], r["price"], r["sl"], r["tp"]), (5, 3, 101, 102, 97))
        m.orders = [NS(ticket=7, magic=bot.magic)]
        self.grow(m, [(100, 100.2, 99.8, 100)]); self.assertEqual(bot.step(), "limit order waiting")
        self.grow(m, [(100, 100.2, 99.8, 100)])           # valid for 2 candles, like the backtest
        self.assertIn("limit expired, cancelled", bot.step())
        self.assertEqual((m.sent[-1]["action"], m.sent[-1]["order"]), (8, 7))
        # a limit already passed by the price becomes a market order
        m.orders = []
        bot.setup = lambda d: S.Setup(-1, 99, 102, 95, expire_bars=2)
        self.grow(m, [(100, 100.2, 99.8, 100)])
        self.assertIn("PLACED SELL", bot.step())
        self.assertEqual((m.sent[-1]["action"], m.sent[-1]["type"]), (1, 1))

    def test_live_time_exit_after_50_candles(self):
        m, bot = self.make(bars([(100, 100.2, 99.8, 100)] * 150), [], dry=False)
        bot.connect()
        opened = m.df.index[-50]
        m.positions = [NS(ticket=9, magic=bot.magic, type=0, volume=0.1, time=opened.timestamp(), profit=12.0, price_open=100)]
        self.assertIn("closed after 50 candles", bot.step())
        self.assertEqual((m.sent[-1]["position"], m.sent[-1]["type"]), (9, 1))


class Portal(unittest.TestCase):
    def test_portal_shows_a_setup_bot(self):
        sys.path.insert(0, os.path.join(ROOT, "agents_portal"))
        import server
        root = tempfile.mkdtemp()
        try:
            d = os.path.join(root, "logs_opt64")
            m = FakeMT5(walk(600))
            bot = SetupBot(m, "opt64", "USTEC", "M15", lots=0.1, logdir=d, clock=lambda: m.df.index[-1].timestamp() + 60)
            bot.connect(); bot.step()
            out = server.bot_detail(root, "logs_opt64")
            self.assertEqual(out["bot"]["setup"], "opt64")
            self.assertEqual(len(out["candles"]), 150)
            self.assertEqual(out["agents"][0]["name"], "opt64")
        finally:
            shutil.rmtree(root, ignore_errors=True)


class Cli(unittest.TestCase):
    def test_setupbot_needs_a_strategy(self):
        r = subprocess.run([sys.executable, "-m", "xauusd_agents", "setupbot"], cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--strategy", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
