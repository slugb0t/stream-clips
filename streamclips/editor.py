"""The clip editor on the site: trim the start and end, cut out parts, fix caption words and
switch the layout of a rendered clip, so the video the app holds is the one that gets posted.

An edit is {"segments": [[a, b], ...], "texts": {"<line>": text}, "layout": "webcam" | "whole" | None},
in seconds of the clip as the worker rendered it (uncut). It is always made from that uncut
clip, never from an earlier edit, so an edit can be changed or undone without losing quality.
Files in the clip's folder:

  portrait.orig.mp4, portrait_clean.orig.mp4   the worker's render, kept from the first edit;
  captions.orig.*, thumb.orig.jpg,             Undo puts them back
  evidence.orig.json
  portrait.layout.mp4, portrait_clean.layout.mp4  the uncut clip in the other layout, rendered
                                                  from snippet.mp4 (clean-up keeps the snippet
                                                  of approved posts until Done)
  caption_words.json                          the caption words in clip time (written by the worker)
  timeline.jpg, timeline.json                 the editor's thumbnails and sound wave of the clip it
                                              edits (made when the page asks, kept until it changes)
  portrait.mp4, portrait_clean.mp4, thumb.jpg  always the edited clip: Share, Download, Instagram
                                              and Facebook use it

The site asks for an edit (request, request_undo; state in clip_edits) and the worker renders it
before new clips (step). candidates.edited_dur is the new length, which Results and steering use.
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile
import threading
import time
from pathlib import Path

from . import caption_style, caption_text, db, layout, publish, render
from .captions import build_cues, write_files

log = logging.getLogger("clips.editor")

MIN_LEN_S = 3.0
MAX_SEGMENTS = 12
MAX_TEXT = 200
LAYOUTS = {"webcam": "Webcam on top", "whole": "Whole stream"}
KIND_LABEL = {**LAYOUTS, "fullwidth_zoom": "Zoomed stream", "center_crop": "Camera only"}
PENDING = ("queued", "rendering", "undo", "undoing")
BACKED_UP = ("portrait.mp4", "portrait_clean.mp4", "captions.ass", "captions.srt", "thumb.jpg", "evidence.json")
LAYOUT_FILES = ("portrait.layout.mp4", "portrait_clean.layout.mp4")
TIMELINE_FILES = ("timeline.jpg", "timeline.json")
TIMELINE_VERSION = 1
# clean-up deletes these with the videos (filmstrip.jpg: the editor's thumbnails before timeline.jpg)
EXTRA_FILES = ("portrait.orig.mp4", "portrait_clean.orig.mp4", *LAYOUT_FILES, "filmstrip.jpg", *TIMELINE_FILES)


def orig(name: str) -> str:
    stem, ext = name.rsplit(".", 1)
    return f"{stem}.orig.{ext}"


# -- caption words ----------------------------------------------------------------------
def save_words(cdir: Path, prefix: str, words: list[dict], r_s: float, r_e: float, style: str) -> None:
    """The words the captions were built from, in clip time (worker, after every render)."""
    out = [{"word": w["word"], "start": round(w["start"] - r_s, 3), "end": round(w["end"] - r_s, 3)}
           for w in words if w["end"] > r_s and w["start"] < r_e]
    (cdir / f"{prefix}caption_words.json").write_text(
        json.dumps({"style": style, "duration": round(r_e - r_s, 3), "words": out}, ensure_ascii=False), encoding="utf-8")


def read_srt(path: Path) -> list[tuple[float, float, str]]:
    def t(x: str) -> float:
        h, m, rest = x.strip().split(":")
        s, ms = rest.split(",")
        return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000

    cues = []
    for block in path.read_text(encoding="utf-8").replace("\r", "").split("\n\n"):
        rows = [r for r in block.split("\n") if r.strip()]
        arrow = next((i for i, r in enumerate(rows) if "-->" in r), None)
        if arrow is None:
            continue
        a, b = rows[arrow].split("-->")
        cues.append((t(a), t(b), " ".join(rows[arrow + 1:]).strip()))
    return cues


def load_words(d: Path, meta: dict) -> tuple[list[dict], str]:
    """(caption words in clip time, caption style). Clips rendered before caption_words.json:
    the SRT's lines, each line's words spread evenly over it."""
    style = (meta.get("render") or {}).get("caption_style") or "classic"
    p = d / "caption_words.json"
    if p.exists():
        data = json.loads(p.read_text(encoding="utf-8"))
        return data["words"], data.get("style") or style
    srt = d / orig("captions.srt") if (d / orig("captions.srt")).exists() else d / "captions.srt"
    words = []
    for s, e, text in read_srt(srt) if srt.exists() else []:
        toks = text.split()
        step = (e - s) / max(1, len(toks))
        words += [{"word": " " + tok, "start": round(s + i * step, 3), "end": round(s + (i + 1) * step, 3)}
                  for i, tok in enumerate(toks)]
    return words, style


def lines(words: list[dict], dur: float, style: str, rcfg: dict) -> list[dict]:
    """The caption lines as they show on screen: {"i", "start", "end", "idx" (word indices), "text"}."""
    if style in caption_style.STYLES:
        pages = caption_style.build_pages(words, 0.0, dur, caption_style.STYLES[style])
        keep = [i for i, w in enumerate(words)
                if caption_style.TRAILING.sub("", w["word"].strip()) and w["end"] > 0 and w["start"] < dur]
        groups = [(p["start"], p["end"], len(p["words"])) for p in pages]
    else:
        cues = build_cues(words, 0.0, dur, rcfg["caption_max_words"], rcfg["caption_max_chars"], rcfg["caption_max_dur_s"])
        keep = [i for i, w in enumerate(words) if w["end"] > 0 and w["start"] < dur and w["word"].strip()]
        groups, pos = [], 0
        for s, e, text in cues:  # each cue joins the next words until its text is complete
            acc: list[str] = []
            while pos + len(acc) < len(keep) and " ".join(acc) != text:
                acc.append(words[keep[pos + len(acc)]]["word"].strip())
            groups.append((s, e, len(acc)))
            pos += len(acc)
    out, pos = [], 0
    for k, (s, e, n) in enumerate(groups):
        idx = keep[pos:pos + n]
        pos += n
        out.append({"i": k, "start": round(s, 2), "end": round(e, 2), "idx": idx,
                    "text": " ".join(words[j]["word"].strip() for j in idx)})
    return out


def apply_texts(words: list[dict], groups: list[dict], texts: dict, rcfg: dict) -> list[dict]:
    """Words with the owner's corrected lines. A line with as many words as before keeps each
    word's timing; otherwise its new words share the line's time evenly. An empty line is removed.
    New words get the channel's lingo fixes and profanity masking, like recognised ones."""
    repl: dict[int, list[dict]] = {}
    drop: set[int] = set()
    for g in groups:
        t = texts.get(str(g["i"]))
        if t is None or not g["idx"]:
            continue
        toks = t.split()
        if " ".join(toks) == g["text"]:
            continue
        idx = g["idx"]
        drop.update(idx)
        if len(toks) == len(idx):
            new = [dict(words[j], word=(words[j]["word"][:len(words[j]["word"]) - len(words[j]["word"].lstrip())] or " ") + tok)
                   for j, tok in zip(idx, toks)]
        else:
            a, b = words[idx[0]]["start"], words[idx[-1]]["end"]
            step = (b - a) / max(1, len(toks))
            new = [{"word": " " + tok, "start": round(a + k * step, 3), "end": round(a + (k + 1) * step, 3)}
                   for k, tok in enumerate(toks)]
        repl[idx[0]] = caption_text.clean_words(new, rcfg)
    out = []
    for j, w in enumerate(words):
        out += repl.get(j, [])
        if j not in drop:
            out.append(dict(w))
    return out


def retime(words: list[dict], segments: list[list[float]]) -> list[dict]:
    """Words in the edited clip's time; a word goes with the kept part it starts in."""
    out, off = [], 0.0
    for a, b in segments:
        for w in words:
            if a <= w["start"] < b:
                out.append(dict(w, start=round(w["start"] - a + off, 3), end=round(min(w["end"], b) - a + off, 3)))
        off += b - a
    return out


def map_time(t: float, segments: list[list[float]]) -> float:
    """A moment of the uncut clip in the edited one; in a removed part: where the next kept part starts."""
    off = 0.0
    for a, b in segments:
        if t < a:
            return off
        if t < b:
            return off + t - a
        off += b - a
    return max(0.0, off - 0.5)


def length(segments: list[list[float]]) -> float:
    return sum(b - a for a, b in segments)


def normalize(body: dict, dur: float, n_lines: int) -> tuple[dict | None, str]:
    """A checked edit from the site's request, or (None, why not)."""
    raw = body.get("segments") or [[0.0, dur]]
    try:
        segs = sorted([max(0.0, round(float(a), 3)), min(dur, round(float(b), 3))] for a, b in raw)
    except (TypeError, ValueError):
        return None, "parts must be [start, end] pairs"
    merged: list[list[float]] = []
    for a, b in segs:
        if b - a < 0.1:
            continue
        if merged and a < merged[-1][1] - 0.01:
            return None, "parts overlap"
        if merged and a - merged[-1][1] < 0.05:  # touching: one part
            merged[-1][1] = b
        else:
            merged.append([a, b])
    if not merged:
        return None, "nothing left of the clip"
    if len(merged) > MAX_SEGMENTS:
        return None, f"at most {MAX_SEGMENTS} parts"
    if length(merged) < MIN_LEN_S:
        return None, f"the clip would be shorter than {MIN_LEN_S:g} s"
    texts: dict[str, str] = {}
    for k, v in (body.get("texts") or {}).items():
        try:
            i = int(k)
        except (TypeError, ValueError):
            return None, "unknown caption line"
        if not 0 <= i < n_lines:
            return None, "unknown caption line"
        texts[str(i)] = " ".join(str(v or "").split())[:MAX_TEXT]
    lay = body.get("layout") or None
    if lay is not None and lay not in LAYOUTS:
        return None, "unknown layout"
    return {"segments": merged, "texts": texts, "layout": lay}, ""


def is_noop(edit: dict, dur: float) -> bool:
    s = edit["segments"]
    return (len(s) == 1 and s[0][0] < 0.05 and s[0][1] > dur - 0.05) and not edit["texts"] and not edit["layout"]


# -- the clip -----------------------------------------------------------------------------
def _json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def uncut_len(c) -> float:
    return float((c["refined_end"] or c["clamp_end"] or 0) - (c["refined_start"] or c["clamp_start"] or 0))


def kind_of(lay: str | None) -> str:
    return "webcam" if lay == "gameplay_facecam" else "whole" if lay in (None, "fullwidth_blur") else lay


def as_rendered(base: dict, meta: dict) -> dict:
    """The render settings the clip was made with (layout and webcam from its meta.json)."""
    r = dict(base)
    rend = meta.get("render") or {}
    r["layout"] = rend.get("layout") or base.get("default_layout")
    if rend.get("facecam"):
        r["facecam"] = rend["facecam"]
    if rend.get("facecam_height"):
        r["facecam_height"] = rend["facecam_height"]
    return r


def snippet_of(conn, c) -> Path:
    if c["parent_id"]:
        p = conn.execute("SELECT dir FROM candidates WHERE id=?", (c["parent_id"],)).fetchone()
        return Path(p["dir"]) / "snippet.mp4"
    return Path(c["dir"]) / "snippet.mp4"


def choices(conn, cfg, c, meta: dict) -> dict[str, dict]:
    """{"webcam" | "whole": {"label", "ok", "why", "rcfg"}}: the layouts the clip can switch to."""
    base = cfg.render_for(c["login"])
    now = kind_of((meta.get("render") or {}).get("layout"))
    have_source = snippet_of(conn, c).exists()
    lost = "the source video is deleted a day after the clip unless the post is approved"
    out = {"whole": {"label": LAYOUTS["whole"], "rcfg": layout.fallback(base)}}
    if now == "webcam":
        cam = as_rendered(base, meta)
    else:
        t = c["media_onset"] or c["created_at"] or time.time()
        rows = [o for o in layout.options(conn, c["login"], c["stream_id"], t) if o["kind"] == "webcam"]
        if not rows:
            r = conn.execute("SELECT * FROM layouts WHERE login=? AND error IS NULL AND kind='webcam' "
                             "ORDER BY measured_at DESC LIMIT 1", (c["login"],)).fetchone()
            rows = [dict(r)] if r else []
        cam = layout.apply(base, rows[0], cfg["layout"]) if rows else None
    out["webcam"] = {"label": LAYOUTS["webcam"], "rcfg": cam}
    for k, v in out.items():
        v["ok"], v["why"] = True, ""
        if k == now:
            continue
        if v["rcfg"] is None:
            v["ok"], v["why"] = False, "no webcam measured for this streamer"
        elif not have_source:
            v["ok"], v["why"] = False, lost
    return out


def _backup(d: Path) -> None:
    for n in BACKED_UP:
        if (d / n).exists() and not (d / orig(n)).exists():
            shutil.copy2(d / n, d / orig(n))


def render_edit(conn, cfg, cid: str, edit: dict, base_layout: str | None, work: Path) -> dict:
    """Make the edited clip (worker). Returns what was done."""
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    d = Path(c["dir"])
    meta = _json(d / "meta.json", {})
    dur0 = uncut_len(c)
    words, style = load_words(d, meta)
    base = dict(cfg.render_for(c["login"]))
    work.mkdir(parents=True, exist_ok=True)
    _backup(d)
    if not (d / orig("portrait_clean.mp4")).exists():
        raise RuntimeError("the clip's video files are missing")
    out: dict = {"layout_render_s": None}
    if edit["layout"]:
        ch = choices(conn, cfg, c, meta)[edit["layout"]]
        if not ch["ok"]:
            raise RuntimeError(f"cannot switch the layout: {ch['why']}")
        rcfg = dict(ch["rcfg"], caption_style=style)
        if base_layout != edit["layout"] or not all((d / n).exists() for n in LAYOUT_FILES):
            ass = work / "uncut.ass"
            write_files(words, 0.0, dur0, rcfg, style, c["login"], ass, work / "uncut.srt")
            fps = float((meta.get("render") or {}).get("fps") or 30.0)
            r = render.render(snippet_of(conn, c), float(c["refined_start"] - c["snippet_t0"]), dur0, rcfg, ass,
                              d / LAYOUT_FILES[0], d / LAYOUT_FILES[1], fps)
            out["layout_render_s"] = r["render_s"]
            conn.execute("UPDATE clip_edits SET base_layout=? WHERE candidate_id=?", (edit["layout"], cid))
        src = d / LAYOUT_FILES[1]
    else:
        rcfg = as_rendered(base, meta)
        for n in LAYOUT_FILES:
            (d / n).unlink(missing_ok=True)
        conn.execute("UPDATE clip_edits SET base_layout=NULL WHERE candidate_id=?", (cid,))
        src = d / orig("portrait_clean.mp4")
    segs = edit["segments"]
    new_dur = length(segs)
    groups = lines(words, dur0, style, rcfg)
    new_words = retime(apply_texts(words, groups, edit["texts"], rcfg), segs)
    ass, srt = work / "captions.ass", work / "captions.srt"
    write_files(new_words, 0.0, new_dur, rcfg, style, c["login"], ass, srt)
    # everything is made next to the clip first, then swapped in at once
    staged = {n: d / n.replace(".", ".edit.", 1) for n in BACKED_UP}
    try:
        out.update(render.cut(src, segs, ass, staged["portrait.mp4"], staged["portrait_clean.mp4"], rcfg))
        shutil.copy(ass, staged["captions.ass"])
        shutil.copy(srt, staged["captions.srt"])
        new_peak = _evidence(d, staged["evidence.json"], dur0, segs, new_words, edit)
        render.thumbnail(staged["portrait.mp4"], min(max(0.5, new_peak), max(0.5, new_dur - 0.5)), staged["thumb.jpg"])
        for n, f in staged.items():
            f.replace(d / n)
    finally:
        for f in staged.values():
            f.unlink(missing_ok=True)
    (d / "filmstrip.jpg").unlink(missing_ok=True)
    db.update(conn, "candidates", "id", cid, edited_dur=round(new_dur, 2))
    db.event(conn, "clip_edited", c["login"], {"id": cid, "from_s": round(dur0, 2), "to_s": round(new_dur, 2),
                                                "parts": len(segs), "lines": len(edit["texts"]), "layout": edit["layout"],
                                                "render_s": out["render_s"]})
    return out


def _evidence(d: Path, out: Path, dur0: float, segs: list[list[float]], new_words: list[dict], edit: dict) -> float:
    """evidence.json for the edited clip (length, chat peak, caption text); returns the new peak time."""
    new_dur = length(segs)
    ev = _json(d / orig("evidence.json"), {})
    peak = float(ev.get("duration_s", dur0)) - float(ev.get("post_peak_s", 0.0))
    new_peak = map_time(peak, segs)
    ev.update({"duration_s": round(new_dur, 2), "post_peak_s": round(new_dur - new_peak, 2),
               "pre_roll_s": round(map_time(float(ev.get("pre_roll_s") or 0.0), segs), 2),
               "caption_text": " ".join(w["word"].strip() for w in new_words),
               "edited": {"from_duration_s": round(dur0, 2), "segments": segs, "layout": edit["layout"],
                          "lines_changed": len(edit["texts"])}})
    out.write_text(json.dumps(ev, ensure_ascii=False), encoding="utf-8")
    return new_peak


def undo(conn, cid: str) -> None:
    """Back to the worker's render."""
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    d = Path(c["dir"])
    for n in BACKED_UP:
        if (d / orig(n)).exists():
            (d / orig(n)).replace(d / n)
    for n in (*LAYOUT_FILES, "filmstrip.jpg"):
        (d / n).unlink(missing_ok=True)
    db.update(conn, "candidates", "id", cid, edited_dur=None)
    conn.execute("DELETE FROM clip_edits WHERE candidate_id=?", (cid,))
    db.event(conn, "clip_edit_undone", c["login"], {"id": cid})


def forget(conn, c) -> None:
    """The worker renders the clip again from scratch: any edit is gone with it."""
    if conn.execute("SELECT 1 FROM clip_edits WHERE candidate_id=?", (c["id"],)).fetchone() is None and not c["edited_dur"]:
        return
    d = Path(c["dir"])
    for n in (*(orig(n) for n in BACKED_UP), *LAYOUT_FILES, "filmstrip.jpg"):
        (d / n).unlink(missing_ok=True)
    db.update(conn, "candidates", "id", c["id"], edited_dur=None)
    conn.execute("DELETE FROM clip_edits WHERE candidate_id=?", (c["id"],))


# -- requests from the site, jobs for the worker --------------------------------------------
def _row(conn, cid: str):
    return conn.execute("SELECT * FROM clip_edits WHERE candidate_id=?", (cid,)).fetchone()


def pending_ids(conn) -> set[str]:
    return {r[0] for r in conn.execute(f"SELECT candidate_id FROM clip_edits WHERE state IN ({','.join('?' * len(PENDING))})",
                                       PENDING)}


def _publishing(p) -> list[str]:
    if p is None:
        return []
    return [publish.LABELS[k] for k in publish.PLATFORMS
            if (publish.entry(p["posted"], k) or {}).get("state") in ("queued", "publishing")]


def _editable(conn, c) -> str:
    if c is None:
        return "no such clip"
    if (c["preset"] or "short") != "short":
        return "only short clips can be edited"
    if c["purged_at"]:
        return "the video files are deleted"
    if c["status"] != "ready":
        return "the clip is not rendered yet"
    p = conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (c["id"],)).fetchone()
    busy = _publishing(p)
    if busy:
        return f"it is being published on {' and '.join(busy)}; edit it after that"
    return ""


def request(conn, cfg, cid: str, body: dict, by: str) -> tuple[bool, str]:
    """The site's Save: check the edit and queue it for the worker."""
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    why = _editable(conn, c)
    if why:
        return False, why
    row = _row(conn, cid)
    if row is not None and row["state"] in PENDING:
        return False, "an edit of this clip is already rendering"
    d = Path(c["dir"])
    meta = _json(d / "meta.json", {})
    dur0 = uncut_len(c)
    words, style = load_words(d, meta)
    rcfg = as_rendered(cfg.render_for(c["login"]), meta)
    edit, err = normalize(body, dur0, len(lines(words, dur0, style, rcfg)))
    if edit is None:
        return False, err
    if edit["layout"] == kind_of((meta.get("render") or {}).get("layout")):
        edit["layout"] = None  # as rendered
    if edit["layout"]:
        ch = choices(conn, cfg, c, meta)[edit["layout"]]
        if not ch["ok"]:
            return False, f"{ch['label']} is not available: {ch['why']}"
    if is_noop(edit, dur0):
        if row is None:
            return False, "nothing to change"
        return request_undo(conn, cid, by)
    now = time.time()
    conn.execute("INSERT INTO clip_edits(candidate_id, state, edit, requested_at, by) VALUES(?,?,?,?,?) "
                 "ON CONFLICT(candidate_id) DO UPDATE SET state=excluded.state, edit=excluded.edit, "
                 "requested_at=excluded.requested_at, by=excluded.by, error=NULL",
                 (cid, "queued", json.dumps(edit), now, by))
    slow = edit["layout"] and (row is None or row["base_layout"] != edit["layout"])
    return True, f"rendering the edit, about {'a minute and a half' if slow else 'half a minute'}"


def request_undo(conn, cid: str, by: str) -> tuple[bool, str]:
    row = _row(conn, cid)
    if row is None:
        return False, "the clip is not edited"
    if row["state"] in PENDING:
        return False, "an edit of this clip is still rendering"
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    why = _editable(conn, c)
    if why:
        return False, why
    conn.execute("UPDATE clip_edits SET state='undo', requested_at=?, by=?, error=NULL WHERE candidate_id=?",
                 (time.time(), by, cid))
    return True, "going back to the original clip"


def recover(conn) -> None:
    conn.execute("UPDATE clip_edits SET state='queued' WHERE state='rendering'")
    conn.execute("UPDATE clip_edits SET state='undo' WHERE state='undoing'")


def step(conn, cfg) -> bool:
    """One edit or undo, the oldest first (worker, before new clips). True when it did one."""
    row = conn.execute("SELECT * FROM clip_edits WHERE state IN ('queued','undo') ORDER BY requested_at LIMIT 1").fetchone()
    if row is None:
        return False
    cid = row["candidate_id"]
    work = Path(cfg["paths"]["work_root"]) / f"edit-{cid}"
    if row["state"] == "undo":
        conn.execute("UPDATE clip_edits SET state='undoing' WHERE candidate_id=?", (cid,))
        try:
            undo(conn, cid)
        except Exception as exc:  # noqa: BLE001
            log.exception("undoing the edit of %s failed", cid)
            conn.execute("UPDATE clip_edits SET state='failed', error=? WHERE candidate_id=?", (f"undo: {exc}"[:300], cid))
        return True
    conn.execute("UPDATE clip_edits SET state='rendering' WHERE candidate_id=?", (cid,))
    try:
        edit = json.loads(row["edit"])
        info = render_edit(conn, cfg, cid, edit, row["base_layout"], work)
        conn.execute("UPDATE clip_edits SET state='done', applied=?, base_layout=?, done_at=?, error=NULL, info=? "
                     "WHERE candidate_id=?", (row["edit"], edit["layout"], time.time(), json.dumps(info), cid))
        log.info("edited %s: %.1f s (%s)", cid, length(edit["segments"]), info)
    except Exception as exc:  # noqa: BLE001
        log.exception("editing %s failed", cid)
        conn.execute("UPDATE clip_edits SET state='failed', error=? WHERE candidate_id=?", (str(exc)[:300], cid))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return True


# -- the editor page ------------------------------------------------------------------------
def _base(d: Path, row) -> tuple[Path, bool]:
    """(the uncut clip the editor shows and edits, whether it is the other-layout render)."""
    on_layout = bool(row is not None and row["base_layout"] and all((d / n).exists() for n in LAYOUT_FILES))
    if on_layout:
        return d / LAYOUT_FILES[0], True
    return (d / orig("portrait.mp4") if (d / orig("portrait.mp4")).exists() else d / "portrait.mp4"), False


_timeline_locks: dict[str, threading.Lock] = {}
_timeline_guard = threading.Lock()


def timeline(conn, cfg, cid: str, url) -> dict | None:
    """Thumbnails and sound wave for the editor's timeline, of the clip the editor shows. Made the
    first time the page asks (a few seconds, mostly on the GPU) and kept next to the clip until
    that video changes. Asked for separately, so the page opens without waiting for it."""
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None or (c["preset"] or "short") != "short" or c["purged_at"] or c["status"] != "ready":
        return None
    d = Path(c["dir"])
    base, _ = _base(d, _row(conn, cid))
    if not base.exists():
        return None
    with _timeline_guard:
        lock = _timeline_locks.setdefault(cid, threading.Lock())
    with lock:  # a second request waits for the first one's files
        st = base.stat()
        key = {"v": TIMELINE_VERSION, "size": st.st_size, "mtime": int(st.st_mtime)}
        meta_p, strip = d / TIMELINE_FILES[1], d / TIMELINE_FILES[0]
        data = _json(meta_p, None)
        if not isinstance(data, dict) or data.get("key") != key or not strip.exists():
            work = Path(tempfile.mkdtemp(prefix=".timeline-", dir=d))
            try:
                t0 = time.time()
                frames = render.timeline_strip(base, uncut_len(c), strip, work)
                peaks = render.audio_peaks(base, work)
                data = {"key": key, **frames, "peaks_per_s": 20, "peaks": peaks}
                log.info("%s: timeline made in %.1f s (%d frames, gpu %s)", cid, time.time() - t0, frames["frames"],
                         frames["gpu"])
            finally:
                shutil.rmtree(work, ignore_errors=True)
            meta_p.write_text(json.dumps(data), encoding="utf-8")
    return {k: v for k, v in data.items() if k != "key"} | {"url": url(strip)}


def info(conn, cfg, cid: str, url) -> dict | None:
    """Everything the editor page needs. `url(path)` makes a media link (with a version)."""
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None or (c["preset"] or "short") != "short":
        return None
    d = Path(c["dir"])
    meta = _json(d / "meta.json", {})
    dur0 = uncut_len(c)
    row = _row(conn, cid)
    applied = json.loads(row["applied"]) if row is not None and row["applied"] else None
    out = {"id": cid, "login": c["login"], "page": f"/p/{cid}", "duration": round(dur0, 3),
           "fps": float((meta.get("render") or {}).get("fps") or 30.0), "min_len": MIN_LEN_S,
           "max_segments": MAX_SEGMENTS, "max_mb": float(cfg["render"].get("max_file_mb") or 0) or None,
           "blocked": _editable(conn, c), "state": row["state"] if row is not None else None,
           "error": row["error"] if row is not None else None,
           "edited_dur": c["edited_dur"], "edit": applied or {"segments": [[0.0, round(dur0, 3)]], "texts": {}, "layout": None}}
    if c["purged_at"] or c["status"] != "ready":
        return out
    base_layout = row["base_layout"] if row is not None else None
    base, on_layout = _base(d, row)
    words, style = load_words(d, meta)
    rcfg = as_rendered(cfg.render_for(c["login"]), meta)
    texts = (applied or {}).get("texts") or {}
    ch = choices(conn, cfg, c, meta)
    now = kind_of((meta.get("render") or {}).get("layout"))
    shown = base_layout if on_layout else now
    p = conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    posted = publish._posted(p["posted"]) if p is not None else {}
    out.update({
        "base_url": url(base) if base.exists() else "",
        "base_layout": shown,
        "mb_per_s": round(base.stat().st_size / 1e6 / max(dur0, 1.0), 3) if base.exists() else None,
        "lines": [{"i": g["i"], "start": g["start"], "end": g["end"], "text": texts.get(str(g["i"]), g["text"]),
                   "original": g["text"]} for g in lines(words, dur0, style, rcfg)],
        "layout_now": {"key": now, "label": KIND_LABEL.get(now, now)},
        "layouts": [{"key": k, "label": v["label"], "ok": v["ok"], "why": v["why"], "shown": k == shown}
                    for k, v in ch.items()],
        "posted_on": [publish.LABELS.get(k, k.capitalize()) for k, e in posted.items()
                      if k != "done" and isinstance(e, dict) and e.get("state", "done") == "done"],
    })
    return out
