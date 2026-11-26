"""Posting while away: the day's picks go out on Instagram and Facebook by themselves.

The owner sets it on the Settings page (stored in meta "autopost", so it is not part of the
config hash and a change never restarts a service):
  mode          "off" | "away" (only while the owner is away) | "always"
  per_day       clips planned per day while it is on (the auto-pick tops the day up to this)
  times         when each of those clips goes out, local, one time per clip; settings saved
                before there were times use the first per_day of posts.slots
  pick_at       local time of that day's auto-pick while it is on, before the first time
  away_after_h  the owner counts as away after this long without a posting decision
  platforms     which of instagram and facebook post by themselves

While it is on (mode "always", or "away" and the owner is away):
  - the daily auto-pick runs at pick_at instead of posts.autopick_at and tops the day up to
    per_day instead of posts.min_per_day, skipping clips that should not go out unseen
    (posts.postable_unseen)
  - new plans (the auto-pick, and approvals with mode "always") take the next free one of
    its times instead of posts.slots, so each clip goes out at its own time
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
DEFAULTS = {"mode": "off", "per_day": 3, "pick_at": "10:00", "away_after_h": 24, "platforms": list(PLATFORMS),
            "times": []}
MAX_PER_DAY = 8
NOT_OWNER = ("model", "auto", "meta")
_HM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def settings(conn) -> dict:
    stored = db.meta_get(conn, KEY) or {}
    out = dict(DEFAULTS)
    if isinstance(stored, dict):
        out.update({k: v for k, v in stored.items() if k in DEFAULTS})
    return out


def times(s: dict, slots: list[str]) -> list[str]:
    """When the day's clips go out while it is on: its own times, or for settings saved before
    there were times, the first per_day of the usual posting slots."""
    own = sorted({str(t) for t in s.get("times") or [] if _HM.match(str(t))})
    return own or sorted(slots)[:max(1, int(s["per_day"]))]


def _minutes(hm: str) -> int:
    return int(hm[:2]) * 60 + int(hm[3:])


def validate(body: dict, slots: list[str], gap_min: int = 0) -> tuple[dict | None, str]:
    """Settings from the Settings page form, or None and what is wrong. `slots` are the usual
    posting times (posts.slots), the default when the form sends no times; `gap_min` is the
    least time between automatic posts (<platform>.min_gap_min)."""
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
    if not 1 <= s["per_day"] <= MAX_PER_DAY:
        return None, f"clips per day is 1 to {MAX_PER_DAY}"
    if not 2 <= s["away_after_h"] <= 168:
        return None, "away after is 2 to 168 hours"
    pick_at = str(body.get("pick_at", DEFAULTS["pick_at"]))
    if not _HM.match(pick_at):
        return None, "pick time is HH:MM"
    s["pick_at"] = pick_at
    raw = body.get("times")
    if raw is None:
        raw = times(s, slots)
    if not isinstance(raw, list) or any(not _HM.match(str(t)) for t in raw):
        return None, "posting times are HH:MM"
    hms = sorted(str(t) for t in raw)
    if len(set(hms)) != len(hms):
        return None, "each clip needs its own posting time"
    if len(hms) != s["per_day"]:
        return None, f"choose a posting time for each of the {s['per_day']} clips"
    for a, b in zip(hms, hms[1:]):
        if _minutes(b) - _minutes(a) < gap_min:
            return None, f"posting times are at least {gap_min} minutes apart ({a} and {b} are closer)"
    if pick_at >= hms[0]:
        return None, f"the pick time comes before the first posting time ({hms[0]})"
    s["times"] = hms
    plats = body.get("platforms")
    if not isinstance(plats, list) or any(p not in PLATFORMS for p in plats) or (mode != "off" and not plats):
        return None, "choose Instagram, Facebook or both"
    s["platforms"] = [p for p in PLATFORMS if p in plats] or list(PLATFORMS)
    return s, "saved"


def save(conn, body: dict, slots: list[str], by: str, gap_min: int = 0) -> tuple[bool, str]:
    s, msg = validate(body, slots, gap_min)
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


def plan_slots(conn, slots: list[str], by: str, now: float | None = None) -> list[str]:
    """The times a new plan can take: its own while it is on, else the usual posting slots.
    A decision by the owner means they are here, so with mode "away" it plans as usual."""
    st = state(conn, now)
    on = st["mode"] == "always" or (st["on"] and by in NOT_OWNER)
    return times(st, slots) if on else list(slots)


def auto_mode(st: dict, cfg, key: str) -> str:
    """<platform>.auto_publish as it applies now: "all" for a chosen platform while it is on."""
    if st["on"] and key in st["platforms"]:
        return "all"
    return cfg[key].get("auto_publish", "off")


def modes(conn, cfg, now: float | None = None) -> dict[str, str]:
    st = state(conn, now)
    return {k: auto_mode(st, cfg, k) for k in PLATFORMS}
