"""Streamer suggestions from Twitch: who streams the scouted categories a lot, gets clipped a lot,
and is live when a recorder is free (the Find streamers page). It only suggests; adding a
streamer is still the owner's choice on that page.

clips-scout.timer runs `clips scout --if-due` every 10 minutes:
  - sample: the most watched live streams of the scouted categories (default: the default
    category, GTA VI) in the scouted languages, one row per stream in scout_samples, and in
    scout_runs how many recorders were busy at that moment
  - once a day after scout.daily_at: the past day's Twitch clips of the streamers seen most
    (and of the watched ones, to compare), for clip moments; on the very first run also the
    category's top clips of the past scout.sweep_days days, so there is something to show at once
  - old rows go after scout.keep_days

Scoring (table()) over a window of days, per streamer: hours seen live in the category, days,
typical viewers, clip moments (several clips of one moment count once, topclips.moments) and
moments per hour, the best clip, and the share of their live time with a recorder free. The
score mixes percentiles of those; while sampling is younger than a day it uses clip moments and
viewers only.
"""

from __future__ import annotations

import logging
import math
import statistics
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import db, topclips
from .analytics import _pct, human

log = logging.getLogger("clips.scout")

LIVE_FRESH_S = 900  # "live now" if seen in a sample this recent
USERS_MAX_AGE_S = 7 * 86400


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def categories(conn, cfg) -> list[str]:
    ids = [str(c) for c in cfg["scout"].get("categories") or [] if str(c).strip()]
    if ids:
        return ids
    d = (db.meta_get(conn, "category") or {}).get("id")
    return [str(d)] if d else []


def category_label(conn, cfg) -> str:
    ids = categories(conn, cfg)
    if len(ids) != 1:
        return "these categories"
    r = conn.execute("SELECT name, short FROM categories WHERE id=?", (ids[0],)).fetchone()
    return (r["short"] or r["name"]) if r else "the category"


def _local_day(cfg, t: float) -> str:
    return datetime.fromtimestamp(t, ZoneInfo(cfg["run"]["timezone"])).strftime("%Y-%m-%d")


# -- collecting ---------------------------------------------------------------------------------
def live_streams(helix, cats: list[str], langs: list[str], top_n: int) -> list[dict]:
    """Live streams of the categories, most viewers first (Helix Get Streams), up to top_n."""
    out, cursor = [], None
    while len(out) < top_n:
        p = [("game_id", c) for c in cats] + [("language", lang) for lang in langs] + [("first", "100")]
        if cursor:
            p.append(("after", cursor))
        body = helix._get("streams", p)
        out += body.get("data", [])
        cursor = body.get("pagination", {}).get("cursor")
        if not cursor or not body.get("data"):
            break
    return out[:top_n]


def sample(conn, cfg, helix, now: float | None = None) -> dict:
    """Write down who is live in the scouted categories right now."""
    sc = cfg["scout"]
    now = now or time.time()
    cats = categories(conn, cfg)
    if not cats:
        raise RuntimeError("default category not resolved yet (clips-monitor sets it)")
    every = float(sc["sample_every_min"]) * 60
    prev = conn.execute("SELECT MAX(t) FROM scout_runs WHERE ok=1").fetchone()[0]
    interval = every if prev is None else max(1.0, min(now - prev, 2 * every))
    rows = conn.execute("SELECT login, broadcaster_id, resolved_name, display, live, game_id, viewers, title, "
                        "started_at, meta_fresh_at, desired_capture FROM channels WHERE enabled=1").fetchall()
    watched = {r["login"] for r in rows}
    recording = sum(1 for r in rows if r["desired_capture"])
    slots = int(cfg["capture"]["max_recordings"])
    try:
        streams = live_streams(helix, cats, [str(x) for x in sc["languages"]], int(sc["top_n"]))
    except Exception as exc:  # network, 5xx, auth: note it, try again next time
        err = f"{type(exc).__name__}: {exc}"[:300]
        conn.execute("INSERT OR REPLACE INTO scout_runs(t, ok, n, recording, slots, interval_s, err) VALUES(?,0,0,?,?,?,?)",
                     (now, recording, slots, interval, err))
        log.warning("scout sample failed: %s", err)
        return {"ok": False, "error": err}
    seen = {}
    for s in streams:
        login = (s.get("user_login") or "").lower()
        if login and login not in seen:
            seen[login] = (login, s.get("user_id"), s.get("user_name") or login, s.get("game_id"),
                           int(s.get("viewer_count") or 0), (s.get("title") or "")[:200], _ts(s.get("started_at")),
                           int(login in watched))
    # watched streamers live in a scouted category count too, even below the top_n (the monitor knows)
    for r in rows:
        if (r["live"] and r["game_id"] in cats and r["login"] not in seen
                and (r["meta_fresh_at"] or 0) >= now - 2 * float(cfg["twitch"]["metadata_max_age_s"])):
            seen[r["login"]] = (r["login"], r["broadcaster_id"], r["resolved_name"] or r["display"] or r["login"],
                                r["game_id"], int(r["viewers"] or 0), (r["title"] or "")[:200], r["started_at"], 1)
    with db.tx(conn):
        conn.execute("INSERT OR REPLACE INTO scout_runs(t, ok, n, recording, slots, interval_s, err) "
                     "VALUES(?,1,?,?,?,?,NULL)", (now, len(seen), recording, slots, interval))
        conn.executemany("INSERT INTO scout_samples(t, login, user_id, name, game_id, viewers, title, started_at, watched) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", [(now, *v) for v in seen.values()])
    # profile pictures for the cards: streamers seen for the first time (or a week ago), one call at most
    fresh = {r[0] for r in conn.execute("SELECT login FROM scout_users WHERE fetched_at>?", (now - USERS_MAX_AGE_S,))}
    need = [login for login in seen if login not in fresh][:100]
    if need:
        try:
            _save_users(conn, helix.users(need), now)
        except Exception as exc:  # noqa: BLE001  (pictures are a nicety)
            log.warning("scout users: %s", exc)
    return {"ok": True, "streams": len(seen), "recording": recording, "slots": slots}


def sample_due(conn, cfg, now: float) -> bool:
    last = conn.execute("SELECT MAX(t) FROM scout_runs").fetchone()[0]
    return last is None or now - last >= float(cfg["scout"]["sample_every_min"]) * 60 - 60


def clips_due(conn, cfg, now: float) -> bool:
    """Once a day after scout.daily_at local time."""
    local = datetime.fromtimestamp(now, ZoneInfo(cfg["run"]["timezone"]))
    hh, mm = (int(x) for x in str(cfg["scout"]["daily_at"]).split(":"))
    if local < local.replace(hour=hh, minute=mm, second=0, microsecond=0):
        return False
    last = db.meta_get(conn, "scout_clips_last") or {}
    return last.get("day") != local.strftime("%Y-%m-%d")


def _store_clips(conn, clips: list[dict], login_of: dict[str, str], cats: list[str], langs: set[str], now: float) -> int:
    rows = []
    for c in clips:
        login = login_of.get(c.get("broadcaster_id") or "")
        if not login or c.get("game_id") not in cats:
            continue
        lang = (c.get("language") or "").lower()
        if langs and lang and lang not in langs and lang.split("-")[0] not in langs:
            continue
        rows.append((c["id"], login, c.get("game_id"), _ts(c.get("created_at")), int(c.get("view_count") or 0),
                     float(c.get("duration") or 0), c.get("video_id") or None,
                     c.get("vod_offset") if c.get("vod_offset") is not None else None, lang, (c.get("title") or "")[:200], now))
    with db.tx(conn):
        conn.executemany(
            "INSERT INTO scout_clips(id, login, game_id, created_at, views, duration, video_id, vod_offset, language, title, "
            "fetched_at) VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET views=excluded.views, "
            "fetched_at=excluded.fetched_at", rows)
    return len(rows)


def sweep(helix, cat: str, since: float, until: float, cap: int) -> list[dict]:
    """The category's most viewed clips between since and until (Helix Get Clips by game)."""
    out, cursor = [], None
    while len(out) < cap:
        p = {"game_id": cat, "first": 100, "started_at": _iso(since), "ended_at": _iso(until)}
        if cursor:
            p["after"] = cursor
        body = helix._get("clips", p)
        out += body.get("data", [])
        cursor = body.get("pagination", {}).get("cursor")
        if not cursor or not body.get("data"):
            break
    return out[:cap]


def users_by_id(helix, ids: list[str]) -> list[dict]:
    out = []
    ids = sorted({i for i in ids if i})
    for i in range(0, len(ids), 100):
        out += helix._get("users", [("id", x) for x in ids[i:i + 100]]).get("data", [])
    return out


def _save_users(conn, users: list[dict], now: float) -> None:
    with db.tx(conn):
        conn.executemany(
            "INSERT OR REPLACE INTO scout_users(login, user_id, name, image, type, fetched_at) VALUES(?,?,?,?,?,?)",
            [(u["login"].lower(), u["id"], u.get("display_name") or u["login"], u.get("profile_image_url") or "",
              u.get("broadcaster_type") or "", now) for u in users if u.get("login")])


def fetch_clips(conn, cfg, helix, now: float | None = None) -> dict:
    """The daily clips fetch (and, the first time, the category sweep), plus profile pictures."""
    sc = cfg["scout"]
    now = now or time.time()
    cats = categories(conn, cfg)
    langs = {str(x).lower() for x in sc["languages"]}
    last = db.meta_get(conn, "scout_clips_last") or {}
    since = max(float(last["t"]), now - 7 * 86400) if last.get("t") else now - 86400
    stats = {"swept": 0, "streamers": 0, "clips": 0}
    login_of = {r["user_id"]: r["login"] for r in conn.execute(
        "SELECT DISTINCT user_id, login FROM scout_samples WHERE user_id IS NOT NULL")}
    login_of.update({r["broadcaster_id"]: r["login"] for r in conn.execute(
        "SELECT login, broadcaster_id FROM channels WHERE broadcaster_id IS NOT NULL")})
    login_of.update({r["user_id"]: r["login"] for r in conn.execute("SELECT login, user_id FROM scout_users")})
    if conn.execute("SELECT COUNT(*) FROM scout_clips").fetchone()[0] == 0:
        found = []
        for cat in cats:
            found += sweep(helix, cat, now - float(sc["sweep_days"]) * 86400, now, int(sc["sweep_max"]))
        unknown = [c.get("broadcaster_id") for c in found if c.get("broadcaster_id") not in login_of]
        users = users_by_id(helix, unknown)
        _save_users(conn, users, now)
        login_of.update({u["id"]: u["login"].lower() for u in users})
        stats["swept"] = _store_clips(conn, found, login_of, cats, langs, now)
    week = now - 7 * 86400
    top = conn.execute(
        "SELECT s.login, MAX(s.user_id) AS uid, SUM(r.interval_s) AS secs FROM scout_samples s JOIN scout_runs r ON r.t=s.t "
        "WHERE s.t>=? AND s.watched=0 AND s.user_id IS NOT NULL GROUP BY s.login ORDER BY secs DESC LIMIT ?",
        (week, int(sc["clip_candidates"]))).fetchall()
    who = [(r["login"], r["uid"]) for r in top]
    who += [(r["login"], r["broadcaster_id"]) for r in conn.execute(
        "SELECT login, broadcaster_id FROM channels WHERE enabled=1 AND broadcaster_id IS NOT NULL")]
    for login, uid in who:
        try:
            got = topclips.fetch(helix, uid, since, now, int(sc["clip_fetch_max"]))
        except Exception as exc:  # noqa: BLE001  (one streamer failing does not stop the rest)
            log.warning("scout clips for %s: %s", login, exc)
            continue
        stats["clips"] += _store_clips(conn, got, {uid: login}, cats, langs, now)
        stats["streamers"] += 1
    fresh = {r["login"] for r in conn.execute("SELECT login FROM scout_users WHERE fetched_at>?", (now - USERS_MAX_AGE_S,))}
    need = [login for login, _ in who if login not in fresh]
    for i in range(0, len(need), 100):
        try:
            _save_users(conn, helix.users(need[i:i + 100]), now)
        except Exception as exc:  # noqa: BLE001
            log.warning("scout users: %s", exc)
    db.meta_set(conn, "scout_clips_last", {"t": now, "day": _local_day(cfg, now), **stats})
    return stats


def prune(conn, cfg, now: float) -> None:
    cut = now - float(cfg["scout"]["keep_days"]) * 86400
    with db.tx(conn):
        conn.execute("DELETE FROM scout_samples WHERE t<?", (cut,))
        conn.execute("DELETE FROM scout_runs WHERE t<?", (cut,))
        conn.execute("DELETE FROM scout_clips WHERE created_at<?", (cut,))


def run(conn, cfg, helix, now: float | None = None, if_due: bool = False, clips: bool | None = None) -> dict:
    """One timer run: a sample when due, the daily clips when due, then pruning."""
    now = now or time.time()
    out: dict = {}
    if not cfg["scout"].get("enabled", True):
        return {"skipped": "scout.enabled is off"}
    if not if_due or sample_due(conn, cfg, now):
        out["sample"] = sample(conn, cfg, helix, now)
    if clips or (clips is None and clips_due(conn, cfg, now)):
        out["clips"] = fetch_clips(conn, cfg, helix, now)
    prune(conn, cfg, now)
    return out


# -- hiding -------------------------------------------------------------------------------------
def hide(conn, login: str, by: str) -> tuple[bool, str]:
    login = (login or "").strip().lower()
    if not login:
        return False, "no streamer given"
    conn.execute("INSERT OR REPLACE INTO scout_hidden(login, at, by) VALUES(?,?,?)", (login, time.time(), by))
    return True, f"{login} is hidden from the suggestions"


def unhide(conn, login: str) -> tuple[bool, str]:
    login = (login or "").strip().lower()
    n = conn.execute("DELETE FROM scout_hidden WHERE login=?", (login,)).rowcount
    return (True, f"{login} is back in the suggestions") if n else (False, f"{login} was not hidden")


# -- scoring ------------------------------------------------------------------------------------
def _moments(rows: list) -> dict[str, dict]:
    """login -> {"n": clip moments, "top": the most viewed clip}."""
    clips = []
    for r in rows:
        if r["created_at"] is None:
            continue
        end = float(r["created_at"]) - topclips.LATENCY_S
        clips.append({"id": r["id"], "login": r["login"], "view_count": int(r["views"] or 0), "title": r["title"] or "",
                      "start": end - float(r["duration"] or 0), "end": end, "exact": False})
    out: dict[str, dict] = {}
    for m in topclips.moments(clips):
        c = m["clip"]
        o = out.setdefault(c["login"], {"n": 0, "top": None})
        o["n"] += 1
        if o["top"] is None or c["view_count"] > o["top"]["views"]:
            o["top"] = {"id": c["id"], "views": c["view_count"], "title": c["title"][:120]}
    return out


def _why(m: dict, label: str, early: bool) -> list[str]:
    out = []
    if m["hours"] > 0:
        out.append(f"{m['hours']:.0f} h of {label} over {m['days']} day{'s' if m['days'] != 1 else ''}"
                   if m["hours"] >= 1 else f"seen live in {label}")
    if m["viewers"]:
        out.append(f"typically {human(m['viewers'])} viewers")
    if m["moments"]:
        per = f", {m['moments_per_h']:.1f} an hour" if m["moments_per_h"] is not None and not early else ""
        out.append(f"{m['moments']} clip moment{'s' if m['moments'] != 1 else ''}{per}")
    elif m["hours"] >= 1:
        out.append("no clipped moments yet")
    if m["free_share"] is not None and m["hours"] >= 1:
        out.append(f"a recorder was free {round(100 * m['free_share'])}% of their live time")
    return out


def table(conn, cfg, days: float = 7, now: float | None = None) -> dict:
    """Everything the Find streamers page shows: suggestions, the watched streamers on the same
    scale, the hidden ones, and how far sampling has got."""
    sc = cfg["scout"]
    now = now or time.time()
    since = now - float(days) * 86400
    label = category_label(conn, cfg)
    runs = conn.execute("SELECT MIN(t) AS first, MAX(t) AS last, SUM(interval_s) AS secs FROM scout_runs "
                        "WHERE ok=1 AND t>=?", (since,)).fetchone()
    sampled_h = float(runs["secs"] or 0) / 3600
    early = sampled_h < 24
    last_t = runs["last"]
    live_t = last_t if last_t and now - last_t <= LIVE_FRESH_S else None
    tz = ZoneInfo(cfg["run"]["timezone"])
    offset = datetime.fromtimestamp(now, tz).utcoffset().total_seconds()
    agg = {r["login"]: r for r in conn.execute(
        "SELECT s.login, MAX(s.user_id) AS uid, SUM(r.interval_s) AS secs, "
        "SUM(CASE WHEN r.recording < r.slots THEN r.interval_s ELSE 0 END) AS free_s, "
        "COUNT(DISTINCT CAST((s.t + ?) / 86400 AS INTEGER)) AS days, MAX(s.t) AS seen "
        "FROM scout_samples s JOIN scout_runs r ON r.t=s.t WHERE s.t>=? GROUP BY s.login", (offset, since))}
    # (a bare column next to a single MAX() comes from that row in SQLite: the latest name)
    names = {r["login"]: r["name"] for r in conn.execute(
        "SELECT login, name, MAX(t) FROM scout_samples WHERE t>=? GROUP BY login", (since,))}
    mom = _moments(conn.execute("SELECT id, login, created_at, views, duration, title FROM scout_clips "
                                "WHERE created_at>=? AND views>=?", (since, int(sc["min_clip_views"]))).fetchall())
    channels = {r["login"]: r for r in conn.execute("SELECT login, enabled, resolved_name, display FROM channels")}
    watched = {k for k, r in channels.items() if r["enabled"]}
    hidden = {r["login"]: r for r in conn.execute("SELECT login, at, by FROM scout_hidden")}
    users = {r["login"]: r for r in conn.execute("SELECT * FROM scout_users")}
    live = {}
    if live_t:
        live = {r["login"]: {"viewers": r["viewers"], "title": r["title"] or ""}
                for r in conn.execute("SELECT login, viewers, title FROM scout_samples WHERE t=?", (live_t,))}

    min_h = float(sc["min_hours"]) * min(1.0, sampled_h / (float(days) * 24)) if sampled_h else 0.0
    logins = set(agg) | set(mom) | watched
    pool: dict[str, dict] = {}
    for login in logins:
        a = agg.get(login)
        hours = float(a["secs"] or 0) / 3600 if a else 0.0
        mo = mom.get(login, {"n": 0, "top": None})
        m = {"login": login, "hours": round(hours, 1), "days": int(a["days"]) if a else 0,
             "viewers": 0, "moments": mo["n"], "top_clip": mo["top"],
             "moments_per_h": round(mo["n"] / hours, 2) if hours >= 1 else None,
             "free_share": round(float(a["free_s"] or 0) / float(a["secs"]), 2) if a and a["secs"] else None,
             "live": live.get(login), "last_seen": a["seen"] if a else None, "user_id": a["uid"] if a else None}
        pool[login] = m
    # typical viewers: median over their samples (only for those who can show up)
    want = [login for login, m in pool.items() if login in watched or m["hours"] >= min_h or m["moments"]]
    for i in range(0, len(want), 500):
        part = want[i:i + 500]
        vals: dict[str, list[int]] = {}
        for r in conn.execute(f"SELECT login, viewers FROM scout_samples WHERE t>=? AND login IN ({','.join('?' * len(part))})",
                              (since, *part)):
            vals.setdefault(r["login"], []).append(int(r["viewers"] or 0))
        for login, v in vals.items():
            pool[login]["viewers"] = int(statistics.median(v))

    def eligible(m: dict) -> bool:
        return (m["hours"] >= min_h and m["hours"] > 0) if not early else (m["hours"] > 0 or m["moments"] > 0)

    scored = [m for m in pool.values() if eligible(m) or m["login"] in watched]
    mph = [m["moments_per_h"] or 0.0 for m in scored]
    hrs = [m["hours"] for m in scored]
    vws = [math.log10(1 + m["viewers"]) for m in scored]
    mos = [float(m["moments"]) for m in scored]
    for m in scored:
        if early:
            s = 0.6 * _pct(float(m["moments"]), mos) + 0.4 * _pct(math.log10(1 + m["viewers"]), vws)
        else:
            free = m["free_share"] if m["free_share"] is not None else 0.0
            s = (float(sc["w_moments"]) * _pct(m["moments_per_h"] or 0.0, mph) + float(sc["w_hours"]) * _pct(m["hours"], hrs)
                 + float(sc["w_free"]) * free + float(sc["w_viewers"]) * _pct(math.log10(1 + m["viewers"]), vws))
            s /= max(1e-9, sum(float(sc[k]) for k in ("w_moments", "w_hours", "w_free", "w_viewers")))
        m["score"] = round(100 * s)

    def card(m: dict) -> dict:
        u = users.get(m["login"])
        ch = channels.get(m["login"])
        name = (u["name"] if u else None) or names.get(m["login"]) or (ch and (ch["resolved_name"] or ch["display"])) or m["login"]
        return {**{k: v for k, v in m.items() if k != "user_id"}, "name": name,
                "image": (u["image"] if u else "") or "", "type": (u["type"] if u else "") or "",
                "removed_before": bool(ch and not ch["enabled"]), "why": _why(m, label, early)}

    sugg = sorted((m for m in scored if eligible(m) and m["login"] not in watched and m["login"] not in hidden),
                  key=lambda m: (-m["score"], -m["hours"], m["login"]))
    shown = [card(m) for m in sugg[:int(sc["show"])]]
    top_scores = [s["score"] for s in shown]
    mine = []
    for login in sorted(watched):
        m = pool.get(login) or {"login": login, "hours": 0.0, "days": 0, "viewers": 0, "moments": 0, "top_clip": None,
                                "moments_per_h": None, "free_share": None, "live": None, "last_seen": None}
        m.setdefault("score", 0)
        c = card(m)
        c["quiet"] = (not early) and m["hours"] < 2
        c["beaten_by"] = sum(1 for s in top_scores if s > m["score"])
        mine.append(c)
    mine.sort(key=lambda m: (-m["score"], m["login"]))
    clips_last = db.meta_get(conn, "scout_clips_last") or {}
    first = conn.execute("SELECT MIN(t) FROM scout_runs WHERE ok=1").fetchone()[0]
    last_err = conn.execute("SELECT t, err FROM scout_runs WHERE ok=0 ORDER BY t DESC LIMIT 1").fetchone()
    return {
        "days": days, "label": label, "early": early, "sampled_h": round(sampled_h, 1), "min_hours": round(min_h, 1),
        "sampling_since": first, "updated_at": last_t, "clips_at": clips_last.get("t"),
        "error": ({"t": last_err["t"], "error": last_err["err"]} if last_err and (not last_t or last_err["t"] > last_t) else None),
        "slots": int(cfg["capture"]["max_recordings"]), "considered": len([m for m in scored if eligible(m)]),
        "suggestions": shown, "watched": mine,
        "hidden": [{"login": k, "name": (users[k]["name"] if k in users else k), "at": v["at"]}
                   for k, v in sorted(hidden.items(), key=lambda kv: -kv[1]["at"])],
    }
