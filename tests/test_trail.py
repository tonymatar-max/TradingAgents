import unittest
from types import SimpleNamespace as NS
from xauusd_agents import trail

INFO = NS(trade_tick_value=1.0, trade_tick_size=0.01, digits=2, trade_stops_level=0, point=0.01)   # gold: $100 per 1.0 per lot


class Trail(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(trail.parse("100,50,20"), [(0, 100), (100, 50), (200, 20)])
        self.assertEqual(trail.parse(""), [])
        self.assertEqual(trail.parse("20,50@200,100@400"), [(0, 20), (200, 50), (400, 100)])
        for bad in ("100,-5", "20,50@200,100@100", "20,50@0", "20@5,50"):
            with self.assertRaises(ValueError):
                trail.parse(bad)

    def test_steps_at_0_1_lots(self):     # 0.1 lots gold: $10 per 1.00 of price
        t = trail.parse("100,50,20")
        self.assertAlmostEqual(trail.level(True, 2000, 2005, 0.1, 100, t), 1995)      # up $50: trail $100 = 10.0
        self.assertAlmostEqual(trail.level(True, 2000, 2012, 0.1, 100, t), 2007)      # up $120: trail $50 = 5.0
        self.assertAlmostEqual(trail.level(False, 2000, 1975, 0.1, 100, t), 1977)     # sell up $250: trail $20 = 2.0

    def test_paper_only_tightens(self):
        tr = trail.Trailer("100,50,20")
        p = {"dir": "BUY", "entry": 2000.0, "lots": 0.1, "sl": 1990.0}
        self.assertTrue(tr.paper(p, INFO, NS(bid=2012.0, ask=2012.3)))
        self.assertEqual(p["sl"], 2007.0)
        self.assertFalse(tr.paper(p, INFO, NS(bid=2008.0, ask=2008.3)))   # price fell back: stop stays, peak kept
        self.assertEqual((p["sl"], p["peak"]), (2007.0, 2012.0))

    def test_live_sends_sltp(self):
        sent = []
        mt5 = NS(POSITION_TYPE_BUY=0, TRADE_ACTION_SLTP=6, TRADE_RETCODE_DONE=10009,
                 symbol_info=lambda s: INFO, symbol_info_tick=lambda s: NS(bid=2025.0, ask=2025.3),
                 positions_get=lambda symbol: [NS(ticket=7, magic=5, type=0, price_open=2000.0, volume=0.1, sl=1990.0, tp=0.0)],
                 order_send=lambda r: sent.append(r) or NS(retcode=10009))
        trail.Trailer("100,50,20").live(mt5, "XAUUSD", 5)
        self.assertEqual(sent[0]["sl"], 2023.0)        # up $250: trail $20
        trail.Trailer("").live(mt5, "XAUUSD", 5)
        self.assertEqual(len(sent), 1)


if __name__ == "__main__":
    unittest.main()
