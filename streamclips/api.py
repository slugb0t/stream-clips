"""JSON API for the review site's app (web/, built into webui/): one data function per page, and
the actions. web.py routes /api/* here through route().

Everything returns plain dicts. The classic HTML pages (/classic) still render from their own
code in web.py, postdesk.py and streamerdesk.py until they are removed. /api/posts,
/api/posts/<id>, /api/feedback and /api/status keep the shapes scripts and agents already use;
the app's extra fields are additions.
"""

from __future__ import annotations

import json
import copy
import logging
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import (analytics, automation, autopost, control, db, editor, eligibility, eventlog, instagram, layout, models, notify, postdesk, posting_goal, posts, safety,
               profiles, publish, scout, streamerdesk, taste, topclips, twitch, watch)

log = logging.getLogger("clips.api")

SOURCE = "owner"  # who acts through the app, as the classic forms record it
LIST_KEYS = postdesk.FILTER_KEYS  # status, channel, sort
REVIEW_STATUSES = ["ready", "queued", "processing", "deferred", "media_ready", "detected", "excluded", "failed"]
_jl, _q = postdesk._jl, postdesk._q


def _filters(q: dict) -> dict:
    """List filters from a query or a JSON body, as postdesk expects them ({key: [value]})."""
    out = {}
    for k in LIST_KEYS:
        v = _q(q, k)
        if v:
            out[k] = [v]
    return out


def _chat(d: Path, app, n: int = 50) -> list[dict]:
    try:
        ex = json.loads((d / "chat.json").read_text()).get("excerpt", [])
    except (OSError, json.JSONDecodeError, AttributeError):
        return []
    return [{"t": m.get("t"), "time": app.ts(m.get("t"), "%H:%M:%S"), "name": m.get("n", ""), "text": m.get("m", "")}
            for m in ex[-n:]]


def _evidence(d: Path, prefix: str = "") -> dict:
    return _jl((d / f"{prefix}evidence.json").read_text() if (d / f"{prefix}evidence.json").exists() else "", {})


def _tag_lists(ticked: set[str] = frozenset()) -> dict:
    return {"good": [{"key": k, "label": t} for k, t in taste.TAGS_GOOD],
            "bad": [{"key": k, "label": t} for k, t in taste.TAGS_BAD], "ticked": sorted(ticked)}


def _review_json(r) -> dict:
    tags = _jl(r["reasons"], [])
    return {"t": r["t"], "verdict": r["verdict"], "label": postdesk.VERDICT_LABEL.get(r["verdict"], r["verdict"]),
            "badge": postdesk.VERDICT_BADGE.get(r["verdict"], r["verdict"]), "tags": tags,
            "text": taste.tag_text(tags, r["note"] or ""), "page": r["page"] or "review"}


def _warnings(conn) -> list[dict]:
    out = []
    err = db.meta_get(conn, "posts_llm_error")
    if isinstance(err, dict):
        out.append({"kind": "caption_model", "title": "Caption model", "text": err.get("error", "")})
    for key in publish.PLATFORMS:
        e = db.meta_get(conn, f"{key}_error")
        if isinstance(e, dict):
            out.append({"kind": key, "title": publish.LABELS[key], "text": e.get("error", ""), "clip": e.get("candidate")})
    e = db.meta_get(conn, "safety_error")
    if isinstance(e, dict):
        out.append({"kind": "safety", "title": "Nudity check", "text": e.get("error", ""), "clip": e.get("candidate")})
    e = db.meta_get(conn, "meta_stats_error")
    if isinstance(e, dict):
        out.append({"kind": "meta_stats", "title": f"{publish.LABELS.get(e.get('platform'), 'Meta')} numbers",
                    "text": e.get("error", ""), "clip": e.get("candidate")})
    return out


# -- posts ---------------------------------------------------------------------------------
def post_counts(conn, q: dict) -> dict[str, int]:
    """Clips per status tab, with the same rules (and streamer filter) as the list itself."""
    return postdesk.tab_counts(conn, _filters(q))


def posts_list(app, q: dict) -> dict:
    """The Posts list: the clips (post_json, plus list extras), tab counts and filter choices."""
    conn = app.conn()
    limit = min(200, int(_q(q, "limit", "60") or 60))
    offset = int(_q(q, "offset", "0") or 0)
    lq = _filters(q)
    rows = postdesk.list_rows(conn, lq, limit, offset)
    items = []
    for r in rows:
        p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (r["id"],)).fetchone()
        it = postdesk.post_json(app, r, p)
        it.update(signal=postdesk._signal(r), verdict=r["r_verdict"],
                  status_label=postdesk.STATUS_LABEL.get(r["p_status"], r["p_status"]))
        items.append(it)
    logins = [r[0] for r in conn.execute("SELECT DISTINCT login FROM candidates WHERE status='ready' ORDER BY login")]
    return {"items": items, "count": len(items), "offset": offset, "more": len(rows) == limit,
            "counts": post_counts(conn, lq), "logins": logins, "shortlist": postdesk.shortlist_info(conn),
            "avatars": profiles.avatars(conn, [it["login"] for it in items]),
            "tabs": [{"key": k, "label": t} for k, t in postdesk.STATUS_TABS],
            "sorts": [{"key": k, "label": t} for k, t in postdesk.SORTS],
            "filters": {"status": _q(q, "status", "review"), "channel": _q(q, "channel"), "sort": _q(q, "sort", "score")}}


PUBLISH_ACTION = {"instagram": "ig_publish", "facebook": "fb_publish"}


def _posting(app, p) -> list[dict]:
    """Per platform: posted (by hand or automatically), publishing, failed, or not yet; and whether
    the app can publish it there (Instagram, Facebook)."""
    out = []
    for k, label in postdesk.platforms(app.cfg):
        e = publish.entry(p["posted"], k)
        state = e.get("state", "done") if e else None
        can = k in PUBLISH_ACTION and publish.ready(app.cfg, k)
        out.append({"key": k, "label": label, "state": state, "url": (e or {}).get("url") or "",
                    "auto": (e or {}).get("by") == "auto", "at": (e or {}).get("at"), "error": (e or {}).get("error", ""),
                    "publish_action": PUBLISH_ACTION[k] if can else None})
    return out


def _post_actions(c, p) -> list[str]:
    """What the clip page offers, by status (as the classic page did)."""
    purged = bool(c["purged_at"])
    if p is None:
        return ["draft_now", "reject"]
    st = p["status"]
    if st in ("drafting", "regen"):
        return []
    out = []
    if st in ("draft", "auto_picked", "rejected") and not purged:
        out.append("approve")
    out.append("save")
    if st in ("draft", "approved", "auto_picked"):
        out.append("reject")
    if st in ("approved", "auto_picked") and not purged:
        out.append("unplan")
    if st in posts.PLANNED and "done" not in _jl(p["posted"], {}):
        out.append("done")
    out += ["regen", "feedback"]
    return out


def _safety(p, c) -> dict | None:
    """The nudity check's answer about the clip's current video (safety.py), if there is one."""
    got = safety.current(p["safety"], c["dir"]) if p is not None else None
    if not got:
        return None
    return {"verdict": got["verdict"], "label": safety.LABEL.get(got["verdict"], got["verdict"]),
            "what": got.get("what") or "", "at": got.get("at")}


def post_detail(app, cid: str, q: dict | None = None) -> dict | None:
    """One clip for the clip page: postdesk.api_get plus its place in the list, tags, chat,
    history, posting state and what can be done with it."""
    out = postdesk.api_get(app, cid)
    if out is None:
        return None
    conn = app.conn()
    cfg, pc = app.cfg, app.cfg["posts"]
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    lq = _filters(q or {})
    prev, nxt, pos, total = postdesk.neighbors(conn, lq, cid)
    last = taste.latest_review(conn, cid)
    history = [{"t": r["t"], "text": f"{r['source'] or ''} {r['kind']}: " + (
                    f"{r['before']!r} -> {r['after']!r}" if r["kind"] == "edit" else
                    ", ".join([*(taste.REASON_LABEL.get(x, x) for x in _jl(r["reasons"], [])), *([r["text"]] if r["text"] else [])]))}
               for r in conn.execute("SELECT * FROM post_feedback WHERE candidate_id=? ORDER BY t DESC LIMIT 10", (cid,))]
    for r in conn.execute("SELECT * FROM reviews WHERE kind='candidate' AND target_id=? ORDER BY t DESC LIMIT 10", (cid,)):
        rv = _review_json(r)
        where = "Posts" if r["page"] == "posts" else "Pilot review"
        history.append({"t": r["t"], "text": f"{rv['badge']} on {where}" + (f": {rv['text']}" if rv["text"] else "")})
    history.sort(key=lambda x: -x["t"])
    f = postdesk._files(app, c)
    out.update({
        "nav": {"prev": prev, "next": nxt, "pos": pos, "total": total, "label": postdesk.filter_label(lq)},
        "tags": {**_tag_lists(set(_jl(last["reasons"], [])) if last else set()),
                 "last": _review_json(last) if last else None},
        "chat": _chat(Path(c["dir"]), app),
        "history": history[:12],
        "posting": _posting(app, p) if p is not None else [],
        "done": bool(p is not None and "done" in _jl(p["posted"], {})),
        "done_at": (_jl(p["posted"], {}).get("done") or {}).get("at") if p is not None else None,
        "instagram_ready": instagram.ready(cfg),
        "limits": {"max_caption_chars": int(pc["max_caption_chars"]), "max_tags": int(pc["max_tags"])},
        "credit": pc["credit"].format(login=c["login"]) if pc.get("credit") else "",
        "download_name": f["name"],
        "purge_label": postdesk.PURGE_LABEL.get(c["purge_note"] or "", c["purge_note"] or "clean-up") if c["purged_at"] else "",
        "purged_at": c["purged_at"],
        "status_label": postdesk.STATUS_LABEL.get(p["status"] if p is not None else None, p["status"] if p is not None else None),
        "actions": _post_actions(c, p),
        "lookback_h": pc["lookback_h"],
        "status_by_label": (p["status_by"] or "") if p is not None else "",
        "held": bool(p is not None and p["status"] in ("draft", "drafting", "regen") and postdesk.held_back(conn, cid)),
        "safety": _safety(p, c),
        "results": analytics.clip_view(conn, cfg, cid) if p is not None and p["status"] in posts.PLANNED else None,
        "edit": _edit_summary(conn, c),
        "can_edit": (c["preset"] or "short") == "short" and not c["purged_at"] and c["status"] == "ready",
    })
    return out


def stats_action(app, cid: str, body: dict) -> tuple[int, dict]:
    """The clip page's Results section: save numbers (entries per platform) or delete one entry."""
    conn = app.conn()
    by = str(body.get("source") or SOURCE)[:40]
    action = _q(body, "action")
    if action == "save":
        ok, msg, _ids = analytics.save(conn, app.cfg, cid, body.get("entries"), by)
    elif action == "delete":
        ok, msg = analytics.delete(conn, app.cfg, cid, body.get("id"))
    else:
        ok, msg = False, f"unknown action {action!r}"
    return (200 if ok else 400), {"ok": ok, "message": msg, "post": post_detail(app, cid) if ok else None}


def edit_get(app, cid: str) -> dict | None:
    """The clip editor page (editor.py)."""
    return editor.info(app.conn(), app.cfg, cid, lambda path: app.media_url(path, True))


def edit_timeline(app, cid: str) -> dict | None:
    """Thumbnails and sound wave for the editor's timeline (made on the first ask, then kept)."""
    try:
        return editor.timeline(app.conn(), app.cfg, cid, lambda path: app.media_url(path, True))
    except (RuntimeError, OSError) as exc:
        log.warning("%s: no timeline: %s", cid, exc)
        return None


def edit_action(app, cid: str, body: dict) -> tuple[int, dict]:
    """Save an edit (trim, cuts, caption lines, layout) or undo all edits; the worker renders it."""
    conn = app.conn()
    by = str(body.get("source") or SOURCE)[:40]
    action = _q(body, "action")
    if action == "save":
        ok, msg = editor.request(conn, app.cfg, cid, body, by)
    elif action == "undo":
        ok, msg = editor.request_undo(conn, cid, by)
    else:
        ok, msg = False, f"unknown action {action!r}"
    return (200 if ok else 400), {"ok": ok, "message": msg, "edit": edit_get(app, cid) if ok else None}


def _edit_summary(conn, c) -> dict | None:
    row = conn.execute("SELECT state, error FROM clip_edits WHERE candidate_id=?", (c["id"],)).fetchone()
    if row is None and not c["edited_dur"]:
        return None
    return {"state": row["state"] if row is not None else None, "error": row["error"] if row is not None else None,
            "duration_s": c["edited_dur"], "original_s": round(editor.uncut_len(c), 1)}


def stats_read(app, cid: str, body: dict) -> tuple[int, dict]:
    """Upload one screenshot of a post's numbers; the caption model reads it (clips-posts)."""
    ok, msg, rid = analytics.queue_read(app.conn(), app.cfg, cid, body.get("image"), _q(body, "platform") or None)
    return (200 if ok else 400), {"ok": ok, "message": msg, "id": rid}


def scout_page(app, q: dict) -> dict:
    """Find streamers: suggestions from Twitch, the watched streamers on the same scale."""
    days_q = _q(q, "days", "7")
    days = float(days_q) if days_q in ("3", "7", "14") else 7.0
    conn = app.conn()
    out = scout.table(conn, app.cfg, days, category=_q(q, "category") or None)
    # the tabs, and for the categories drawer: what the watched streamers were live in last
    out["scouted"] = [{"id": c["id"], "name": c["name"], "label": c["label"]} for c in scout.scouted(conn, app.cfg)]
    out["max_scouted"] = scout.MAX_SCOUTED
    out["streamer_games"] = [{"id": r["game_id"], "name": r["game_name"]} for r in conn.execute(
        "SELECT game_id, MAX(game_name) AS game_name FROM channels WHERE enabled=1 AND game_id IS NOT NULL "
        "AND game_id<>'' AND game_name IS NOT NULL GROUP BY game_id ORDER BY COUNT(*) DESC, game_name")]
    # for the Add drawer: the default category, the categories in use, whether the list is full
    out["default_category"] = watch.default_category(conn)
    out["categories"] = [{"id": c["id"], "name": c["name"]} for c in watch.all_categories(conn)]
    out["full"] = conn.execute("SELECT COUNT(*) FROM channels WHERE enabled=1").fetchone()[0] >= watch.MAX_STREAMERS
    return out


def scout_action(app, body: dict) -> tuple[int, dict]:
    action, login = str(body.get("action") or ""), str(body.get("login") or "")[:40]
    if action == "hide":
        ok, msg = scout.hide(app.conn(), login, str(body.get("source") or SOURCE)[:40])
    elif action == "unhide":
        ok, msg = scout.unhide(app.conn(), login)
    elif action == "categories":
        try:
            ok, msg = scout.set_scouted(app.conn(), app.cfg, app.helix(), body.get("categories"), SOURCE)
        except Exception as exc:  # Twitch unreachable while checking a new category
            return 502, {"ok": False, "message": f"Twitch check failed ({type(exc).__name__}); try again in a minute"}
    else:
        ok, msg = False, "unknown action"
    return (200 if ok else 400), {"ok": ok, "message": msg}


def results(app, q: dict) -> dict:
    """The Results page: how posted clips did, per platform and by kind of clip."""
    days_q = _q(q, "days", "30")
    days = None if days_q == "all" else float(days_q) if days_q in ("7", "30", "90") else 30.0
    pf = _q(q, "platform")
    pf = pf if pf in dict(postdesk.platforms(app.cfg)) else None
    conn = app.conn()
    out = analytics.results(conn, app.cfg, days, pf, library=_q(q, "library") == "1")

    def files(row: dict) -> dict:
        thumb = app.media_url(Path(row["dir"]) / "thumb.jpg") if row.get("dir") else None
        return {k: v for k, v in row.items() if k != "dir"} | {"thumb": thumb}

    if "library_rows" in out:
        rows = out.pop("library_rows")
        streamers = sorted({r["login"] for r in rows})
        kind, login, search = _q(q, "kind", "all"), _q(q, "login", ""), _q(q, "search", "").casefold()[:200]
        def matches(row):
            settled = any(p["counted"] for p in row["platforms"])
            if login and row["login"] != login:
                return False
            if search and search not in f"{row['login']} {row['caption']} {row['category']}".casefold():
                return False
            if kind == "needs":
                return bool(row["needs"])
            if kind == "numbers":
                return row["views"] is not None
            if kind in ("best", "worst", "settled"):
                return settled and row["score"] is not None
            if kind == "early":
                return bool(row["platforms"]) and not settled
            return True
        rows = [r for r in rows if matches(r)]
        sort = _q(q, "sort", "newest")
        field, reverse = {"newest": ("posted_at", True), "oldest": ("posted_at", False),
                          "views_desc": ("views", True), "views_asc": ("views", False),
                          "score_desc": ("score", True), "score_asc": ("score", False),
                          "engagement": ("engagement", True)}.get(sort, ("posted_at", True))
        if kind in ("best", "worst"):
            field, reverse = "score", kind == "best"
        def value(row):
            if field == "engagement":
                return max((p["engagement"] for p in row["platforms"]), default=None)
            return row[field]
        known, missing = [r for r in rows if value(r) is not None], [r for r in rows if value(r) is None]
        rows = sorted(known, key=lambda r: (value(r), r["id"]), reverse=reverse) + sorted(missing, key=lambda r: r["id"])
        size = 30
        pages = max(1, (len(rows) + size - 1) // size)
        try:
            page = min(pages, max(1, int(_q(q, "page", "1"))))
        except (ValueError, TypeError):
            page = 1
        out["library"] = {"items": [files(r) for r in rows[(page - 1) * size:page * size]],
                          "total": len(rows), "page": page, "pages": pages, "streamers": streamers}

    for key in ("top", "bottom", "recent", "due"):
        out[key] = [files(r) for r in out[key]]
    return out


def post_action(app, cid: str, body: dict) -> tuple[int, dict]:
    """Apply one clip-page action. With `filters`, `next` is the clip to open after Approve,
    Reject or Done, worked out before the action as the classic page did."""
    conn = app.conn()
    filt = body.get("filters") if isinstance(body.get("filters"), dict) else {}
    lq = _filters(filt)
    action = _q(body, "action")
    nxt = postdesk.next_after(conn, lq, cid) if action in postdesk.MOVE_ON else None
    ok, msg = postdesk.handle_action(app, cid, body, str(body.get("source") or "api")[:40])
    return (200 if ok else 400), {"ok": ok, "message": msg, "next": nxt, "post": post_detail(app, cid, filt)}


# -- today and queue --------------------------------------------------------------------------
def today(app) -> dict:
    """The home screen: today's posting plan, what waits for you, who records, health, warnings."""
    from .web import status_json

    conn = app.conn()
    pc = app.cfg["posts"]
    day = datetime.now(app.tz).strftime("%Y-%m-%d")
    counts = post_counts(conn, {})
    planned = []
    for r in conn.execute("SELECT p.*, c.dir, c.id AS cid, c.login AS c_login FROM posts p JOIN candidates c ON "
                          "c.id=p.candidate_id WHERE p.plan_day=? AND p.status IN ('approved','auto_picked','posted') "
                          "ORDER BY p.slot", (day,)):
        f = postdesk._files(app, {"dir": r["dir"], "login": r["c_login"], "id": r["cid"]})
        planned.append({"id": r["cid"], "login": r["c_login"], "slot": r["slot"], "status": r["status"],
                        "status_label": postdesk.STATUS_LABEL.get(r["status"], r["status"]), "thumb": f["thumb"],
                        "caption": r["caption"] or "", "done": "done" in _jl(r["posted"], {})})
    st = status_json(app, conn)
    recording = [{"login": ch["login"], "state": ch["state"], "label": streamerdesk.state_label(ch["state"], ch.get("game")),
                  "viewers": ch["viewers"]} for ch in st["channels"] if ch["desired"]]
    live = [{"login": ch["login"], "state": ch["state"], "label": streamerdesk.state_label(ch["state"], ch.get("game")),
             "viewers": ch["viewers"]} for ch in st["channels"] if ch["state"] in ("waiting_capacity", "eligible")]
    since = time.time() - 86400
    made = conn.execute("SELECT COUNT(*) FROM candidates WHERE status='ready' AND preset='short' AND created_at>?",
                        (since,)).fetchone()[0]
    ap = autopost_view(app, conn)
    return {
        "day": day, "now": time.time(),
        "plan": {"count": len(planned), "min": ap["plan_min"], "max": ap["plan_max"], "goal_enabled": ap["goal_enabled"],
                 "slots": ap["plan_slots"], "autopick_at": ap["plan_at"], "items": planned},
        "autopost": ap, "automation": automation.settings(conn, app.cfg),
        "counts": counts, "clips_24h": made, "shortlist": postdesk.shortlist_info(conn),
        "stats_due": len(analytics.due(conn, app.cfg)),
        "recording": recording, "waiting": live, "slots": int(app.cfg["capture"]["max_recordings"]),
        "health": {"services": {k: (v is not None and v < 120) for k, v in st["heartbeats_age_s"].items()},
                   "twitch_auth": bool(st["auth"].get("ok"))},
        "warnings": _warnings(conn), "disk": st["disk"], "run": st["run"], "run_days": app.cfg["run"]["days"],
        "setup": setup_view(app, conn, st["auth"]),
    }


def setup_view(app, conn, auth: dict | None = None) -> dict:
    """The first steps of a new install, in order: the owner's own Twitch app and its login (the
    Client ID pasted in Settings, or twitch.client_id, then Log in with Twitch), then the first
    streamers. Settings shows the setup steps until `done`."""
    if auth is None:
        auth = db.meta_get(conn, "auth_state", {}) or {}
    logged_in = bool(auth.get("ok"))
    from_config = twitch.configured_client_id(app.cfg)
    client_id = twitch.login_client_id(app.cfg)
    error = None if logged_in else (auth.get("error") or None)
    n = conn.execute("SELECT COUNT(*) FROM channels WHERE enabled=1").fetchone()[0]
    return {"app": logged_in or bool(client_id), "login": logged_in,
            # "no login yet" is what the card already says; any other error is worth showing
            "login_error": None if error == twitch.NO_TOKEN else error,
            "client_id": client_id, "client_id_source": "config" if from_config else ("saved" if client_id else ""),
            "login_flow": app.login_flow().status(),
            "streamers": n, "config_path": app.cfg.path or "/etc/clips/clips.toml",
            "done": logged_in and n > 0}


def twitch_login(app, body: dict | None) -> tuple[int, dict]:
    """Log in to Twitch from the site: {"action": "start", "client_id"} gets a code to approve on
    Twitch (the Client ID only while clips.toml has none), {"action": "cancel"} drops it. GET
    /api/twitch/login tells when it is approved."""
    body = body or {}
    flow = app.login_flow()
    if body.get("action") == "cancel":
        return 200, flow.cancel()
    if body.get("action") != "start":
        return 400, {"error": "unknown action"}
    client_id = twitch.configured_client_id(app.cfg)
    if not client_id:
        client_id = "".join(str(body.get("client_id") or "").split())
        if not client_id:
            return 400, {"error": "Paste your app's Client ID first."}
        if not twitch.CLIENT_ID_RE.match(client_id):
            return 400, {"error": "That does not look like a Client ID: it is about 30 letters and digits, "
                                  "shown under the app's name in the Twitch console."}
    try:
        return 200, flow.start(client_id)
    except twitch.AuthError as exc:
        if twitch.configured_client_id(app.cfg):
            return 400, {"error": f"{exc}. It comes from twitch.client_id in {app.cfg.path or '/etc/clips/clips.toml'}: "
                                  "fix it there and restart the services."}
        return 400, {"error": f"{exc}. Check that you copied the Client ID of a Public app."}
    except Exception as exc:  # Twitch unreachable
        return 502, {"error": f"Could not reach Twitch ({type(exc).__name__}); try again in a minute."}


def queue(app) -> dict:
    """The posting plan: approved, auto-picked and posted clips not yet Done, by day and slot."""
    conn = app.conn()
    pc = app.cfg["posts"]
    today_s = datetime.now(app.tz).strftime("%Y-%m-%d")
    now_hm = datetime.now(app.tz).strftime("%H:%M")
    rows = conn.execute(
        "SELECT p.*, c.dir, c.login AS c_login, c.id AS cid FROM posts p JOIN candidates c ON c.id=p.candidate_id "
        "WHERE p.status IN ('approved','auto_picked','posted') AND c.purged_at IS NULL ORDER BY p.plan_day, p.slot").fetchall()
    days: dict[str, list] = {}
    best = analytics.best_on(conn, app.cfg)
    ap = autopost_view(app, conn)
    modes = ap["modes"]
    auto_on = [k for k in publish.PLATFORMS if modes[k] != "off" and publish.ready(app.cfg, k)
               and automation.allowed(conn, "publishing", app.cfg)]
    for r in rows:
        posted = _jl(r["posted"], {})
        if "done" in posted:
            continue
        f = postdesk._files(app, {"dir": r["dir"], "login": r["c_login"], "id": r["cid"]})
        states = []
        for k, lbl in postdesk.platforms(app.cfg):
            e = publish.entry(r["posted"], k)
            if e:
                s = e.get("state", "done")
                states.append(f"{lbl} {'posted' if s == 'done' else s}")
            elif k in auto_on and k in publish.pending(app.cfg, r, modes=modes):
                states.append(f"{lbl} automatic")
        day = r["plan_day"] or "unplanned"
        days.setdefault(day, []).append({
            "id": r["cid"], "login": r["c_login"], "slot": r["slot"] or "", "status": r["status"],
            "status_label": postdesk.STATUS_LABEL.get(r["status"], r["status"]), "states": states,
            "best_on": best.get(r["c_login"], ""),
            "thumb": f["thumb"], "video": f["video"], "download_name": f["name"],
            "text": posts.compose(r["caption"] or "", _jl(r["hashtags"], []), r["c_login"], pc),
            "due": day < today_s or (day == today_s and (r["slot"] or "") <= now_hm)})
    n_done = conn.execute("SELECT COUNT(*) FROM posts WHERE status='posted' AND status_at>?",
                          (time.time() - 7 * 86400,)).fetchone()[0]
    return {"days": [{"day": d, "label": "Today" if d == today_s else d, "items": days[d]} for d in sorted(days)],
            "done_7d": n_done, "min_per_day": ap["plan_min"], "max_per_day": ap["plan_max"], "goal_enabled": ap["goal_enabled"],
            "slots": ap["plan_slots"], "autopick_at": ap["plan_at"],
            "auto_on": [publish.LABELS[k] for k in auto_on], "autopost": ap}


def _gap_min(cfg) -> int:
    """The least time between automatic posts on any platform (<platform>.min_gap_min)."""
    return max(int(cfg[k].get("min_gap_min", 0)) for k in publish.PLATFORMS)


def autopost_view(app, conn) -> dict:
    """Posting while away (autopost.py) for the Settings page and the home screen."""
    pc = app.cfg["posts"]
    st = autopost.state(conn)
    goal = posting_goal.settings(conn, app.cfg)
    on = st["on"]
    own = autopost.times(st, list(pc["slots"]))
    return {
        "mode": st["mode"], "per_day": st["per_day"], "pick_at": st["pick_at"], "away_after_h": st["away_after_h"],
        "platforms": st["platforms"], "times": own, "away": st["away"], "on": on,
        "last_decision": st["last_decision"], "away_at": st["away_at"],
        "connected": [{"key": k, "label": publish.LABELS[k], "ready": publish.ready(app.cfg, k)} for k in publish.PLATFORMS],
        "modes": {k: autopost.auto_mode(st, app.cfg, k) for k in publish.PLATFORMS},
        "plan_min": int(st["per_day"]) if on else int(goal["min"]) if goal["enabled"] else 0,
        "plan_max": int(st["per_day"]) if on else int(goal["max"]),
        "goal_enabled": on or goal["enabled"],
        "plan_at": ((st["pick_at"] if on else pc["autopick_at"] if goal["enabled"] and goal["autopick"] else "")
                    if automation.allowed(conn, "drafting", app.cfg) else ""),
        "plan_slots": own if on else list(pc["slots"]),
        "slots": list(pc["slots"]), "gap_min": _gap_min(app.cfg), "max_per_day": autopost.MAX_PER_DAY,
    }


def autopost_save(app, body: dict) -> tuple[int, dict]:
    conn = app.conn()
    ok, msg = autopost.save(conn, body, list(app.cfg["posts"]["slots"]), str(body.get("source") or SOURCE)[:40],
                            _gap_min(app.cfg))
    return (200 if ok else 400), {"ok": ok, "message": msg, "autopost": autopost_view(app, conn)}


# -- settings page -------------------------------------------------------------------------
STYLE_MAX = 300
AUTO_LABEL = {"off": "only by the Publish button", "approved": "approved clips at their slot",
              "all": "approved and auto-picked clips at their slot"}


def style_notes(conn, pc: dict) -> dict:
    """Caption style notes ("apply to all future captions"): the newest posts.feedback_notes go to
    the caption model with every draft."""
    n = int(pc["feedback_notes"])
    rows = conn.execute("SELECT id, t, text, candidate_id FROM post_feedback WHERE kind='style' AND text<>'' "
                        "ORDER BY t DESC, id DESC").fetchall()
    return {"used": n, "items": [{"id": r["id"], "t": r["t"], "text": r["text"], "clip": r["candidate_id"] or "",
                                  "in_use": i < n} for i, r in enumerate(rows)]}


def _hours(h) -> str:
    h = float(h)
    return f"{h:g} h" if h < 48 else f"{h / 24:g} days"


def config_groups(cfg) -> list[dict]:
    """The settings that live in clips.toml, read-only, for the Settings page."""
    pc, cap, cl, bud, ret, cu = (cfg["posts"], cfg["capture"], cfg["clip"], cfg["budget"], cfg["retention"],
                                 cfg["cleanup"])

    def row(label, value, key):
        return {"label": label, "value": str(value), "key": key}

    publishing = []
    for k in publish.PLATFORMS:
        pk = cfg[k]
        publishing.append(row(publish.LABELS[k], ("connected" if publish.ready(cfg, k) else "not connected")
                              + ", automatic: " + AUTO_LABEL.get(pk.get("auto_publish", "off"), pk.get("auto_publish", "off")),
                              f"{k}.auto_publish"))
    ic, nc = cfg["instagram"], cfg["notify"]
    waits = ", ".join(f"{float(x):g}" for x in ic["retry_after_min"])
    publishing += [row("Automatic posts apart", f"at least {_gap_min(cfg)} min", "<platform>.min_gap_min"),
                   row("Skip planned posts older than", _hours(ic["max_overdue_h"]), "<platform>.max_overdue_h"),
                   row("Tries per post", f"{ic['max_attempts']}, waiting {waits} min between them; Instagram also tries "
                       f"{ic['containers_per_try']} fresh uploads per try", "<platform>.max_attempts, retry_after_min"),
                   row("Discord messages", (", ".join(nc["events"]) if notify.ready(cfg) else
                                            "not set up (clips notify set)"), "notify.events")]
    return [
        {"title": "Posting plan", "icon": "i-lucide-calendar-clock", "rows": [
            row("Usual posting times", ", ".join(pc["slots"]), "posts.slots"),
            row("Default daily goal", f"{pc['min_per_day']} to {pc['max_per_day']}", "posts.min_per_day, max_per_day"),
            row("Auto-pick", f"at {pc['autopick_at']}, from drafts of the last {_hours(pc['autopick_hours'])}"
                if pc["autopick"] else "off", "posts.autopick_at"),
            row("Captions drafted", f"newest {_hours(pc['lookback_h'])} of clips, {pc['options']} options each, "
                f"at most {pc['max_caption_chars']} characters", "posts.lookback_h, options, max_caption_chars"),
            row("Hashtags", f"{' '.join(pc['fixed_tags'])} + the streamer + {pc['extra_tags']} from a pool of "
                f"{len(pc['hashtag_pool'])}, {pc['max_tags']} at most", "posts.fixed_tags, hashtag_pool"),
        ]},
        {"title": "Publishing", "icon": "i-lucide-send", "rows": publishing},
        {"title": "Recording and clips", "icon": "i-lucide-radio-tower", "rows": [
            row("Recorders at once", cap["max_recordings"], "capture.max_recordings"),
            row("Quality, best first", ", ".join(cap["quality"]), "capture.quality"),
            row("Clip length", f"{cl['min_len_s']} to {cl['max_len_s']} s, {cl['pre_roll_s']} s before the chat spike",
                "clip.min_len_s, max_len_s, pre_roll_s"),
            row("Clips per streamer", f"at most {bud['per_channel_per_hour']} an hour, {bud['global_per_hour']} an hour in all",
                "budget.per_channel_per_hour, global_per_hour"),
        ]},
        {"title": "Storage", "icon": "i-lucide-hard-drive", "rows": [
            row("Raw recordings", f"kept {_hours(ret['raw_max_age_h'])}, at most {ret['raw_quota_gb']} GB", "retention.raw_*"),
            row("Clip videos", f"at most {ret['derived_quota_gb']} GB", "retention.derived_quota_gb"),
            row("Video of rejected clips", f"deleted after {_hours(cu['rejected_after_h'])}", "cleanup.rejected_after_h"),
            row("Video of clips never approved", f"deleted after {_hours(cu['unreviewed_after_h'])}",
                "cleanup.unreviewed_after_h"),
            row("Video of posted clips", f"deleted {_hours(cu['posted_after_h'])} after posting (Done deletes at once)",
                "cleanup.posted_after_h"),
        ]},
        {"title": "Time", "icon": "i-lucide-clock", "rows": [
            row("Time zone", cfg["run"]["timezone"], "run.timezone"),
        ]},
    ]


def settings_view(app) -> dict:
    from . import server_config
    conn = app.conn()
    token = instagram.load_token(app.cfg["instagram"]) or {}
    connections = [
        {"key": "instagram", "label": "Instagram", "configured": bool(token.get("ig_user_id") and token.get("page_token")),
         "enabled": bool(app.cfg["instagram"]["enabled"]), "use": "Publishing"},
        {"key": "facebook", "label": "Facebook", "configured": bool(token.get("page_id") and token.get("page_token")),
         "enabled": bool(app.cfg["facebook"]["enabled"]), "use": "Publishing"},
        {"key": "discord", "label": "Discord", "configured": notify.load_webhook(app.cfg["notify"]) is not None,
         "enabled": bool(app.cfg["notify"]["enabled"]), "use": "Alerts"},
    ]
    return {"autopost": autopost_view(app, conn), "automation": automation.settings(conn, app.cfg),
            "setup": setup_view(app, conn), "connections": connections,
            "goal": {**posting_goal.settings(conn, app.cfg), "limit": max(1, len(set(app.cfg["posts"]["slots"])))},
            "style": style_notes(conn, app.cfg["posts"]),
            "server": server_config.view(conn, app.cfg), "config": config_groups(app.cfg), "config_path": str(getattr(app.cfg, "path", "") or "")}


def settings_save(app, body: dict) -> tuple[int, dict]:
    """Caption style notes: add one, or stop using one (kept as kind style_off, not deleted)."""
    conn = app.conn()
    action = str(body.get("action") or "")
    if action in ("server_preview", "server_save"):
        from . import server_config
        return server_config.handle(conn, app.cfg, body, SOURCE)
    if action == "goal":
        ok, msg = posting_goal.save(conn, app.cfg, body, SOURCE)
        return (200 if ok else 400), {"ok": ok, "message": msg,
                                    "goal": {**posting_goal.settings(conn, app.cfg),
                                             "limit": max(1, len(set(app.cfg["posts"]["slots"])))}}
    if action == "style_add":
        text = " ".join(str(body.get("text") or "").split())
        if not text:
            return 400, {"ok": False, "message": "write the note first"}
        if len(text) > STYLE_MAX:
            return 400, {"ok": False, "message": f"keep it under {STYLE_MAX} characters"}
        conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,text) VALUES(?,?,?,?,?)",
                     ("", time.time(), SOURCE, "style", text))
        msg = "Style note added"
    elif action == "style_off":
        try:
            nid = int(body.get("id"))
        except (TypeError, ValueError):
            return 400, {"ok": False, "message": "which note?"}
        cur = conn.execute("UPDATE post_feedback SET kind='style_off' WHERE id=? AND kind='style'", (nid,))
        if not cur.rowcount:
            return 404, {"ok": False, "message": "that note is not in use"}
        msg = "Style note no longer used"
    else:
        return 400, {"ok": False, "message": "unknown action"}
    return 200, {"ok": True, "message": msg, "style": style_notes(conn, app.cfg["posts"])}


def queue_done(app, body: dict) -> tuple[int, dict]:
    ids = body.get("ids") if isinstance(body.get("ids"), list) else []
    results = []
    for cid in [str(x) for x in ids][:100]:
        ok, msg = postdesk.handle_action(app, cid, {"action": "done"}, str(body.get("source") or SOURCE)[:40])
        results.append({"id": cid, "ok": ok, "message": msg})
    return 200, {"ok": all(r["ok"] for r in results), "results": results}


# -- streamers ------------------------------------------------------------------------------
def streamers(app) -> dict:
    """The Streamers page: who records, who waits, the owner's controls and what feedback does."""
    conn = app.conn()
    cfg = app.cfg
    now = time.time()
    rows = conn.execute("SELECT * FROM channels WHERE enabled=1 ORDER BY cfg_order").fetchall()
    prefs = control.load(conn)
    tab = taste.table(conn, cfg)
    run = db.active_run(conn)
    cov = eligibility.coverage_since(conn, run["started_at"] if run else now - 86400, now)
    clips = {r[0]: r[1] for r in conn.execute(
        "SELECT login, COUNT(*) FROM candidates WHERE status='ready' AND preset='short' AND created_at>? GROUP BY login",
        (now - 86400,))}
    recording = [r["login"] for r in rows if r["desired_capture"]]
    cats = watch.categories_by_login(conn)
    default = watch.default_category(conn)
    meas = layout.latest(conn)
    asked = {r["login"]: r["reason"] for r in conn.execute("SELECT login, reason FROM layout_requests")}
    base = int(cfg["budget"]["per_channel_per_hour"])
    floor = float(cfg["taste"]["backfill_min_factor"])
    prof = profiles.view(conn)
    out = []
    for r in rows:
        login = r["login"]
        p = prefs.get(login, {})
        t = tab.get(login, {"approved": 0, "rejected": 0, "factor": 1.0})
        state = r["state"] or ""
        budget = taste.channel_budget(base, t["factor"])
        picked = bool(p.get("swap_in") and p["swap_in"] == r["stream_id"])
        skipped = bool(p.get("skip") and p["skip"] == r["stream_id"])
        m = meas.get(login)
        frame = app.media_url(Path(m["frame"])) if m and m.get("frame") and Path(m["frame"]).exists() else None
        out.append({
            "login": login, "name": r["resolved_name"] or r["display"] or login, "state": state,
            "state_label": streamerdesk.state_label(state, r["game_name"] if r["live"] else None),
            "tone": "on" if state in ("recording", "starting") else "wait" if state == "waiting_capacity" else "",
            "live": bool(r["live"]), "viewers": r["viewers"] or 0, "title": (r["title"] or "") if r["live"] else "",
            "mode": p.get("mode") or "auto", "picked": picked, "skipped": skipped,
            "covered_s": cov.get(login, 0), "clips_24h": clips.get(login, 0),
            "taste": {"approved": t["approved"], "rejected": t["rejected"], "factor": t["factor"], "budget": budget,
                      "audience": {"clips": t.get("audience_n", 0), "weight": t.get("audience_weight"),
                                   "share": t.get("audience_share", 0.0)},
                      "text": (f"You judged {t['approved']} good, {t['rejected']} bad"
                               + (f"; viewers: {t['audience_n']} posted clip{'s' if t['audience_n'] != 1 else ''}, "
                                  f"{round(100 * t['audience_weight'])} of 100" if t.get("audience_share") else "")
                               + f": up to {budget} clips an hour"
                               f"{'' if t['factor'] >= floor else ', no extra clips when the GPU is idle'}"
                               f"{', more recording time' if t['factor'] > 1 else ', less recording time' if t['factor'] < 1 else ''}")},
            "cam": streamerdesk.cam_text(cfg, login, m, now), "frame": frame, "asked": asked.get(login),
            "categories": cats.get(login) or ([dict(default, short=default["name"], tag="")] if default else []),
            "added": {"at": r["added_at"], "by": r["added_by"] or ""},
            "profile": prof.get(login) or {},
            "actions": {"swap": [o for o in recording if o != login] if state == "waiting_capacity" else [],
                        "skip": state in ("recording", "starting"), "clear": picked or skipped,
                        "measure": state in ("recording", "starting")},
        })
    s = taste.summary(conn)

    def top(counter) -> list[dict]:
        return [{"key": k, "label": taste.TAG_LABEL.get(k, k), "n": n} for k, n in counter.most_common(6)]

    removing = [{"login": r["login"], "name": r["resolved_name"] or r["display"] or r["login"], "since": r["removed_at"],
                 "time": app.ts(r["removed_at"], "%H:%M")} for r in watch.pending_removals(conn)]
    return {"streamers": out, "slots": int(cfg["capture"]["max_recordings"]), "used": len(recording),
            "removing": removing, "max_streamers": watch.MAX_STREAMERS, "default_category": default,
            "categories": watch.all_categories(conn), "setup": setup_view(app, conn),
            "poll_s": int(cfg["twitch"]["poll_interval_s"]),
            "modes": [{"key": k, "label": v, "hint": control.MODE_HINTS[k]} for k, v in control.MODES],
            "learned": {"n_good": s["n_good"], "n_bad": s["n_bad"], "good": top(s["good"]), "bad": top(s["bad"])}}


def streamer_action(app, body: dict) -> tuple[int, dict]:
    ok, msg = streamerdesk.handle(app, body, str(body.get("source") or SOURCE)[:40])
    return (200 if ok else 400), {"ok": ok, "message": msg}


def twitch_user(app, q: dict) -> tuple[int, dict]:
    """Check a Twitch account before adding it (Add streamer on the Streamers page)."""
    try:
        return 200, watch.lookup(app.conn(), app.helix(), _q(q, "login"))
    except Exception as exc:  # Twitch unreachable, token missing
        return 502, {"ok": False, "error": f"Twitch check failed ({type(exc).__name__}); try again in a minute"}


def twitch_categories(app, q: dict) -> tuple[int, dict]:
    """Twitch category search for the category picker: an exact name first, then Twitch's matches."""
    text = " ".join(_q(q, "q").split())[:60]
    if len(text) < 2:
        return 200, {"categories": []}
    try:
        h = app.helix()
        found = h.games_by_name([text]) + h.search_categories(text)
    except Exception as exc:
        return 502, {"error": f"Twitch search failed ({type(exc).__name__}); try again in a minute"}
    seen, out = set(), []
    for g in found:
        if g.get("id") and g["id"] not in seen:
            seen.add(g["id"])
            out.append({"id": g["id"], "name": g.get("name") or "", "box_art": box_art(g.get("box_art_url"), 60, 80)})
    return 200, {"categories": out[:10]}


def box_art(url: str | None, w: int, h: int) -> str:
    """Twitch's box art URL template ({width}x{height}) at a size; "" when Twitch gave none."""
    return (url or "").replace("{width}", str(w)).replace("{height}", str(h))


TOP_TTL_S = 1800
_top: dict = {}


def twitch_top(app) -> tuple[int, dict]:
    """Twitch's top categories right now with their box art (the category picker's grid), kept for
    half an hour: the order barely moves and every open picker would ask Twitch again."""
    now = time.time()
    if _top and now - _top["t"] < TOP_TTL_S:
        return 200, {"categories": _top["categories"]}
    try:
        games = app.helix().top_games(48)
    except Exception as exc:  # Twitch unreachable, token missing: an older list beats none
        if _top:
            return 200, {"categories": _top["categories"]}
        return 502, {"error": f"Twitch top categories failed ({type(exc).__name__}); try again in a minute"}
    cats = [{"id": g["id"], "name": g.get("name") or "", "box_art": box_art(g.get("box_art_url"), 188, 250)}
            for g in games if g.get("id")]
    _top.update(t=now, categories=cats)
    return 200, {"categories": cats}


def removal_preview(app, login: str) -> dict | None:
    st = watch.removal_preview(app.conn(), app.cfg, login)
    if st is None:
        return None
    return {"login": st["login"], "clips": st["clips"], "posts": st["posts"], "posted": st["posted"],
            "rendering": st["in_progress"], "gb": st["gb"]}


def category_edit(app, cid: str, body: dict) -> tuple[int, dict]:
    """A category's short name and hashtag, or (action add / remove, login) who is recorded in it."""
    action = body.get("action")
    if action in ("add", "remove"):
        by = str(body.get("source") or SOURCE)[:40]
        login = str(body.get("login") or "")
        if action == "add":
            ok, msg = watch.join_category(app.conn(), app.cfg, login, cid, None, by)
        else:
            ok, msg = watch.leave_category(app.conn(), app.cfg, login, cid, by)
        return (200 if ok else 400), {"ok": ok, "message": msg}
    short = body.get("short")
    tag = body.get("tag")
    ok, msg = watch.edit_category(app.conn(), cid, None if short is None else str(short),
                                  None if tag is None else str(tag), str(body.get("source") or SOURCE)[:40])
    return (200 if ok else 400), {"ok": ok, "message": msg}


# -- status ---------------------------------------------------------------------------------
def status(app) -> dict:
    from .web import status_json

    conn = app.conn()
    st = status_json(app, conn)
    st["run_days"] = app.cfg["run"]["days"]
    st["timezone"] = app.cfg["run"]["timezone"]
    cats = watch.categories_by_login(conn)
    default = watch.default_category(conn)
    prof = profiles.view(conn)
    prefs = control.load(conn)
    rows = {r["login"]: r for r in conn.execute("SELECT login, display, resolved_name, title FROM channels")}
    for ch in st["channels"]:
        r = rows.get(ch["login"])
        p = prof.get(ch["login"]) or {}
        ch["name"] = p.get("twitch_name") or (r["resolved_name"] or r["display"] if r else "") or ch["login"]
        ch["title"] = (r["title"] if r else "") or ""
        ch["label"] = streamerdesk.state_label(ch["state"], ch.get("game"))
        ch["categories"] = [c["name"] for c in cats.get(ch["login"]) or ([default] if default else [])]
        ch["record"] = ch["state"] in streamerdesk.RECORDABLE and (ch["state"] != "other_category" or bool(ch.get("game")))
        ch["priority"] = (prefs.get(ch["login"]) or {}).get("mode") == "favorite"
        ch["profile"] = p
    st["slots"] = streamerdesk.slots(app, conn)
    return st


def events(app, q: dict) -> dict:
    """Recent events in plain words for the Status page (eventlog.recent)."""
    conn = app.conn()
    names = {r["login"]: r["resolved_name"] or r["display"] or r["login"]
             for r in conn.execute("SELECT login, display, resolved_name FROM channels")}
    period = _q(q, "period", "all")
    seconds = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}.get(period)
    out = eventlog.recent(conn, app.cfg, app.ts, name=lambda l: names.get(l, l),
                          limit=max(1, min(300, int(_q(q, "limit", "80") or 80))),
                          routine=_q(q, "routine", "0") == "1", group=_q(q, "group", ""),
                          tone=_q(q, "tone", ""), login=_q(q, "login", ""),
                          since=time.time() - seconds if seconds else None, search=_q(q, "search", "")[:200])
    out["streamers"] = [{"value": key, "label": value} for key, value in sorted(names.items())]
    return out


# -- pilot review ------------------------------------------------------------------------------
def _dur(c) -> float:
    return ((c["refined_end"] or c["clamp_end"] or c["src_end"] or 0)
            - (c["refined_start"] or c["clamp_start"] or c["src_start"] or 0))


def _cand_card(app, c, rated: dict) -> dict:
    prefix = "" if c["preset"] == "short" else f"{c['preset']}_"
    return {"id": c["id"], "login": c["login"], "status": c["status"], "preset": c["preset"],
            "thumb": app.media_url(Path(c["dir"]) / f"{prefix}thumb.jpg") if c["status"] == "ready" and c["dir"] else "",
            "media_onset": c["media_onset"], "duration_s": round(_dur(c), 1), "peak_ratio": c["peak_ratio"],
            "verdict": rated.get(c["id"]), "badge": postdesk.VERDICT_BADGE.get(rated.get(c["id"]), rated.get(c["id"]))}


def review(app, q: dict) -> dict:
    """Pilot review: today's random review set and all candidates by status and streamer."""
    from .web import run_day

    conn = app.conn()
    status_ = _q(q, "status", "ready")
    login = _q(q, "channel")
    run, day = run_day(conn)
    rated = {r["target_id"]: r["verdict"] for r in conn.execute(
        "SELECT target_id, verdict FROM reviews WHERE kind='candidate' ORDER BY t")}
    sql, args = "SELECT * FROM candidates WHERE status=?", [status_]
    if login:
        sql += " AND login=?"
        args.append(login)
    cands = conn.execute(sql + " ORDER BY created_at DESC LIMIT 120", args).fetchall()
    sample = None
    if run and day:
        samp = conn.execute("SELECT * FROM candidates WHERE daily_sample=? AND run_id=? ORDER BY media_onset",
                            (day, run["run_id"])).fetchall()
        sample = {"day": day, "done": sum(1 for c in samp if c["id"] in rated), "total": len(samp),
                  "items": [_cand_card(app, c, rated) for c in samp]}
    return {"sample": sample, "items": [_cand_card(app, c, rated) for c in cands], "statuses": REVIEW_STATUSES,
            "logins": [r[0] for r in conn.execute("SELECT DISTINCT login FROM candidates ORDER BY login")],
            "filters": {"status": status_, "channel": login}}


def candidate(app, cid: str, q: dict | None = None) -> dict | None:
    """The clip review page: video and files, rating history, transcript, chat and details."""
    conn = app.conn()
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None:
        return None
    d = Path(c["dir"]) if c["dir"] else Path("/nonexistent")
    prefix = "" if c["preset"] == "short" else f"{c['preset']}_"
    vid = d / f"{prefix}portrait.mp4"
    files = None
    if vid.exists():
        files = {"video": app.media_url(vid), "clean": app.media_url(d / f"{prefix}portrait_clean.mp4"),
                 "srt": app.media_url(d / f"{prefix}captions.srt"), "post_text": app.media_url(d / f"{prefix}post.txt"),
                 "snippet": app.media_url(d / "snippet.mp4"), "thumb": app.media_url(d / f"{prefix}thumb.jpg")}
    prev = conn.execute("SELECT * FROM reviews WHERE target_id=? AND kind='candidate' ORDER BY t DESC", (cid,)).fetchall()
    login = _q(q or {}, "channel")
    nxt = conn.execute("SELECT id FROM candidates WHERE status='ready' AND created_at<? AND (?='' OR login=?) "
                       "ORDER BY created_at DESC LIMIT 1", (c["created_at"], login, login)).fetchone()
    newer = conn.execute("SELECT id FROM candidates WHERE status='ready' AND created_at>? AND (?='' OR login=?) "
                         "ORDER BY created_at ASC LIMIT 1", (c["created_at"], login, login)).fetchone()
    tw = topclips.info(c)
    made = ([("Twitch top clip", f"\"{tw.get('title', '')}\", {tw.get('views', 0)} views, rank {tw.get('rank')}, "
                                 f"clipped by {tw.get('clipped_by') or 'a viewer'}: {tw.get('url', '')}")] if tw else
            [("Chat onset / peak / end", f"{app.ts(c['chat_onset'])} / {app.ts(c['chat_peak'])} / {app.ts(c['chat_end'])}"),
             ("Peak", f"x{c['peak_ratio']} ({c['peak_capped']} msgs, {c['peak_unique']} chatters; baseline "
                      f"{c['baseline_capped'] or 0:.1f} / {c['baseline_unique'] or 0:.1f})"),
             ("Chat to video offset", f"{c['latency_offset'] or 0:.1f}s")])
    details = [("Channel", c["login"]), ("Status", f"{c['status']} {c['status_reason'] or ''}".strip()), ("Preset", c["preset"]),
               *made,
               ("Original source", f"{app.ts(c['src_start'])} to {app.ts(c['src_end'])}"),
               ("Clamped", f"{app.ts(c['clamp_start'])} to {app.ts(c['clamp_end'])}"),
               ("Refined", f"{app.ts(c['refined_start'])} to {app.ts(c['refined_end'])}"),
               ("Flags", c["flags"] or ""), ("Run / config / revision", f"{c['run_id']} / {c['config_hash']} / {c['revision']}"),
               ("Timing", f"extract {c['extract_s']}s, ASR {c['asr_s']}s, render {c['render_s']}s, "
                          f"ready {((c['ready_at'] or 0) - (c['created_at'] or 0)):.0f}s after detection"),
               ("Error", c["error"] or "")]
    ev = _evidence(d, prefix)
    return {
        "id": c["id"], "login": c["login"], "status": c["status"], "status_reason": c["status_reason"] or "",
        "preset": c["preset"], "media_onset": c["media_onset"], "duration_s": round(_dur(c), 1),
        "files": files, "purged_at": c["purged_at"], "purge_note": c["purge_note"] or "",
        "transcript": ev.get("transcript", ""), "caption_text": ev.get("caption_text", ""),
        "chat": _chat(d, app), "reviews": [_review_json(r) for r in prev],
        "tags": _tag_lists(set(_jl(prev[0]["reasons"], [])) if prev else set()),
        "next": nxt["id"] if nxt else None, "newer": newer["id"] if newer else None,
        "story": bool(c["preset"] == "short" and c["snippet_t0"] and not topclips.is_top(c)),
        "has_post": conn.execute("SELECT 1 FROM posts WHERE candidate_id=?", (cid,)).fetchone() is not None,
        "details": [{"label": k, "value": str(v)} for k, v in details], "opened_at": time.time(),
    }


def save_review(app, target: str, kind: str, verdict: str, reasons: list, note: str, opened: float | None) -> bool:
    """One rating from the pilot review (kind 'candidate') or the miss check (kind 'eval');
    shared by the classic forms and the app."""
    conn = app.conn()
    if verdict not in ("accept", "reject", "unsure", "missed", "nothing"):
        return False
    seconds = round(time.time() - opened, 1) if opened else None
    reasons = [str(x) for x in (reasons if isinstance(reasons, list) else [reasons] if reasons else [])]
    if kind == "candidate":
        taste.save_review(conn, target, verdict, reasons, note or "", "review", seconds)
        row = conn.execute("SELECT login FROM candidates WHERE id=?", (target,)).fetchone()
        if row:  # ratings count toward the streamer's taste too
            taste.rescore(conn, app.cfg, row["login"])
    else:
        conn.execute("INSERT INTO reviews(target_id,kind,t,verdict,reasons,note,seconds,page) VALUES(?,?,?,?,?,?,?,?)",
                     (target, kind, time.time(), verdict, json.dumps(reasons), (note or "")[:2000], seconds, "review"))
    return True


def candidate_review(app, cid: str, body: dict) -> tuple[int, dict]:
    if app.conn().execute("SELECT 1 FROM candidates WHERE id=?", (cid,)).fetchone() is None:
        return 404, {"ok": False, "message": "no such clip"}
    verdict = _q(body, "verdict")
    if verdict not in dict(taste.VERDICTS):
        return 400, {"ok": False, "message": "unknown verdict"}
    tags = body.get("tags") if isinstance(body.get("tags"), list) else []
    save_review(app, cid, "candidate", verdict, tags, _q(body, "note"), float(body.get("opened_at") or 0) or None)
    return 200, {"ok": True, "message": postdesk.VERDICT_LABEL.get(verdict, verdict),
                 "candidate": candidate(app, cid, body.get("filters") if isinstance(body.get("filters"), dict) else {})}


def story(app, cid: str) -> tuple[int, dict]:
    from .worker import Worker

    w = Worker.__new__(Worker)
    w.cfg, w.conn = app.cfg, app.conn()
    try:
        new_id = w.enqueue_story(cid)
    except ValueError as exc:
        return 400, {"ok": False, "message": str(exc)}
    db.event(app.conn(), "story_requested", detail={"parent": cid})
    return 200, {"ok": True, "message": "story version queued", "id": new_id}


# -- miss check -----------------------------------------------------------------------------
def evals(app) -> dict:
    conn = app.conn()
    rated = {r["target_id"]: r["verdict"] for r in conn.execute(
        "SELECT target_id, verdict FROM reviews WHERE kind='eval' ORDER BY t")}
    rows = conn.execute("SELECT * FROM eval_windows WHERE COALESCE(status,'')<>'removed' ORDER BY created_at DESC LIMIT 100")
    items = [{"id": e["id"], "login": e["login"], "t_start": e["t_start"], "time": app.ts(e["t_start"]),
              "verdict": rated.get(e["id"])} for e in rows]
    return {"items": items, "rated": sum(1 for i in items if i["verdict"]), "timezone": app.cfg["run"]["timezone"]}


def eval_detail(app, eid: str) -> dict | None:
    conn = app.conn()
    e = conn.execute("SELECT * FROM eval_windows WHERE id=?", (eid,)).fetchone()
    if e is None:
        return None
    vid = Path(e["dir"]) / "window.mp4" if e["dir"] else None
    last = conn.execute("SELECT * FROM reviews WHERE kind='eval' AND target_id=? ORDER BY t DESC LIMIT 1", (eid,)).fetchone()
    nxt = conn.execute("SELECT e.id FROM eval_windows e WHERE COALESCE(e.status,'')<>'removed' AND e.id<>? AND NOT EXISTS "
                       "(SELECT 1 FROM reviews r WHERE r.kind='eval' AND r.target_id=e.id) ORDER BY e.created_at DESC LIMIT 1",
                       (eid,)).fetchone()
    return {"id": e["id"], "login": e["login"], "t_start": e["t_start"], "time": app.ts(e["t_start"]),
            "video": app.media_url(vid) if vid and vid.exists() else None, "rule": e["sample_rule"] or "",
            "last": {"verdict": last["verdict"], "note": last["note"] or "", "t": last["t"]} if last else None,
            "next": nxt["id"] if nxt else None, "opened_at": time.time()}


def eval_review(app, eid: str, body: dict) -> tuple[int, dict]:
    if app.conn().execute("SELECT 1 FROM eval_windows WHERE id=?", (eid,)).fetchone() is None:
        return 404, {"ok": False, "message": "no such window"}
    verdict = _q(body, "verdict")
    if verdict not in ("missed", "nothing", "unsure"):
        return 400, {"ok": False, "message": "unknown verdict"}
    save_review(app, eid, "eval", verdict, [], _q(body, "note"), float(body.get("opened_at") or 0) or None)
    return 200, {"ok": True, "message": "saved", "window": eval_detail(app, eid)}


# -- reports --------------------------------------------------------------------------------
def _report_summary(p: Path) -> dict | None:
    """The headline of a pilot report's JSON file for the list: title, period, health and how many
    chat spikes became clips. None when it is not a report or cannot be read."""
    try:
        d = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(d, dict) or "period" not in d:
        return None
    period, health = d.get("period") or {}, d.get("health_at_generation") or {}
    g = (d.get("candidates") or {}).get("global") or {}
    return {"title": d.get("title", ""), "start": period.get("start"), "end": period.get("end"),
            "generated_at": d.get("generated_at"), "ok": health.get("ok"), "problems": len(health.get("problems") or []),
            "triggered": g.get("triggered"), "ready": g.get("ready"), "accepted": g.get("accepted"),
            "rejected": g.get("rejected")}


def reports(app) -> dict:
    root = app.reports_root
    items = []
    if root.exists():
        for p in sorted(root.rglob("*"), reverse=True):
            if p.is_file() and p.suffix in (".md", ".json", ".html"):
                rel = p.relative_to(root).as_posix()
                item = {"path": rel, "folder": rel.rsplit("/", 1)[0] if "/" in rel else "", "name": p.name,
                        "kind": p.suffix[1:], "size": p.stat().st_size, "mtime": p.stat().st_mtime,
                        "url": "/reports/" + urllib.parse.quote(rel)}
                if p.suffix == ".json" and p.stat().st_size < 2_000_000:
                    item["summary"] = _report_summary(p)
                items.append(item)
    return {"items": items}


# -- routing --------------------------------------------------------------------------------
def route(app, method: str, path: str, q: dict, body: dict | None = None) -> tuple[int, dict]:
    """(HTTP status, JSON object) for /api/<...>. `q` is the parsed query string, `body` the
    parsed JSON body of a POST."""
    from . import server_config
    app = copy.copy(app)
    app.cfg = server_config.effective(app.conn(), app.cfg)
    body = body or {}
    parts = [urllib.parse.unquote(x) for x in path[len("/api/"):].strip("/").split("/")]
    head, rest = parts[0], parts[1:]
    if method == "GET":
        if head == "today" and not rest:
            return 200, today(app)
        if head == "status" and not rest:
            return 200, status(app)
        if head == "events" and not rest:
            return 200, events(app, q)
        if head == "posts" and not rest:
            return 200, posts_list(app, q)
        if head == "posts" and len(rest) == 1:
            got = post_detail(app, rest[0], q)
            return (200, got) if got else (404, {"error": "not found"})
        if head == "feedback" and not rest:
            return 200, postdesk.api_feedback(app, q)
        if head == "queue" and not rest:
            return 200, queue(app)
        if head == "settings" and not rest:
            return 200, settings_view(app)
        if head == "models" and not rest:
            return 200, models.view(app.conn(), app.cfg)
        if head == "streamers" and not rest:
            return 200, streamers(app)
        if head == "streamers" and len(rest) == 2 and rest[1] == "removal":
            got = removal_preview(app, rest[0])
            return (200, got) if got else (404, {"error": "not found"})
        if head == "twitch" and rest == ["user"]:
            return twitch_user(app, q)
        if head == "twitch" and rest == ["categories"]:
            return twitch_categories(app, q)
        if head == "twitch" and rest == ["top"]:
            return twitch_top(app)
        if head == "twitch" and rest == ["login"]:
            return 200, app.login_flow().status()
        if head == "review" and not rest:
            return 200, review(app, q)
        if head == "candidates" and len(rest) == 1:
            got = candidate(app, rest[0], q)
            return (200, got) if got else (404, {"error": "not found"})
        if head == "eval" and not rest:
            return 200, evals(app)
        if head == "eval" and len(rest) == 1:
            got = eval_detail(app, rest[0])
            return (200, got) if got else (404, {"error": "not found"})
        if head == "reports" and not rest:
            return 200, reports(app)
        if head == "results" and not rest:
            return 200, results(app, q)
        if head == "scout" and not rest:
            return 200, scout_page(app, q)
        if head == "edit" and len(rest) == 1:
            got = edit_get(app, rest[0])
            return (200, got) if got else (404, {"error": "not found"})
        if head == "edit" and len(rest) == 2 and rest[1] == "timeline":
            got = edit_timeline(app, rest[0])
            return (200, got) if got else (404, {"error": "not found"})
    elif method == "POST":
        if head == "posts" and len(rest) == 1:
            return post_action(app, rest[0], body)
        if head == "posts" and len(rest) == 2 and rest[1] == "stats":
            return stats_action(app, rest[0], body)
        if head == "posts" and len(rest) == 3 and rest[1:] == ["stats", "read"]:
            return stats_read(app, rest[0], body)
        if head == "queue" and rest == ["done"]:
            return queue_done(app, body)
        if head == "models" and not rest:
            return models.handle(app.conn(), app.cfg, body, SOURCE)
        if head == "autopost" and not rest:
            return autopost_save(app, body)
        if head == "automation" and not rest:
            conn = app.conn()
            ok, msg = automation.save(conn, app.cfg, body, SOURCE)
            return (200 if ok else 400), {"ok": ok, "message": msg, "automation": automation.settings(conn, app.cfg)}
        if head == "settings" and not rest:
            return settings_save(app, body)
        if head == "streamers" and not rest:
            return streamer_action(app, body)
        if head == "twitch" and rest == ["login"]:
            return twitch_login(app, body)
        if head == "scout" and not rest:
            return scout_action(app, body)
        if head == "edit" and len(rest) == 1:
            return edit_action(app, rest[0], body)
        if head == "categories" and len(rest) == 1:
            return category_edit(app, rest[0], body)
        if head == "candidates" and len(rest) == 2 and rest[1] == "review":
            return candidate_review(app, rest[0], body)
        if head == "candidates" and len(rest) == 2 and rest[1] == "story":
            return story(app, rest[0])
        if head == "eval" and len(rest) == 2 and rest[1] == "review":
            return eval_review(app, rest[0], body)
    return 404, {"error": "not found"}
