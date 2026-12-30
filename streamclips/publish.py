"""Posting on Instagram and Facebook through Meta's official API: what both platforms share.

Each platform keeps its state in posts.posted[<platform>]:
  {"state": "queued" | "publishing" | "done" | "failed", "at", "by", "url", "id", "error", "attempts"}
Entries without "state" are manual "Posted on ..." marks and count as done. The upload itself is
in instagram.py and facebook.py (publish_post); this module decides what goes out when.

What goes out when (step(), called by the posts service, one post per tick and platform):
  - the owner's "Publish to ... now" first, at once
  - with <platform>.auto_publish "approved" (or "all": also the 18:00 auto-picks), every planned
    post whose slot has passed, the earliest first, at least min_gap_min apart, up to
    max_overdue_h late, max_attempts tries, retry_after_min apart after a failure (the last
    value repeats). Posting while away (autopost.py) makes it "all" for
    its platforms while it is on. A post that was Done (posted on TikTok by hand) or
    already went out on the other platform still goes out: posts.planned_as remembers whether it
    was approved or auto-picked.
An auto-picked post, which nobody looked at, also needs a clear nudity check of its video
(safety.py); without one it waits.
pending() says whether a platform would still post a clip, so clean-up keeps its video until then.
The owner hears about failures on Discord (notify.py): when a post will not go out by itself any
more, and with notify.events also each failed try and each post that went out.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import automation, autopost, db, notify, safety

log = logging.getLogger("clips.publish")
PLATFORMS = ("instagram", "facebook")
LABELS = {"instagram": "Instagram", "facebook": "Facebook"}
WHERE = {"instagram": "Instagram profile", "facebook": "Facebook Page"}
AUTO_MODES = {"off": (), "approved": ("approved",), "all": ("approved", "auto_picked")}
PLANNED = ("approved", "auto_picked", "posted")  # = posts.PLANNED (posts imports the publishers)


def _posted(posted_json) -> dict:
    try:
        p = json.loads(posted_json or "{}") if isinstance(posted_json, str) else (posted_json or {})
    except json.JSONDecodeError:
        return {}
    return p if isinstance(p, dict) else {}


def entry(posted_json, key: str) -> dict | None:
    e = _posted(posted_json).get(key)
    if not isinstance(e, dict):
        return None
    return dict(e, state="done") if "state" not in e else e


def set_entry(conn, cid: str, key: str, value: dict, **post_fields) -> None:
    row = conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    posted = _posted(row["posted"] if row else None)
    posted[key] = value
    db.update(conn, "posts", "candidate_id", cid, posted=json.dumps(posted), updated_at=time.time(), **post_fields)


def planned_as(row) -> str | None:
    """approved or auto_picked: what the post was before it became posted (Done, a platform)."""
    st = row["status"]
    if st in ("approved", "auto_picked"):
        return st
    try:
        return row["planned_as"]
    except (KeyError, IndexError):
        return None


def posted_fields(conn, cid: str, by: str, now: float) -> dict:
    """Post fields for "it is posted now", keeping in planned_as what it was planned as."""
    row = conn.execute("SELECT status, planned_as FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    return {"status": "posted", "status_by": by, "status_at": now, "planned_as": planned_as(row) if row else None}


def ready(cfg, key: str) -> bool:
    from . import facebook, instagram  # they import this module

    return (instagram if key == "instagram" else facebook).ready(cfg)


def request_publish(conn, cid: str, by: str, key: str) -> tuple[bool, str]:
    """Owner pressed "Publish to ... now": the posts service picks it up within a minute."""
    row = conn.execute("SELECT status, posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    if row is None or row["status"] not in PLANNED:
        return False, "approve the post first"
    e = entry(row["posted"], key) or {}
    if e.get("state") in ("done", "publishing", "queued"):
        return False, f"already {e['state']} on {LABELS[key]}"
    set_entry(conn, cid, key, {"state": "queued", "at": time.time(), "by": by, "attempts": int(e.get("attempts") or 0)})
    return True, f"queued for {LABELS[key]}; it goes out within a minute or two"


def recover_interrupted(conn, key: str, cfg=None) -> None:
    """A publish cut off by a restart may or may not have reached the platform: never retry it blindly."""
    for r in conn.execute("SELECT candidate_id, posted FROM posts WHERE posted LIKE '%\"publishing\"%'").fetchall():
        e = entry(r["posted"], key) or {}
        if e.get("state") == "publishing":
            err = f"interrupted by a restart; check the {WHERE[key]} before trying again"
            set_entry(conn, r["candidate_id"], key, dict(e, state="failed", attempts=99, error=err))
            if cfg is not None:
                tell_failed(conn, cfg, key, r["candidate_id"], err, None)


def _slot_time(row, tz) -> datetime | None:
    if not row["plan_day"] or not row["slot"]:
        return None
    try:
        return datetime.strptime(f"{row['plan_day']} {row['slot']}", "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError:
        return None


def due(rows: list[dict], now: datetime, pcfg: dict, last_auto: float, key: str) -> tuple[dict | None, str]:
    """Next post to publish on one platform: owner requests first, then (auto mode) the earliest
    planned post whose slot has passed. `rows` are posts rows as dicts with plan_day, slot,
    status, planned_as (optional) and posted."""
    queued = [r for r in rows if (entry(r["posted"], key) or {}).get("state") == "queued"]
    if queued:
        return min(queued, key=lambda r: (entry(r["posted"], key) or {}).get("at", 0)), "owner"
    statuses = AUTO_MODES.get(pcfg.get("auto_publish", "off"), ())
    if not statuses or now.timestamp() - last_auto < float(pcfg["min_gap_min"]) * 60:
        return None, ""
    cands = []
    for r in rows:
        if planned_as(r) not in statuses:
            continue
        e = entry(r["posted"], key) or {}
        if e.get("state") in ("done", "publishing") or int(e.get("attempts") or 0) >= int(pcfg["max_attempts"]):
            continue
        at = _slot_time(r, now.tzinfo)
        if at is None:
            continue
        age_h = (now - at).total_seconds() / 3600
        if 0 <= age_h <= float(pcfg["max_overdue_h"]):
            cands.append((at, r))
    if not cands:
        return None, ""
    return min(cands, key=lambda x: x[0])[1], "auto"


def pending(cfg, row, now: float | None = None, modes: dict[str, str] | None = None) -> list[str]:
    """Platforms that would still post this clip: asked for or publishing, or automatic posting
    with its slot ahead or not too long past and tries left. Clean-up keeps the video until then.
    `modes` is autopost.modes() (auto_publish as it applies now); without it, the config's."""
    now = now or time.time()
    out = []
    tz = ZoneInfo(cfg["run"]["timezone"])
    for key in PLATFORMS:
        if not ready(cfg, key):
            continue
        pcfg = cfg[key]
        mode = (modes or {}).get(key) or pcfg.get("auto_publish", "off")
        e = entry(row["posted"], key) or {}
        if e.get("state") in ("queued", "publishing"):
            out.append(key)
            continue
        if e.get("state") == "done" or planned_as(row) not in AUTO_MODES.get(mode, ()):
            continue
        if int(e.get("attempts") or 0) >= int(pcfg["max_attempts"]):
            continue
        at = _slot_time(row, tz)
        if at is not None and (now - at.timestamp()) / 3600 <= float(pcfg["max_overdue_h"]):
            out.append(key)
    return out


def retry_wait_s(pcfg: dict, attempts: int) -> float:
    """Pause after the attempts-th failed try: retry_after_min[attempts-1], the last value repeating."""
    waits = [float(x) for x in (pcfg.get("retry_after_min") or [30])]
    return 60 * waits[min(max(attempts, 1), len(waits)) - 1]


# -- Discord messages (notify.py); they never raise ---------------------------------------
def _when(row, cfg) -> str:
    at = _slot_time(row, ZoneInfo(cfg["run"]["timezone"])) if row is not None else None
    return f" planned for {at.strftime('%a %H:%M')}" if at else ""


def _post(conn, cid: str):
    return conn.execute("SELECT p.candidate_id, p.status, p.planned_as, p.plan_day, p.slot, p.posted, c.login "
                        "FROM posts p LEFT JOIN candidates c ON c.id = p.candidate_id WHERE p.candidate_id=?",
                        (cid,)).fetchone()


def _others(row, key: str) -> str:
    out = []
    for k in PLATFORMS:
        e = entry(row["posted"], k) if k != key else None
        if e:
            out.append(f"{LABELS[k]}: {'posted' if e['state'] == 'done' else e['state']}")
    return f" ({', '.join(out)})" if out else ""


def tell_failed(conn, cfg, key: str, cid: str, error: str, next_at: float | None) -> None:
    """A failed try: "failed" when nothing will try again by itself, else "retry"."""
    try:
        if not notify.wants(cfg, "retry" if next_at else "failed"):
            return
        row = _post(conn, cid)
        who = f"{row['login'] or 'clip'} clip{_when(row, cfg)}" if row is not None else cid
        e = (entry(row["posted"], key) or {}) if row is not None else {}
        n = int(e.get("attempts") or 0)
        tz = ZoneInfo(cfg["run"]["timezone"])
        if next_at:
            head = (f"**{LABELS[key]}: try {n} of {cfg[key]['max_attempts']} failed** for the {who}. "
                    f"Next try about {datetime.fromtimestamp(next_at, tz).strftime('%H:%M')}.")
        elif e.get("by") not in (None, "auto") and n < 99:
            head = f"**{LABELS[key]}: Publish now failed** for the {who}. Press it again to retry."
        else:
            tries = f"Tried {n} times, no more automatic tries." if n < 99 else ""
            head = f"**{LABELS[key]}: post failed** for the {who}. {tries}".rstrip()
        lines = [head + (_others(row, key) if row is not None else ""), f"{notify.short_error(error)}.",
                 f"`{error[:180]}`"]
        if notify.link(cfg, cid):
            lines.append(notify.link(cfg, cid))
        notify.send(cfg, "\n".join(lines))
    except Exception:  # noqa: BLE001
        log.exception("Discord message about %s failed", cid)


def tell_published(conn, cfg, key: str, cid: str) -> None:
    try:
        if not notify.wants(cfg, "published"):
            return
        row = _post(conn, cid)
        e = (entry(row["posted"], key) or {}) if row is not None else {}
        who = f"{row['login'] or 'clip'} clip{_when(row, cfg)}" if row is not None else cid
        tries = f" after {e['attempts']} tries" if int(e.get("attempts") or 1) > 1 else ""
        notify.send(cfg, f"Posted on {LABELS[key]}{tries}: the {who}. {e.get('url') or notify.link(cfg, cid)}".rstrip())
    except Exception:  # noqa: BLE001
        log.exception("Discord message about %s failed", cid)


def step(conn, cfg, key: str, state: dict, publish_fn) -> bool:
    """One posts-service tick for one platform: publish at most one due post. `state` keeps the
    backoff; publish_fn(conn, cfg, cid, by) uploads and raises the platform's error on failure."""
    from . import facebook, instagram

    if not automation.allowed(conn, "publishing", cfg) or not ready(cfg, key):
        return False
    pcfg = dict(cfg[key], auto_publish=autopost.auto_mode(autopost.state(conn), cfg, key))
    # a clip whose edit is still rendering waits for it (editor.py)
    rows = [dict(r) for r in conn.execute(
        f"SELECT candidate_id, status, planned_as, plan_day, slot, posted, safety, "
        f"(SELECT dir FROM candidates WHERE id=candidate_id) AS dir FROM posts WHERE status IN "
        f"({','.join('?' * len(PLANNED))}) AND candidate_id NOT IN (SELECT candidate_id FROM clip_edits WHERE state IN "
        f"('queued','rendering','undo','undoing'))", PLANNED)]
    if safety.enabled(cfg):  # nobody saw an auto-pick; a button press by the owner still goes through
        rows = [r for r in rows if planned_as(r) != "auto_picked" or (entry(r["posted"], key) or {}).get("state") == "queued"
                or safety.is_clear(r["safety"], r["dir"])]
    now = datetime.now(ZoneInfo(cfg["run"]["timezone"]))
    last_auto = float(db.meta_get(conn, f"{key}_last_auto", 0) or 0)
    row, why = due(rows, now, pcfg, last_auto, key)
    # after a failure, automatic posts pause; a button press by the owner always goes through
    if row is None or (why == "auto" and time.time() < state.get("backoff_until", 0)):
        return False
    by = (entry(row["posted"], key) or {}).get("by", "auto") if why == "owner" else "auto"
    cid = row["candidate_id"]
    try:
        publish_fn(conn, cfg, cid, by)
        db.meta_set(conn, f"{key}_error", None)
        if why == "auto":
            db.meta_set(conn, f"{key}_last_auto", time.time())
    except (instagram.InstagramError, facebook.FacebookError) as exc:
        db.meta_set(conn, f"{key}_error", {"t": time.time(), "candidate": cid, "error": str(exc)[:300]})
        after = conn.execute("SELECT status, planned_as, plan_day, slot, posted FROM posts WHERE candidate_id=?",
                             (cid,)).fetchone()
        attempts = int((entry(after["posted"], key) or {}).get("attempts") or 0) if after else 0
        again = after is not None and key in pending(cfg, after, modes={key: pcfg["auto_publish"]})
        # a post with tries left waits retry_after_min; after the last one the next post waits the shortest pause
        state["backoff_until"] = time.time() + retry_wait_s(cfg[key], attempts if again else 1)
        log.warning("%s publish failed for %s (try %d, %s): %s", LABELS[key], cid, attempts,
                    "tries again later" if again else "no more automatic tries", exc)
        next_at = None
        if again:
            at = _slot_time(after, now.tzinfo)
            next_at = max(state["backoff_until"], at.timestamp() if at else 0)
        tell_failed(conn, cfg, key, cid, str(exc), next_at)
        return True
    tell_published(conn, cfg, key, cid)
    return True
