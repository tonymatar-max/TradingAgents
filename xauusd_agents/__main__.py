"""CLI:  python -m xauusd_agents demo | backtest --csv F | signal --csv F"""
from __future__ import annotations

import argparse


import pandas as pd

from .backtest import Config, run_backtest
from .committee import Committee
from .data import load_csv, synthetic_xauusd


def main():
    p = argparse.ArgumentParser(prog="xauusd_agents")
    p.add_argument("cmd", choices=["demo", "backtest", "signal", "mt5", "export", "optimize", "news", "tfscan", "confluence", "servertime", "newsbrief", "portal", "agentstats", "parity", "reportcheck", "aireport", "lossreport", "walkforward", "coach", "vwapbot", "setupbot", "notifytest"])
    p.add_argument("--csv", help="OHLC csv (time,open,high,low,close)")
    p.add_argument("--threshold", type=float, default=0.8, help="fraction of agents that must agree")
    p.add_argument("--risk", type=float, default=0.01)
    p.add_argument("--symbol", default="XAUUSD", help="broker gold symbol, e.g. XAUUSD / GOLD / XAUUSD.m")
    p.add_argument("--timeframe", default="H1", choices=["M1", "M3", "M5", "M15", "M30", "H1", "H4", "D1"])
    p.add_argument("--live-orders", action="store_true", help="mt5: really send orders (DEMO account only). Default is dry-run")
    p.add_argument("--from", dest="start", help="start date YYYY-MM-DD (backtest/export)")
    p.add_argument("--to", dest="end", help="end date YYYY-MM-DD (backtest/export)")
    p.add_argument("--out", default="xauusd.csv", help="export: output csv")
    p.add_argument("--spread", type=float, default=0.30, help="backtest: spread in USD per oz")
    p.add_argument("--report", action="store_true", help="backtest: monthly, long/short and buy&hold breakdown")
    p.add_argument("--split", help="optimize: first date of the TEST period, e.g. 2026-07-01")
    p.add_argument("--sl-atr", type=float, default=1.5, help="stop distance in ATR multiples")
    p.add_argument("--tp-atr", type=float, default=3.0, help="target distance in ATR multiples")
    p.add_argument("--agents", type=int, choices=[10, 12], default=10, help="10 = validated set; 12 adds Inside Bar + Initial Balance")
    p.add_argument("--ib-bars", type=int, default=2, help="Initial Balance length in bars (H1: 2 = first 2 hours)")
    p.add_argument("--ib-start-hour", type=int, default=0, help="session open hour in your broker's server clock")
    p.add_argument("--news", action="store_true", help="mt5: block new trades around high-impact USD news")
    p.add_argument("--news-before", type=int, default=30, help="minutes before an event")
    p.add_argument("--news-after", type=int, default=30, help="minutes after an event")
    p.add_argument("--ai-review", choices=["off", "shadow", "veto"], default="off",
                   help="mt5: AI second opinion before an entry. shadow = log only (start here), veto = a VETO blocks the trade. Fails open. Key from env AI_REVIEW_API_KEY")
    p.add_argument("--ai-url", default="http://127.0.0.1:3001/v1", help="OpenAI-compatible base URL for --ai-review")
    p.add_argument("--ai-model", default="auto", help="model id for --ai-review")
    p.add_argument("--lock-profit", type=float, default=0.0, help="mt5: once a position is up this many USD, move its stop to lock that profit (target unchanged; 0 = off)")
    p.add_argument("--stop-atr", type=float, default=1.5, help="vwapbot: safety stop in ATR(14) multiples")
    p.add_argument("--exit", default="cross", choices=["cross", "signal"], help="vwapbot: close when the EMA crosses the VWAP (cross) or on the opposite signal")
    p.add_argument("--strategy", choices=["opt64", "sr"], help="setupbot: opt64 (USTEC M15 long only) or sr (XAGUSD M30, H4 levels)")
    p.add_argument("--swing-k", type=int, default=0, help="vwapbot: also need a close beyond the last swing high/low (pivot with k candles each side); 0 = off")
    p.add_argument("--swing-within", type=int, default=3, help="vwapbot: the swing break must be within this many candles of the cross")
    p.add_argument("--commission", type=float, default=11.0, help="vwapbot: paper commission in USD per lot, round trip")
    p.add_argument("--root", default=".", help="coach: folder that holds bots.json and the bots' log folders")
    p.add_argument("--no-download", action="store_true", help="coach: do not refresh history from MT5, use saved CSVs")
    p.add_argument("--magic", type=int, default=26001, help="mt5: order tag; use a different one per bot when running several")
    p.add_argument("--tfs", default="M15,M30,H1,H4", help="tfscan: comma list of timeframes")
    p.add_argument("--htf-min", type=int, default=0, help="require >= N of 10 agents on the higher timeframe to agree (0 = off)")
    p.add_argument("--htf-tf", default="H4", choices=["H1", "H4", "D1"], help="higher timeframe (H1 suits an M30 main chart)")
    p.add_argument("--htf-csv", help="optional CSV of the higher timeframe (else it is built from the main CSV)")
    p.add_argument("--htf-mins", default="0,5,6,7,8,9", help="confluence: values of --htf-min to compare")
    p.add_argument("--balance", type=float, default=10_000.0, help="backtest: starting balance in USD")
    p.add_argument("--lots", type=float, default=None, help="backtest: fixed lot size per trade (1 lot = 100 oz); default = risk-based sizing")
    p.add_argument("--leverage", type=float, default=0.0, help="backtest: account leverage, e.g. 100 for 1:100 (0 = ignore margin)")
    p.add_argument("--stopout", type=float, default=0.5, help="backtest: broker stop-out level as fraction of margin (0.5 = 50%%)")
    p.add_argument("--max-risk", type=float, default=None, help="with --lots: skip trades whose stop would risk more than this fraction of equity, e.g. 0.10 (mt5 default 0.10; backtest default off; 0 = no cap)")
    p.add_argument("--list-trades", action="store_true", help="backtest: print every trade (to compare with the bot log)")
    p.add_argument("--server-utc-offset", type=float, default=None, help="mt5: broker server clock minus UTC in hours (e.g. 2 or 3). Auto-detected when the market is open")
    p.add_argument("--log-file", help="mt5: also write the log to this file (rotates daily, keeps 60 days)")
    p.add_argument("--logdir", default="logs", help="mt5/portal: folder for events.jsonl, status.json, logs")
    p.add_argument("--port", type=int, default=8765, help="portal port")
    p.add_argument("--host", default="127.0.0.1", help="portal host (use 0.0.0.0 to open it to your network, with --token)")
    p.add_argument("--token", default=None, help="portal: require ?token=... (recommended with --host 0.0.0.0)")
    p.add_argument("--thresholds", default="0.7,0.8,0.9", help="optimize: thresholds to try, e.g. 0.8,0.9,1.0 (1.0 = all 10 agents)")
    p.add_argument("--sls", default="1.0,1.5,2.0", help="optimize: stop sizes in ATR to try")
    p.add_argument("--tps", default="2.0,3.0,4.0", help="optimize: target sizes in ATR to try")
    p.add_argument("--live", action="store_true", help="agentstats: analyse the live/dry-run paper trades in --logdir instead of a backtest")
    p.add_argument("--train-months", type=int, default=12, help="walkforward: months of past data used to learn each month's agent weights")
    p.add_argument("--horizon", type=int, default=10, help="walkforward: bars ahead used to score whether an agent's vote was right")
    p.add_argument("--events", help="parity: the EA's events.jsonl (Common\\Files\\xauusd_ea)")
    p.add_argument("--agent-scale", type=float, default=1.0, help="multiply every agent period (2.0 on M30 keeps the same time spans as H1)")
    p.add_argument("--require", default="", help="agent numbers (1-10) that MUST agree in addition to the vote count, e.g. 6 = Stochastic Bias, 3,6 = RSI and Stochastic")
    p.add_argument("--tester-report", dest="report_file", help="reportcheck: MT5 Strategy Tester report (.html)")
    a = p.parse_args()

    from .agents import default_agents, extended_agents
    agents = extended_agents(a.ib_bars, a.ib_start_hour) if a.agents == 12 else default_agents(a.agent_scale)
    req = tuple(int(x) for x in a.require.split(",") if x.strip())
    make_com = lambda: Committee(agents, threshold=a.threshold, require=req)

    def load_htf(df_):
        from .htf import RULES, resample_ohlc
        return load_csv(a.htf_csv) if a.htf_csv else resample_ohlc(df_, RULES[a.htf_tf])

    if a.cmd == "confluence":
        from .htf import confluence_table
        if not (a.csv and a.start and a.split):
            raise SystemExit("confluence needs --csv (H1 file), --from and --split")
        ltf = load_csv(a.csv)
        res = confluence_table(ltf, load_htf(ltf), a.start, a.split, [int(x) for x in a.htf_mins.split(",")],
                               a.threshold, a.sl_atr, a.tp_atr, a.spread, a.risk, agents)
        print(f"{a.htf_tf} confluence on the main timeframe: thr={a.threshold} sl={a.sl_atr} tp={a.tp_atr} spread={a.spread}")
        print(f"train = {a.start} -> {a.split}, test = {a.split} -> end. htf_min = agents needed on {a.htf_tf}\n")
        print(res.to_string(index=False))
        return

    if a.cmd == "tfscan":
        from .tfscan import scan_mt5
        if not (a.start and a.split):
            raise SystemExit("tfscan needs --from and --split")
        res = scan_mt5(a.symbol, a.tfs.split(","), a.start, a.end, a.split, thr=a.threshold, sl=a.sl_atr,
                       tp=a.tp_atr, spread=a.spread, risk=a.risk, agents=agents)
        print(f"\nSame settings on every timeframe: thr={a.threshold} sl={a.sl_atr} tp={a.tp_atr} spread={a.spread}")
        print(f"train = {a.start} -> {a.split}, test = {a.split} -> end (test never used to choose settings)\n")
        print(res.to_string(index=False))
        return

    if a.cmd == "servertime":
        import time as _t
        import MetaTrader5 as mt5
        if not mt5.initialize():
            raise SystemExit(f"MT5 initialize failed: {mt5.last_error()}")
        mt5.symbol_select(a.symbol, True)
        off = mt5.symbol_info_tick(a.symbol).time - _t.time()
        snapped = round(off / 1800) * 1800
        mt5.shutdown()
        if abs(off - snapped) < 30 and abs(snapped) <= 14 * 3600:
            print(f"Broker server clock = UTC{snapped / 3600:+g} (use --server-utc-offset {snapped / 3600:g} if you want to fix it)")
        else:
            print("Cannot tell: the last tick is old, so the market looks closed. Run this again while gold is trading.")
        return

    if a.cmd == "reportcheck":
        from .tester_report import compare, parse_report
        from .htf import filter_signals, htf_direction
        if not (a.report_file and a.csv):
            raise SystemExit("reportcheck needs --tester-report (tester .html) and --csv (the SAME symbol/timeframe candles, covering the test period)")
        rep_ = parse_report(a.report_file)
        mt, inp, ea_t = rep_["meta"], rep_["inputs"], rep_["trades"]
        votes, htf_min = int(inp.get("InpVotes", 9)), int(inp.get("InpHtfMin", 0)) if inp.get("InpUseHtf", "true") == "true" else 0
        sl, tp = float(inp.get("InpSlAtr", 2.0)), float(inp.get("InpTpAtr", 2.0))
        fixed = float(inp["InpLots"]) if inp.get("InpLotMode", "0") == "0" else None
        df_all = load_csv(a.csv)
        start, end = mt.get("start", str(df_all.index[0])), mt.get("end", str(df_all.index[-1]))
        df = df_all[: pd.Timestamp(end) + pd.Timedelta(days=1)]
        com = Committee(default_agents(), threshold=votes / 10, require=req)
        sig = com.signals(df)
        if htf_min:
            sig = filter_signals(sig, htf_direction(df, load_htf(df), htf_min))
        cfg = Config(balance=mt.get("deposit", 10000.0), sl_atr=sl, tp_atr=tp, spread=a.spread, fixed_lots=fixed,
                     risk_pct=float(inp.get("InpRiskPct", 1.0)) / 100, leverage=mt.get("leverage", 0.0))
        ptr, _, _ = run_backtest(df, com, cfg, start=start, signals=sig)
        res = compare(rep_, ptr, df.index)
        print(f"Report: {mt.get('expert')} {mt.get('symbol')} {mt.get('period')}  quality {mt.get('quality')}")
        print(f"EA inputs used for Python: votes {votes}, H4 filter {htf_min or 'off'}, stop {sl} / target {tp}, "
              f"{'fixed ' + str(fixed) + ' lots' if fixed else 'risk-based'}, balance {cfg.balance}, spread {a.spread}\n")
        print(f"{'':10s}{'trades':>8s}{'win%':>8s}{'PF':>7s}{'net $':>12s}")
        for k, lab in (("ea", "EA (tester)"), ("python", "Python")):
            v = res[k]; print(f"{lab:10s}{v['trades']:>8}{v['win%']:>8}{v['pf']:>7}{v['net']:>12}")
        print(f"\nSame entry candle and direction in both: {res['matched']}  (EA-only {len(res['ea_only'])}, Python-only {len(res['py_only'])})")
        print(f"Same exit reason on matched trades: {res['same_exit_reason_%']}%   median entry-price difference: {res['entry_price_diff_median']}")
        for lab, key in (("EA-only", "ea_only"), ("Python-only", "py_only")):
            if res[key]:
                print(f"{lab} (first 8): " + ", ".join(f"{t:%m-%d %H:%M} {'BUY' if d > 0 else 'SELL'}" for t, d in res[key][:8]))
        return

    if a.cmd == "parity":
        from .parity import compare, read_ea_candles
        if not (a.csv and a.events):
            raise SystemExit("parity needs --csv (candles of the SAME symbol/timeframe/broker) and --events")
        res = compare(load_csv(a.csv), read_ea_candles(a.events))
        print(f"EA logged {res['ea_candles']} candles; {res['compared']} found in the CSV")
        if not res["compared"]:
            raise SystemExit("No overlap: export the CSV AFTER the EA ran, from the same broker and timeframe.")
        for k, v in res["agents"].items():
            print(f"  {k:22s} agree {v['agree_%']:6.2f}%   mismatches {v['mismatches']}")
        print(f"  committee vote counts identical on {res['same_vote_counts_%']}% of candles")
        for t, name, ea_v, py_v in res["examples"][:10]:
            print(f"  e.g. {t} {name}: EA {ea_v:+d} vs Python {py_v:+d}")
        return

    if a.cmd == "coach":
        from os.path import abspath
        from .coach import run as coach_run
        res = coach_run(abspath(a.root), a.ai_url, a.ai_model, download=not a.no_download)
        print(res["note"] or f"LLM {res['model']}: {len(res['items'])} suggestion(s)")
        for it in res["items"]:
            print(f"  {it['bot']:8s} {it['now']} -> {it['change']}  {'PASSED' if it['passed'] else 'failed'}: {it['verdict']}")
            print(f"           why: {it['reason']}")
        print("Review and apply in the agents portal (Suggestions). Nothing was changed.")
        return

    if a.cmd in ("lossreport", "walkforward"):
        from .learning import live_context, loss_report, trade_context, walk_forward
        pd.set_option("display.width", 220)
        pd.set_option("display.max_rows", 500)
        if a.cmd == "lossreport" and a.live:
            ctx = live_context(a.logdir)
            if ctx.empty:
                raise SystemExit("No closed paper trades with recorded votes yet.")
            res = loss_report(ctx)
            print(f"Live/dry-run: {len(ctx)} closed paper trades, {res.attrs['losses']} losses (needs 30+ to mean anything)\n")
            print(res.drop(columns=["n_early", "avgR_early", "n_late", "avgR_late", "pattern"]).to_string(index=False))
            return
        if not (a.csv and a.start and (a.split or a.cmd == "walkforward")):
            raise SystemExit(f"{a.cmd} needs --csv and --from" + (" and --split (or --live)" if a.cmd == "lossreport" else ""))
        df = load_csv(a.csv)
        if a.end:
            df = df[: pd.Timestamp(a.end) + pd.Timedelta(days=1)]
        dirn = None
        if a.htf_min:
            from .htf import htf_direction
            dirn = htf_direction(df, load_htf(df), a.htf_min)
        cfg = Config(risk_pct=a.risk, spread=a.spread, sl_atr=a.sl_atr, tp_atr=a.tp_atr, balance=a.balance, fixed_lots=a.lots)
        if a.cmd == "lossreport":
            from .htf import filter_signals
            com = make_com()
            table = com.vote_table(df)
            sig = com.signals(df, table)
            if dirn is not None:
                sig = filter_signals(sig, dirn)
            trades, _, _ = run_backtest(df, com, cfg, start=a.start, signals=sig)
            ctx = trade_context(df, trades, table, cfg.contract_oz)
            if ctx.empty:
                raise SystemExit("No trades.")
            res = loss_report(ctx, a.split)
            o = res.attrs["overall"]
            print(f"{o['n']} trades, {res.attrs['losses']} losses, win {o['win%']}%, avg {o['avg_R']}R. "
                  f"early = {a.start} -> {a.split}, late = {a.split} -> end\n")
            print(res.to_string(index=False))
            print(f"\npattern: a group is flagged only if its avg R is 0.1R+ worse (or better) than average in BOTH halves with "
                  f"{20}+ trades in each.\n'noise' is the normal answer. A flagged group is a candidate rule to test, not a rule.")
            return
        monthly, summ, weights = walk_forward(df, agents, a.threshold, cfg, a.start, a.train_months, a.horizon, dirn)
        print(f"Walk-forward: weights re-learned monthly from the previous {a.train_months} months (scored {a.horizon} bars ahead), "
              f"traded on the next month only.\n")
        print(monthly.to_string(index=False))
        print("\nSummary (R = profit in multiples of the money risked):")
        for name in ("plain", "learned"):
            for part, st in summ[name].items():
                print(f"  {name:8s} {part:12s} {st}")
        print(f"  months learned better: {summ['months_learned_better']}, plain better: {summ['months_plain_better']}")
        print("\nLast learned weights (10 = equal share; 0 = no say):")
        print(weights.tail(3).to_string())
        print("\nAdopt 'learned' only if it beats 'plain' in BOTH halves. Even then it is a new version to dry-run first.")
        return

    if a.cmd == "agentstats":
        from .agent_stats import backtest_report, live_report
        pd.set_option("display.width", 200)
        if a.live:
            res = live_report(a.logdir)
            if res.empty:
                raise SystemExit("No closed paper trades with recorded votes yet.")
            print(f"Live/dry-run attribution on {res.attrs['trades']} closed paper trades (needs 30+ to mean anything)\n")
            print(res.to_string(index=False))
            return
        if not (a.csv and a.start and a.split):
            raise SystemExit("agentstats needs --csv, --from and --split (or --live)")
        df = load_csv(a.csv)
        if a.end:
            df = df[: pd.Timestamp(a.end) + pd.Timedelta(days=1)]
        dirn = None
        if a.htf_min:
            from .htf import htf_direction
            dirn = htf_direction(df, load_htf(df), a.htf_min)
        req_votes = make_com().required
        res = backtest_report(df, agents, req_votes, a.start, a.split,
                              Config(risk_pct=a.risk, spread=a.spread, sl_atr=a.sl_atr, tp_atr=a.tp_atr, balance=a.balance,
                                     fixed_lots=a.lots), dirn, make_com().require_cols)
        cp = res.attrs["committee_pf"]
        print(f"Committee ({req_votes}/{len(agents)} agree{', H4 filter ' + str(a.htf_min) if a.htf_min else ''}"
              f"{', must include agent(s) ' + a.require if a.require else ''}): "
              f"{res.attrs['committee_trades']} trades, PF all={cp['all']} train={cp['train']} test={cp['test']}")
        print(f"train = {a.start} -> {a.split}, test = {a.split} -> end\n")
        print(res.to_string(index=False))
        bv = res.attrs.get("by_votes")
        if bv is not None and len(bv):
            print("\nCommittee trades by how many agents agreed (is a stronger consensus actually better?):")
            print(bv.to_string(index=False))
        print("\nsolo_*: the agent trading alone. agree/other: committee trades where it voted WITH the trade vs not.\n"
              "pf_without: profit factor of the committee trades that do NOT depend on this agent's vote. dPF = that minus the\n"
              "full committee's (positive = trades needing this agent were worse than the rest). A verdict needs the same sign\n"
              "in BOTH halves; 'unclear' is the normal answer. Trust nothing with fewer than ~30 trades in a bucket.")
        return

    if a.cmd == "portal":
        from .portal import serve
        import math
        from .entry_check import EntryChecker
        from .news import NewsFilter
        reviewer = None
        if a.ai_review != "off":
            from .ai_review import AiReviewer
            reviewer = AiReviewer(a.ai_url, a.ai_model, "shadow")
        # --csv is only needed for "check a past candle"; "Check now" reads the running bot's snapshot in --logdir
        checker = EntryChecker(a.csv, a.htf_csv, a.htf_tf, reviewer, votes=math.ceil(round(a.threshold * 10, 9)),
                               htf_min=a.htf_min, sl_atr=a.sl_atr, tp_atr=a.tp_atr, logdir=a.logdir,
                               news=NewsFilter(a.news_before, a.news_after))
        serve(a.logdir, a.host, a.port, a.token, checker=checker)
        return

    if a.cmd == "aireport":
        from .ai_report import report
        print(report(a.logdir))
        return
    if a.cmd == "newsbrief":
        from .news import NewsFilter, brief
        text = brief(NewsFilter(a.news_before, a.news_after))
        print(text)
        if a.out and a.out != "xauusd.csv":
            with open(a.out, "w", encoding="utf-8") as f:
                f.write(text + "\n")
        return

    if a.cmd == "news":
        from .news import NewsFilter
        nf = NewsFilter(a.news_before, a.news_after)
        ev = nf.upcoming(10)
        if nf.loaded_at is None:
            raise SystemExit(f"Could not load the calendar: {getattr(nf, 'last_error', '?')}")
        print(f"{len(nf.events)} high-impact USD events this week. Next ones (UTC):")
        for e in ev:
            print(f"  {e['time']:%a %Y-%m-%d %H:%M}  {e['title']}")
        print("Blocked right now:", nf.blocked())
        return

    if a.cmd == "export":
        from .mt5_export import export_csv
        export_csv(a.symbol, a.timeframe, a.start, a.end, a.out, scale=a.agent_scale)
        return

    if a.cmd == "notifytest":
        from . import notify
        cfg = notify.config()
        if not cfg:
            print("Email not configured: set NOTIFY_SMTP_HOST, NOTIFY_SMTP_USER, NOTIFY_SMTP_PASSWORD (and NOTIFY_TO).")
            return
        err = notify._send(cfg, "[test] trading bot email works", "If you can read this, trade-open emails will arrive.")
        print(f"FAILED via {cfg['host']}:{cfg['port']}: {err}" if err else f"Sent a test email to {', '.join(cfg['to'])}.")
        return
    if a.cmd == "setupbot":
        import logging
        import os
        import sys
        from logging.handlers import TimedRotatingFileHandler
        if not a.strategy:
            raise SystemExit("setupbot needs --strategy opt64 or --strategy sr")
        try:
            import MetaTrader5 as mt5
        except ImportError:
            raise SystemExit("Install with: pip install MetaTrader5   (Windows only, MT5 terminal must be open)")
        from .setup_bot import SetupBot
        handlers = [logging.StreamHandler(sys.stdout)]
        if a.log_file:
            os.makedirs(os.path.dirname(os.path.abspath(a.log_file)), exist_ok=True)
            handlers.append(TimedRotatingFileHandler(a.log_file, when="midnight", backupCount=60, encoding="utf-8"))
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
        SetupBot(mt5, a.strategy, a.symbol, a.timeframe, lots=a.lots, risk_pct=a.risk, magic=a.magic,
                 logdir=a.logdir or f"logs_setup_{a.strategy}", dry_run=not a.live_orders).run()
        return

    if a.cmd == "vwapbot":
        import logging
        import sys
        from logging.handlers import TimedRotatingFileHandler
        try:
            import MetaTrader5 as mt5
        except ImportError:
            raise SystemExit("Install with: pip install MetaTrader5   (Windows only, MT5 terminal must be open)")
        from .vwap_bot import VwapPaperBot
        handlers = [logging.StreamHandler(sys.stdout)]
        if a.log_file:
            import os
            os.makedirs(os.path.dirname(os.path.abspath(a.log_file)), exist_ok=True)
            handlers.append(TimedRotatingFileHandler(a.log_file, when="midnight", backupCount=60, encoding="utf-8"))
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
        VwapPaperBot(mt5, a.symbol, a.timeframe, risk_pct=a.risk, stop_atr=a.stop_atr, logdir=a.logdir,
                     commission_per_lot=a.commission, dry_run=not a.live_orders, magic=a.magic,
                     lots=a.lots, exit=a.exit, swing_k=a.swing_k, swing_within=a.swing_within).run()
        return

    if a.cmd == "mt5":
        import logging

        try:
            import MetaTrader5 as mt5
        except ImportError:
            raise SystemExit("Install with: pip install MetaTrader5   (Windows only, MT5 terminal must be open)")
        from .mt5_bot import Mt5Bot
        import sys
        from logging.handlers import TimedRotatingFileHandler
        handlers = [logging.StreamHandler(sys.stdout)]
        if a.log_file:
            import os
            os.makedirs(os.path.dirname(os.path.abspath(a.log_file)), exist_ok=True)
            handlers.append(TimedRotatingFileHandler(a.log_file, when="midnight", backupCount=60, encoding="utf-8"))
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", handlers=handlers)
        from .news import NewsFilter
        news = NewsFilter(a.news_before, a.news_after) if a.news else None
        reviewer = None
        if a.ai_review != "off":
            from .ai_review import AiReviewer
            reviewer = AiReviewer(a.ai_url, a.ai_model, a.ai_review)
        Mt5Bot(mt5, a.symbol, a.timeframe, make_com(), news=news, ai_review=reviewer, risk_pct=a.risk,
               sl_atr=a.sl_atr, tp_atr=a.tp_atr, magic=a.magic,
               htf_min=a.htf_min, htf_tf=a.htf_tf, server_utc_offset_hours=a.server_utc_offset, logdir=a.logdir,
               describe={"timeframe": a.timeframe, "threshold": a.threshold, "sl_atr": a.sl_atr, "tp_atr": a.tp_atr,
                         "htf_min": a.htf_min, "news": bool(a.news), "ai_review": a.ai_review, "lots": a.lots, "risk": a.risk, "magic": a.magic, "lock_usd": a.lock_profit},
               fixed_lots=a.lots, max_risk_pct=0.10 if a.max_risk is None else a.max_risk, dry_run=not a.live_orders, lock_usd=a.lock_profit).run()
        return

    df = synthetic_xauusd() if a.cmd == "demo" else load_csv(a.csv)
    if a.end:
        df = df[: pd.Timestamp(a.end) + pd.Timedelta(days=1)]
    if a.cmd == "demo":
        print("NOTE: demo uses SYNTHETIC data, not real gold prices.\n")
    com = make_com()

    if a.cmd == "optimize":
        from .optimize import sweep
        if not (a.start and a.split):
            raise SystemExit("optimize needs --from (train start) and --split (test start)")
        res = sweep(df, a.start, a.split, spread=a.spread, risk=a.risk, agents=agents,
                    htf=load_htf(df) if a.htf_min else None, htf_min=a.htf_min,
                    thresholds=tuple(float(x) for x in a.thresholds.split(",")),
                    sls=tuple(float(x) for x in a.sls.split(",")), tps=tuple(float(x) for x in a.tps.split(",")))
        if res.empty:
            raise SystemExit("No setting produced >= 20 trades in both periods.")
        print(f"Train: {a.start} -> {a.split} | Test: {a.split} -> {df.index[-1]} | sorted by WORST of the two profit factors")
        print("(default settings are thr=0.8 sl=1.5 tp=3.0)\n")
        print(res.head(12).to_string(index=False))
        print("\nOnly trust a setting that is good in BOTH periods AND close to its neighbours in the table.")
        return

    if a.cmd == "signal":
        d = com.decide(df)
        print(f"Decision: {d.action}  (BUY {d.buy} / SELL {d.sell} / NEUTRAL {d.neutral}; need {d.required})")
        for k, v in d.votes.items():
            print(f"  {k:24s} {'BUY' if v == 1 else 'SELL' if v == -1 else '-'}")
        return
    sigs = None
    if a.htf_min:
        from .htf import filter_signals, htf_direction
        sigs = filter_signals(com.signals(df), htf_direction(df, load_htf(df), a.htf_min))
    trades, _, stats = run_backtest(df, com, Config(balance=a.balance, risk_pct=a.risk, spread=a.spread, sl_atr=a.sl_atr, tp_atr=a.tp_atr, fixed_lots=a.lots, max_risk_pct=a.max_risk,
                                                  leverage=a.leverage, stopout_pct=a.stopout), start=a.start, signals=sigs)
    if a.start:
        print(f"Trading from {a.start} to {df.index[-1]} ({len(df)} candles loaded incl. warm-up)")
    print(f"Committee needs {com.required}/{len(com.agents)} agents to agree")
    for k, v in stats.items():
        print(f"  {k}: {v}")
    if a.list_trades and len(trades):
        print("\nTrades (broker-clock candle times; entry is the open of the candle after the signal):")
        for _, r in trades.iterrows():
            print(f"  {df.index[int(r.entry_i)]}  {'BUY ' if r['dir'] == 1 else 'SELL'}  entry {r.entry:.2f}  SL {r.sl:.2f}  "
                  f"TP {r.tp:.2f}  exit {r['exit']:.2f} {r.reason:7s} pnl {r.pnl:9.2f}")
    if a.report and len(trades):
        t = trades.copy()
        t["month"] = df.index[t.exit_i].to_period("M")
        m = t.groupby("month").pnl.agg(trades="count", net="sum", wins=lambda x: (x > 0).sum())
        print("\nMonthly (by exit date):\n" + m.round(2).to_string())
        t["year"] = df.index[t.exit_i].year
        def _pf(x):
            return round(x[x > 0].sum() / abs(x[x <= 0].sum()), 2) if (x <= 0).any() and x[x <= 0].sum() else float("inf")
        yr = t.groupby("year").pnl.agg(trades="count", net="sum", win_pct=lambda x: 100 * (x > 0).mean(), pf=_pf).round(2)
        dd = df[df.index >= pd.Timestamp(a.start)] if a.start else df
        yr["gold_%"] = (dd.groupby(dd.index.year).apply(lambda g: 100 * (g.close.iloc[-1] / g.open.iloc[0] - 1))).round(1)
        print("\nBy year (gold_% = what plain buy&hold gold did that year):\n" + yr.to_string())
        print("\nBy direction:")
        print(t.assign(side=t["dir"].map({1: "LONG", -1: "SHORT"})).groupby("side").pnl
              .agg(trades="count", net="sum", avg="mean").round(2).to_string())
        w = t.nsmallest(3, "pnl")
        print("\nThree worst trades (check these candles on your MT5 chart for bad data):")
        for _, r in w.iterrows():
            print(f"  {df.index[int(r.entry_i)]}  {'LONG' if r['dir'] == 1 else 'SHORT'}  lots {r.lots}  entry {r.entry:.2f}  "
                  f"stop distance {abs(r.entry - r.sl):.2f}  exit {r['exit']:.2f} ({r.reason})  pnl {r.pnl:.2f}")
        typ = (t.entry - t.sl).abs().median()
        print(f"  typical (median) stop distance: {typ:.2f}")
        d = df[df.index >= pd.Timestamp(a.start)] if a.start else df
        print(f"\nBuy&hold gold same period: {100 * (d.close.iloc[-1] / d.open.iloc[0] - 1):.1f}%  "
              f"({d.open.iloc[0]:.2f} -> {d.close.iloc[-1]:.2f})")


if __name__ == "__main__":
    main()
