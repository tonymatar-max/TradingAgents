"""Email when a bot opens a trade (every "signal" event, paper or demo order). Optional, off unless configured.

Settings come from user environment variables (set them yourself; the password never goes in git or a file):
  NOTIFY_SMTP_HOST   e.g. smtp.gmail.com          NOTIFY_SMTP_PORT  587 (STARTTLS) or 465 (SSL)
  NOTIFY_SMTP_USER   the sending mailbox           NOTIFY_SMTP_PASSWORD  an app password for that mailbox
  NOTIFY_TO          where to send (comma-separated; default = NOTIFY_SMTP_USER)
  NOTIFY_PAPER       1 = also email paper (dry-run) trades (default 1)
Sending runs in a background thread and fails open: a mail problem is logged, never stops or delays the bot."""
from __future__ import annotations

import logging
import os
import smtplib
import ssl
import threading
from email.message import EmailMessage

log = logging.getLogger(__name__)


def config(env=os.environ) -> dict | None:
    host, user, pw = env.get("NOTIFY_SMTP_HOST"), env.get("NOTIFY_SMTP_USER"), env.get("NOTIFY_SMTP_PASSWORD")
    if not (host and user and pw):
        return None
    return {"host": host, "port": int(env.get("NOTIFY_SMTP_PORT") or 587), "user": user, "password": pw,
            "to": [a.strip() for a in (env.get("NOTIFY_TO") or user).split(",") if a.strip()],
            "paper": (env.get("NOTIFY_PAPER") or "1") != "0"}


def compose(bot: str, ev: dict) -> tuple[str, str]:
    mode = "DEMO ORDER" if ev.get("mode") == "live" else "PAPER"
    d = ev.get("dir", "?")
    subject = f"[{bot}] {mode}: {d} {ev.get('lots', '')} @ {ev.get('entry', '')}".replace("  ", " ")
    keys = ("strategy", "dir", "lots", "entry", "sl", "tp", "risk_usd", "risk_pct", "order", "ticket", "opened_bar", "ts")
    body = "\n".join(f"{k}: {ev[k]}" for k in keys if ev.get(k) is not None)
    return subject, f"{bot} opened a trade ({mode}).\n\n{body}\n"


def _send(cfg: dict, subject: str, body: str) -> str | None:
    """Returns None when sent, else the error text."""
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = cfg["user"], ", ".join(cfg["to"]), subject
    msg.set_content(body)
    try:
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], 465, context=ssl.create_default_context(), timeout=20) as s:
                s.login(cfg["user"], cfg["password"]); s.send_message(msg)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=20) as s:
                s.starttls(context=ssl.create_default_context()); s.login(cfg["user"], cfg["password"]); s.send_message(msg)
        log.info("Trade email sent: %s", subject)
        return None
    except Exception as e:      # fail open
        log.warning("Trade email failed (%s): %s", type(e).__name__, e)
        return f"{type(e).__name__}: {e}"


def on_event(bot: str, ev: dict, cfg: dict | None = None, sender=None) -> bool:
    """Called for every event; emails trade opens. Returns True if an email was queued."""
    if ev.get("type") != "signal":
        return False
    cfg = cfg if cfg is not None else config()
    if not cfg or (ev.get("mode") != "live" and not cfg["paper"]):
        return False
    subject, body = compose(bot, ev)
    if sender:
        sender(cfg, subject, body)
    else:
        threading.Thread(target=_send, args=(cfg, subject, body), daemon=True).start()
    return True
