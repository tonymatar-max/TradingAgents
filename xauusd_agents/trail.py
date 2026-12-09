"""Stepped trailing stop in account dollars, for any bot (--trail 100,50,20).

"100,50,20" (or "20,50@200,100@400", steps that start at a chosen profit): the stop trails $100 behind the best price since the entry; once the trade has been up $100 the trail
tightens to $50; once it has been up $200, to $20. Dollars are the position's profit at its own lot size, so the
price distance shrinks as lots grow. The stop only ever moves in the trade's favour, never past the broker's minimum
distance, and the target (if any) is left alone.

Backtest (XAUUSD VWAP M5, 2026, 0.1 lots): largest drop $6.0k -> $1.5k but profit $29.6k -> $13.7k, because it closes
the few big trend trades early. M3 swing: profit fell about 80%. Treat it as a risk dial, not an edge.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def parse(text) -> list[tuple[float, float]]:
    """'100,50,20' -> [(0, 100), (100, 50), (200, 20)]: (profit reached in USD, trail distance in USD).
    With '@' each step names the profit that switches it on: '20,50@200,100@400' -> [(0, 20), (200, 50), (400, 100)]."""
    if not text:
        return []
    parts = [v for v in str(text).replace(" ", "").split(",") if v]
    if not parts or len(parts) > 5:
        raise ValueError("trail: 1-5 steps, e.g. 100,50,20 or 20,50@200,100@400")
    out = []
    for i, p in enumerate(parts):
        dist, _, thr = p.partition("@")
        dist = float(dist)
        thr = float(thr) if thr else (0.0 if "@" not in str(text) else None)
        if "@" not in str(text):
            thr = i * float(parts[0])
        elif i == 0:
            thr = 0.0 if thr is None else thr
        if dist <= 0 or thr is None or thr < 0 or (out and thr <= out[-1][0]):
            raise ValueError("trail: amounts above 0; with @ every step after the first needs a higher profit, e.g. 20,50@200,100@400")
        out.append((thr, dist))
    return out


def level(buy: bool, entry: float, best: float, lots: float, usd_per_price: float, tiers) -> float | None:
    """Stop price for a position whose best price since entry is `best`, or None if no step applies yet."""
    d = 1 if buy else -1
    usd = lots * usd_per_price
    if not tiers or usd <= 0:
        return None
    peak_usd = d * (best - entry) * usd
    dist = None
    for thr, tr in tiers:
        if peak_usd >= thr:
            dist = tr
    return None if dist is None else best - d * dist / usd


def better(buy: bool, new: float | None, old: float | None) -> bool:
    return new is not None and (not old or (new > old if buy else new < old))


class Trailer:
    def __init__(self, steps):
        self.text = str(steps or "")
        self.tiers = parse(steps)
        self.peaks: dict = {}          # live ticket -> best price seen (lost on restart: restarts from the current price)

    def __bool__(self):
        return bool(self.tiers)

    @staticmethod
    def _upp(info):
        return info.trade_tick_value / info.trade_tick_size

    def paper(self, p: dict, info, tick) -> bool:
        """Move a paper position's stop (dict with dir, entry, lots, sl). Keeps p['peak']. True if the stop moved."""
        if not self.tiers or not p:
            return False
        buy = p["dir"] in ("BUY", 1)
        now = tick.bid if buy else tick.ask
        best = p.get("peak", p["entry"])
        best = max(best, now) if buy else min(best, now)
        p["peak"] = best
        new = level(buy, p["entry"], best, p["lots"], self._upp(info), self.tiers)
        if new is None:
            return False
        new = round(new, info.digits)
        if not better(buy, new, p.get("sl")) or (now - new) * (1 if buy else -1) <= 0:
            return False
        p["sl"] = new
        return True

    def live(self, mt5, symbol, magic, events=None):
        """Move the stops of this bot's open MT5 positions (TRADE_ACTION_SLTP)."""
        if not self.tiers:
            return
        info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
        if info is None or tick is None:
            return
        mine = [p for p in mt5.positions_get(symbol=symbol) or [] if p.magic == magic]
        self.peaks = {k: v for k, v in self.peaks.items() if k in {p.ticket for p in mine}}
        for pos in mine:
            buy = pos.type == mt5.POSITION_TYPE_BUY
            now = tick.bid if buy else tick.ask
            best = self.peaks.get(pos.ticket, max(pos.price_open, now) if buy else min(pos.price_open, now))
            best = max(best, now) if buy else min(best, now)
            self.peaks[pos.ticket] = best
            new = level(buy, pos.price_open, best, pos.volume, self._upp(info), self.tiers)
            if new is None:
                continue
            new = round(new, info.digits)
            if not better(buy, new, pos.sl):
                continue
            if (now - new) * (1 if buy else -1) <= info.trade_stops_level * info.point:
                continue                     # too close for the broker: try again next poll
            res = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "position": pos.ticket, "symbol": symbol,
                                  "sl": new, "tp": pos.tp, "magic": magic})
            ok = res is not None and res.retcode == mt5.TRADE_RETCODE_DONE
            log.info("Trailing stop %s: ticket %s stop %s -> %s%s", "moved" if ok else "FAILED", pos.ticket, pos.sl, new,
                     "" if ok else f" {res}")
            if events is not None:
                events.append(type="trail", mode="live", ticket=pos.ticket, dir="BUY" if buy else "SELL",
                              entry=pos.price_open, sl=new, steps=self.text, ok=ok)
