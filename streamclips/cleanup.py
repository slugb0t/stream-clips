"""Clip clean-up: delete the large video files of clips nobody needs any more.

Always kept: thumbnail, captions, transcript, chat excerpt, metadata and post text (a few
hundred KB per clip), so pages, history and the taste signal keep working. Deleted:

  - Done on the post desk (posted by hand): the videos, right away
  - posted by the app (Instagram, Facebook) or marked "Posted on ...": after cleanup.posted_after_h
  - either way not while Instagram or Facebook would still post it by themselves (publish.pending)
  - rejected: after cleanup.rejected_after_h (time to change your mind)
  - drafts held back from the day's shortlist: after cleanup.held_after_h
  - never approved (drafts, no draft, deferred, failed): after cleanup.unreviewed_after_h
  - the source snippet and the re-render backup (portrait.prev.mp4), which are only needed to
    render again: after cleanup.source_after_h, unless a story version is being rendered or the
    post is approved or auto-picked (the clip editor can still switch its layout until Done)
  - with the videos: the clip editor's original and other-layout copies and its timeline thumbnails
Clips whose edit is rendering are left alone until it is finished.
Approved and auto-picked clips keep their videos until they are Done. Clips in a run's daily
review set, and clips rated on the Review page, keep everything until the run ends plus
cleanup.keep_review_set_days (ratings given on the Posts page do not keep a clip). Webcam
measurement frames (media_root/layouts) go after layout.keep_days, except each streamer's newest.
A streamer taken off the list can be removed completely with remove_streamer().
Runs with retention (clips-retention.timer, every 10 minutes).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path

from . import autopost, db, editor, publish

log = logging.getLogger("clips.cleanup")

IN_FLIGHT = ("detected", "media_ready", "queued", "processing")
SOURCE = ("snippet.mp4", "portrait.prev.mp4")


def video_files(preset: str) -> list[str]:
    if preset != "short":
        return [f"{preset}_portrait.mp4", f"{preset}_portrait_clean.mp4"]
    return ["portrait.mp4", "portrait_clean.mp4", *editor.EXTRA_FILES]


def plan(c: dict, now: float, ccfg: dict, protected: bool = False, child_busy: bool = False) -> tuple[list[str], str | None]:
    """What to delete for one clip now: (file names in its folder, reason). The reason is set
    only for a full clean-up (videos gone), which marks the clip as cleaned up.
    `c` has the candidate's status, preset, ready_at, created_at and the post's p_status,
    p_status_at, p_posted; `held` is True for a draft left off the day's shortlist."""
    if c["status"] in IN_FLIGHT or protected:
        return [], None
    h = 3600.0

    def first(*vals) -> float:
        return next((v for v in vals if v is not None), now)

    born = first(c.get("ready_at"), c.get("created_at"))
    decided = first(c.get("p_status_at"))
    source = [] if c.get("preset", "short") != "short" or child_busy else list(SOURCE)
    full = video_files(c.get("preset", "short")) + source
    ps = c.get("p_status")
    if ps in ("approved", "auto_picked", "posted") and c.get("publish_pending"):
        return [], None  # Instagram or Facebook still posts it by itself
    if ps == "posted":
        try:
            posted = json.loads(c.get("p_posted") or "{}")
        except json.JSONDecodeError:
            posted = {}
        if "done" in posted:
            return full, "done"
        if now - decided >= float(ccfg["posted_after_h"]) * h:
            return full, "posted"
    elif ps == "rejected":
        if now - decided >= float(ccfg["rejected_after_h"]) * h:
            return full, "rejected"
    elif ps in ("drafting", "regen"):
        return [], None
    elif ps not in ("approved", "auto_picked"):
        held = bool(c.get("held")) and ps == "draft"
        after = float(ccfg.get("held_after_h", ccfg["unreviewed_after_h"]) if held else ccfg["unreviewed_after_h"])
        if now - born >= after * h:
            return full, "held_back" if held else "unreviewed"
    if now - born >= float(ccfg["source_after_h"]) * h and ps not in ("approved", "auto_picked"):
        return source, None
    return [], None


def _inside(root: Path, d: Path) -> bool:
    try:
        d.resolve().relative_to(root)
        return True
    except ValueError:
        return False


def _delete(d: Path, names: list[str], dry_run: bool) -> int:
    freed = 0
    for n in names:
        p = d / n
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if not dry_run:
            try:
                os.unlink(p)
            except OSError as exc:
                log.warning("could not delete %s: %s", p, exc)
                continue
        freed += size
    return freed


def _protected(conn, ccfg: dict, now: float) -> set[str]:
    keep = float(ccfg["keep_review_set_days"]) * 86400
    open_runs = {r["run_id"] for r in conn.execute("SELECT run_id, planned_end, ended_at FROM runs")
                 if now < (r["ended_at"] or r["planned_end"] or float("inf")) + keep}
    if not open_runs:
        return set()
    rows = conn.execute("SELECT id, run_id FROM candidates WHERE daily_sample IS NOT NULL OR id IN "
                        "(SELECT target_id FROM reviews WHERE kind='candidate' AND COALESCE(page,'review')='review')").fetchall()
    return {r["id"] for r in rows if r["run_id"] in open_runs}


def _layout_frames(root: Path, keep_days: float, now: float, dry_run: bool) -> int:
    """Delete webcam measurement frames older than keep_days, keeping each streamer's newest."""
    n = 0
    if not root.is_dir():
        return 0
    for d in root.iterdir():
        if not d.is_dir():
            continue
        frames = sorted(d.glob("*.jpg"), key=lambda f: f.stat().st_mtime)
        for f in frames[:-1]:
            if now - f.stat().st_mtime > keep_days * 86400:
                if not dry_run:
                    f.unlink(missing_ok=True)
                n += 1
    return n


def _rows(conn, where: str = "", args: tuple = ()) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT c.id, c.login, c.status, c.preset, c.parent_id, c.dir, c.ready_at, c.created_at, "
        "p.status AS p_status, p.status_at AS p_status_at, p.posted AS p_posted, p.planned_as AS p_planned_as, "
        "p.plan_day AS p_plan_day, p.slot AS p_slot "
        "FROM candidates c LEFT JOIN posts p ON p.candidate_id=c.id "
        f"WHERE c.purged_at IS NULL AND c.dir IS NOT NULL {where}", args)]


def _post_view(c: dict) -> dict:
    """The post fields publish.pending reads, from a _rows() row."""
    return {"status": c.get("p_status"), "planned_as": c.get("p_planned_as"), "posted": c.get("p_posted"),
            "plan_day": c.get("p_plan_day"), "slot": c.get("p_slot")}


def _shortlist_ids(conn) -> set[str] | None:
    """The clips on the daily shortlist (posts.refresh_shortlist), or None when it is off."""
    sl = db.meta_get(conn, "posts_shortlist")
    return set(sl["ids"]) if isinstance(sl, dict) and isinstance(sl.get("ids"), list) else None


def run(conn, cfg, dry_run: bool = False, now: float | None = None) -> dict:
    """Apply the policy to every clip. Returns counts and bytes (would be) freed."""
    ccfg = cfg["cleanup"]
    now = now or time.time()
    root = (Path(cfg["paths"]["media_root"]) / "candidates").resolve()
    protected = _protected(conn, ccfg, now) | editor.pending_ids(conn)
    busy = {r[0] for r in conn.execute(
        f"SELECT parent_id FROM candidates WHERE parent_id IS NOT NULL AND status IN ({','.join('?' * len(IN_FLIGHT))})",
        IN_FLIGHT)}
    stats: dict = {"bytes": 0, "clips": 0, "source_only": 0, "protected": len(protected), "by_reason": {}}
    on_list = _shortlist_ids(conn)
    modes = autopost.modes(conn, cfg, now)
    for c in _rows(conn):
        c["held"] = on_list is not None and c["id"] not in on_list
        c["publish_pending"] = bool(c.get("p_status") in publish.PLANNED
                                    and publish.pending(cfg, _post_view(c), now, modes))
        d = Path(c["dir"])
        if not _inside(root, d):
            continue
        names, reason = plan(c, now, ccfg, c["id"] in protected, c["id"] in busy)
        if not names and not reason:
            continue
        freed = _delete(d, names, dry_run)
        stats["bytes"] += freed
        if reason:
            stats["clips"] += 1
            stats["by_reason"][reason] = stats["by_reason"].get(reason, 0) + 1
            if not dry_run:
                db.update(conn, "candidates", "id", c["id"], purged_at=now, purge_note=reason)
        elif freed:
            stats["source_only"] += 1
    stats["gb"] = round(stats["bytes"] / 1e9, 2)
    stats["layout_frames"] = _layout_frames(Path(cfg["paths"]["media_root"]) / "layouts",
                                            float(cfg["layout"]["keep_days"]), now, dry_run)
    if not dry_run and (stats["clips"] or stats["bytes"]):
        db.event(conn, "cleanup", detail={k: v for k, v in stats.items() if k != "bytes"})
    return stats


def _rmtree(d: Path, dry_run: bool) -> int:
    """Delete a folder and everything in it; returns bytes (would be) freed."""
    if not d.is_dir():
        return 0
    size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
    if not dry_run:
        shutil.rmtree(d, ignore_errors=True)
    return size


def remove_streamer(conn, cfg, login: str, dry_run: bool = False, check_watched: bool = True) -> dict:
    """Everything of a streamer the owner no longer wants (Remove on the Streamers page, through
    watch.finish_removals, or `clips remove-streamer`). Their clips leave Posts, the queue,
    auto-picks, the review lists and the taste signal (database rows stay with status 'removed',
    so pilot history and reports still add up). Deleted: their clip folders, raw recording, chat
    archive, miss-check windows and webcam frames. Refused while they are still watched."""
    login = login.lower()
    if check_watched and conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        raise ValueError(f"{login} is still on the watch list: remove them on the Streamers page first")
    media = Path(cfg["paths"]["media_root"]).resolve()
    now = time.time()
    st = {"login": login, "clips": 0, "in_progress": 0, "posts": 0, "eval_windows": 0, "gb": 0.0}
    freed = 0
    # (clips watch.remove already took off the lists are 'removed' without purged_at: files still there)
    for r in conn.execute("SELECT id, status, dir FROM candidates WHERE login=? AND (status<>'removed' OR purged_at IS NULL)",
                          (login,)).fetchall():
        if r["status"] == "processing":  # the worker finishes it first; run again afterwards
            st["in_progress"] += 1
            continue
        if r["dir"] and _inside(media / "candidates", Path(r["dir"])):
            freed += _rmtree(Path(r["dir"]), dry_run)
        if not dry_run:
            conn.execute("UPDATE candidates SET status='removed', status_reason='streamer removed', "
                         "purged_at=COALESCE(purged_at, ?), purge_note='streamer removed' WHERE id=?", (now, r["id"]))
        st["clips"] += 1
    open_posts = ("draft", "drafting", "regen", "approved", "auto_picked")
    st["posts"] = conn.execute(f"SELECT COUNT(*) FROM posts WHERE login=? AND status IN ({','.join('?' * len(open_posts))})",
                               (login, *open_posts)).fetchone()[0]
    for r in conn.execute("SELECT id, dir FROM eval_windows WHERE login=? AND COALESCE(status,'')<>'removed'",
                          (login,)).fetchall():
        if r["dir"] and _inside(media, Path(r["dir"])):
            freed += _rmtree(Path(r["dir"]), dry_run)
        st["eval_windows"] += 1
    for sub in ("raw", "chat", "layouts"):
        d = media / sub / login
        if _inside(media / sub, d):
            freed += _rmtree(d, dry_run)
    st["gb"] = round(freed / 1e9, 2)
    if dry_run:
        return st
    conn.execute(f"UPDATE posts SET status='removed', status_by='owner', status_at=? WHERE login=? AND status IN "
                 f"({','.join('?' * len(open_posts))})", (now, login, *open_posts))
    conn.execute("UPDATE eval_windows SET status='removed' WHERE login=?", (login,))
    conn.execute("UPDATE chunks SET deleted=1, deleted_at=? WHERE login=? AND deleted=0", (now, login))
    conn.execute("UPDATE channels SET enabled=0, desired_capture=0 WHERE login=?", (login,))
    conn.execute("DELETE FROM layout_requests WHERE login=?", (login,))
    db.event(conn, "streamer_removed", login, st)
    return st


def purge_now(conn, cfg, cid: str, reason: str) -> int:
    """Delete one clip's videos and source now (Done on the post desk). Clips the run's review
    set protects are left for run() to clean up later. Returns bytes freed."""
    rows = _rows(conn, "AND c.id=?", (cid,))
    if not rows:
        return 0
    c = rows[0]
    root = (Path(cfg["paths"]["media_root"]) / "candidates").resolve()
    now = time.time()
    if c["id"] in _protected(conn, cfg["cleanup"], now) | editor.pending_ids(conn) or not _inside(root, Path(c["dir"])):
        return 0
    if c.get("p_status") in publish.PLANNED and publish.pending(cfg, _post_view(c), now, autopost.modes(conn, cfg, now)):
        return 0  # Instagram or Facebook still posts it; run() cleans up after that
    busy = conn.execute(f"SELECT 1 FROM candidates WHERE parent_id=? AND status IN ({','.join('?' * len(IN_FLIGHT))})",
                        (cid, *IN_FLIGHT)).fetchone()
    names = video_files(c["preset"] or "short") + ([] if busy or (c["preset"] or "short") != "short" else list(SOURCE))
    freed = _delete(Path(c["dir"]), names, False)
    db.update(conn, "candidates", "id", cid, purged_at=now, purge_note=reason)
    return freed
