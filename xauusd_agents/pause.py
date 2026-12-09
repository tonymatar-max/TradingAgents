"""Pause NEW trades of a bot (the Instruments panel, e.g. around a Fed decision). Open trades keep their exits and trail.

The panel writes <logdir>/pause.json: {"until": "2026-12-09T19:30:00+00:00"} or {"until": null} (until you resume).
Bots read it on every candle, so no restart is needed; a timed pause ends by itself.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

FILE = "pause.json"


def _now():
    return datetime.now(timezone.utc)


def status(logdir: str, now: datetime | None = None) -> dict | None:
    """None if not paused; else {"until": iso or None}. Unreadable file = not paused (never block a bot by accident)."""
    try:
        with open(os.path.join(logdir, FILE), encoding="utf-8-sig") as f:
            j = json.load(f)
        until = j.get("until")
        if until and datetime.fromisoformat(until) <= (now or _now()):
            return None
        return {"until": until or None}
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def reason(logdir: str, now: datetime | None = None) -> str | None:
    s = status(logdir, now)
    if s is None:
        return None
    return "paused from the portal" + (f" until {s['until'][11:16]} UTC" if s["until"] else " until resumed")


def set_pause(logdir: str, minutes: float | None = None, now: datetime | None = None) -> None:
    """minutes None = until resumed; minutes <= 0 = resume now."""
    path = os.path.join(logdir, FILE)
    if minutes is not None and minutes <= 0:
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        return
    os.makedirs(logdir, exist_ok=True)
    until = None if minutes is None else ((now or _now()) + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"until": until}, f)
    os.replace(tmp, path)
