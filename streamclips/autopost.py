"""Posting while away: the day's picks go out on Instagram and Facebook by themselves.

The owner sets it on the Queue page (stored in meta "autopost", so it is not part of the
config hash and a change never restarts a service):
  mode          "off" | "away" (only while the owner is away) | "always"
  per_day       clips planned per day while it is on (the auto-pick tops the day up to this)
  pick_at       local time of that day's auto-pick while it is on
  away_after_h  the owner counts as away after this long without a posting decision
  platforms     which of instagram and facebook post by themselves

While it is on (mode "always", or "away" and the owner is away):
  - the daily auto-pick runs at pick_at instead of posts.autopick_at and tops the day up to
    per_day instead of posts.min_per_day, skipping clips that should not go out unseen
    (posts.postable_unseen)
  - approved and auto-picked posts go out at their slot on the chosen platforms, as with
    <platform>.auto_publish = "all"
While it is off, [posts] and <platform>.auto_publish apply as before.

A posting decision is a post status change by the owner: approve, reject, back to drafts,
regenerate, Done, Publish now, saving a post's numbers. Changes by the caption model, the
auto-pick, automatic publishing and Meta's numbers do not count, nor does browsing the site.
"""

from __future__ import annotations

import re
import time

from . import db

KEY = "autopost"
MODES = ("off", "away", "always")
PLATFORMS = ("instagram", "facebook")  # = publish.PLATFORMS (publish imports this module)
DEFAULTS = {"mode": "off", "per_day": 3, "pick_at": "10:00", "away_after_h": 24, "platforms": list(PLATFORMS)}
NOT_OWNER = ("model", "auto", "meta")
_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def settings(conn) -> dict:
    stored = db.meta_get(conn, KEY) or {}
    out = dict(DEFAULTS)
    if isinstance(stored, dict):
        out.update({k: v for k, v in stored.items() if k in DEFAULTS})
    return out


def validate(body: dict, slots: int) -> tuple[dict | None, str]:
    """Settings from the Queue page form, or None and what is wrong."""
    s = dict(DEFAULTS)
    mode = str(body.get("mode", ""))
    if mode not in MODES:
        return None, "mode is off, away or always"
    s["mode"] = mode
    try:
        s["per_day"] = int(body.get("per_day", DEFAULTS["per_day"]))
        s["away_after_h"] = int(body.get("away_after_h", DEFAULTS["away_after_h"]))
    except (TypeError, ValueError):
        return None, "clips per day and away after are whole numbers"
    if not 1 <= s["per_day"] <= max(1, slots):
        return None, f"clips per day is 1 to {slots} (one per posting slot)"
    if not 2 <= s["away_after_h"] <= 168:
        return None, "away after is 2 to 168 hours"
    pick_at = str(body.get("pick_at", DEFAULTS["pick_at"]))
    if not _HM.match(pick_at):
        return None, "pick time is HH:MM"
    s["pick_at"] = pick_at
    plats = body.get("platforms")
    if not isinstance(plats, list) or any(p not in PLATFORMS for p in plats) or (mode != "off" and not plats):
        return None, "choose Instagram, Facebook or both"
    s["platforms"] = [p for p in PLATFORMS if p in plats] or list(PLATFORMS)
    return s, "saved"


def save(conn, body: dict, slots: int, by: str) -> tuple[bool, str]:
    s, msg = validate(body, slots)
    if s is None:
        return False, msg
    before = settings(conn)
    db.meta_set(conn, KEY, s)
    if s != before:
        db.event(conn, "autopost_settings", detail={"by": by, "before": before, "after": s})
    return True, msg


def last_decision(conn) -> float | None:
    row = conn.execute(f"SELECT MAX(status_at) FROM posts WHERE COALESCE(status_by,'') NOT IN "
                       f"({','.join('?' * len(NOT_OWNER))})", NOT_OWNER).fetchone()
    return float(row[0]) if row and row[0] else None


def state(conn, now: float | None = None) -> dict:
    """The settings plus whether the owner is away and whether automatic posting is on now."""
    now = now or time.time()
    s = settings(conn)
    last = last_decision(conn)
    away_at = (last or 0) + float(s["away_after_h"]) * 3600
    away = now >= away_at
    on = s["mode"] == "always" or (s["mode"] == "away" and away)
    return dict(s, away=away, on=on, last_decision=last, away_at=away_at if last else None)


def auto_mode(st: dict, cfg, key: str) -> str:
    """<platform>.auto_publish as it applies now: "all" for a chosen platform while it is on."""
    if st["on"] and key in st["platforms"]:
        return "all"
    return cfg[key].get("auto_publish", "off")


def modes(conn, cfg, now: float | None = None) -> dict[str, str]:
    st = state(conn, now)
    return {k: auto_mode(st, cfg, k) for k in PLATFORMS}
