import unittest
from types import SimpleNamespace as NS

import numpy as np

from xauusd_agents import Committee
from xauusd_agents.agents import Agent
from xauusd_agents.data import synthetic_xauusd
from xauusd_agents.mt5_bot import Mt5Bot, lot_size

INFO = NS(trade_tick_size=0.01, trade_tick_value=1.0, volume_step=0.01, volume_min=0.01, volume_max=50,
          trade_stops_level=0, point=0.01, digits=2, filling_mode=2)


class Always(Agent):
    def __init__(self, v, n):
        self.v, self.name = v, f"a{n}"

    def votes(self, df):
        import pandas as pd
        return pd.Series(self.v, index=df.index)


class FakeMT5:
    TIMEFRAME_H1 = 1; ACCOUNT_TRADE_MODE_DEMO = 0; TRADE_ACTION_DEAL = 1; ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1; ORDER_TIME_GTC = 0; ORDER_FILLING_FOK = 0; ORDER_FILLING_IOC = 1
    ORDER_FILLING_RETURN = 2; TRADE_RETCODE_DONE = 10009

    def __init__(self, mode=0, positions=()):
        self.mode, self.pos, self.sent = mode, list(positions), []
        df = synthetic_xauusd(400)
        self.rates = [(t.timestamp(), *r) for t, r in zip(df.index, df[["open", "high", "low", "close"]].values)]
        self.now = self.rates[-1][0] + 600  # server clock: 10 min into the forming candle

    def initialize(self): return True
    def shutdown(self): pass
    def last_error(self): return (0, "")
    def account_info(self): return NS(trade_mode=self.mode, login=1, balance=10000, equity=10000)
    def symbol_select(self, s, e): return True
    def symbol_info(self, s): return INFO
    def symbol_info_tick(self, s): return NS(ask=2000.2, bid=2000.0, time=self.now)
    def positions_get(self, symbol=None): return self.pos
    def history_deals_get(self, a, b): return []
    def copy_rates_from_pos(self, s, tf, pos, n):
        import numpy as np
        dt = np.dtype([("time", "f8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8")])
        return np.array(self.rates, dtype=dt)
    def order_send(self, req):
        self.sent.append(req); return NS(retcode=self.TRADE_RETCODE_DONE)


def bot(mt5, dry=True, buys=10):
    ags = [Always(1, i) for i in range(buys)] + [Always(0, 50 + i) for i in range(10 - buys)]
    return Mt5Bot(mt5, committee=Committee(ags, 0.8), dry_run=dry, clock=lambda: mt5.now)


class T(unittest.TestCase):
    def test_refuses_real_account(self):
        with self.assertRaises(RuntimeError):
            bot(FakeMT5(mode=2)).connect()

    def test_lot_size_rounds_down(self):
        # $100 risk, stop 10$ => 1000 ticks * $1 = $1000/lot => 0.10 lot
        self.assertAlmostEqual(lot_size(10_000, 0.01, 10.0, INFO), 0.10)
        self.assertEqual(lot_size(100, 0.01, 10.0, INFO), 0.0)  # below min lot -> skip

    def test_dry_run_sends_nothing(self):
        m = FakeMT5(); b = bot(m); b.connect()
        self.assertTrue(b.step().startswith("DRY-RUN BUY"))
        self.assertEqual(m.sent, [])
        self.assertEqual(b.step(), "waiting for new candle")

    def test_live_order_has_sl_tp(self):
        m = FakeMT5(); b = bot(m, dry=False); b.connect()
        self.assertTrue(b.step().startswith("PLACED"))
        r = m.sent[0]
        self.assertLess(r["sl"], r["price"]); self.assertGreater(r["tp"], r["price"])

    def test_no_second_position(self):
        m = FakeMT5(positions=[NS(magic=26001)]); b = bot(m, dry=False); b.connect()
        self.assertIn("already open", b.step()); self.assertEqual(m.sent, [])

    def test_stale_candle_skipped(self):
        m = FakeMT5()
        b = bot(m, dry=False); b.fixed_offset, b.server_offset = True, 0; b.connect()
        b.clock = lambda: m.now + 3 * 3600      # known offset 0; PC clock says the last closed candle is >3 bars old
        self.assertIn("stale candle", b.step()); self.assertEqual(m.sent, [])

    def test_weekend_frozen_tick_does_not_fool_the_guard(self):
        """Market closed: tick.time is frozen (Friday) while the PC clock is days later -> must NOT trade."""
        m = FakeMT5()
        b = bot(m, dry=False); b.connect()
        b.clock = lambda: m.now + 2 * 86400 + 47 * 60 + 13   # Sunday evening on the PC, tick still Friday
        out = b.step()
        self.assertIn("unknown broker clock", out); self.assertEqual(m.sent, [])

    def test_offset_learned_from_fresh_tick(self):
        m = FakeMT5()
        b = bot(m, dry=False); b.connect()
        b.clock = lambda: m.now - 3 * 3600 + 2     # server is UTC+3, tick 2s old
        self.assertTrue(b.step().startswith("PLACED")); self.assertEqual(b.server_offset, 3 * 3600)

    def test_fixed_offset_overrides(self):
        m = FakeMT5()
        b = bot(m, dry=False); b.fixed_offset, b.server_offset = True, 3 * 3600; b.connect()
        b.clock = lambda: m.now - 3 * 3600 + 120
        self.assertTrue(b.step().startswith("PLACED"))

    def test_no_consensus_no_trade(self):
        m = FakeMT5(); b = bot(m, dry=False, buys=7); b.connect()
        self.assertEqual(b.step(), "HOLD"); self.assertEqual(m.sent, [])


if __name__ == "__main__":
    unittest.main()


class TestFixedLotsBot(unittest.TestCase):
    def test_fixed_lot_placed_with_risk_in_log(self):
        m = FakeMT5(); b = bot(m, dry=False); b.fixed_lots = 0.1; b.connect()
        out = b.step()
        self.assertTrue(out.startswith("PLACED BUY 0.1 "), out)
        self.assertIn("risk $", out)
        self.assertEqual(m.sent[0]["volume"], 0.1)

    def test_risk_cap_skips_wide_stops(self):
        m = FakeMT5(); b = bot(m, dry=False); b.fixed_lots = 0.1; b.max_risk_pct = 0.00001; b.connect()
        self.assertIn("exceeds", b.step()); self.assertEqual(m.sent, [])

    def test_cap_off_with_zero(self):
        m = FakeMT5(); b = bot(m, dry=False); b.fixed_lots = 0.1; b.max_risk_pct = 0; b.connect()
        self.assertTrue(b.step().startswith("PLACED"))


class ProfitLock(unittest.TestCase):
    """--lock-profit 20: once a position is up $20, its stop moves to lock +$20; the target stays."""

    def setUp(self):
        FakeMT5.TRADE_ACTION_SLTP, FakeMT5.POSITION_TYPE_BUY = 6, 0

    def lock_bot(self, m):
        b = bot(m, dry=False, buys=0)            # no new signals: only the lock logic acts
        b.lock_usd = 20.0
        return b

    def test_live_buy_locks_once_up_20(self):
        # INFO: $1 per 0.01 per lot => 0.10 lot earns $10 per 1.00 of price. Entry 1997 -> bid 2000 = +$30.
        p = NS(magic=26001, type=0, price_open=1997.0, volume=0.10, sl=1990.0, tp=2010.0, ticket=7)
        m = FakeMT5(positions=[p]); b = self.lock_bot(m)
        b.lock_profit()
        self.assertEqual(m.sent, [{"action": 6, "position": 7, "symbol": "XAUUSD", "sl": 1999.0, "tp": 2010.0, "magic": 26001}])
        p.sl = 1999.0; m.sent.clear()
        b.lock_profit()
        self.assertEqual(m.sent, [])             # already locked: nothing sent again

    def test_not_yet_up_20_or_other_magic(self):
        m = FakeMT5(positions=[NS(magic=26001, type=0, price_open=1998.5, volume=0.10, sl=1990.0, tp=2010.0, ticket=1),
                               NS(magic=999, type=0, price_open=1990.0, volume=1.0, sl=0, tp=0, ticket=2)])
        self.lock_bot(m).lock_profit()
        self.assertEqual(m.sent, [])             # +$15 only; the other magic is not ours

    def test_sell_side(self):
        # sell at 2003.2, ask 2000.2 => +$30 at 0.10 lot; lock = 2003.2 - 2.0 = 2001.2
        m = FakeMT5(positions=[NS(magic=26001, type=1, price_open=2003.2, volume=0.10, sl=2010.0, tp=1990.0, ticket=3)])
        self.lock_bot(m).lock_profit()
        self.assertEqual(m.sent[0]["sl"], 2001.2)

    def test_off_by_default(self):
        m = FakeMT5(positions=[NS(magic=26001, type=0, price_open=1990.0, volume=1.0, sl=1980.0, tp=2010.0, ticket=1)])
        bot(m, dry=False, buys=0).lock_profit()
        self.assertEqual(m.sent, [])

    def test_paper_position_locks_and_closes_as_lock(self):
        import tempfile
        from xauusd_agents.events import PaperBook
        m = FakeMT5(); b = self.lock_bot(m)
        b.paper = PaperBook(tempfile.mkdtemp(), 10000)
        b.paper.open_position({"dir": "BUY", "lots": 0.10, "entry": 1997.0, "sl": 1990.0, "tp": 2010.0}, "2000-01-01 00:00:00")
        b.lock_profit()
        self.assertEqual((b.paper.open["sl"], b.paper.open["locked"]), (1999.0, True))
        import pandas as pd
        bar = pd.DataFrame({"open": [2000.0], "high": [2001.0], "low": [1998.0], "close": [1998.5]},
                           index=[pd.Timestamp("2000-01-01 01:00")])
        c = b.paper.update(bar, INFO)[0]
        self.assertEqual((c["reason"], c["pnl"]), ("LOCK", 20.0))

    def test_cli_flag_reaches_the_bot(self):
        import sys
        from unittest import mock
        from xauusd_agents import __main__ as cli
        seen = {}
        class Spy:
            def __init__(self, *a, **k): seen.update(k)
            def run(self): pass
        with mock.patch.dict(sys.modules, {"MetaTrader5": FakeMT5()}), mock.patch("xauusd_agents.mt5_bot.Mt5Bot", Spy), \
                mock.patch.object(sys, "argv", ["x", "mt5", "--lock-profit", "20", "--logdir", __import__("tempfile").mkdtemp()]):
            cli.main()
        self.assertEqual(seen["lock_usd"], 20.0)
