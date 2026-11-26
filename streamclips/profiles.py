"""Streamer profiles for the Status and Streamers pages: the Twitch avatar and name (scout_users,
refreshed weekly), the follower count (meta "followers", refreshed every 6 hours) and what the
monitor's observations say about the last week (last online, hours live, streams, viewers).

refresh() runs from the scout timer (every 10 minutes) and does little on most runs; view() is
cached in the web process for a few minutes, since the observation queries cost about 0.3 s.
"""

from __future__ import annotations

import logging
import time

from . import db

log = logging.getLogger("clips.profiles")

USERS_MAX_AGE_S = 7 * 86400
FOLLOWERS_MAX_AGE_S = 6 * 3600
FOLLOWERS_PER_RUN = 20
CACHE_S = 300
WEEK_S = 7 * 86400
_cache: dict = {}


def watched(conn) -> list[str]:
    return [r[0] for r in conn.execute("SELECT login FROM channels WHERE enabled=1 ORDER BY cfg_order")]


def refresh(conn, helix, now: float | None = None) -> dict:
    """Fetch missing or week-old avatars and 6 hour old follower counts of the watched streamers.
    Twitch errors are logged and left for the next run."""
    from .scout import _save_users

    now = now or time.time()
    logins = watched(conn)
    out = {"users": 0, "followers": 0}
    fresh = {r[0] for r in conn.execute("SELECT login FROM scout_users WHERE fetched_at>?", (now - USERS_MAX_AGE_S,))}
    need = [l for l in logins if l not in fresh]
    if need:
        try:
            users = helix.users(need)
            _save_users(conn, users, now)
            out["users"] = len(users)
        except Exception as exc:  # noqa: BLE001  (Twitch down or token missing)
            log.warning("profile users failed: %s", exc)
            out["error"] = f"{type(exc).__name__}"
    counts = db.meta_get(conn, "followers", {}) or {}
    ids = {r["login"]: r["broadcaster_id"] for r in conn.execute(
        "SELECT login, broadcaster_id FROM channels WHERE enabled=1 AND broadcaster_id IS NOT NULL")}
    stale = sorted((l for l in logins if l in ids and now - (counts.get(l) or {}).get("t", 0) > FOLLOWERS_MAX_AGE_S),
                   key=lambda l: (counts.get(l) or {}).get("t", 0))[:FOLLOWERS_PER_RUN]
    for login in stale:
        try:
            total = helix._get("channels/followers", [("broadcaster_id", ids[login]), ("first", "1")]).get("total")
        except Exception as exc:  # noqa: BLE001
            log.warning("followers for %s failed: %s", login, exc)
            out["error"] = f"{type(exc).__name__}"
            break
        if isinstance(total, int):
            counts[login] = {"n": total, "t": now}
            out["followers"] += 1
    if out["followers"]:
        # streamers taken off the list drop out of the counts
        db.meta_set(conn, "followers", {l: v for l, v in counts.items() if l in set(logins)})
    return out


def _week(conn, logins: list[str], now: float) -> dict[str, dict]:
    since = now - WEEK_S
    out = {l: {"hours_7d": 0.0, "streams_7d": 0, "avg_viewers_7d": 0, "peak_viewers_7d": 0, "last_live": None} for l in logins}
    for login in logins:
        last = conn.execute("SELECT MAX(t) FROM observations WHERE login=? AND live=1", (login,)).fetchone()[0]
        out[login]["last_live"] = last
        rows = conn.execute(
            "SELECT stream_id, MIN(t), MAX(t), AVG(viewers), MAX(viewers) FROM observations "
            "WHERE login=? AND t>=? AND live=1 AND stream_id IS NOT NULL GROUP BY stream_id", (login, since)).fetchall()
        if not rows:
            continue
        secs = sum(max(0.0, r[2] - r[1]) for r in rows)
        out[login].update({
            "hours_7d": round(secs / 3600, 1), "streams_7d": len(rows),
            # weighted by how long each stream ran, so a 5 minute test stream does not pull it down
            "avg_viewers_7d": round(sum((r[3] or 0) * max(1.0, r[2] - r[1]) for r in rows)
                                    / sum(max(1.0, r[2] - r[1]) for r in rows)),
            "peak_viewers_7d": max(int(r[4] or 0) for r in rows)})
    return out


def avatars(conn, logins) -> dict[str, str]:
    """{login: avatar url} from the stored Twitch profiles; logins without one are left out."""
    logins = sorted(set(logins))
    if not logins:
        return {}
    rows = conn.execute(f"SELECT login, image FROM scout_users WHERE login IN ({','.join('?' * len(logins))})", logins)
    return {r[0]: r[1] for r in rows if r[1]}


def view(conn, logins: list[str] | None = None, now: float | None = None) -> dict[str, dict]:
    """{login: {avatar, name, partner, followers, followers_t, last_live, live_since, hours_7d,
    streams_7d, avg_viewers_7d, peak_viewers_7d}} for the watched streamers."""
    now = now or time.time()
    logins = logins if logins is not None else watched(conn)
    key = tuple(logins)
    hit = _cache.get(key)
    if hit and now - hit[0] < CACHE_S:
        week = hit[1]
    else:
        week = _week(conn, logins, now)
        _cache.clear()
        _cache[key] = (now, week)
    users = {r["login"]: r for r in conn.execute("SELECT * FROM scout_users")}
    counts = db.meta_get(conn, "followers", {}) or {}
    live = {r["login"]: r for r in conn.execute("SELECT login, live, started_at FROM channels")}
    out = {}
    for login in logins:
        u, f, ch = users.get(login), counts.get(login) or {}, live.get(login)
        w = dict(week.get(login) or {})
        if ch is not None and ch["live"]:
            w["last_live"] = now  # live now beats a cached observation
        out[login] = {"avatar": (u["image"] if u else "") or "", "twitch_name": (u["name"] if u else "") or "",
                      "partner": (u["type"] if u else "") or "", "followers": f.get("n"), "followers_t": f.get("t"),
                      "live_since": ch["started_at"] if ch is not None and ch["live"] else None, **w}
    return out
