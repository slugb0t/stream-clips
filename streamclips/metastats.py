"""Numbers of posts on Instagram and Facebook, read from Meta by the app: no screenshots needed.

What gets read: clips on Instagram or Facebook that the app published (the media or video id is
stored at publish), and clips posted there by hand with a link. An Instagram link is matched to
its media id through /{ig_user_id}/media; a Facebook reel link carries its video id.

When: analytics.meta_read_days after posting (1, 3, 7, then weekly to 28 days), one read per
posts-service tick, the oldest due first. Each read is a snapshot in post_stats (source "api",
by "meta") and counts for Results, steering and the caption model like typed numbers.

  Instagram  GET /{media}/insights: views, likes, comments, shares, saved, reposts,
             ig_reels_avg_watch_time (milliseconds)
  Facebook   GET /{video}/video_insights: fb_reels_total_plays (plays with replays, as views;
             blue_reels_play_count when missing), post_video_avg_time_watched (milliseconds),
             post_video_likes_by_reaction_type, post_video_social_actions (comments and shares)

The token (`clips ig login`) needs instagram_manage_insights, read_insights and
pages_read_engagement. Reading never posts anything and works while publishing is off.
"""

from __future__ import annotations

import json
import logging
import re
import time

from . import analytics, db, facebook, instagram, publish

log = logging.getLogger("clips.metastats")

IG_METRICS = ("views", "likes", "comments", "shares", "saved", "reposts", "ig_reels_avg_watch_time")
IG_BASIC = ("views", "likes", "comments", "shares", "saved")  # when the full list is refused
FB_METRICS = ("fb_reels_total_plays", "blue_reels_play_count", "post_video_avg_time_watched",
              "post_video_likes_by_reaction_type", "post_video_social_actions")
FB_BASIC = ("blue_reels_play_count", "post_video_avg_time_watched")
BACKOFF_S = 6 * 3600  # after a failed read of one post
_SHORTCODE = re.compile(r"instagram\.com/(?:[\w.]+/)?(?:reels?|p|tv)/([\w-]+)")
_FB_ID = re.compile(r"facebook\.com/(?:reel/|[^?#]*/videos/(?:[^/?#]+/)?|watch/?\?v=|video\.php\?v=)(\d+)")


def token(cfg) -> dict | None:
    return instagram.load_token(cfg["instagram"])


def platforms(cfg) -> list[str]:
    """Platforms the app can read numbers from: connected through `clips ig login`, reads on."""
    if not cfg["analytics"].get("meta_read_days"):
        return []
    tok = token(cfg)
    if not tok:
        return []
    return [k for k, need in (("instagram", "ig_user_id"), ("facebook", "page_id")) if tok.get(need)]


def shortcode(url: str) -> str:
    m = _SHORTCODE.search(url or "")
    return m.group(1) if m else ""


def fb_video_id(url: str) -> str:
    m = _FB_ID.search(url or "")
    return m.group(1) if m else ""


def readable(cfg, key: str, e: dict | None, live: list[str] | None = None) -> bool:
    """Whether the app reads this platform's numbers for a post entry (so the owner is not asked)."""
    if not e or e.get("state", "done") != "done" or key not in (live if live is not None else platforms(cfg)):
        return False
    if e.get("id"):
        return True
    return bool(shortcode(e.get("url", ""))) if key == "instagram" else bool(fb_video_id(e.get("url", "")))


def _value(m: dict):
    v = (m.get("values") or [{}])[0].get("value") if m.get("values") else (m.get("total_value") or {}).get("value")
    return v


def _num(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, dict):
        xs = [x for x in v.values() if isinstance(x, (int, float)) and not isinstance(x, bool)]
        return int(sum(xs)) if xs else None
    return None


def _metrics(body: dict) -> dict:
    return {m.get("name"): _value(m) for m in body.get("data") or [] if isinstance(m, dict)}


def _insights(client, path: str, full: tuple, basic: tuple) -> dict:
    """Metrics by name. Meta refuses the whole request over one metric it does not know for this
    post: then the basic list."""
    try:
        return _metrics(client._call("GET", client._url(path), params={"metric": ",".join(full)}))
    except client.Error as exc:
        if " 100" not in f" {exc}" and "metric" not in str(exc).lower():
            raise
        log.info("%s: full metric list refused (%s); reading the basic list", path.split("/")[-1], exc)
        return _metrics(client._call("GET", client._url(path), params={"metric": ",".join(basic)}))


def read_instagram(client: instagram.Client, media_id: str) -> dict:
    m = _insights(client, f"{media_id}/insights", IG_METRICS, IG_BASIC)
    watch = _num(m.get("ig_reels_avg_watch_time"))
    return {"views": _num(m.get("views")), "likes": _num(m.get("likes")), "comments": _num(m.get("comments")),
            "shares": _num(m.get("shares")), "saves": _num(m.get("saved")), "reposts": _num(m.get("reposts")),
            "avg_watch_s": round(watch / 1000, 1) if watch is not None else None}


def read_facebook(client: facebook.Client, video_id: str) -> dict:
    m = _insights(client, f"{video_id}/video_insights", FB_METRICS, FB_BASIC)
    views = _num(m.get("fb_reels_total_plays"))
    if views is None:
        views = _num(m.get("blue_reels_play_count"))
    social = m.get("post_video_social_actions")
    comments = shares = None
    if isinstance(social, dict):
        up = {str(k).upper(): v for k, v in social.items()}
        comments, shares = _num(up.get("COMMENT")), _num(up.get("SHARE"))
    elif _num(social) is not None:  # one number for both: comments from the post, the rest are shares
        try:
            b = client._call("GET", client._url(video_id), params={"fields": "comments.limit(0).summary(true)"})
            comments = _num(((b.get("comments") or {}).get("summary") or {}).get("total_count"))
        except client.Error:
            comments = None
        if comments is not None:
            shares = max(0, _num(social) - comments)
    watch = _num(m.get("post_video_avg_time_watched"))
    return {"views": views, "likes": _num(m.get("post_video_likes_by_reaction_type")), "comments": comments,
            "shares": shares, "saves": None, "reposts": None,
            "avg_watch_s": round(watch / 1000, 1) if watch is not None else None}


def match_instagram(client: instagram.Client, codes: set[str], pages: int = 4) -> dict[str, str]:
    """shortcode -> media id for the account's recent posts (up to 50 per page)."""
    out: dict[str, str] = {}
    params = {"fields": "id,permalink,timestamp", "limit": "50"}
    for _ in range(pages):
        b = client._call("GET", client._url(f"{client.ig}/media"), params=params)
        for m in b.get("data") or []:
            sc = shortcode(m.get("permalink", ""))
            if sc in codes:
                out[sc] = str(m.get("id"))
        after = ((b.get("paging") or {}).get("cursors") or {}).get("after")
        if not (b.get("paging") or {}).get("next") or not after or len(out) == len(codes):
            break
        params = dict(params, after=after)
    return out


def targets(conn, cfg, now: float | None = None) -> list[dict]:
    """Reads due now, the most overdue first: {"id", "platform", "entry", "posted_at", "day"}."""
    now = now or time.time()
    live = platforms(cfg)
    days = sorted(float(d) for d in cfg["analytics"].get("meta_read_days") or [])
    if not live or not days:
        return []
    last = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT candidate_id, platform, MAX(t) FROM post_stats WHERE source='api' GROUP BY candidate_id, platform")}
    out = []
    oldest = now - (days[-1] + 2) * 86400
    for r in conn.execute("SELECT candidate_id, posted FROM posts WHERE status='posted' AND COALESCE(status_at, 0) >= ?",
                          (oldest - 7 * 86400,)):
        for key in live:
            e = publish.entry(r["posted"], key)
            if not readable(cfg, key, e, live):
                continue
            at = float(e.get("at") or 0)
            if at < oldest:
                continue
            passed = [d for d in days if at + d * 86400 <= now]
            if not passed:
                continue
            want = at + passed[-1] * 86400
            if (last.get((r["candidate_id"], key)) or 0) >= want:
                continue
            out.append({"id": r["candidate_id"], "platform": key, "entry": e, "posted_at": at, "day": passed[-1],
                        "late": now - want})
    return sorted(out, key=lambda t: -t["late"])


def _remember_id(conn, cid: str, key: str, media_id: str) -> None:
    row = conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    posted = json.loads(row["posted"] or "{}") if row else {}
    if isinstance(posted.get(key), dict):
        posted[key]["id"] = media_id
        db.update(conn, "posts", "candidate_id", cid, posted=json.dumps(posted))


def read_one(conn, cfg, t: dict, clients: dict, now: float | None = None) -> bool:
    """Read and save one target's numbers. Returns True when a snapshot was saved."""
    key, e, cid = t["platform"], t["entry"], t["id"]
    if key == "instagram":
        client = clients.get("instagram") or instagram.Client(cfg["instagram"])
        mid = str(e.get("id") or "")
        if not mid:
            sc = shortcode(e.get("url", ""))
            mid = match_instagram(client, {sc}).get(sc, "")
            if not mid:
                raise instagram.InstagramError("the Instagram link is not among the account's recent posts")
            _remember_id(conn, cid, key, mid)
        nums = read_instagram(client, mid)
    else:
        client = clients.get("facebook") or facebook.Client(cfg)
        nums = read_facebook(client, str(e.get("id") or fb_video_id(e.get("url", ""))))
    if nums["views"] is None:  # Meta has nothing yet (up to 48 h late): try at the next read
        log.info("no numbers yet for %s on %s", cid, key)
        return False
    ok, msg, _ids = analytics.save(conn, cfg, cid, [{"platform": key, "source": "api", **nums}], "meta", now)
    if not ok:
        log.warning("numbers for %s on %s not saved: %s", cid, key, msg)
    return ok


def step(conn, cfg, state: dict, clients: dict | None = None, now: float | None = None) -> bool:
    """One posts-service tick: at most one read, every analytics.meta_check_min. True when Meta was called."""
    now = now or time.time()
    if now < state.get("next_check", 0):
        return False
    backoff = state.setdefault("backoff", {})
    due = [t for t in targets(conn, cfg, now) if backoff.get((t["id"], t["platform"]), 0) <= now]
    if not due:
        state["next_check"] = now + float(cfg["analytics"]["meta_check_min"]) * 60
        return False
    t = due[0]
    try:
        read_one(conn, cfg, t, clients or {}, now)
        db.meta_set(conn, "meta_stats_error", None)
        backoff[(t["id"], t["platform"])] = now + 3600  # nothing new to read for this one within the hour
    except (instagram.InstagramError, facebook.FacebookError) as exc:
        backoff[(t["id"], t["platform"])] = now + BACKOFF_S
        db.meta_set(conn, "meta_stats_error", {"t": now, "candidate": t["id"], "platform": t["platform"],
                                               "error": str(exc)[:300]})
        log.warning("reading %s numbers for %s failed: %s", publish.LABELS[t["platform"]], t["id"], exc)
    return True
