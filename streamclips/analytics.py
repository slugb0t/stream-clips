"""How posted clips did: views, likes, comments, shares, reposts and saves per platform.

The owner enters the numbers on a posted clip's page, typed or read from screenshots: the
screenshot is stored in the clip's folder (stats/) and the caption model in clips-posts reads it
(read_step); the owner checks the numbers and saves them. Every save is a snapshot (post_stats),
so a clip can be updated as its views grow.

Scoring (used by the Results page, the taste table and the caption model):
  - a snapshot counts once it was read taste.audience_min_age_h after posting (views keep
    growing for the first days); the newest counted snapshot per clip and platform is used
  - per platform, each clip gets a percentile among the past taste.audience_window_days of clips
    there: views (weight taste.audience_views_weight) and engagement, which is
    (likes + comments + shares + reposts + saves) / views
  - a clip's result is the mean over its platforms (0 to 1, 0.5 is typical)
Once taste.audience_min_clips clips have counted numbers, taste.table() mixes each streamer's
result into their weight (clip budget, recording slots, ranking) and the caption model sees the
posted clips that did best and worst (examples()).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import statistics
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db

log = logging.getLogger("clips.analytics")

PLATFORM_LABELS = {"tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook Reels", "youtube": "YouTube Shorts"}
SOURCES = ("form", "screenshot", "api")  # how a snapshot was entered; "api": read from Meta by the app
COUNTS = ("views", "likes", "comments", "shares", "reposts", "saves")
ENGAGE = ("likes", "comments", "shares", "reposts", "saves")
EXTRA = ("avg_watch_s", "full_watch_pct")
MAX_COUNT = 10**11
PENDING_READS = 8  # screenshots waiting per clip
READ_TIMEOUT_S = 1800  # a read still waiting after this has failed


def platforms(cfg) -> list[tuple[str, str]]:
    keys = cfg["posts"].get("platforms") or list(PLATFORM_LABELS)
    return [(k, PLATFORM_LABELS[k]) for k in keys if k in PLATFORM_LABELS]


def _jl(s, default):
    try:
        v = json.loads(s) if isinstance(s, str) and s else default
    except json.JSONDecodeError:
        return default
    return v if isinstance(v, type(default)) else default


# -- parsing ----------------------------------------------------------------------------------
_MULT = {"": 1, "k": 10**3, "m": 10**6, "b": 10**9}


def parse_count(v) -> int | None:
    """12.3K -> 12300, 1,234 -> 1234, 1.2M -> 1200000, 1,2K -> 1200; blank or a dash -> None."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(round(v)) if 0 <= v < MAX_COUNT else None
    s = str(v).strip().lower().replace("\u00a0", " ").replace("\u202f", " ")
    m = re.match(r"^([0-9][0-9.,' ]*)\s*([kmb]?)(?![a-z])", s)
    if not m:
        return None
    num, mult = m.group(1).replace(" ", "").replace("'", "").rstrip(".,"), m.group(2)
    if mult:
        if "," in num and "." not in num and len(num.rsplit(",", 1)[1]) <= 2:
            num = num.replace(",", ".")  # 1,2K: a decimal comma
        num = num.replace(",", "")
    else:
        num = num.replace(",", "").replace(".", "")  # a count has no fraction: dots group thousands
    try:
        n = round(float(num) * _MULT[mult])
    except ValueError:
        return None
    return n if 0 <= n < MAX_COUNT else None


def parse_seconds(v) -> float | None:
    """0:07 -> 7, 1:02:03 -> 3723, 7.3s -> 7.3, 1m 5s -> 65, 7.3 -> 7.3."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if 0 <= v <= 36000 else None
    s = str(v).strip().lower().replace(",", ".")
    if not s:
        return None
    if re.fullmatch(r"\d+(:\d{1,2}){1,2}(\.\d+)?", s):
        t = 0.0
        for part in s.split(":"):
            t = t * 60 + float(part)
        return t
    m = re.fullmatch(r"(?:(\d+(?:\.\d+)?)\s*m(?:in)?)?\s*(?:(\d+(?:\.\d+)?)\s*s(?:ec)?)?", s)
    if m and (m.group(1) or m.group(2)):
        return float(m.group(1) or 0) * 60 + float(m.group(2) or 0)
    try:
        t = float(s)
    except ValueError:
        return None
    return t if 0 <= t <= 36000 else None


def parse_pct(v) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        m = re.match(r"^\s*([0-9]+(?:[.,][0-9]+)?)\s*%?", str(v))
        if not m:
            return None
        x = float(m.group(1).replace(",", "."))
    return x if 0 <= x <= 100 else None


def human(n: int | float | None) -> str:
    if n is None:
        return "-"
    n = float(n)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            v = n / div
            return f"{v:.1f}".rstrip("0").rstrip(".") + suf if v < 100 else f"{v:.0f}{suf}"
    return f"{n:.0f}"


# -- saving -----------------------------------------------------------------------------------
def _post(conn, cid: str):
    return conn.execute("SELECT p.*, c.login AS c_login, c.dir AS c_dir FROM posts p JOIN candidates c ON c.id=p.candidate_id "
                        "WHERE p.candidate_id=?", (cid,)).fetchone()


def posted_times(posted_json) -> dict[str, float]:
    """platform -> when it went up there, from posts.posted ("done" is the Done press)."""
    out = {}
    for k, e in _jl(posted_json, {}).items():
        if isinstance(e, dict) and isinstance(e.get("at"), (int, float)) and e.get("state", "done") == "done":
            out[k] = float(e["at"])
    return out


def default_posted_at(posted_json, platform: str | None = None) -> float | None:
    t = posted_times(posted_json)
    if platform and platform in t:
        return t[platform]
    return t.get("done") or (min(t.values()) if t else None)


def _day_to_time(day: str, tz: ZoneInfo, keep: float | None) -> float | None:
    """A posted date (YYYY-MM-DD) as a time: `keep` when it is that day already, else local noon."""
    try:
        d = datetime.strptime(day, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    if keep is not None and datetime.fromtimestamp(keep, tz).date() == d:
        return keep
    return datetime(d.year, d.month, d.day, 12, 0, tzinfo=tz).timestamp()


def save(conn, cfg, cid: str, entries: list, by: str, now: float | None = None) -> tuple[bool, str, list[int]]:
    """Store one snapshot per entry ({platform, views, likes, ..., posted_day?, read_id?}). A clip
    not yet marked posted on that platform is marked, at the posted date. Returns (ok, message, ids)."""
    from . import taste

    now = now or time.time()
    p = _post(conn, cid)
    if p is None:
        return False, "this clip has no post", []
    if p["status"] in ("rejected", "removed"):
        return False, f"this clip was {p['status']}", []
    keys = dict(platforms(cfg))
    tz = ZoneInfo(cfg["run"]["timezone"])
    rows = []
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict):
            continue
        pf = str(e.get("platform") or "")
        if pf not in keys:
            return False, f"unknown platform {pf!r}", []
        vals = {k: parse_count(e.get(k)) for k in COUNTS}
        if vals["views"] is None:
            return False, f"{keys[pf]}: views are missing", []
        vals["avg_watch_s"] = parse_seconds(e.get("avg_watch_s"))
        vals["full_watch_pct"] = parse_pct(e.get("full_watch_pct"))
        at = default_posted_at(p["posted"], pf)
        if e.get("posted_day"):
            at = _day_to_time(str(e["posted_day"]), tz, at)
            if at is None:
                return False, f"{keys[pf]}: posted date not understood", []
        at = min(at or now, now)
        rid = e.get("read_id")
        rid = int(rid) if isinstance(rid, int) or str(rid or "").isdigit() else None
        src = str(e.get("source") or "") if e.get("source") in SOURCES else ("screenshot" if rid else "form")
        rows.append((pf, vals, at, rid, src))
    if not rows:
        return False, "no numbers to save", []
    posted = _jl(p["posted"], {})
    ids = []
    with db.tx(conn):
        for pf, vals, at, rid, src in rows:
            cur = conn.execute(
                "INSERT INTO post_stats(candidate_id,platform,t,posted_at,views,likes,comments,shares,reposts,saves,"
                "avg_watch_s,full_watch_pct,source,read_id,by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cid, pf, now, at, *(vals[k] for k in COUNTS), vals["avg_watch_s"], vals["full_watch_pct"],
                 src, rid, by[:40]))
            ids.append(cur.lastrowid)
            e = posted.get(pf)
            if not isinstance(e, dict) or e.get("state", "done") != "done":
                posted[pf] = {"at": at, "url": (e or {}).get("url", "") if isinstance(e, dict) else "", "by": by[:40], "from": "results"}
            elif e.get("from") == "results":
                e["at"] = at  # the date was corrected
        fields = {"posted": json.dumps(posted), "updated_at": now}
        if p["status"] != "posted":
            fields.update(status="posted", status_by=by[:40], status_at=now,
                          planned_as=p["status"] if p["status"] in ("approved", "auto_picked") else p["planned_as"])
        db.update(conn, "posts", "candidate_id", cid, **fields)
    taste.rescore(conn, cfg, p["c_login"])
    n = len(ids)
    return True, f"saved numbers for {n} platform{'s' if n != 1 else ''}", ids


def delete(conn, cfg, cid: str, sid) -> tuple[bool, str]:
    from . import taste

    try:
        sid = int(sid)
    except (TypeError, ValueError):
        return False, "unknown entry"
    n = conn.execute("DELETE FROM post_stats WHERE id=? AND candidate_id=?", (sid, cid)).rowcount
    if not n:
        return False, "unknown entry"
    p = _post(conn, cid)
    if p is not None:
        taste.rescore(conn, cfg, p["c_login"])
    return True, "numbers deleted"


# -- scoring ----------------------------------------------------------------------------------
def _snap(r) -> dict:
    d = {k: r[k] for k in ("id", "candidate_id", "platform", "t", "posted_at", *COUNTS, *EXTRA, "source")}
    v = d["views"] or 0
    d["engagement"] = (sum(d[k] or 0 for k in ENGAGE) / v) if v else 0.0
    d["age_h"] = (d["t"] - (d["posted_at"] or d["t"])) / 3600
    return d


def latest(conn, cfg, counted_only: bool, since: float | None = None, cid: str | None = None) -> dict[tuple[str, str], dict]:
    """(clip, platform) -> the newest snapshot (only ones read audience_min_age_h after posting
    when counted_only), for clips posted after `since`."""
    min_age = float(cfg["taste"]["audience_min_age_h"]) * 3600
    sql = "SELECT * FROM post_stats WHERE 1=1"
    args: list = []
    if counted_only:
        sql += " AND t - COALESCE(posted_at, t) >= ?"
        args.append(min_age)
    if since is not None:
        sql += " AND posted_at >= ?"
        args.append(since)
    if cid is not None:
        sql += " AND candidate_id = ?"
        args.append(cid)
    out: dict = {}
    for r in conn.execute(sql + " ORDER BY t, id", args):
        d = _snap(r)
        d["counted"] = d["age_h"] * 3600 >= min_age
        out[(r["candidate_id"], r["platform"])] = d
    return out


def _pct(x: float, xs: list[float]) -> float:
    """Mid-rank percentile of x among xs (0 to 1; 0.5 when alone)."""
    if len(xs) <= 1:
        return 0.5
    below = sum(1 for v in xs if v < x)
    same = sum(1 for v in xs if v == x)
    return (below + 0.5 * same) / len(xs)


def hold_of(s: dict, duration: float | None) -> float | None:
    """Average watch time as a share of the clip's length (0 to 1), when the platform gives it."""
    if not duration or duration <= 0 or s.get("avg_watch_s") is None:
        return None
    return max(0.0, min(1.0, float(s["avg_watch_s"]) / float(duration)))


def scores(snaps: dict[tuple[str, str], dict], views_weight: float, durations: dict[str, float] | None = None,
           hold_weight: float = 0.0) -> dict[str, dict]:
    """clip -> {"score": 0..1, "platforms": {platform: score}, "views": total, "best": platform
    with the most views, "hold": {platform: share watched}}. Where a platform gives the average
    watch time (for at least two clips), how much of the clip viewers watched counts hold_weight,
    taken out of the views weight."""
    by_pf: dict[str, list[dict]] = {}
    for (_cid, pf), s in snaps.items():
        by_pf.setdefault(pf, []).append(s)
    out: dict[str, dict] = {}
    durations = durations or {}
    for pf, rows in by_pf.items():
        views = [float(r["views"] or 0) for r in rows]
        eng = [float(r["engagement"]) for r in rows]
        holds = {id(r): hold_of(r, durations.get(r["candidate_id"])) for r in rows}
        held = [h for h in holds.values() if h is not None]
        for r in rows:
            x = out.setdefault(r["candidate_id"], {"platforms": {}, "views": 0, "by_views": {}, "hold": {}})
            x["views"] += int(r["views"] or 0)
            x["by_views"][pf] = int(r["views"] or 0)
            h = holds[id(r)]
            if h is not None:
                x["hold"][pf] = round(h, 3)
            if len(rows) > 1:  # a platform with one clip says nothing about how it did
                hw = hold_weight if h is not None and len(held) > 1 else 0.0
                sc = ((views_weight - hw) * _pct(float(r["views"] or 0), views)
                      + (1 - views_weight) * _pct(float(r["engagement"]), eng) + (hw * _pct(h, held) if hw else 0.0))
                x["platforms"][pf] = round(sc, 4)
    for x in out.values():
        x["score"] = round(sum(x["platforms"].values()) / len(x["platforms"]), 4) if x["platforms"] else 0.5
        x["best"] = max(x["by_views"], key=lambda k: x["by_views"][k])
    return out


def clip_len(r) -> float:
    """A clip's length in seconds from its candidates row (as postdesk._dur): after the owner's
    edit on the site when there is one (editor.py), so it is the length that was posted."""
    try:
        edited = r["edited_dur"]
    except (KeyError, IndexError):
        edited = None
    if edited:
        return float(edited)
    return float((r["refined_end"] or r["clamp_end"] or 0) - (r["refined_start"] or r["clamp_start"] or 0))


def durations(conn, ids) -> dict[str, float]:
    ids = sorted(set(ids))
    out: dict[str, float] = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT id, refined_start, refined_end, clamp_start, clamp_end, edited_dur FROM candidates "
                              f"WHERE id IN ({','.join('?' * len(part))})", part):
            out[r["id"]] = clip_len(r)
    return out


def scored(conn, cfg, snaps: dict) -> dict[str, dict]:
    tc = cfg["taste"]
    return scores(snaps, float(tc["audience_views_weight"]), durations(conn, [c for c, _pf in snaps]),
                  float(tc.get("audience_hold_weight", 0.0)))


def counted_scores(conn, cfg, now: float | None = None) -> dict[str, dict]:
    tc = cfg["taste"]
    now = now or time.time()
    return scored(conn, cfg, latest(conn, cfg, True, since=now - float(tc["audience_window_days"]) * 86400))


def audience(conn, cfg, now: float | None = None) -> dict:
    """{"active", "n": clips with counted numbers, "min", "by_login": {login: {"n", "weight"}}}.
    Twitch top clips were picked by viewers, not our detector: they show on Results and teach the
    caption model but do not move a streamer's weight (as in taste.decisions)."""
    tc = cfg["taste"]
    sc = counted_scores(conn, cfg, now)
    need = int(tc["audience_min_clips"])
    out = {"active": len(sc) >= need and float(tc["audience_share"]) > 0, "n": len(sc), "min": need, "by_login": {}}
    if not sc:
        return out
    marks = ",".join("?" * len(sc))
    prior = float(tc["audience_prior"])
    per: dict[str, list[float]] = {}
    for r in conn.execute(f"SELECT id, login, source FROM candidates WHERE id IN ({marks})", list(sc)):
        if not r["source"]:
            per.setdefault(r["login"], []).append(sc[r["id"]]["score"])
    for login, xs in per.items():
        out["by_login"][login] = {"n": len(xs), "weight": round((sum(xs) + 0.5 * prior) / (len(xs) + prior), 4)}
    return out


def mix(owner_w: float, login: str, aud: dict, tcfg: dict) -> tuple[float, float]:
    """(weight, audience share) for a streamer: the owner's weight with their viewers' result mixed in."""
    a = aud.get("by_login", {}).get(login) if aud.get("active") else None
    if not a:
        return owner_w, 0.0
    n, prior = float(a["n"]), float(tcfg["audience_prior"])
    s = float(tcfg["audience_share"]) * n / (n + prior)
    return (1 - s) * owner_w + s * float(a["weight"]), s


def best_on(conn, cfg, now: float | None = None, min_clips: int = 2) -> dict[str, str]:
    """login -> the platform where their clips get the most views (typical views of settled
    numbers), when at least two platforms each have min_clips of their clips."""
    sc_snaps = latest(conn, cfg, True, since=(now or time.time()) - float(cfg["taste"]["audience_window_days"]) * 86400)
    if not sc_snaps:
        return {}
    ids = sorted({c for c, _pf in sc_snaps})
    logins = {r[0]: r[1] for r in conn.execute(f"SELECT id, login FROM candidates WHERE id IN ({','.join('?' * len(ids))})", ids)}
    views: dict[str, dict[str, list[int]]] = {}
    for (cid, pf), s in sc_snaps.items():
        if cid in logins:
            views.setdefault(logins[cid], {}).setdefault(pf, []).append(int(s["views"] or 0))
    out = {}
    for login, per in views.items():
        med = {pf: statistics.median(v) for pf, v in per.items() if len(v) >= min_clips}
        if len(med) >= 2:
            out[login] = PLATFORM_LABELS.get(max(med, key=med.get), "")
    return out


def examples(conn, cfg, n: int, now: float | None = None) -> dict:
    """The posted clips that did best and worst, as short lines for the caption model, once the
    audience minimum is met: {"best": [...], "worst": [...]}."""
    from . import taste

    out: dict = {"best": [], "worst": []}
    if n <= 0:
        return out
    sc = counted_scores(conn, cfg, now)
    if len(sc) < int(cfg["taste"]["audience_min_clips"]):
        return out
    ranked = sorted(sc.items(), key=lambda kv: -kv[1]["score"])
    k = min(n, len(ranked) // 2)
    labels = dict(platforms(cfg)) | PLATFORM_LABELS
    for key, part in (("best", ranked[:k]), ("worst", ranked[::-1][:k])):
        for cid, x in part:
            r = conn.execute("SELECT p.caption, c.login FROM posts p JOIN candidates c ON c.id=p.candidate_id "
                             "WHERE c.id=?", (cid,)).fetchone()
            if r is None:
                continue
            nums = ", ".join(f"{labels.get(pf, pf)} {human(v)} views"
                             + (f", watched {round(100 * x['hold'][pf])}% of it on average" if pf in x.get("hold", {}) else "")
                             for pf, v in sorted(x["by_views"].items(), key=lambda kv: -kv[1]))
            what = taste._what(conn, cid)
            cap = (r["caption"] or "").strip()[:120]
            pct = round(100 * x["score"])
            line = f"{r['login']}: {what}" + (f"; posted caption {cap!r}" if cap and cap not in what else "")
            out[key].append(f"{line}; {nums} (better than {pct}% of posted clips)")
    return out


# -- clip traits that do well rank up --------------------------------------------------------
TRAIT_KINDS = (("category", "Category"), ("length", "Length"), ("spike", "Chat reaction"))


def traits_of(conn, cfg, r) -> dict[str, str]:
    """What is known about a clip before review: its category, length bucket and chat reaction."""
    from . import watch

    game = watch.game_for(conn, cfg, r["game_id"])
    dur = clip_len(r)
    return {"category": game.get("short") or game.get("name") or "Other",
            "length": _bucket(dur, LENGTHS) if dur > 0 else "",
            "spike": "Twitch top clip" if r["source"] else _bucket(float(r["peak_ratio"] or 0), SPIKES)}


def traits(conn, cfg, now: float | None = None) -> dict:
    """How each trait does with viewers, once analytics.trait_min_clips clips have counted numbers:
    {"active", "n", "min", "lift": {kind: {name: {"lift", "clips", "mult"}}}}. A trait group needs
    trait_min_group clips; its ranking multiplier is lift ** 0.25 (1.4x typical views: +9%),
    capped at +/- trait_max_lift."""
    ac = cfg["analytics"]
    sc = counted_scores(conn, cfg, now)
    need = int(ac["trait_min_clips"])
    out: dict = {"active": False, "n": len(sc), "min": need, "lift": {}}
    if len(sc) < need:
        return out
    cap = float(ac["trait_max_lift"])
    overall = statistics.median(x["views"] for x in sc.values()) or 0
    if overall <= 0:
        return out
    ids = sorted(sc)
    groups: dict[str, dict[str, list[int]]] = {}
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(f"SELECT * FROM candidates WHERE id IN ({','.join('?' * len(part))})", part):
            for kind, name in traits_of(conn, cfg, r).items():
                if name:
                    groups.setdefault(kind, {}).setdefault(name, []).append(sc[r["id"]]["views"])
    for kind, per in groups.items():
        for name, views in per.items():
            if len(views) < int(ac["trait_min_group"]):
                continue
            lift = statistics.median(views) / overall
            mult = max(1 - cap, min(1 + cap, max(lift, 1e-6) ** 0.25))
            out["lift"].setdefault(kind, {})[name] = {"lift": round(lift, 2), "clips": len(views), "mult": round(mult, 3)}
    out["active"] = True
    return out


def trait_effect(conn, cfg, tab: dict, r) -> tuple[float, list[str]]:
    """(ranking multiplier, plain notes) for one clip (a candidates row), from traits()."""
    if not tab.get("active"):
        return 1.0, []
    mult, notes = 1.0, []
    names = traits_of(conn, cfg, r)
    for kind, _label in TRAIT_KINDS:
        g = tab["lift"].get(kind, {}).get(names.get(kind) or "")
        if g:
            mult *= g["mult"]
            notes.append(f"{names[kind]}: {g['lift']:.1f}x typical views ({g['clips']} clips)")
    cap = float(cfg["analytics"]["trait_max_lift"])
    return max(1 - cap, min(1 + cap, mult)), notes


# -- what still needs numbers -----------------------------------------------------------------
def due(conn, cfg, now: float | None = None) -> list[dict]:
    """Posted clips between analytics.due_after_h and due_window_days old that still need numbers
    typed in: a platform it was posted on by hand has no counted numbers (Done alone counts as one,
    usually TikTok). Platforms the app reads from Meta itself (metastats.py) are not asked for."""
    from . import metastats

    ac = cfg["analytics"]
    now = now or time.time()
    lo, hi = now - float(ac["due_window_days"]) * 86400, now - float(ac["due_after_h"]) * 3600
    counted = set(latest(conn, cfg, True, since=lo))
    have = {cid for cid, _pf in latest(conn, cfg, False, since=lo)}
    live = metastats.platforms(cfg)
    out = []
    for r in conn.execute("SELECT p.candidate_id AS id, p.posted, c.login, c.dir FROM posts p JOIN candidates c ON c.id=p.candidate_id "
                          "WHERE p.status='posted' AND p.status_at>=?", (lo,)):
        at = default_posted_at(r["posted"])
        if at is None or not lo <= at <= hi:
            continue
        posted = _jl(r["posted"], {})
        on = [k for k in posted_times(r["posted"]) if k in PLATFORM_LABELS]
        hand = [k for k in on if not metastats.readable(cfg, k, posted.get(k), live)]
        if hand:
            if all((r["id"], k) in counted for k in hand):
                continue
        elif "done" not in posted or any((r["id"], k) in counted for k in PLATFORM_LABELS if k not in on):
            continue  # every platform is read by the app, or the Done platform has its numbers
        out.append({"id": r["id"], "login": r["login"], "dir": r["dir"], "posted_at": at,
                    "platforms": [k for k in hand if (r["id"], k) not in counted], "early": r["id"] in have})
    return sorted(out, key=lambda d: d["posted_at"])


# -- the Results page -------------------------------------------------------------------------
LENGTHS = ((20, "Under 20 s"), (35, "20 to 35 s"), (50, "35 to 50 s"), (1e9, "50 s or more"))
SPIKES = ((3, "Chat under 3x"), (4, "Chat 3x to 4x"), (6, "Chat 4x to 6x"), (1e9, "Chat 6x or more"))
TIMES = ((12, "Posted before noon"), (17, "Posted 12:00 to 17:00"), (21, "Posted 17:00 to 21:00"), (24, "Posted after 21:00"))


def _bucket(x: float, table) -> str:
    return next(label for limit, label in table if x < limit)


def results(conn, cfg, days: float | None = None, platform: str | None = None, now: float | None = None,
            library: bool = False) -> dict:
    """Everything the Results page shows. `platform` None means all platforms (views added up)."""
    from . import metastats, postdesk, taste, watch

    now = now or time.time()
    tc = cfg["taste"]
    vw = float(tc["audience_views_weight"])
    tz = ZoneInfo(cfg["run"]["timezone"])
    since = now - days * 86400 if days else None
    pfs = platforms(cfg)
    snaps = latest(conn, cfg, False, since=since)
    if platform:
        snaps = {k: v for k, v in snaps.items() if k[1] == platform}
    counted = {k: v for k, v in snaps.items() if v["counted"]}
    sc_all = scored(conn, cfg, snaps)
    sc = scored(conn, cfg, counted)

    tiles = []
    for key, label in pfs:
        rows = [s for (c, pf), s in snaps.items() if pf == key]
        if not rows:
            continue
        multi = [c for c, x in sc_all.items() if key in x["by_views"] and len(x["by_views"]) > 1]
        tiles.append({"key": key, "label": label, "clips": len(rows), "views": sum(int(r["views"] or 0) for r in rows),
                      "median_views": statistics.median(int(r["views"] or 0) for r in rows),
                      "engagement": round(100 * statistics.median(r["engagement"] for r in rows), 2),
                      "best": sum(1 for c in multi if sc_all[c]["best"] == key), "compared": len(multi)})

    ids = sorted({c for c, _pf in snaps})
    info: dict[str, dict] = {}
    if ids:
        marks = ",".join("?" * len(ids))
        tags = {cid: d["tags"] for cid, d in taste.labeled(conn).items()}
        for r in conn.execute(f"SELECT c.*, p.caption, p.posted, p.score AS p_score FROM candidates c "
                              f"JOIN posts p ON p.candidate_id=c.id WHERE c.id IN ({marks})", ids):
            r = dict(r)
            at = min((s["posted_at"] for (c, _pf), s in snaps.items() if c == r["id"] and s["posted_at"]), default=None)
            dur = postdesk._dur(r)
            game = watch.game_for(conn, cfg, r.get("game_id"))
            spike = "Twitch top clip" if r.get("source") else _bucket(float(r.get("peak_ratio") or 0), SPIKES)
            hour = datetime.fromtimestamp(at, tz).hour if at else None
            info[r["id"]] = {
                "id": r["id"], "login": r["login"], "dir": r["dir"], "caption": r.get("caption") or "",
                "posted_at": at, "duration": round(dur, 1), "category": game.get("short") or game.get("name") or "",
                "groups": {"streamer": [r["login"]], "category": [game.get("short") or game.get("name") or "Other"],
                           "tag": [taste.TAG_LABEL.get(t, t) for t in tags.get(r["id"], []) if t in taste.GOOD_KEYS],
                           "length": [_bucket(dur, LENGTHS)] if dur > 0 else [], "spike": [spike],
                           "time": [_bucket(hour, TIMES)] if hour is not None else []}}

    def clip_row(cid: str, x: dict) -> dict:
        i = info.get(cid, {"id": cid, "login": "", "dir": "", "caption": "", "posted_at": None, "duration": 0, "category": ""})
        per = {pf: s for (c, pf), s in snaps.items() if c == cid}
        return {**{k: i[k] for k in ("id", "login", "dir", "caption", "posted_at", "duration", "category")},
                "score": round(100 * x["score"]) if x.get("score") is not None else None, "views": x["views"], "best": x["best"],
                "platforms": [{"key": pf, "label": PLATFORM_LABELS.get(pf, pf), "views": s["views"], "likes": s["likes"],
                               "comments": s["comments"], "shares": s["shares"], "reposts": s["reposts"], "saves": s["saves"],
                               "engagement": round(100 * s["engagement"], 2), "age_h": round(s["age_h"], 1), "counted": s["counted"],
                               "hold": round(100 * x["hold"][pf]) if pf in x.get("hold", {}) else None,
                               "auto": s["source"] == "api"}
                              for pf, s in sorted(per.items(), key=lambda kv: -(kv[1]["views"] or 0))]}

    groups: dict[str, list[dict]] = {}
    overall = statistics.median([x["views"] for x in sc.values()]) if sc else 0
    for kind in ("streamer", "category", "tag", "length", "spike", "time"):
        bucket: dict[str, list[str]] = {}
        for cid in sc:
            for g in info.get(cid, {}).get("groups", {}).get(kind, []):
                bucket.setdefault(g, []).append(cid)
        rows = []
        for g, cids in bucket.items():
            med = statistics.median(sc[c]["views"] for c in cids)
            rows.append({"name": g, "clips": len(cids), "median_views": med,
                         "lift": round(med / overall, 2) if overall else None,
                         "score": round(100 * statistics.mean(sc[c]["score"] for c in cids)),
                         "enough": len(cids) >= 3})
        groups[kind] = sorted(rows, key=lambda r: (-r["enough"], -r["score"], -r["clips"]))

    ranked = sorted(sc.items(), key=lambda kv: -kv[1]["score"])
    recent = sorted(sc_all.items(), key=lambda kv: -(info.get(kv[0], {}).get("posted_at") or 0))
    aud = audience(conn, cfg, now)
    pending = due(conn, cfg, now)
    library_rows = []
    if library:
        needs = {d["id"]: [pf for pf in (d["platforms"] or ["manual"]) if not platform or pf == platform] for d in pending}
        library_rows = [{**clip_row(cid, x), "score": round(100 * sc[cid]["score"]) if cid in sc else None, "needs": needs.get(cid, [])} for cid, x in recent]
        have = {r["id"] for r in library_rows}
        for d in pending:
            if d["id"] in have or not needs[d["id"]] or (since and d["posted_at"] < since):
                continue
            row = conn.execute("SELECT p.caption, c.* FROM posts p JOIN candidates c ON c.id=p.candidate_id WHERE c.id=?", (d["id"],)).fetchone()
            if row is None:
                continue
            game = watch.game_for(conn, cfg, row["game_id"])
            library_rows.append({"id": d["id"], "login": d["login"], "dir": d.get("dir"),
                                 "caption": row["caption"] or "", "posted_at": d["posted_at"],
                                 "duration": round(postdesk._dur(row), 1), "category": game.get("short") or game.get("name") or "",
                                 "score": None, "views": None, "best": "", "platforms": [], "needs": needs[d["id"]]})
    return {
        "platforms": [{"key": k, "label": v} for k, v in pfs], "platform": platform, "days": days,
        "tiles": tiles, "overall_median_views": overall, "counted": len(sc), "clips": len(sc_all),
        "groups": groups,
        "top": [clip_row(c, x) for c, x in ranked[:5]],
        "bottom": [clip_row(c, x) for c, x in ranked[::-1][:5]] if len(ranked) > 5 else [],
        "recent": [clip_row(c, x) for c, x in recent[:30]],
        "due": pending,
        **({"library_rows": library_rows} if library else {}),
        "auto_platforms": metastats.platforms(cfg),
        "steering": {"active": aud["active"], "counted": aud["n"], "min": aud["min"],
                     "min_age_h": float(tc["audience_min_age_h"])},
    }


def clip_view(conn, cfg, cid: str, now: float | None = None) -> dict:
    """The Results section of one clip's page."""
    now = now or time.time()
    p = _post(conn, cid)
    tz = ZoneInfo(cfg["run"]["timezone"])
    min_age = float(cfg["taste"]["audience_min_age_h"])
    hist = [dict(_snap(r), counted=(r["t"] - (r["posted_at"] or r["t"])) >= min_age * 3600)
            for r in conn.execute("SELECT * FROM post_stats WHERE candidate_id=? ORDER BY t DESC, id DESC", (cid,))]
    newest: dict[str, dict] = {}
    for h in hist:
        newest.setdefault(h["platform"], h)
    used = {r[0] for r in conn.execute("SELECT read_id FROM post_stats WHERE candidate_id=? AND read_id IS NOT NULL", (cid,))}
    reads = [{"id": r["id"], "status": r["status"], "hint": r["platform_hint"], "error": r["error"] or "",
              "result": _jl(r["result"], {}), "created_at": r["created_at"]}
             for r in conn.execute("SELECT * FROM stat_reads WHERE candidate_id=? AND created_at>? ORDER BY id",
                                   (cid, now - 86400)) if r["id"] not in used]
    at = default_posted_at(p["posted"]) if p is not None else None
    return {
        "platforms": [{"key": k, "label": v} for k, v in platforms(cfg)],
        "latest": newest, "history": hist, "reads": reads,
        "posted_day": datetime.fromtimestamp(at or now, tz).strftime("%Y-%m-%d"),
        "posted_on": [k for k in posted_times(p["posted"] if p is not None else None) if k in PLATFORM_LABELS],
        "due": any(d["id"] == cid for d in due(conn, cfg, now)),
        "min_age_h": min_age,
    }


# -- screenshots ------------------------------------------------------------------------------
READ_SYSTEM = (
    "You read numbers from screenshots of one short video post on TikTok, Instagram, Facebook or YouTube: the "
    "video's own screen or its insights or analytics page. You copy numbers exactly as shown and never guess."
)
READ_USER = """Which app is this screenshot from? Then copy this video's numbers exactly as shown, for example "12.3K", "1,204" or "1.2M". Use "" for a number that is not on the screenshot.
- views: views or plays
- likes: likes, hearts or reactions
- comments
- shares: shares or sends
- reposts
- saves: saves, favorites or bookmarks
- avg_watch: average watch time, for example "7.3s" or "0:07"
- full_watch: the share of viewers who watched to the end, for example "23.4%"
Icons without words: on TikTok the heart is likes, the speech bubble comments, the bookmark saves, the arrow shares. On Instagram the heart is likes, the bubble comments, the two arrows in a loop reposts, the paper plane shares, the play triangle views.
Only numbers of this one video, never the account's followers or totals.{hint}"""
READ_FIELDS = ("views", "likes", "comments", "shares", "reposts", "saves", "avg_watch", "full_watch")
READ_SCHEMA = {
    "type": "object",
    "properties": {"platform": {"type": "string", "enum": [*PLATFORM_LABELS, "other"]},
                   **{k: {"type": "string", "maxLength": 24} for k in READ_FIELDS}},
    "required": ["platform", *READ_FIELDS],
    "additionalProperties": False,
}


def queue_read(conn, cfg, cid: str, image: str, hint: str | None, now: float | None = None) -> tuple[bool, str, int | None]:
    """Store an uploaded screenshot (a JPEG data URL) and queue it for the caption model."""
    now = now or time.time()
    c = conn.execute("SELECT c.id, c.dir FROM candidates c JOIN posts p ON p.candidate_id=c.id WHERE c.id=?", (cid,)).fetchone()
    if c is None:
        return False, "no post for this clip", None
    prefix = "data:image/jpeg;base64,"
    if not isinstance(image, str) or not image.startswith(prefix):
        return False, "send the screenshot as a JPEG", None
    limit = float(cfg["analytics"]["max_upload_mb"]) * 1e6
    if len(image) > limit * 4 / 3 + len(prefix) + 4:
        return False, "the screenshot is too large", None
    try:
        data = base64.b64decode(image[len(prefix):], validate=True)
    except ValueError:
        return False, "the screenshot could not be decoded", None
    if len(data) > limit:
        return False, "the screenshot is too large", None
    if not data.startswith(b"\xff\xd8\xff"):
        return False, "that is not a JPEG", None
    waiting = conn.execute("SELECT COUNT(*) FROM stat_reads WHERE candidate_id=? AND status IN ('queued','reading')",
                           (cid,)).fetchone()[0]
    if waiting >= PENDING_READS:
        return False, "wait for the screenshots already sent", None
    root = (Path(cfg["paths"]["media_root"]) / "candidates").resolve()
    d = Path(c["dir"]) if c["dir"] else None
    try:
        inside = d is not None and d.is_dir() and d.resolve().is_relative_to(root)
    except OSError:
        inside = False
    folder = d / "stats" if inside else Path(cfg["paths"]["media_root"]) / "stats" / re.sub(r"[^A-Za-z0-9_.-]", "_", cid)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{int(now * 1000)}.jpg"
    path.write_bytes(data)
    pf = hint if hint in dict(platforms(cfg)) else None
    cur = conn.execute("INSERT INTO stat_reads(candidate_id,platform_hint,path,status,created_at) VALUES(?,?,?,?,?)",
                       (cid, pf, str(path), "queued", now))
    return True, "reading the screenshot", cur.lastrowid


def recover_reads(conn) -> None:
    """At service start: reads interrupted mid-way go back to the queue."""
    conn.execute("UPDATE stat_reads SET status='queued' WHERE status='reading'")


def parse_read(out: dict, hint: str | None, keys: set[str]) -> dict:
    pf = out.get("platform")
    res = {"platform": pf if pf in keys else (hint if hint in keys else None),
           **{k: parse_count(out.get(k)) for k in COUNTS},
           "avg_watch_s": parse_seconds(out.get("avg_watch")), "full_watch_pct": parse_pct(out.get("full_watch")),
           "raw": {k: str(out.get(k) or "")[:24] for k in READ_FIELDS}}
    if pf == "other":
        res["note"] = "This does not look like TikTok, Instagram, Facebook or YouTube."
    elif all(res[k] is None for k in COUNTS):
        res["note"] = "No numbers found on this screenshot."
    return res


def read_step(conn, cfg, llm, state: dict, now: float | None = None) -> bool:
    """Read one queued screenshot (clips-posts loop). Returns True if it did work."""
    from .llm import LLMUnavailable

    now = now or time.time()
    conn.execute("UPDATE stat_reads SET status='failed', done_at=?, error=? WHERE status='queued' AND created_at<?",
                 (now, "Took too long. Type the numbers instead.", now - READ_TIMEOUT_S))
    if now < state.get("backoff_until", 0):
        msg = state.get("error") or "The caption model is not available right now. Type the numbers instead."
        conn.execute("UPDATE stat_reads SET status='failed', done_at=?, error=? WHERE status='queued'", (now, msg))
        return False
    if not getattr(llm, "vision", True):
        if getattr(llm, "could_see", False):  # a model with vision is only away: wait (READ_TIMEOUT_S)
            return False
        conn.execute("UPDATE stat_reads SET status='failed', done_at=?, error=? WHERE status='queued'",
                     (now, "The caption model cannot see images (llm.vision is off). Type the numbers instead."))
        return False
    r = conn.execute("SELECT * FROM stat_reads WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
    if r is None:
        return False
    conn.execute("UPDATE stat_reads SET status='reading', started_at=? WHERE id=?", (now, r["id"]))
    hint = r["platform_hint"]
    try:
        url = "data:image/jpeg;base64," + base64.b64encode(Path(r["path"]).read_bytes()).decode()
    except OSError:
        conn.execute("UPDATE stat_reads SET status='failed', done_at=?, error=? WHERE id=?",
                     (time.time(), "The screenshot file is missing.", r["id"]))
        return True
    label = PLATFORM_LABELS.get(hint or "")
    user = READ_USER.replace("{hint}", f"\nThe owner says it is from {label}." if label else "")
    try:
        out = llm.chat_json(READ_SYSTEM, user, READ_SCHEMA, [url], temperature=0.0, max_tokens=300)
    except LLMUnavailable as exc:
        retried = state.setdefault("retried", set())
        if type(exc) is LLMUnavailable and r["id"] not in retried:
            # The server did not start. llama-server now and then crashes while loading and
            # starts fine the next time, so try once more before giving up.
            retried.add(r["id"])
            conn.execute("UPDATE stat_reads SET status='queued' WHERE id=?", (r["id"],))
            log.warning("screenshot read %s: model did not start (%s), trying again", r["id"], exc)
            return True
        msg = f"The caption model could not read it ({str(exc)[:120]}). Type the numbers instead."
        conn.execute("UPDATE stat_reads SET status='failed', done_at=?, error=? WHERE id=?", (time.time(), msg, r["id"]))
        if type(exc) is LLMUnavailable:  # it cannot start: fail the next ones at once for a minute
            state["backoff_until"] = time.time() + 60
            state["error"] = msg
        log.warning("screenshot read %s failed: %s", r["id"], exc)
        return True
    res = parse_read(out if isinstance(out, dict) else {}, hint, set(dict(platforms(cfg))))
    conn.execute("UPDATE stat_reads SET status='done', done_at=?, result=? WHERE id=?",
                 (time.time(), json.dumps(res), r["id"]))
    log.info("screenshot read %s: %s", r["id"], {k: res[k] for k in ("platform", "views", "likes")})
    return True
