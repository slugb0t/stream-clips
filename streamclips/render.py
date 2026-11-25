"""Portrait 1080x1920 layouts rendered with FFmpeg (NVENC with libx264 fallback)."""

from __future__ import annotations

import math
import sys
import time
from array import array
from pathlib import Path

from .caption_style import FONT_DIR
from .media import probe, run_ffmpeg

LAYOUTS = ("fullwidth_blur", "fullwidth_zoom", "center_crop", "gameplay_facecam")


def layout_geometry(rcfg: dict) -> dict:
    """Where the video band sits, so captions and the credit avoid it and platform UI."""
    w, h = rcfg["width"], rcfg["height"]
    lay = rcfg.get("layout", rcfg["default_layout"])
    if lay == "fullwidth_blur":
        band_h = int(w * 9 / 16) // 2 * 2
        top = (h - band_h) // 2
        return {"caption_y": top + band_h + 150, "credit_y": top - 60, "badge_y": top - 64}
    if lay == "fullwidth_zoom":
        band_h = int(w * 1.35 * 9 / 16) // 2 * 2
        top = (h - band_h) // 2
        return {"caption_y": top + band_h + 140, "credit_y": top - 55, "badge_y": top - 60}
    if lay == "gameplay_facecam":
        top_h = int(rcfg.get("facecam_height", 640))
        # New captions sit lower, leaving room for the name badge on the facecam/gameplay seam.
        return {"caption_y": top_h + 170, "credit_y": 40, "badge_y": top_h, "styled_caption_y": top_h + 270}
    return {"caption_y": int(h * 0.68), "credit_y": 90, "badge_y": 230}


def filter_graph(rcfg: dict, fps: float) -> str:
    w, h = rcfg["width"], rcfg["height"]
    lay = rcfg.get("layout", rcfg["default_layout"])
    pre = f"[0:v]fps={fps:g},setsar=1"
    if lay == "fullwidth_blur":
        g = (f"{pre},split=2[a][b];"
             f"[a]scale={w // 4}:{h // 4}:force_original_aspect_ratio=increase,crop={w // 4}:{h // 4},"
             f"boxblur=8:2,scale={w}:{h},eq=brightness=-0.12:saturation=0.85[bg];"
             f"[b]scale={w}:-2[fg];[bg][fg]overlay=0:(H-h)/2[base]")
    elif lay == "fullwidth_zoom":
        zw = int(w * 1.35) // 2 * 2
        g = (f"{pre},split=2[a][b];"
             f"[a]scale={w // 4}:{h // 4}:force_original_aspect_ratio=increase,crop={w // 4}:{h // 4},"
             f"boxblur=8:2,scale={w}:{h},eq=brightness=-0.12:saturation=0.85[bg];"
             f"[b]scale={zw}:-2,crop={w}:ih[fg];[bg][fg]overlay=0:(H-h)/2[base]")
    elif lay == "gameplay_facecam":
        fx, fy, fw, fh = rcfg["facecam"]
        top_h = int(rcfg.get("facecam_height", 640)) // 2 * 2
        bot_h = h - top_h
        gx = float(rcfg.get("game_center_x", 0.5))
        g = (f"{pre},split=2[c][g];"
             f"[c]crop=iw*{fw}:ih*{fh}:iw*{fx}:ih*{fy},scale={w}:{top_h}:force_original_aspect_ratio=increase,"
             f"crop={w}:{top_h}[cam];"
             f"[g]scale=-2:{bot_h},crop={w}:{bot_h}:(iw-{w})*{gx}:0[game];[cam][game]vstack[base]")
    else:  # center_crop
        g = f"{pre},scale=-2:{h},crop={w}:{h}[base]"
    return g


PEAK_KBPS = 14000  # quality-based encoding never goes above this
AUDIO_KBPS = 160


def peak_kbps(dur: float, max_file_mb: float | None) -> int:
    """Video bitrate ceiling that keeps a clip of `dur` seconds under max_file_mb (decimal MB),
    10% to spare for the encoder's buffer and the container. Instagram refuses uploads over
    about 100 MB."""
    if not max_file_mb:
        return PEAK_KBPS
    fit = float(max_file_mb) * 8000 * 0.9 / max(float(dur), 1.0) - AUDIO_KBPS
    return int(max(2000, min(PEAK_KBPS, fit)))


def _venc(encoder: str, kbps: int = PEAK_KBPS) -> list[str]:
    cap = ["-maxrate", f"{kbps}k", "-bufsize", f"{kbps * 2}k"]
    if encoder == "h264_nvenc":
        return ["-c:v", "h264_nvenc", "-preset", "p5", "-tune", "hq", "-rc", "vbr", "-cq", "21", "-b:v", "0",
                *cap, "-profile:v", "high", "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21", *cap, "-profile:v", "high", "-pix_fmt", "yuv420p"]


AENC = ["-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ar", "48000"]


def render(snippet: Path, ss: float, dur: float, rcfg: dict, ass_path: Path, out_cap: Path, out_clean: Path,
           src_fps: float) -> dict:
    fps = min(float(rcfg["max_fps"]), src_fps or 30.0)
    graph = filter_graph(rcfg, fps) + f";[base]split=2[clean][ci];[ci]ass=filename={ass_path}:fontsdir={FONT_DIR}[cap]"
    t0 = time.time()
    tmp_cap = out_cap.with_suffix(".tmp.mp4")
    tmp_clean = out_clean.with_suffix(".tmp.mp4")
    last_err = None
    kbps = peak_kbps(dur, rcfg.get("max_file_mb"))
    for enc in (rcfg["encoder"], rcfg["fallback_encoder"]):
        try:
            run_ffmpeg(["-ss", f"{ss:.3f}", "-t", f"{dur:.3f}", "-i", str(snippet), "-filter_complex", graph,
                        "-map", "[cap]", "-map", "0:a:0?", *_venc(enc, kbps), *AENC, "-movflags", "+faststart", str(tmp_cap),
                        "-map", "[clean]", "-map", "0:a:0?", *_venc(enc, kbps), *AENC, "-movflags", "+faststart",
                        str(tmp_clean)])
            tmp_cap.replace(out_cap)
            tmp_clean.replace(out_clean)
            return {"encoder": enc, "render_s": round(time.time() - t0, 2), "fps": fps, "peak_kbps": kbps}
        except RuntimeError as exc:
            last_err = exc
    raise RuntimeError(f"render failed with all encoders: {last_err}")


def cut(src: Path, segments: list[list[float]], ass_path: Path, out_cap: Path, out_clean: Path, rcfg: dict) -> dict:
    """The kept parts of a rendered clip without captions (`src`), joined, as the clean video and
    with captions burned in from `ass_path` (clip editor). Times are seconds of `src`."""
    has_audio = any(st.get("codec_type") == "audio" for st in probe(src).get("streams", []))
    parts, ins = [], ""
    for i, (a, b) in enumerate(segments):
        parts.append(f"[0:v]trim=start={a:.3f}:end={b:.3f},setpts=PTS-STARTPTS[v{i}]")
        ins += f"[v{i}]"
        if has_audio:
            parts.append(f"[0:a]atrim=start={a:.3f}:end={b:.3f},asetpts=PTS-STARTPTS[a{i}]")
            ins += f"[a{i}]"
    n = len(segments)
    graph = ";".join(parts) + f";{ins}concat=n={n}:v=1:a={int(has_audio)}[cv]" + ("[ca]" if has_audio else "")
    graph += f";[cv]split=2[clean][ci];[ci]ass=filename={ass_path}:fontsdir={FONT_DIR}[cap]"
    if has_audio:
        graph += ";[ca]asplit=2[aa][ab]"
    dur = sum(b - a for a, b in segments)
    kbps = peak_kbps(dur, rcfg.get("max_file_mb"))
    t0 = time.time()
    tmp_cap, tmp_clean = out_cap.with_suffix(".tmp.mp4"), out_clean.with_suffix(".tmp.mp4")
    last_err = None
    for enc in (rcfg["encoder"], rcfg["fallback_encoder"]):
        try:
            run_ffmpeg(["-i", str(src), "-filter_complex", graph,
                        "-map", "[cap]", *(["-map", "[aa]"] if has_audio else []), *_venc(enc, kbps), *AENC,
                        "-movflags", "+faststart", str(tmp_cap),
                        "-map", "[clean]", *(["-map", "[ab]"] if has_audio else []), *_venc(enc, kbps), *AENC,
                        "-movflags", "+faststart", str(tmp_clean)])
            tmp_cap.replace(out_cap)
            tmp_clean.replace(out_clean)
            return {"encoder": enc, "render_s": round(time.time() - t0, 2), "peak_kbps": kbps, "duration_s": round(dur, 3)}
        except RuntimeError as exc:
            last_err = exc
    tmp_cap.unlink(missing_ok=True)
    tmp_clean.unlink(missing_ok=True)
    raise RuntimeError(f"cut failed with all encoders: {last_err}")


def timeline_strip(video: Path, dur: float, out: Path, work: Path, width: int = 72, max_frames: int = 90) -> dict:
    """The clip editor's thumbnails: about one frame a second (at most `max_frames`), side by side
    in one JPEG. Decoded on the GPU (about 5 s for a minute of 1080x1920 at 60 fps, under 1 s of
    CPU); without it only the keyframes are decoded on the CPU (one every few seconds, repeated to
    fill the gaps, well under a second). Frame k shows the clip at k / rate seconds.
    Returns {"frames", "rate", "w", "h", "gpu"}."""
    rate = round(min(1.0, max_frames / max(dur, 1.0)), 6)
    frames = work / "frames"
    frames.mkdir(parents=True, exist_ok=True)
    scale = f"scale={width}:-2:out_range=pc,format=yuvj420p,setsar=1"
    pattern = str(frames / "%04d.jpg")
    gpu = True
    try:
        run_ffmpeg(["-hwaccel", "cuda", "-hwaccel_output_format", "cuda", "-i", str(video), "-an",
                    "-vf", f"fps={rate},hwdownload,format=nv12,{scale}", "-q:v", "5", pattern], timeout=120, nice=True)
    except (RuntimeError, OSError):
        gpu = False
        for f in frames.glob("*.jpg"):
            f.unlink()
        run_ffmpeg(["-skip_frame", "nokey", "-i", str(video), "-an", "-vf", f"fps={rate},{scale}", "-q:v", "5", pattern],
                   timeout=120, nice=True)
    n = len(list(frames.glob("*.jpg")))
    if not n:
        raise RuntimeError("no frames for the timeline")
    st = next(s for s in probe(frames / "0001.jpg")["streams"] if s.get("width"))
    tmp = out.with_name(out.stem + ".tmp.jpg")
    run_ffmpeg(["-framerate", "1", "-i", pattern, "-vf", f"tile={n}x1", "-frames:v", "1", "-q:v", "6", str(tmp)],
               timeout=60, nice=True)
    tmp.replace(out)
    return {"frames": n, "rate": rate, "w": int(st["width"]), "h": int(st["height"]), "gpu": gpu}


def audio_peaks(video: Path, work: Path, per_s: int = 20) -> list[float]:
    """How loud the clip is, `per_s` values a second from 0 (quiet, -50 dB and below) to 1 (full
    scale), for the editor's sound wave. Empty when the clip has no sound."""
    raw = work / "audio.raw"
    n = 200
    try:
        run_ffmpeg(["-i", str(video), "-vn", "-ac", "1", "-ar", str(per_s * n), "-f", "s16le", str(raw)], timeout=60,
                   nice=True)
    except RuntimeError:
        return []
    data = array("h")
    data.frombytes(raw.read_bytes()[: (raw.stat().st_size // 2) * 2])
    if sys.byteorder == "big":
        data.byteswap()
    out = []
    for i in range(0, len(data), n):
        chunk = data[i:i + n]
        peak = max(max(chunk), -min(chunk)) / 32768
        db = 20 * math.log10(peak) if peak > 0 else -60.0
        out.append(round(min(1.0, max(0.0, (db + 50) / 50)), 3))
    return out


# JPEG needs full-range YUV. Some streams do not tag their colour range, and ffmpeg 7 then
# refuses to pick one, so convert explicitly.
_JPEG_VF = "scale={w}:-2:out_range=pc,format=yuvj420p"


def thumbnail(video: Path, at: float, out: Path) -> None:
    run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(video), "-frames:v", "1", "-vf", _JPEG_VF.format(w=360), "-q:v", "4",
                str(out)])


def extract_audio(snippet: Path, ss: float, dur: float, out_wav: Path) -> None:
    run_ffmpeg(["-ss", f"{ss:.3f}", "-t", f"{dur:.3f}", "-i", str(snippet), "-vn", "-ac", "1", "-ar", "16000",
                "-c:a", "pcm_s16le", str(out_wav)])


def frame(snippet: Path, at: float, out: Path, width: int = 960) -> None:
    vf = _JPEG_VF.format(w=width) if str(out).lower().endswith((".jpg", ".jpeg")) else f"scale={width}:-2"
    run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(snippet), "-frames:v", "1", "-vf", vf, str(out)])
