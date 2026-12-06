"""VWAP + 9 EMA stop-and-reverse bot (gold M3 / M5). Paper by default; with dry_run=False it trades the DEMO account
(it refuses any other account), one position per magic number, stop at the broker, reversal = close + open.

Rule (closed candles only):
  BUY  when the 9 EMA is above the day's VWAP and the candle closes above the EMA,
  SELL when the 9 EMA is below the day's VWAP and the candle closes below the EMA.
  Hold until the opposite signal, then reverse. Safety stop 1.5 x ATR(14) from the entry.
VWAP restarts each broker day and is weighted by tick volume, as in the backtest. Lots come from risk % of the paper
balance; commission is charged per lot. Results go to events.jsonl / status.json / paper_state.json for the portal.
"""
from __future__ import annotations

import json
import logging
import os
import time

import numpy as np
import pandas as pd

from .mt5_bot import lot_size

log = logging.getLogger("vwapbot")


def lines(df: pd.DataFrame):
    """9 EMA of the close and the daily VWAP (typical price weighted by tick volume, reset each broker day)."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    v = df["tick_volume"].clip(lower=1)
    day = df.index.normalize()
    vwap = (tp * v).groupby(day).cumsum() / v.groupby(day).cumsum()
    ema = df["close"].ewm(span=9, adjust=False).mean()
    return ema, vwap


def signals(df: pd.DataFrame) -> pd.Series:
    """+1 buy / -1 sell / 0 none on every closed candle."""
    ema, vwap = lines(df)
    buy = (ema > vwap) & (df["close"] > ema)
    sell = (ema < vwap) & (df["close"] < ema)
    return pd.Series(np.where(buy, 1, np.where(sell, -1, 0)), index=df.index)


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


class VwapPaperBot:
    def __init__(self, mt5, symbol="XAUUSD", timeframe="M3", risk_pct=0.005, stop_atr=1.5, logdir="logs_vwap",
                 commission_per_lot=11.0, bars=1500, clock=time.time, dry_run=True, magic=26101, deviation=30):
        self.mt5, self.symbol, self.timeframe = mt5, symbol, timeframe
        self.tf = getattr(mt5, f"TIMEFRAME_{timeframe}")
        self.risk_pct, self.stop_atr, self.commission = risk_pct, stop_atr, commission_per_lot
        self.bars, self.clock, self.dir = bars, clock, logdir
        self.last_bar = None
        self.dry_run, self.magic, self.deviation = dry_run, magic, deviation
        from .events import EventLog
        self.events = EventLog(logdir)
        self.state_path = os.path.join(logdir, "paper_state.json")
        self.state = {"open": None, "balance": None, "start_balance": None}

    # ---- setup / state ----------------------------------------------------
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
        log.info(("PAPER ONLY (no orders)" if self.dry_run else f"DEMO ORDERS, magic {self.magic}") + ": %s %s, VWAP + 9 EMA, risk %.1f%%, stop %.1f ATR, paper balance %.2f",
                 self.symbol, self.timeframe, 100 * self.risk_pct, self.stop_atr, self.state["balance"])

    def _save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f)
        os.replace(tmp, self.state_path)

    def fetch(self) -> pd.DataFrame:
        r = self.mt5.copy_rates_from_pos(self.symbol, self.tf, 0, self.bars)
        if r is None or len(r) < 100:
            raise RuntimeError("Not enough candles from MT5")
        df = pd.DataFrame(r)
        df.index = pd.to_datetime(df["time"], unit="s")
        return df[["open", "high", "low", "close", "tick_volume"]].iloc[:-1]     # drop the forming candle

    # ---- paper positions ---------------------------------------------------
    def _usd_per_price(self, info):
        return info.trade_tick_value / info.trade_tick_size

    def _open(self, d, price, atr_val, bar, info):
        stop_dist = self.stop_atr * atr_val
        lots = lot_size(self.state["balance"], self.risk_pct, stop_dist, info)
        if lots <= 0:
            return "signal skipped: risk budget below broker minimum lot"
        pos = {"dir": "BUY" if d == 1 else "SELL", "lots": lots, "entry": round(price, info.digits),
               "sl": round(price - d * stop_dist, info.digits), "tp": None, "opened_bar": str(bar),
               "risk_usd": round(lots * stop_dist * self._usd_per_price(info), 2), "risk_pct": round(100 * self.risk_pct, 2)}
        self.state["open"] = pos
        self._save()
        self.events.append(type="signal", mode="dry", strategy="vwap_ema", **pos)
        log.info("PAPER %s %s %s @ %s stop %s [risk $%.0f]", pos["dir"], lots, self.symbol, pos["entry"], pos["sl"], pos["risk_usd"])
        return f"PAPER {pos['dir']} {lots} @ {pos['entry']}"

    def _close(self, price, reason, info, bar=None):
        p = self.state["open"]
        d = 1 if p["dir"] == "BUY" else -1
        pnl = d * (price - p["entry"]) * p["lots"] * self._usd_per_price(info) - self.commission * p["lots"]
        self.state["balance"] = round(self.state["balance"] + pnl, 2)
        self.state["open"] = None
        self._save()
        c = {**p, "exit": round(price, info.digits), "reason": reason, "pnl": round(pnl, 2), "closed_bar": str(bar or self.last_bar),
             "balance": self.state["balance"]}
        self.events.append(type="paper_close", strategy="vwap_ema", **c)
        log.info("PAPER closed %s %s %.2f -> %.2f (%s) pnl $%.2f, paper balance %.2f", p["dir"], p["lots"], p["entry"],
                 price, reason, pnl, self.state["balance"])

    # ---- demo orders ---------------------------------------------------------
    def live_position(self):
        return next((p for p in self.mt5.positions_get(symbol=self.symbol) or [] if p.magic == self.magic), None)

    def _send(self, req):
        m, info = self.mt5, self.mt5.symbol_info(self.symbol)
        fill = info.filling_mode
        req.update(symbol=self.symbol, magic=self.magic, deviation=self.deviation, type_time=m.ORDER_TIME_GTC,
                   type_filling=m.ORDER_FILLING_FOK if fill & 1 else m.ORDER_FILLING_IOC if fill & 2 else m.ORDER_FILLING_RETURN,
                   comment="VWAP+9EMA", action=m.TRADE_ACTION_DEAL)
        res = m.order_send(req)
        ok = res is not None and res.retcode == m.TRADE_RETCODE_DONE
        if not ok:
            log.error("Order failed: %s", res)
        return ok, res

    def _live_decide(self, sig, df, bar, info, tick) -> str:
        m = self.mt5
        want = "BUY" if sig == 1 else "SELL"
        pos = self.live_position()
        if pos is not None:
            held = "BUY" if pos.type == m.POSITION_TYPE_BUY else "SELL"
            if held == want:
                return f"{want} signal: already holding {held}"
            ok, res = self._send({"position": pos.ticket, "volume": pos.volume,
                                  "type": m.ORDER_TYPE_SELL if held == "BUY" else m.ORDER_TYPE_BUY,
                                  "price": tick.bid if held == "BUY" else tick.ask})
            self.events.append(type="close", mode="live", strategy="vwap_ema", ticket=pos.ticket, dir=held, lots=pos.volume,
                               entry=pos.price_open, exit=tick.bid if held == "BUY" else tick.ask, reason="REVERSE",
                               pnl=round(pos.profit, 2), ok=ok)
            if not ok:
                return f"REVERSE FAILED: could not close ticket {pos.ticket} ({res})"
            log.info("Closed %s ticket %s on reverse signal (profit about $%.2f)", held, pos.ticket, pos.profit)
        stop_dist = self.stop_atr * float(atr(df).iloc[-1])
        stop_dist = max(stop_dist, info.trade_stops_level * info.point)
        lots = lot_size(m.account_info().equity, self.risk_pct, stop_dist, info)
        if lots <= 0:
            return "signal skipped: risk budget below broker minimum lot"
        price = tick.ask if sig == 1 else tick.bid
        sl = round(price - sig * stop_dist, info.digits)
        ok, res = self._send({"volume": lots, "type": m.ORDER_TYPE_BUY if sig == 1 else m.ORDER_TYPE_SELL, "price": price, "sl": sl})
        sigev = {"dir": want, "lots": lots, "entry": price, "sl": sl, "tp": None, "opened_bar": str(bar),
                 "risk_usd": round(lots * stop_dist * self._usd_per_price(info), 2), "risk_pct": round(100 * self.risk_pct, 2)}
        if not ok:
            return f"ORDER FAILED {res}"
        self.events.append(type="signal", mode="live", strategy="vwap_ema", **sigev)
        log.info("Order placed: %s %s %s @ %s SL %s [risk $%.0f]", want, lots, self.symbol, price, sl, sigev["risk_usd"])
        return f"PLACED {want} {lots} @ {price} SL {sl}"

    def check_stop(self, tick, info, df=None):
        """Every poll with the live price; also the candles since the entry, in case the bot was not polling."""
        p = self.state["open"]
        if not p:
            return False
        buy = p["dir"] == "BUY"
        hit = (tick.bid <= p["sl"]) if buy else (tick.ask >= p["sl"])
        if not hit and df is not None:
            after = df[df.index > pd.Timestamp(p["opened_bar"])]
            hit = bool((after["low"] <= p["sl"]).any() if buy else (after["high"] >= p["sl"]).any())
        if hit:
            self._close(p["sl"], "SL", info)
        return hit

    # ---- loop ---------------------------------------------------------------
    def step(self) -> str:
        m = self.mt5
        info, tick = m.symbol_info(self.symbol), m.symbol_info_tick(self.symbol)
        if self.dry_run:
            self.check_stop(tick, info)
        df = self.fetch()
        bar = df.index[-1]
        if bar == self.last_bar:
            self._status(getattr(self, "_last_status", "waiting for new candle"))   # heartbeat for the portal
            return "waiting for new candle"
        self.last_bar = bar
        status = self._decide(df, bar, info, tick)
        self.events.append(type="candle", bar=str(bar), status=status, strategy="vwap_ema")
        self._last_status = status
        self._status(status, df)
        return status

    def _decide(self, df, bar, info, tick) -> str:
        bar_s = (df.index[-1] - df.index[-2]).total_seconds()
        # A live tick is our UTC clock plus the broker's offset (a whole number of half-hours); a frozen weekend tick is not.
        off = tick.time - self.clock()
        snapped = round(off / 1800) * 1800
        if abs(off - snapped) > 120 or abs(snapped) > 14 * 3600:
            return "no live price (market closed?) - skipped"
        if self.clock() + snapped - bar.timestamp() > 3 * bar_s:
            return "stale candle (market closed?) - skipped"
        sig = int(signals(df).iloc[-1])
        if not self.dry_run:
            return self._live_decide(sig, df, bar, info, tick) if sig else "no signal"
        self.check_stop(tick, info, df)
        p = self.state["open"]
        if not sig:
            return "no signal" + (f", holding {p['dir']}" if p else "")
        want = "BUY" if sig == 1 else "SELL"
        if p and p["dir"] == want:
            return f"{want} signal: already holding {want}"
        price = tick.ask if sig == 1 else tick.bid
        if p:
            self._close(tick.bid if p["dir"] == "BUY" else tick.ask, "REVERSE", info, bar)
        return self._open(sig, price, float(atr(df).iloc[-1]), bar, info)

    def _status(self, last_status, df=None):
        try:
            acc = self.mt5.account_info()
            self.events.write_status(
                mode="PAPER (VWAP + 9 EMA, no orders)" if self.dry_run else "LIVE ORDERS (demo) VWAP + 9 EMA", symbol=self.symbol, last_bar=str(self.last_bar), last_status=last_status,
                settings={"magic": self.magic, "timeframe": self.timeframe, "strategy": "VWAP + 9 EMA stop-and-reverse", "risk": self.risk_pct,
                          "stop_atr": self.stop_atr, "commission_per_lot": self.commission},
                balance=self.state["balance"] if self.dry_run else getattr(acc, "balance", None),
                equity=self.state["balance"] if self.dry_run else getattr(acc, "equity", None), magic=self.magic,
                paper_open=self.state["open"], paper_start_balance=self.state["start_balance"])
            if df is not None:
                tmp = os.path.join(self.dir, "live_candles.csv.tmp")
                df[["open", "high", "low", "close", "tick_volume"]].iloc[-500:].rename_axis("time").to_csv(tmp)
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
