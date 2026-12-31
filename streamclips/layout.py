"""Where each streamer's webcam is, so clips can show it on top of the gameplay.

Measured from the live recording by the caption model's vision (clips-posts owns the model):
  - when a stream or a recording starts, every layout.recheck_min minutes while recording, and
    when the worker or the owner asks (table layout_requests)
  - on a few frames seconds apart: the kind most frames agree on wins, its box is the median
  - kinds: webcam (a camera picture over the gameplay), avatar (a character standing in for the
    streamer), fullscreen_camera (camera only, no gameplay), none (gameplay only, break screen)
Every clip then checks its own frames (the worker, render_settings()): a webcam measurement only
counts for a clip if a face shows inside the box often enough. That catches a layout changed
mid-stream, or a streamer away from the desk: the clip falls back to the whole-stream layout
and asks for a new measurement. When a new measurement differs from the one before, recent
undecided clips of that stream are rendered again (reconcile()).

The model answers in coordinates from 0 to 1000, its own scale (asking for pixels gave mixed
answers in a test on 2026-11-20). Boxes are stored as [x, y, w, h] fractions of the frame.
"""

from __future__ import annotations

import base64
import json
import logging
import shutil
import statistics
import subprocess
import time
from collections import Counter
from pathlib import Path

from . import db, media

log = logging.getLogger("clips.layout")

KINDS = ("webcam", "avatar", "fullscreen_camera", "none")
KIND_LABEL = {"webcam": "Webcam", "avatar": "Avatar", "fullscreen_camera": "Camera only", "none": "No webcam"}
FRAME_W, FRAME_H = 1280, 720
CROP_W = 480

SYSTEM = "You locate overlays on frames of Twitch streams. Answer with JSON only."
USER = ("This is one frame of a Twitch stream of {what}. Find the streamer's webcam: the rectangle that shows "
        "the real person (or an avatar standing in for them) on top of the gameplay.\n"
        "kind: \"webcam\" (a camera picture of the streamer over the gameplay), \"avatar\" (a drawn or animated character "
        "standing in for the streamer), \"fullscreen_camera\" (the camera fills the frame, no gameplay visible), or \"none\" "
        "(gameplay only, or a break or loading screen).\n"
        "box: for webcam or avatar, the whole rectangle including its border, but not chat, alerts, the minimap or other "
        "overlays, as [left, top, right, bottom] in coordinates from 0 to 1000 across the width and height of the image. "
        "Otherwise [0, 0, 0, 0].")
SCHEMA = {"type": "object", "properties": {
    "kind": {"type": "string", "enum": list(KINDS)},
    "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
    "note": {"type": "string"}}, "required": ["kind", "box", "note"]}


# -- boxes ---------------------------------------------------------------------------------
def to_frac(box) -> list[float] | None:
    """[left, top, right, bottom] from 0 to 1000 -> [x, y, w, h] fractions, or None if implausible
    (too small to be a webcam, or more than 40 % of the frame)."""
    try:
        x1, y1, x2, y2 = (min(max(float(v), 0.0), 1000.0) / 1000 for v in box)
    except (TypeError, ValueError):
        return None
    w, h = x2 - x1, y2 - y1
    if w < 0.04 or h < 0.04 or w * h > 0.4:
        return None
    return [round(x1, 4), round(y1, 4), round(w, 4), round(h, 4)]


def iou(a, b) -> float:
    iw = max(0.0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    ih = max(0.0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def box_of(row: dict | None) -> list[float] | None:
    if not row or row.get("box") is None:
        return None
    return json.loads(row["box"]) if isinstance(row["box"], str) else list(row["box"])


def same(a: dict | None, b: dict | None) -> bool:
    """Same layout: same kind and, for a box, mostly the same place."""
    if not a or not b or a["kind"] != b["kind"]:
        return False
    if a["kind"] in ("webcam", "avatar"):
        return iou(box_of(a), box_of(b)) >= 0.6
    return True


def where(box) -> str:
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    v = "top" if cy < 0.34 else "bottom" if cy > 0.66 else "middle"
    h = "left" if cx < 0.34 else "right" if cx > 0.66 else "center"
    return f"{v} {h}"


# -- render settings -----------------------------------------------------------------------
def apply(base: dict, row: dict | None, lc: dict) -> dict:
    """The render settings for a clip under one measurement."""
    r = dict(base)
    if row is None:
        return r
    kind = row["kind"]
    if kind == "webcam" or (kind == "avatar" and lc["avatar_layout"] == "gameplay_facecam"):
        box = box_of(row)
        r["layout"], r["facecam"] = "gameplay_facecam", box
        if lc.get("fit_cam_height", True):  # the band takes the webcam's shape (16:9 source frames)
            aspect = (box[2] * 16) / (box[3] * 9)
            top = min(max(float(r["width"]) / aspect, float(lc["cam_height_min"])), float(lc["cam_height_max"]))
            r["facecam_height"] = int(top) // 2 * 2
        return r
    r.pop("facecam", None)
    r["layout"] = lc["avatar_layout"] if kind == "avatar" else "center_crop" if kind == "fullscreen_camera" else "fullwidth_blur"
    return r


def fallback(base: dict) -> dict:
    r = dict(base)
    r.pop("facecam", None)
    r["layout"] = "fullwidth_blur"
    return r


def signature(rcfg: dict) -> tuple:
    lay = rcfg.get("layout", rcfg.get("default_layout"))
    return (lay, tuple(rcfg["facecam"]) if lay == "gameplay_facecam" and rcfg.get("facecam") else None)


def same_signature(a: tuple, b: tuple) -> bool:
    if a[0] != b[0]:
        return False
    if a[1] is None or b[1] is None:
        return a[1] is None and b[1] is None
    return iou(a[1], b[1]) >= 0.8


def rendered_signature(meta: dict, base: dict) -> tuple:
    """What a clip was rendered with. Renders before 2026-11-20 did not record the box: they used
    the settings' box."""
    r = meta.get("render", {})
    lay = r.get("layout")
    box = r.get("facecam") or (base.get("facecam") if lay == "gameplay_facecam" else None)
    return (lay, tuple(box) if lay == "gameplay_facecam" and box else None)


def _row(r) -> dict | None:
    return dict(r) if r else None


def options(conn, login: str, stream_id: str | None, t: float) -> list[dict]:
    """Measurements that may describe the stream at time t, most likely first: the one before t
    while a clip has confirmed it at or after t, otherwise the next one after t first. A stream
    never measured gets the streamer's latest webcam measurement from another stream (the clip's
    face check decides whether it still fits)."""
    q = "SELECT * FROM layouts WHERE login=? AND stream_id=? AND error IS NULL AND kind IS NOT NULL"
    before = _row(conn.execute(q + " AND t<=? ORDER BY t DESC LIMIT 1", (login, stream_id, t)).fetchone())
    after = _row(conn.execute(q + " AND t>? ORDER BY t LIMIT 1", (login, stream_id, t)).fetchone())
    if not before and not after:
        other = _row(conn.execute("SELECT * FROM layouts WHERE login=? AND error IS NULL AND kind='webcam' "
                                  "ORDER BY measured_at DESC LIMIT 1", (login,)).fetchone())
        return [other] if other else []
    if before and after and same(before, after):
        return [before]
    if before and t <= (before["confirmed_until"] or before["t"]) + 1:
        return [x for x in (before, after) if x]
    return [x for x in (after, before) if x]


def request(conn, login: str, reason: str, min_gap_s: float = 120) -> bool:
    """Ask clips-posts to measure this streamer again (it does so while they are recording)."""
    row = conn.execute("SELECT t FROM layout_requests WHERE login=?", (login,)).fetchone()
    if row and time.time() - row["t"] < min_gap_s:
        return False
    conn.execute("INSERT INTO layout_requests(login,t,reason) VALUES(?,?,?) ON CONFLICT(login) DO UPDATE SET "
                 "t=excluded.t, reason=excluded.reason", (login, time.time(), reason[:200]))
    return True


def render_settings(conn, cfg, cand, check) -> tuple[dict, dict]:
    """(render settings, how they were chosen) for one clip. `check(box)` returns the share of the
    clip's frames with a face inside the box (None when it cannot tell)."""
    base = cfg.render_for(cand["login"])
    lc = cfg["layout"]
    if not lc.get("enabled", True) or base.get("auto_layout") is False:
        return base, {"from": "settings"}
    t = cand["media_onset"] or cand["created_at"] or time.time()
    opts = options(conn, cand["login"], cand["stream_id"], t)
    need = float(lc["min_face_share"])

    def verified(box) -> tuple[bool, float | None]:
        try:
            share = check(box)
        except Exception as exc:  # noqa: BLE001  (cannot tell: trust the measurement)
            log.warning("%s: face check failed: %s", cand["id"], exc)
            share = None
        return share is None or share >= need, share

    # A webcam measurement is checked against the clip's own frames, so it goes first; the
    # others (avatar, camera only, none) cannot be checked.
    failed = []
    for row in [o for o in opts if o["kind"] == "webcam"]:
        ok, share = verified(box_of(row))
        if ok:
            if t > (row["confirmed_until"] or row["t"]):
                conn.execute("UPDATE layouts SET confirmed_until=? WHERE id=?", (t, row["id"]))
            return apply(base, row, lc), {"from": "measured", "id": row["id"], "kind": "webcam", "face_share": share}
        failed.append({"id": row["id"], "face_share": share})
    for row in [o for o in opts if o["kind"] != "webcam"]:
        return apply(base, row, lc), {"from": "measured", "id": row["id"], "kind": row["kind"], "failed": failed}
    if not opts and base.get("layout") == "gameplay_facecam" and base.get("facecam"):
        ok, share = verified(base["facecam"])
        if ok:
            return base, {"from": "settings", "face_share": share}
        failed.append({"id": "settings", "face_share": share})
    if failed:
        request(conn, cand["login"], f"no face in the webcam box on clip {cand['id']}")
        return fallback(base), {"from": "fallback", "failed": failed}
    return base, {"from": "settings"}


# -- face check ----------------------------------------------------------------------------
def _crop_size(box) -> tuple[int, int]:
    h = int(CROP_W * (box[3] * 9) / (box[2] * 16)) // 2 * 2
    return CROP_W, min(max(h, 64), 960)


def _faces(crops, model: str) -> int:
    import mediapipe as mp
    import numpy as np
    from mediapipe.tasks.python import BaseOptions
    from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions, RunningMode

    opts = FaceLandmarkerOptions(base_options=BaseOptions(model_asset_path=model), running_mode=RunningMode.IMAGE,
                                 num_faces=1, min_face_detection_confidence=0.4)
    n = 0
    with FaceLandmarker.create_from_options(opts) as lm:
        for fr in crops:
            res = lm.detect(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(fr)))
            n += bool(res.face_landmarks)
    return n


def _crop_vf(box) -> str:
    x, y, w, h = box
    return f"crop=iw*{w}:ih*{h}:iw*{x}:ih*{y}"


def _crops(path: Path, times: list[float | None], box) -> list:
    """The box cut out of single frames (one quick seek each; None = the first frame)."""
    import numpy as np

    w, h = _crop_size(box)
    out = []
    for t in times:
        seek = ["-ss", f"{t:.3f}"] if t is not None else []
        p = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", *seek, "-i", str(path), "-frames:v", "1",
                            "-vf", f"{_crop_vf(box)},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           capture_output=True, timeout=60)
        if p.returncode == 0 and len(p.stdout) == w * h * 3:
            out.append(np.frombuffer(p.stdout, np.uint8).reshape(h, w, 3))
    return out


def face_share_clip(snippet: Path, a0: float, a1: float, box, model: str, n: int) -> float:
    """Share of n frames spread over the clip with a face inside the box."""
    n = max(n, 1)
    crops = _crops(snippet, [a0 + (i + 0.5) * (a1 - a0) / n for i in range(n)], box)
    return _faces(crops, model) / len(crops) if crops else 0.0


def face_share_images(images: list[Path], box, model: str) -> float:
    crops = [c for img in images for c in _crops(img, [None], box)]
    return _faces(crops, model) / len(crops) if crops else 0.0


# -- measuring (clips-posts) ---------------------------------------------------------------
def live_frames(conn, login: str, stream_id: str, work: Path, n: int, spacing: int = 3) -> list[tuple[float, Path]]:
    """Up to n frames from the newest recorded segments, `spacing` segments apart, newest first:
    (time, jpg)."""
    now = time.time()
    segs = media.load_segments(conn, login, stream_id, now - 300, now + 60)
    out = []
    for i, s in enumerate(segs[::-1][::spacing][:n]):
        raw = work / f"seg{i}.{'m4s' if s.init_len else 'ts'}"
        with open(s.chunk_path, "rb") as fh, open(raw, "wb") as o:
            if s.init_len:
                o.write(fh.read(s.init_len))
            fh.seek(s.off)
            o.write(fh.read(s.length))
        jpg = work / f"frame{i}.jpg"
        p = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(raw), "-frames:v", "1",
                            "-vf", f"scale={FRAME_W}:{FRAME_H}", "-q:v", "3", str(jpg)], capture_output=True, timeout=60)
        raw.unlink(missing_ok=True)
        if p.returncode == 0 and jpg.exists():
            out.append((s.pdt, jpg))
    return out


def what_of(game: dict | None) -> str:
    """The stream's category for the prompt: "the game Minecraft", "the category Just Chatting"."""
    if not game:
        return "a game"
    return f"the game {game['short']}" if game["game"] else f"the category {game['name']}"


def ask(llm, jpg: Path, what: str = "a game") -> dict:
    url = "data:image/jpeg;base64," + base64.b64encode(jpg.read_bytes()).decode()
    out = llm.chat_json(SYSTEM, USER.replace("{what}", what), SCHEMA, [url], temperature=0.1, max_tokens=200)
    kind = out.get("kind") if out.get("kind") in KINDS else None
    box = to_frac(out.get("box")) if kind in ("webcam", "avatar") else None
    if kind in ("webcam", "avatar") and box is None:
        kind = None  # a webcam without a usable box: no answer
    return {"kind": kind, "box": box, "raw": out.get("box"), "note": str(out.get("note", ""))[:300]}


def annotate(jpg: Path, box, out: Path) -> None:
    vf = (f"drawbox=x=iw*{box[0]}:y=ih*{box[1]}:w=iw*{box[2]}:h=ih*{box[3]}:color=lime:t=5" if box else "null")
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-i", str(jpg), "-vf", vf, "-q:v", "4", str(out)],
                   capture_output=True, timeout=60)


def _store(conn, login: str, stream_id: str, reason: str, **kw) -> dict:
    now = time.time()
    cols = {"login": login, "stream_id": stream_id, "reason": reason, "measured_at": now, "t": kw.pop("t", now), **kw}
    if isinstance(cols.get("box"), list):
        cols["box"] = json.dumps(cols["box"])
    cur = conn.execute(f"INSERT INTO layouts({','.join(cols)}) VALUES({','.join('?' * len(cols))})", tuple(cols.values()))
    row = dict(conn.execute("SELECT * FROM layouts WHERE id=?", (cur.lastrowid,)).fetchone())
    detail = {k: row[k] for k in ("id", "kind", "box", "face_share", "reason", "error") if row.get(k) is not None}
    db.event(conn, "layout_failed" if row.get("error") else "layout_measured", login, detail)
    return row


def measure(conn, cfg, llm, login: str, stream_id: str, reason: str) -> dict:
    """Measure one streamer's layout from the live recording; stores and returns the row (with
    `error` set when nothing usable came out). The model's own failures raise LLMUnavailable."""
    lc = cfg["layout"]
    root = Path(cfg["paths"]["media_root"]) / "layouts" / login
    work = root / "work"
    work.mkdir(parents=True, exist_ok=True)
    try:
        frames = live_frames(conn, login, stream_id, work, int(lc["frames"]))
        if not frames:
            return _store(conn, login, stream_id, reason, error="no recorded video to look at yet")
        from . import watch

        ch = conn.execute("SELECT game_id FROM channels WHERE login=?", (login,)).fetchone()
        what = what_of(watch.game_for(conn, cfg, ch["game_id"] if ch else None))
        answers = [(t, jpg, ask(llm, jpg, what)) for t, jpg in frames]
        votes = Counter(a["kind"] for _, _, a in answers if a["kind"])
        if not votes:
            return _store(conn, login, stream_id, reason, t=frames[0][0], error="no usable answer from the model",
                          note=json.dumps([a["raw"] for _, _, a in answers]))
        kind = votes.most_common(1)[0][0]
        mine = [(t, jpg, a) for t, jpg, a in answers if a["kind"] == kind]
        box = ([round(statistics.median(a["box"][i] for _, _, a in mine), 4) for i in range(4)]
               if kind in ("webcam", "avatar") else None)
        share = None
        if kind == "webcam":
            try:
                share = round(face_share_images([j for _, j, _ in mine], box, cfg["speaker"]["face_model"]), 2)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s: face check on the measured frames failed: %s", login, exc)
        frame = root / f"{int(time.time())}.jpg"
        annotate(mine[0][1], box, frame)
        return _store(conn, login, stream_id, reason, t=max(t for t, _, _ in mine), kind=kind, box=box, face_share=share,
                      frame=str(frame) if frame.exists() else None, note=mine[0][2]["note"],
                      votes=json.dumps(dict(votes)))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def due(conn, cfg, now: float | None = None) -> list[tuple[str, str, str]]:
    """(login, stream_id, reason) for recordings whose layout should be measured now."""
    lc = cfg["layout"]
    now = now or time.time()
    out = []
    for r in conn.execute("SELECT login, stream_id, rec_last_segment FROM channels WHERE enabled=1 AND desired_capture=1 "
                          "AND rec_state='recording' AND stream_id IS NOT NULL ORDER BY cfg_order").fetchall():
        if (r["rec_last_segment"] or 0) < now - 60:
            continue
        login = r["login"]
        last = conn.execute("SELECT * FROM layouts WHERE login=? ORDER BY measured_at DESC LIMIT 1", (login,)).fetchone()
        if last and last["error"] and now - last["measured_at"] < float(lc["retry_min"]) * 60:
            continue
        ok = conn.execute("SELECT * FROM layouts WHERE login=? AND error IS NULL ORDER BY measured_at DESC LIMIT 1",
                          (login,)).fetchone()
        started = conn.execute("SELECT MAX(started_at) FROM recordings WHERE login=?", (login,)).fetchone()[0] or 0
        req = conn.execute("SELECT t, reason FROM layout_requests WHERE login=?", (login,)).fetchone()
        if ok is None or ok["stream_id"] != r["stream_id"]:
            reason = "stream started"
        elif started > ok["measured_at"]:
            reason = "recording started"
        elif req and req["t"] > ok["measured_at"]:
            reason = req["reason"]
        elif now - ok["measured_at"] >= float(lc["recheck_min"]) * 60:
            reason = "regular check"
        else:
            continue
        out.append((login, r["stream_id"], reason))
    return out


def queue_rerender(conn, c, why: str, keep_previous: bool = False) -> None:
    d = Path(c["dir"])
    if keep_previous and (d / "portrait.mp4").exists():
        shutil.copy(d / "portrait.mp4", d / "portrait.prev.mp4")
    db.update(conn, "candidates", "id", c["id"], status="queued", status_reason="rerender", queued_at=time.time(),
              attempts=0, error=None)
    db.event(conn, "rerender", c["login"], {"id": c["id"], "previous_status": c["status"], "why": why})


def reconcile(conn, cfg, new: dict) -> int:
    """After a measurement that differs from the stream's previous one: render again the recent
    clips of that stream nobody decided on yet, from the last moment the old layout was
    confirmed, if they were rendered with a different layout. Returns clips queued."""
    lc = cfg["layout"]
    prev = _row(conn.execute("SELECT * FROM layouts WHERE login=? AND stream_id=? AND error IS NULL AND id<? "
                             "ORDER BY t DESC LIMIT 1", (new["login"], new["stream_id"], new["id"])).fetchone())
    if prev and same(prev, new):
        return 0
    since = (prev["confirmed_until"] or prev["t"]) if prev else 0.0
    base = cfg.render_for(new["login"])
    want = signature(apply(base, new, lc))
    rows = conn.execute(
        "SELECT c.* FROM candidates c LEFT JOIN posts p ON p.candidate_id=c.id WHERE c.login=? AND c.stream_id=? "
        "AND c.status='ready' AND c.preset='short' AND c.purged_at IS NULL AND c.media_onset>? AND c.created_at>? "
        "AND (p.status IS NULL OR p.status='draft') AND c.id NOT IN (SELECT candidate_id FROM clip_edits) "
        "ORDER BY c.media_onset DESC",
        (new["login"], new["stream_id"], since, time.time() - float(lc["reconcile_h"]) * 3600)).fetchall()
    n = 0
    for c in rows:
        if n >= int(lc["reconcile_max"]):
            break
        d = Path(c["dir"])
        try:
            meta = json.loads((d / "meta.json").read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not (d / "snippet.mp4").exists() or same_signature(rendered_signature(meta, base), want):
            continue
        queue_rerender(conn, c, f"layout measurement {new['id']}")
        n += 1
    if n:
        db.event(conn, "layout_rerender", new["login"], {"clips": n, "measurement": new["id"]})
    return n


def step(conn, cfg, llm, state: dict) -> bool:
    """One measurement if one is due (clips-posts loop). Returns True if it did work."""
    from .llm import LLMUnavailable

    if not cfg["layout"].get("enabled", True) or time.time() < state.get("backoff_until", 0):
        return False
    if not getattr(llm, "vision", True):  # the model cannot see frames: keep the last layouts, log once
        if not state.get("no_vision"):
            log.info("layout: the caption model has no vision (llm.vision), not measuring")
            state["no_vision"] = True
        return False
    jobs = due(conn, cfg)
    if not jobs:
        return False
    login, stream_id, reason = jobs[0]
    try:
        row = measure(conn, cfg, llm, login, stream_id, reason)
    except LLMUnavailable as exc:
        log.warning("layout: model unavailable, retrying in 5 minutes: %s", exc)
        state["backoff_until"] = time.time() + 300
        return False
    conn.execute("DELETE FROM layout_requests WHERE login=? AND t<=?", (login, row["measured_at"]))
    if not row.get("error"):
        reconcile(conn, cfg, row)
    return True


def latest(conn) -> dict[str, dict]:
    """login -> newest successful measurement."""
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT * FROM layouts WHERE error IS NULL ORDER BY measured_at"):
        out[r["login"]] = dict(r)
    return out
