"""Email when a bot opens a trade (every "signal" event, paper or demo order). Optional, off unless configured.

Settings: the portal's Email panel (notify_settings.json in the repo root, not in git; the password is encrypted with
Windows DPAPI for this Windows user) or, if NOTIFY_SMTP_HOST/USER/PASSWORD are all set, these environment variables:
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


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS = "notify_settings.json"
EMAIL_RE = r"^[^@\s,]+@[^@\s,]+\.[^@\s,]+$"


def _read(root):
    import json
    try:
        with open(os.path.join(root, SETTINGS), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write(root, raw):
    import json
    tmp = os.path.join(root, SETTINGS + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f)
    os.replace(tmp, os.path.join(root, SETTINGS))


def file_config(root=ROOT, need_enabled=True) -> dict | None:
    import base64
    from .coach import _dpapi
    raw = _read(root)
    if (need_enabled and not raw.get("enabled")) or not (raw.get("host") and raw.get("user") and raw.get("pw_dpapi")):
        return None
    try:
        pw = _dpapi(base64.b64decode(raw["pw_dpapi"]), False).decode()
    except (OSError, ValueError, AttributeError):
        log.warning("Email password could not be decrypted (saved by another Windows user?): save it again in the portal")
        return None
    return {"host": raw["host"], "port": int(raw.get("port") or 587), "user": raw["user"], "password": pw,
            "to": raw.get("to") or [raw["user"]], "paper": bool(raw.get("paper", True))}


def send_test(root=ROOT) -> str:
    cfg = env_config() or file_config(root, need_enabled=False)
    if not cfg:
        return "Not set up: fill in the server, sender and password first."
    err = _send(cfg, "[test] trading bot email works", "If you can read this, trade-open emails will arrive.")
    return f"Failed: {err}" if err else f"Test email sent to {', '.join(cfg['to'])}."


def public_settings(root=ROOT) -> dict:
    """What the portal may show: never the password."""
    raw = _read(root)
    return {"enabled": bool(raw.get("enabled")), "host": raw.get("host", ""), "port": int(raw.get("port") or 587),
            "user": raw.get("user", ""), "to": ", ".join(raw.get("to") or []), "paper": bool(raw.get("paper", True)),
            "pw_saved": bool(raw.get("pw_dpapi")), "env_override": env_config() is not None}


def save_settings(root=ROOT, *, enabled=None, host=None, port=None, user=None, to=None, paper=None, password=None) -> dict:
    """Portal form. password=None keeps the saved one, "" removes it."""
    import base64, re
    from .coach import _dpapi
    raw = _read(root)
    if host is not None:
        if host and not re.match(r"^[A-Za-z0-9.\-]{3,100}$", host):
            raise ValueError("SMTP server: e.g. smtp.gmail.com")
        raw["host"] = host
    if port is not None:
        port = int(port)
        if port not in (25, 465, 587, 2525):
            raise ValueError("port must be 587 (usual), 465, 25 or 2525")
        raw["port"] = port
    if user is not None:
        if user and not re.match(EMAIL_RE, user):
            raise ValueError("sender must be an email address")
        raw["user"] = user
    if to is not None:
        lst = [a.strip() for a in to.split(",") if a.strip()]
        if len(lst) > 5 or any(not re.match(EMAIL_RE, a) for a in lst):
            raise ValueError("send to: up to 5 email addresses, separated by commas")
        raw["to"] = lst
    if paper is not None:
        raw["paper"] = bool(paper)
    if enabled is not None:
        raw["enabled"] = bool(enabled)
    if password is not None:
        if len(password) > 200:
            raise ValueError("password too long")
        if password:
            raw["pw_dpapi"] = base64.b64encode(_dpapi(password.encode(), True)).decode()
        else:
            raw.pop("pw_dpapi", None)
    _write(root, raw)
    return public_settings(root)


def config(env=None, root=ROOT) -> dict | None:
    """Environment variables win when complete; otherwise the portal's saved settings."""
    if env is not None:
        return env_config(env)
    return env_config() or file_config(root)


def env_config(env=None) -> dict | None:
    env = os.environ if env is None else env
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
