"""Twitch top clips: once a day, a few of the watched streamers' popular clips (in their categories) made into shorts.

clips-topclips.timer runs `clips topclips --if-due` every hour; once a day, after topclips.daily_at
(local time), it:
  - fetches every watched streamer's Twitch clips in their categories of the past window_h hours (Helix Get
    Clips, most viewed first); streamers set to Never on the Streamers page are skipped
  - counts clips of the same moment (several viewers clipping it) as one moment, shown by its
    most viewed clip
  - ranks all moments together by views and keeps ranks rank_from to rank_to (50 to 100):
    popular, but not the handful everyone has already seen and reposted
  - drops moments already used, moments our own recordings already made into a clip, and clips
    shorter than min_len_s; at most max_per_streamer from one streamer
  - picks `picks` (5) at random, downloads each with streamlink and queues it for the worker
The worker treats them like recorded clips (captions, webcam layout, speaker filter), with the
whole Twitch clip as the clip. They belong to no pilot run, do not use a streamer's hourly clip
budget and do not change a streamer's taste factor; ratings on them still teach the caption model.
"""

from __future__ import annotations

import json
import logging
import random
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, watch
from .config import behaviour_hash

log = logging.getLogger("clips.topclips")

SOURCE = "twitch_top"
LATENCY_S = 5.0  # a viewer's clip ends about this long after the broadcast moment (estimate)


def _ts(s: str) -> float:
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(helix, broadcaster_id: str, since: float, until: float, cap: int = 500) -> list[dict]:
    """A streamer's clips made between since and until, most viewed first (up to cap)."""
    out, cursor = [], None
    while len(out) < cap:
        p = {"broadcaster_id": broadcaster_id, "first": 100, "started_at": _iso(since), "ended_at": _iso(until)}
        if cursor:
            p["after"] = cursor
        body = helix._get("clips", p)
        out += body.get("data", [])
        cursor = body.get("pagination", {}).get("cursor")
        if not cursor or not body.get("data"):
            break
    return out[:cap]


def video_starts(helix, video_ids: list[str]) -> dict[str, float]:
    out = {}
    ids = sorted({v for v in video_ids if v})
    for i in range(0, len(ids), 100):
        for v in helix._get("videos", [("id", x) for x in ids[i:i + 100]]).get("data", []):
            out[v["id"]] = _ts(v["created_at"])
    return out


def window(clip: dict, starts: dict[str, float]) -> tuple[float, float, bool]:
    """(start, end, exact) of the clip in broadcast time. Exact from the VOD offset when Twitch
    gives one, otherwise estimated from when the clip was made."""
    dur = float(clip["duration"])
    vstart = starts.get(clip.get("video_id") or "")
    if vstart is not None and clip.get("vod_offset") is not None:
        s = vstart + float(clip["vod_offset"])
        return s, s + dur, True
    end = _ts(clip["created_at"]) - LATENCY_S
    return end - dur, end, False


def _tol(exact: bool) -> float:
    return 3.0 if exact else 15.0


def overlap(a0: float, a1: float, b0: float, b1: float, tol: float) -> bool:
    return a0 < b1 + tol and b0 < a1 + tol


def moments(clips: list[dict]) -> list[dict]:
    """Clips of the same moment as one, most viewed first. Each clip has login, start, end, exact."""
    out: list[dict] = []
    for c in sorted(clips, key=lambda c: -c["view_count"]):
        tol = _tol(c["exact"])
        for m in out:
            r = m["clip"]
            if r["login"] == c["login"] and overlap(r["start"], r["end"], c["start"], c["end"], max(tol, _tol(r["exact"]))):
                m["members"].append(c["id"])
                break
        else:
            out.append({"clip": c, "members": [c["id"]]})
    for i, m in enumerate(out, 1):
        m["rank"] = i
    return out


def used_ids(conn) -> set[str]:
    out = set()
    for r in conn.execute("SELECT source_ref, source_info FROM candidates WHERE source=?", (SOURCE,)):
        out.add(r["source_ref"])
        try:
            out.update(json.loads(r["source_info"] or "{}").get("same_moment", []))
        except json.JSONDecodeError:
            pass
    return out


def ours(conn, login: str, start: float, end: float, tol: float) -> bool:
    """Did our own recordings already make a clip of this moment?"""
    return conn.execute("SELECT 1 FROM candidates WHERE login=? AND source IS NULL AND src_start IS NOT NULL "
                        "AND src_start<? AND src_end>? LIMIT 1", (login, end + tol, start - tol)).fetchone() is not None


def choose(conn, cfg, ranked: list[dict], rng: random.Random) -> tuple[list[dict], dict]:
    tc = cfg["topclips"]
    pool = ranked[int(tc["rank_from"]) - 1:int(tc["rank_to"])]
    used = used_ids(conn)
    why = {"used": 0, "ours": 0, "short": 0, "long": 0}
    ok = []
    for m in pool:
        c = m["clip"]
        if used & set(m["members"]):
            why["used"] += 1
        elif c["duration"] < float(tc["min_len_s"]):
            why["short"] += 1
        elif c["duration"] > float(tc["max_len_s"]):
            why["long"] += 1
        elif ours(conn, c["login"], c["start"], c["end"], _tol(c["exact"])):
            why["ours"] += 1
        else:
            ok.append(m)
    rng.shuffle(ok)
    picked, per = [], {}
    for m in ok:
        login = m["clip"]["login"]
        if per.get(login, 0) >= int(tc["max_per_streamer"]):
            continue
        per[login] = per.get(login, 0) + 1
        picked.append(m)
        if len(picked) >= int(tc["picks"]):
            break
    return picked, {"moments": len(ranked), "pool": len(pool), "eligible": len(ok), "skipped": why}


def download(url: str, out: Path, timeout: float = 300) -> float:
    """The clip as mp4 (streamlink); returns its length in seconds."""
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".part.mp4")
    exe = Path(sys.executable).with_name("streamlink")  # the venv's own; services do not have it on PATH
    p = subprocess.run([str(exe) if exe.exists() else "streamlink", "--loglevel", "warning", "-f", "-o", str(tmp), url, "best"],
                       capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"streamlink failed ({p.returncode}): {(p.stderr or p.stdout)[-300:]}")
    q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-select_streams", "v:0",
                        "-show_entries", "stream=codec_type", "-of", "json", str(tmp)], capture_output=True, text=True, timeout=60)
    info = json.loads(q.stdout or "{}")
    if not info.get("streams"):
        tmp.unlink(missing_ok=True)
        raise RuntimeError("downloaded clip has no video")
    tmp.replace(out)
    return float(info["format"]["duration"])


def make_candidate(conn, cfg, m: dict, stats: dict, rev: str, now: float) -> str:
    c = m["clip"]
    start = c["start"]
    cid = f"{c['login']}-top-{int(start * 1000)}"
    day = datetime.fromtimestamp(start).strftime("%Y-%m-%d")
    cdir = Path(cfg["paths"]["media_root"]) / "candidates" / day / cid
    dur = download(c["url"], cdir / "snippet.mp4")
    end = start + dur
    info = {"url": c["url"], "title": c["title"], "views": c["view_count"], "clipped_by": c.get("creator_name"),
            "made_at": c["created_at"], "rank": m["rank"], "moments": stats["moments"], "pool": stats["pool"],
            "ranks": [int(cfg["topclips"]["rank_from"]), int(cfg["topclips"]["rank_to"])],
            "time_exact": c["exact"], "same_moment": [x for x in m["members"] if x != c["id"]]}
    (cdir / "chat.json").write_text(json.dumps({"event": None, "excerpt": [], "source": SOURCE}, ensure_ascii=False))
    conn.execute(
        "INSERT OR IGNORE INTO candidates(id,login,stream_id,run_id,created_at,config_hash,revision,preset,media_onset,"
        "media_peak,src_start,src_end,clamp_start,clamp_end,snippet_t0,snippet_end,flags,status,status_reason,"
        "priority_class,queued_at,dir,source,source_ref,source_info,game_id) "
        "VALUES(?,?,NULL,NULL,?,?,?,'short',?,?,?,?,?,?,?,?,'[]','queued','twitch_top','top_clip',?,?,?,?,?,?)",
        (cid, c["login"], now, behaviour_hash(cfg), rev, start + dur / 2, start + dur * 0.6, start, end, start, end,
         start, end, now, str(cdir), SOURCE, c["id"], json.dumps(info, ensure_ascii=False), c.get("game_id")))
    db.event(conn, "top_clip", c["login"], {"id": cid, "clip": c["id"], "views": c["view_count"], "rank": m["rank"]})
    return cid


def gather(conn, cfg, helix, now: float) -> list[dict]:
    """Every watched streamer's clips of the window in their categories, with broadcast times."""
    tc = cfg["topclips"]
    cat = (db.meta_get(conn, "category") or {}).get("id")
    if not cat:
        raise RuntimeError("default category not resolved yet (clips-monitor sets it)")
    cats = watch.ids_by_login(conn)
    never = {r["login"] for r in conn.execute("SELECT login FROM channel_prefs WHERE mode='never'")}
    since = now - float(tc["window_h"]) * 3600
    clips = []
    for ch in conn.execute("SELECT login, broadcaster_id FROM channels WHERE enabled=1 AND broadcaster_id IS NOT NULL "
                           "ORDER BY cfg_order").fetchall():
        if ch["login"] in never:
            continue
        for c in fetch(helix, ch["broadcaster_id"], since, now, int(tc["fetch_max"])):
            if c.get("game_id") in (cats.get(ch["login"]) or {cat}):
                clips.append({**c, "login": ch["login"]})
    starts = video_starts(helix, [c.get("video_id") for c in clips if c.get("vod_offset") is not None])
    for c in clips:
        c["start"], c["end"], c["exact"] = window(c, starts)
    return clips


def run(conn, cfg, helix, rev: str, dry_run: bool = False, rng: random.Random | None = None,
        now: float | None = None) -> dict:
    from . import server_config
    cfg = server_config.effective(conn, cfg)
    from . import automation
    if not dry_run and not automation.allowed(conn, "recording", cfg):
        return {"moments": 0, "pool": 0, "eligible": 0, "skipped": 0, "picked": [], "paused": True}
    now = now or time.time()
    ranked = moments(gather(conn, cfg, helix, now))
    picked, stats = choose(conn, cfg, ranked, rng or random.Random())
    stats["picked"] = []
    for m in picked:
        if not dry_run and not automation.allowed(conn, "recording", cfg):
            stats["paused"] = True
            break
        c = m["clip"]
        row = {"login": c["login"], "rank": m["rank"], "views": c["view_count"], "seconds": round(c["duration"]),
               "title": c["title"][:80]}
        if not dry_run:
            try:
                row["id"] = make_candidate(conn, cfg, m, stats, rev, now)
            except Exception as exc:  # noqa: BLE001  (one failed download does not stop the others)
                log.warning("top clip %s: %s", c["id"], exc)
                row["error"] = str(exc)[:200]
        stats["picked"].append(row)
    if not dry_run and not stats.get("paused"):
        db.meta_set(conn, "topclips_last", {"t": now, "day": local_day(cfg, now), **{k: v for k, v in stats.items()
                                                                                         if k != "picked"},
                                            "made": sum(1 for p in stats["picked"] if p.get("id"))})
        db.event(conn, "top_clips", detail={k: v for k, v in stats.items() if k != "picked"} |
                 {"made": [p.get("id") for p in stats["picked"] if p.get("id")]})
    return stats


def local_day(cfg, now: float) -> str:
    return datetime.fromtimestamp(now, ZoneInfo(cfg["run"]["timezone"])).strftime("%Y-%m-%d")


def due(conn, cfg, now: float | None = None) -> bool:
    """Once a day, after daily_at local time."""
    tc = cfg["topclips"]
    from . import automation
    if not automation.allowed(conn, "recording", cfg):
        return False
    if not tc.get("enabled", True):
        return False
    now = now or time.time()
    local = datetime.fromtimestamp(now, ZoneInfo(cfg["run"]["timezone"]))
    hh, mm = (int(x) for x in str(tc["daily_at"]).split(":"))
    if local < local.replace(hour=hh, minute=mm, second=0, microsecond=0):
        return False
    last = db.meta_get(conn, "topclips_last") or {}
    return last.get("day") != local.strftime("%Y-%m-%d")


def is_top(cand) -> bool:
    try:
        return cand["source"] == SOURCE
    except (IndexError, KeyError):
        return False


def info(cand) -> dict:
    try:
        return json.loads(cand["source_info"] or "{}") if is_top(cand) else {}
    except json.JSONDecodeError:
        return {}
