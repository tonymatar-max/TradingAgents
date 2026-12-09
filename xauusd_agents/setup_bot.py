"""SetupBot: trades the rule-based setups in strategies.py (opt64 on USTEC M15, sr on XAGUSD M30 + H4).
Paper by default; with dry_run=False it trades the DEMO account only (refuses any other), one position or pending order
per magic number, stop and target at the broker. Same execution model as strategies.backtest_setup:
  market setup -> order at the next candle's price; limit setup -> pending limit cancelled after `expire_bars` candles;
  time exit after `max_bars` candles; a new setup only when flat with no pending order.
"""
from __future__ import annotations

import json
import logging
import os
import time

import pandas as pd

from . import pause
from .trail import Trailer
from . import strategies as S
from .mt5_bot import lot_size

log = logging.getLogger("setupbot")

STRATEGIES = {
    "opt64": "Range Filter + RSI + Waddah Attar, long only, stop 3 / target 10.5 x ATR(175), exit after 50 candles",
    "sr": "H4 support/resistance test, M30 range break, limit on the retest, target next H4 level",
}


class SetupBot:
    def __init__(self, mt5, strategy, symbol, timeframe, lots=None, risk_pct=0.005, magic=26201, logdir="logs_setup",
                 dry_run=True, bars=2000, deviation=30, commission_per_lot=0.0, clock=time.time, trail=""):
        if strategy not in STRATEGIES:
            raise ValueError(f"strategy must be one of {sorted(STRATEGIES)}")
        self.mt5, self.strategy, self.symbol, self.timeframe = mt5, strategy, symbol, timeframe
        self.tf = getattr(mt5, f"TIMEFRAME_{timeframe}")
        self.fixed_lots, self.risk_pct, self.magic, self.dir = (lots or None), risk_pct, magic, logdir
        self.dry_run, self.bars, self.deviation, self.commission, self.clock = dry_run, bars, deviation, commission_per_lot, clock
        self.last_bar = None
        from .events import EventLog
        self.events = EventLog(logdir)
        self.trailer = Trailer(trail)
        self.state_path = os.path.join(logdir, "paper_state.json")
        self.state = {"open": None, "pending": None, "balance": None, "start_balance": None}

    # ---- setup / state ------------------------------------------------------------------------------------------------
    def connect(self):
        m = self.mt5
        if not m.initialize():
            raise RuntimeError(f"MT5 initialize failed: {m.last_error()}")
        acc = m.account_info()
        if acc is None or acc.trade_mode != m.ACCOUNT_TRADE_MODE_DEMO:
            m.shutdown()
            raise RuntimeError("Refusing to run: logged-in account is not a DEMO account.")
        if not m.symbol_select(self.symbol, True) or m.symbol_info(self.symbol) is None:
            raise RuntimeError(f"Symbol {self.symbol!r} not found")
        if os.path.exists(self.state_path):
            try:
                with open(self.state_path, encoding="utf-8") as f:
                    self.state.update(json.load(f))
            except (OSError, ValueError):
                log.warning("paper_state.json unreadable: starting a fresh paper account")
        if self.state["balance"] is None:
            self.state["balance"] = self.state["start_balance"] = float(acc.balance)
        self._save()
        log.info(("PAPER ONLY (no orders)" if self.dry_run else f"DEMO ORDERS, magic {self.magic}") + ": %s %s, %s: %s, %s",
                 self.symbol, self.timeframe, self.strategy, STRATEGIES[self.strategy], self._size_text())

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def _rates(self, tf, n):
        r = self.mt5.copy_rates_from_pos(self.symbol, tf, 0, n)
        if r is None or len(r) < 100:
            raise RuntimeError("Not enough candles from MT5")
        df = pd.DataFrame(r)
        df.index = pd.to_datetime(df["time"], unit="s")
        return df[["open", "high", "low", "close", "tick_volume"]].iloc[:-1]       # drop the forming candle

    def fetch(self):
        return self._rates(self.tf, self.bars)

    def setup(self, df):
        if self.strategy == "opt64":
            return S.opt64_setup(df)
        return S.sr_setup(df, self._rates(self.mt5.TIMEFRAME_H4, 400))

    def _size_text(self):
        return f"fixed {self.fixed_lots} lots" if self.fixed_lots else f"risk {100 * self.risk_pct:.1f}%"

    def _lots(self, balance, stop_dist, info):
        if not self.fixed_lots:
            return lot_size(balance, self.risk_pct, stop_dist, info)
        step = info.volume_step
        lots = min(round(round(self.fixed_lots / step) * step, 8), info.volume_max)
        return lots if lots >= info.volume_min else 0.0

    @staticmethod
    def _usd_per_price(info):
        return info.trade_tick_value / info.trade_tick_size

    @staticmethod
    def _bars_since(df, when):
        return int((df.index >= pd.Timestamp(when)).sum())

    # ---- paper --------------------------------------------------------------------------------------------------------
    def _paper_open(self, s, price, bar, info):
        lots = self._lots(self.state["balance"], abs(price - s.sl), info)
        if lots <= 0:
            return "setup skipped: lot size below broker minimum"
        d = s.dir
        pos = {"dir": "BUY" if d == 1 else "SELL", "lots": lots, "entry": round(price, info.digits),
               "sl": round(s.sl, info.digits), "tp": round(s.tp, info.digits), "opened_bar": str(bar), "max_bars": s.max_bars,
               "risk_usd": round(lots * abs(price - s.sl) * self._usd_per_price(info), 2)}
        self.state["open"], self.state["pending"] = pos, None
        self._save()
        self.events.append(type="signal", mode="dry", strategy=self.strategy, **pos)
        log.info("PAPER %s %s %s @ %s SL %s TP %s", pos["dir"], lots, self.symbol, pos["entry"], pos["sl"], pos["tp"])
        return f"PAPER {pos['dir']} {lots} @ {pos['entry']}"

    def _paper_close(self, price, reason, info, bar):
        p = self.state["open"]
        d = 1 if p["dir"] == "BUY" else -1
        pnl = d * (price - p["entry"]) * p["lots"] * self._usd_per_price(info) - self.commission * p["lots"]
        self.state["balance"] = round(self.state["balance"] + pnl, 2)
        self.state["open"] = None
        self._save()
        self.events.append(type="paper_close", strategy=self.strategy, **p, exit=round(price, info.digits), reason=reason,
                           pnl=round(pnl, 2), closed_bar=str(bar), balance=self.state["balance"])
        log.info("PAPER closed %s %.5g -> %.5g (%s) pnl $%.2f, paper balance %.2f", p["dir"], p["entry"], price, reason, pnl,
                 self.state["balance"])
        return f"closed {p['dir']} ({reason}) pnl ${pnl:.2f}"

    def _paper_manage(self, df, bar, info):
        """Limit fills and exits from the candles (the paper account has no live order book)."""
        notes = []
        q = self.state["pending"]
        if q and not self.state["open"]:
            after = df[df.index > pd.Timestamp(q["placed_bar"])].iloc[:q["expire_bars"]]
            touched = (after["low"] <= q["price"]) if q["dir"] == 1 else (after["high"] >= q["price"])
            if touched.any():
                notes.append(self._paper_open(S.Setup(q["dir"], q["price"], q["sl"], q["tp"]), q["price"], touched.idxmax(), info))
            elif len(after) >= q["expire_bars"]:
                self.state["pending"] = None
                self._save()
                notes.append("limit expired")
        p = self.state["open"]
        if p:
            buy = p["dir"] == "BUY"
            after = df[df.index > pd.Timestamp(p["opened_bar"])]
            for n, (t, row) in enumerate(after.iterrows(), 1):
                if (row.low <= p["sl"]) if buy else (row.high >= p["sl"]):
                    notes.append(self._paper_close(p["sl"], "SL", info, t)); break
                if (row.high >= p["tp"]) if buy else (row.low <= p["tp"]):
                    notes.append(self._paper_close(p["tp"], "TP", info, t)); break
                if p.get("max_bars") and n >= p["max_bars"]:
                    notes.append(self._paper_close(float(row.close), "TIME", info, t)); break
        return "; ".join(notes)

    # ---- demo orders ----------------------------------------------------------------------------------------------------
    def _filling(self, info):
        m, fill = self.mt5, info.filling_mode
        return m.ORDER_FILLING_FOK if fill & 1 else m.ORDER_FILLING_IOC if fill & 2 else m.ORDER_FILLING_RETURN

    def _send(self, req, info):
        m = self.mt5
        req.update(symbol=self.symbol, magic=self.magic, deviation=self.deviation, type_time=m.ORDER_TIME_GTC,
                   type_filling=self._filling(info), comment=f"setup {self.strategy}")
        req.setdefault("action", m.TRADE_ACTION_DEAL)
        res = m.order_send(req)
        ok = res is not None and res.retcode == m.TRADE_RETCODE_DONE
        if not ok:
            log.error("Order failed: %s", res)
        return ok, res

    def _live_manage(self, df, info, tick):
        m, notes = self.mt5, []
        pos = next((p for p in m.positions_get(symbol=self.symbol) or [] if p.magic == self.magic), None)
        if pos is not None and self.strategy == "opt64":
            held = self._bars_since(df, pd.to_datetime(pos.time, unit="s").floor(df.index[-1] - df.index[-2]))
            if held >= 50:
                buy = pos.type == m.POSITION_TYPE_BUY
                ok, _ = self._send({"position": pos.ticket, "volume": pos.volume, "type": m.ORDER_TYPE_SELL if buy else m.ORDER_TYPE_BUY,
                                    "price": tick.bid if buy else tick.ask}, info)
                self.events.append(type="close", mode="live", strategy=self.strategy, ticket=pos.ticket, reason="TIME",
                                   pnl=round(pos.profit, 2), ok=ok)
                notes.append(f"closed after 50 candles ({'ok' if ok else 'FAILED'})")
                pos = None if ok else pos
        order = next((o for o in m.orders_get(symbol=self.symbol) or [] if o.magic == self.magic), None)
        q = self.state.get("pending")
        if order is not None and q and int((df.index > pd.Timestamp(q["placed_bar"])).sum()) >= q["expire_bars"]:
            ok, _ = self._send({"action": m.TRADE_ACTION_REMOVE, "order": order.ticket}, info)
            notes.append(f"limit expired, cancelled ({'ok' if ok else 'FAILED'})")
            order = None if ok else order
        if order is None and q:
            self.state["pending"] = None
            self._save()
        return pos, order, "; ".join(notes)

    def _live_place(self, s, bar, info, tick):
        m = self.mt5
        price_now = tick.ask if s.dir == 1 else tick.bid
        limit = s.entry is not None and ((s.entry < price_now) if s.dir == 1 else (s.entry > price_now))
        price = s.entry if limit else price_now
        if (s.dir * (price - s.sl) <= 0) or (s.dir * (s.tp - price) <= 0):
            return "setup skipped: price already beyond the stop or target"
        min_d = info.trade_stops_level * info.point
        if abs(price - s.sl) < min_d or abs(s.tp - price) < min_d:
            return "setup skipped: stop/target closer than the broker minimum"
        lots = self._lots(m.account_info().equity, abs(price - s.sl), info)
        if lots <= 0:
            return "setup skipped: lot size below broker minimum"
        want = "BUY" if s.dir == 1 else "SELL"
        req = {"volume": lots, "price": round(price, info.digits), "sl": round(s.sl, info.digits), "tp": round(s.tp, info.digits)}
        if limit:
            req.update(action=m.TRADE_ACTION_PENDING, type=m.ORDER_TYPE_BUY_LIMIT if s.dir == 1 else m.ORDER_TYPE_SELL_LIMIT)
        else:
            req.update(type=m.ORDER_TYPE_BUY if s.dir == 1 else m.ORDER_TYPE_SELL)
        ok, res = self._send(req, info)
        if not ok:
            return f"ORDER FAILED {res}"
        if limit:
            self.state["pending"] = {"dir": s.dir, "price": req["price"], "sl": req["sl"], "tp": req["tp"], "placed_bar": str(bar),
                                     "expire_bars": s.expire_bars}
            self._save()
        ev = {"dir": want, "lots": lots, "entry": req["price"], "sl": req["sl"], "tp": req["tp"], "opened_bar": str(bar),
              "risk_usd": round(lots * abs(price - s.sl) * self._usd_per_price(info), 2)}
        self.events.append(type="signal", mode="live", strategy=self.strategy, order="limit" if limit else "market", **ev)
        log.info("%s placed: %s %s %s @ %s SL %s TP %s", "Limit" if limit else "Order", want, lots, self.symbol, req["price"], req["sl"], req["tp"])
        return f"PLACED {'LIMIT ' if limit else ''}{want} {lots} @ {req['price']} SL {req['sl']} TP {req['tp']}"

    # ---- loop -------------------------------------------------------------------------------------------------------------
    def _trail(self, info, tick):
        """Stepped trailing stop (--trail): every poll, paper or demo positions."""
        if not self.trailer:
            return
        try:
            if self.dry_run:
                p = self.state.get("open")
                if p and self.trailer.paper(p, info, tick):
                    self._save()
                    log.info("PAPER trailing stop moved to %s", p["sl"])
                    self.events.append(type="trail", mode="dry", dir=p["dir"], entry=p["entry"], sl=p["sl"], steps=self.trailer.text)
            else:
                self.trailer.live(self.mt5, self.symbol, self.magic, self.events)
        except Exception:  # noqa: BLE001 - never let this stop the bot
            log.exception("trailing stop check failed (will retry)")

    def step(self) -> str:
        m = self.mt5
        info, tick = m.symbol_info(self.symbol), m.symbol_info_tick(self.symbol)
        self._trail(info, tick)
        df = self.fetch()
        bar = df.index[-1]
        if bar == self.last_bar:
            self._status(getattr(self, "_last_status", "waiting for new candle"))
            return "waiting for new candle"
        self.last_bar = bar
        status = self._decide(df, bar, info, tick)
        self.events.append(type="candle", bar=str(bar), status=status, strategy=self.strategy)
        self._last_status = status
        self._status(status, df)
        return status

    def _decide(self, df, bar, info, tick) -> str:
        bar_s = (df.index[-1] - df.index[-2]).total_seconds()
        off = tick.time - self.clock()
        snapped = round(off / 1800) * 1800
        if abs(off - snapped) > 120 or abs(snapped) > 14 * 3600:
            return "no live price (market closed?) - skipped"
        if self.clock() + snapped - bar.timestamp() > 3 * bar_s:
            return "stale candle (market closed?) - skipped"
        if self.dry_run:
            note = self._paper_manage(df, bar, info)
            if self.state["open"]:
                return (note + "; " if note else "") + f"holding {self.state['open']['dir']}"
            if self.state["pending"]:
                return (note + "; " if note else "") + "limit order waiting"
            if why := pause.reason(self.dir):
                return (note + "; " if note else "") + f"new trades off: {why}"
            s = self.setup(df)
            if s is None:
                return (note + "; " if note else "") + "no setup"
            if s.entry is None:
                return (note + "; " if note else "") + self._paper_open(s, tick.ask if s.dir == 1 else tick.bid, bar, info)
            self.state["pending"] = {"dir": s.dir, "price": s.entry, "sl": s.sl, "tp": s.tp, "placed_bar": str(bar), "expire_bars": s.expire_bars}
            self._save()
            self.events.append(type="pending", mode="dry", strategy=self.strategy, **self.state["pending"])
            return (note + "; " if note else "") + f"PAPER LIMIT {'BUY' if s.dir == 1 else 'SELL'} @ {s.entry:.5g}"
        pos, order, note = self._live_manage(df, info, tick)
        pre = note + "; " if note else ""
        if pos is not None:
            return pre + f"holding {'BUY' if pos.type == self.mt5.POSITION_TYPE_BUY else 'SELL'}"
        if order is not None:
            return pre + "limit order waiting"
        if why := pause.reason(self.dir):
            return pre + f"new trades off: {why}"
        s = self.setup(df)
        return pre + ("no setup" if s is None else self._live_place(s, bar, info, tick))

    def _status(self, last_status, df=None):
        try:
            acc = self.mt5.account_info()
            self.events.write_status(
                mode=f"PAPER ({self.strategy}, no orders)" if self.dry_run else f"LIVE ORDERS (demo) {self.strategy}",
                symbol=self.symbol, last_bar=str(self.last_bar), last_status=last_status,
                settings={"magic": self.magic, "timeframe": self.timeframe, "strategy": STRATEGIES[self.strategy],
                          "setup": self.strategy, "lots": self.fixed_lots, "risk": self.risk_pct},
                balance=self.state["balance"] if self.dry_run else getattr(acc, "balance", None),
                equity=self.state["balance"] if self.dry_run else getattr(acc, "equity", None), magic=self.magic,
                paper_open=self.state["open"], paper_start_balance=self.state["start_balance"])
            if df is not None:
                tmp = os.path.join(self.dir, "live_candles.csv.tmp")
                df.iloc[-500:].rename_axis("time").to_csv(tmp)
                os.replace(tmp, os.path.join(self.dir, "live_candles.csv"))
        except Exception:  # noqa: BLE001 - the portal is optional
            log.debug("could not write status", exc_info=True)

    def run(self, poll_seconds=5):
        self.connect()
        try:
            while True:
                try:
                    s = self.step()
                    if s != "waiting for new candle":
                        log.info("%s %s: %s", self.symbol, self.last_bar, s)
                except Exception:  # noqa: BLE001
                    log.exception("cycle error (will retry)")
                time.sleep(poll_seconds)
        except KeyboardInterrupt:
            log.info("stopped")
        finally:
            self.mt5.shutdown()
