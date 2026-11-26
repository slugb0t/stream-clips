"""Keep captions to the streamer's own speech.

Stream audio is one mixed track, so the transcript also contains game dialogue. Two visual
signals decide, per speech run (words grouped by short pauses):

1. Game subtitles: the game prints its dialogue on screen. Words that match the OCR text of
   the subtitle strip at that moment are game dialogue.
2. Lip motion: on channels with a facecam box, speech heard while the streamer's lips do not
   move is not the streamer. Motion is measured relative to the same clip's quiet moments, so
   framing, face size and tracker jitter cancel out and subtle talking still counts.

Runs with no evidence either way (no facecam, face not visible) are kept. Every decision is
returned with its evidence so it can be reviewed and tuned.
"""

from __future__ import annotations

import logging
import re
import subprocess
import threading
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

log = logging.getLogger("clips.speaker")

LIP_FPS = 15
LIP_PAD = 0.15  # lips start moving a moment before the sound
QUIET_PAD = 0.3  # frames this close to speech do not count as quiet
OCR_FPS = 2
SUB_PAD = 0.5  # seconds of subtitle checked before and after a speech run
# Share of near-white pixels in the subtitle strip below which a frame cannot hold a subtitle.
# One short subtitle line covers about 0.15 % of the strip.
WHITE_MIN = 0.0008
# Face mesh landmarks: inner-lip pairs (upper, lower) across the mouth, mouth corners, the lip
# outline (outer and inner) and the outer eye corners (scale).
_PAIRS = ((80, 88), (81, 178), (82, 87), (13, 14), (312, 317), (311, 402), (310, 318))
_CORNERS = (78, 308)
_LIPS = (61, 146, 91, 181, 84, 17, 314, 405, 321, 375, 291, 409, 270, 269, 267, 0, 37, 39, 40, 185,
         78, 95, 88, 178, 87, 14, 317, 402, 318, 324, 308, 415, 310, 311, 312, 13, 82, 81, 80, 191)
_EYES = (33, 263)
_lock = threading.Lock()
_ocr = None


def speech_runs(words: list[dict], gap: float = 0.35, max_len: float = 3.0) -> list[list[dict]]:
    runs, cur = [], []
    for w in words:
        if not w["word"].strip():
            continue
        if cur and (w["start"] - cur[-1]["end"] > gap or w["end"] - cur[0]["start"] > max_len):
            runs.append(cur)
            cur = []
        cur.append(w)
    if cur:
        runs.append(cur)
    return runs


FILLERS = {"uh", "um", "umm", "mm", "mmm", "hmm", "mhm", "ah", "oh", "huh", "eh", "uhh", "hm"}
# Short words that match by chance; alone they never count as subtitle evidence.
STOP = {"the", "a", "an", "to", "of", "and", "i", "you", "it", "is", "in", "on", "that", "this", "we", "me", "my",
        "be", "so", "do", "just", "are", "for", "at", "with", "your", "what", "yeah", "no", "yes", "go", "get", "got",
        "all", "right", "okay", "now", "come", "here", "there", "they", "he", "she", "him", "her", "them", "up"}
_SPELLING = {"alright": "all right", "ok": "okay", "em": "them", "cuz": "because", "cause": "because",
             "gotta": "got to", "wanna": "want to", "gonna": "going to", "yep": "yeah", "yup": "yeah"}


def tokens(text: str) -> list[str]:
    """Lowercase word tokens with spelling variants unified, so the transcript and the game's
    subtitle compare equal ("Alright" / "all right", "'em" / "them", "can't" / "cant")."""
    out = []
    for tok in re.sub(r"[^a-z0-9' ]+", " ", text.lower().replace("’", "'").replace("-", " ")).split():
        tok = tok.strip("'").replace("'", "")
        out.extend(_SPELLING.get(tok, tok).split())
    return [t for t in out if t]


def _similar(a: str, b: str) -> bool:
    return a == b or (len(a) >= 4 and len(b) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.8)


def subtitle_match(run_words: list[dict], sub_lines: list[str]) -> tuple[float, int, set[int]]:
    """How much of a speech run is the game's subtitle, in order: (share of the run's tokens,
    matched tokens, indexes of words in a matched 3+ token stretch at the start or end of the
    run, where a game line runs into the streamer's words). Fillers are ignored; near-identical
    longer words (misheard by speech recognition) still match."""
    toks = [(i, t) for i, w in enumerate(run_words) for t in tokens(w["word"]) if t not in FILLERS]
    sub = [t for t in tokens(" ".join(sub_lines)) if t not in FILLERS]
    if not toks or not sub:
        return 0.0, 0, set()
    seq = []
    for _, t in toks:
        near = next((s for s in sub if _similar(t, s)), None) if t not in sub else t
        seq.append(near or t)
    hit, words = 0, set()
    for blk in SequenceMatcher(None, seq, sub, autojunk=False).get_matching_blocks():
        span = seq[blk.a: blk.a + blk.size]
        content = any(t not in STOP for t in span)
        # Common words ("are you") match by chance; count them only as part of a longer stretch
        # in the same order, or when they are the whole run.
        if blk.size >= 3 or (blk.size == 2 and (content or len(seq) == 2)) or (
                blk.size == 1 and content and len(span[0]) >= 4):
            hit += blk.size
        at_edge = blk.a == 0 or blk.a + blk.size == len(seq)
        if at_edge and (blk.size >= 4 or (blk.size == 3 and content)):
            words.update(toks[k][0] for k in range(blk.a, blk.a + blk.size))
    return hit / len(toks), hit, words


def _frames(snippet: Path, a0: float, a1: float, vf: str, w: int, h: int) -> np.ndarray:
    """Decode a time range to RGB frames (GPU decode when available)."""
    base = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    tail = ["-ss", f"{a0:.3f}", "-t", f"{a1 - a0:.3f}", "-i", str(snippet), "-vf", f"{vf},scale={w}:{h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    for extra in (["-hwaccel", "cuda"], []):
        p = subprocess.run(base + extra + tail, capture_output=True)
        if p.returncode == 0 and p.stdout:
            return np.frombuffer(p.stdout, np.uint8).reshape(-1, h, w, 3)
    raise RuntimeError(f"frame decode failed: {p.stderr.decode(errors='replace')[-300:]}")


def _get_ocr():
    global _ocr
    with _lock:
        if _ocr is None:
            from rapidocr_onnxruntime import RapidOCR

            _ocr = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        return _ocr


def subtitle_text(snippet: Path, runs: list[list[dict]], box: list[float], a0: float, a1: float) -> list[list[str]]:
    """On-screen subtitle lines near each run. OCR only runs on frames that contain
    subtitle-like white text and reuses results while the same subtitle stays on screen."""
    bx, by, bw, bh = box
    W, H = int(1920 * bw) // 2 * 2, int(1080 * bh) // 2 * 2
    frames = _frames(snippet, a0, a1, f"fps={OCR_FPS},crop=iw*{bw}:ih*{bh}:iw*{bx}:ih*{by}", W, H)
    ocr = _get_ocr()
    cache: dict[int, list[str]] = {}
    masks: dict[int, np.ndarray] = {}

    def at(t: float) -> list[str]:
        i = min(max(int(round((t - a0) * OCR_FPS)), 0), len(frames) - 1)
        if i in cache:
            return cache[i]
        m = masks.setdefault(i, frames[i].min(axis=2) > 215)
        if m.mean() < WHITE_MIN:
            cache[i] = []
            return []
        for j, lines in list(cache.items()):
            if lines and j in masks:
                uni = (m | masks[j]).sum()
                if uni and (m & masks[j]).sum() / uni > 0.8:
                    cache[i] = lines
                    return lines
        # Read only the area holding white text: far less work than the whole strip.
        rows, cols = np.flatnonzero(m.any(axis=1)), np.flatnonzero(m.any(axis=0))
        r0, r1 = max(0, rows[0] - 16), min(H, rows[-1] + 17)
        c0, c1 = max(0, cols[0] - 24), min(W, cols[-1] + 25)
        res, _ = ocr(np.ascontiguousarray(frames[i][r0:r1, c0:c1, ::-1]), use_cls=False)  # RapidOCR wants BGR
        cache[i] = [r[1] for r in (res or []) if float(r[2]) > 0.6]
        return cache[i]

    out = []
    for run in runs:
        # Subtitles can appear a little before the line is heard and stay a little after it.
        s, e = run[0]["start"] - SUB_PAD, run[-1]["end"] + SUB_PAD
        lines: list[str] = []
        for k in range(int(np.floor(s * OCR_FPS)), int(np.ceil(e * OCR_FPS)) + 1):
            for line in at(k / OCR_FPS):
                if line not in lines:
                    lines.append(line)
        out.append(lines)
    return out


def _nanmean(x: np.ndarray) -> float | None:
    x = x[~np.isnan(x)]
    return float(x.mean()) if len(x) else None


def lip_motion(snippet: Path, runs: list[list[dict]], facecam: list[float], model: str, a0: float,
               a1: float) -> list[tuple[float | None, float]]:
    """(lip motion, share of frames with a face) per run, from the facecam crop.

    Two per-frame signals: how far the mouth is open (seven inner-lip pairs over the mouth
    width) and the whole lip outline (scaled by the eye distance). A run's motion is its mean
    frame-to-frame change divided by the median change while nobody in the transcript speaks;
    the larger of the two ratios counts. 1.0 means "as still as when quiet".
    """
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions
    from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions, RunningMode

    fx, fy, fw, fh = facecam
    W = 480
    H = int(W * (fh * 1080) / (fw * 1920)) // 2 * 2
    frames = _frames(snippet, a0, a1, f"fps={LIP_FPS},crop=iw*{fw}:ih*{fh}:iw*{fx}:ih*{fy}", W, H)
    n = len(frames)
    opening = np.full(n, np.nan)
    shape = np.full((n, len(_LIPS), 2), np.nan)
    opts = FaceLandmarkerOptions(base_options=BaseOptions(model_asset_path=model), running_mode=RunningMode.VIDEO,
                                 num_faces=1, min_face_detection_confidence=0.4, min_tracking_confidence=0.4)
    with FaceLandmarker.create_from_options(opts) as lm:
        for i, fr in enumerate(frames):
            res = lm.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=np.ascontiguousarray(fr)),
                                      int(i * 1000 / LIP_FPS))
            if not res.face_landmarks:
                continue
            p = np.array([[q.x * W, q.y * H] for q in res.face_landmarks[0]])
            width = max(float(np.linalg.norm(p[_CORNERS[1]] - p[_CORNERS[0]])), 1e-6)
            opening[i] = np.mean([np.linalg.norm(p[b] - p[a]) for a, b in _PAIRS]) / width
            lips = p[list(_LIPS)]
            shape[i] = (lips - lips.mean(axis=0)) / max(float(np.linalg.norm(p[_EYES[1]] - p[_EYES[0]])), 1e-6)
    d_open = np.abs(np.diff(opening))
    d_shape = np.linalg.norm(np.diff(shape, axis=0), axis=2).mean(axis=1)

    def idx(t: float) -> int:
        return min(max(int(round((t - a0) * LIP_FPS)), 0), n)

    quiet = np.ones(max(n - 1, 0), bool)
    for run in runs:
        quiet[idx(run[0]["start"] - QUIET_PAD): idx(run[-1]["end"] + QUIET_PAD)] = False
    base = []
    for d in (d_open, d_shape):
        q = d[quiet & ~np.isnan(d)]
        allv = d[~np.isnan(d)]
        base.append(float(np.median(q if len(q) >= 10 else allv)) if len(allv) else None)
    out = []
    for run in runs:
        i0, i1 = idx(run[0]["start"] - LIP_PAD), idx(run[-1]["end"] + LIP_PAD) + 1
        face = float(np.mean(~np.isnan(opening[i0:i1]))) if i1 > i0 else 0.0
        ratios = []
        for d, b in zip((d_open, d_shape), base):
            m = _nanmean(d[i0: max(i0, i1 - 1)])
            if m is not None and b:
                ratios.append(m / b)
        out.append((max(ratios) if ratios else None, face))
    return out


def lip_threshold(game_lip_values: list[float], scfg: dict) -> float:
    """Lip motion needed to count as the streamer speaking. Streamers differ (some keep
    reacting while game characters talk), so once enough subtitle-confirmed game lines were
    seen on a channel, use a quantile of the lip motion measured during them."""
    lo, hi = float(scfg["lip_motion_min"]), float(scfg["lip_motion_max"])
    if len(game_lip_values) < int(scfg["lip_min_samples"]):
        return lo
    return float(min(hi, max(lo, np.quantile(np.asarray(game_lip_values, dtype=float), float(scfg["lip_quantile"])))))


def decide(run_words: list[dict], sub_lines: list[str], lip: tuple[float | None, float] | None,
           scfg: dict) -> tuple[bool, str, float, set[int]]:
    """Keep this run in the captions? Returns (keep, reason, subtitle match share, indexes of
    words to drop from a kept run because they repeat a 3+ word stretch of the subtitle)."""
    share, hit, game_words = subtitle_match(run_words, sub_lines)
    ntok = sum(1 for w in run_words for t in tokens(w["word"]) if t not in FILLERS)
    if ntok >= 2 and hit >= 2 and share >= float(scfg["subtitle_match"]):
        return False, "game_subtitle", share, set()
    if lip is not None:
        act, face = lip
        if act is not None and face >= float(scfg["face_min"]):
            if act >= float(scfg["lip_motion_min"]):
                return True, "streamer_lips", share, game_words
            return False, "lips_still", share, set()
    return True, "no_evidence", share, game_words


def filter_words(snippet: Path, words: list[dict], rcfg: dict, scfg: dict) -> dict:
    """Split transcript words into kept (streamer) and dropped (game) with per-run evidence."""
    runs = speech_runs(words)
    if not runs:
        return {"kept": [], "runs": [], "mode": scfg["mode"], "lip_source": "no speech"}
    a0 = max(0.0, runs[0][0]["start"] - 1.0)
    a1 = runs[-1][-1]["end"] + 1.0
    subs = subtitle_text(snippet, runs, scfg["game_subtitle_box"], a0, a1)
    lips: list = [None] * len(runs)
    lip_note = "no facecam box"
    if rcfg.get("layout") == "gameplay_facecam" and rcfg.get("facecam"):
        if Path(scfg["face_model"]).exists():
            lips = lip_motion(snippet, runs, rcfg["facecam"], scfg["face_model"], a0, a1)
            lip_note = "facecam"
        else:
            lip_note = "face model missing"
            log.warning("face model %s missing: lip check skipped", scfg["face_model"])
    kept, ev = [], []
    for run, sub, lip in zip(runs, subs, lips):
        text = "".join(w["word"] for w in run).strip()
        keep, reason, match, game_words = decide(run, sub, lip, scfg)
        if scfg["mode"] == "shadow":
            kept.extend(run)
        elif keep:
            kept.extend(w for i, w in enumerate(run) if i not in game_words)
        ev.append({"start": round(run[0]["start"], 2), "end": round(run[-1]["end"], 2), "text": text, "keep": keep,
                   "reason": reason, "subtitle_match": round(match, 2), "subtitle": sub[:4],
                   "game_words": "".join(run[i]["word"] for i in sorted(game_words)).strip(),
                   "lip_motion": round(lip[0], 4) if lip and lip[0] is not None else None,
                   "face": round(lip[1], 2) if lip else None})
    return {"kept": kept, "runs": ev, "mode": scfg["mode"], "lip_source": lip_note}
