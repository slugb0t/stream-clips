"""Wall-clock to recorded-media mapping, gap detection and snippet extraction."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Seg:
    chunk_path: str
    init_len: int
    pdt: float
    dur: float
    off: int
    length: int

    @property
    def end(self) -> float:
        return self.pdt + self.dur


def load_segments(conn, login: str, stream_id: str, t0: float, t1: float) -> list[Seg]:
    rows = conn.execute(
        "SELECT path, manifest, init_len FROM chunks WHERE login=? AND stream_id=? AND deleted=0 "
        "AND pdt_end > ? AND pdt_start < ? ORDER BY pdt_start",
        (login, stream_id, t0, t1),
    ).fetchall()
    segs: list[Seg] = []
    for r in rows:
        try:
            with open(r["manifest"]) as fh:
                for line in fh:
                    try:
                        m = json.loads(line)
                    except json.JSONDecodeError:
                        continue  # partially written last line of an open chunk
                    s = Seg(r["path"], r["init_len"] or 0, m["pdt"], m["dur"], m["off"], m["len"])
                    if s.end > t0 and s.pdt < t1:
                        segs.append(s)
        except FileNotFoundError:
            continue
    segs.sort(key=lambda s: s.pdt)
    return segs


def runs(segs: list[Seg], tol: float) -> list[list[Seg]]:
    """Split into contiguous runs (no gap larger than tol between segments)."""
    out: list[list[Seg]] = []
    for s in segs:
        if out and abs(s.pdt - out[-1][-1].end) <= tol and s.chunk_path.rsplit(".", 1)[-1] == out[-1][-1].chunk_path.rsplit(".", 1)[-1]:
            out[-1].append(s)
        else:
            out.append([s])
    return out


def covering_run(segs: list[Seg], t: float, tol: float) -> list[Seg] | None:
    for run in runs(segs, tol):
        if run[0].pdt - tol <= t <= run[-1].end + tol:
            return run
    return None


def media_end(conn, login: str, stream_id: str) -> float | None:
    row = conn.execute(
        "SELECT MAX(pdt_end) FROM chunks WHERE login=? AND stream_id=? AND deleted=0", (login, stream_id)
    ).fetchone()
    return row[0]


def write_concat(run: list[Seg], out_path: Path) -> float:
    """Byte-concatenate the run's segments into one file; returns the PDT of its first segment."""
    first_init_done = False
    with open(out_path, "wb") as out:
        cur_path = None
        fh = None
        try:
            for s in run:
                if s.chunk_path != cur_path:
                    if fh:
                        fh.close()
                    fh = open(s.chunk_path, "rb")
                    cur_path = s.chunk_path
                    if s.init_len and not first_init_done:
                        out.write(fh.read(s.init_len))
                        first_init_done = True
                fh.seek(s.off)
                out.write(fh.read(s.length))
        finally:
            if fh:
                fh.close()
    return run[0].pdt


def run_ffmpeg(args: list[str], timeout: float = 900, nice: bool = False) -> subprocess.CompletedProcess:
    """`nice`: at the lowest CPU priority, for work the site asks for while clips are processing."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error", *args]
    if nice:
        cmd = ["nice", "-n", "19", *cmd]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({p.returncode}): {p.stderr[-1500:]}")
    return p


def probe(path: str | Path) -> dict:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=start_time,duration:stream=codec_type,width,height,r_frame_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    if p.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {p.stderr[-500:]}")
    return json.loads(p.stdout)


def _remux(inp: list[str], out_mp4: Path) -> None:
    tmp = out_mp4.with_suffix(".tmp.mp4")
    run_ffmpeg([*inp, "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(tmp)])
    tmp.replace(out_mp4)


def _duration(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


def extract_snippet(run: list[Seg], t0: float, t1: float, out_mp4: Path, work: Path,
                    tol: float = 1.0) -> tuple[float, float, str]:
    """Stream-copy the segments covering [t0, t1] into an MP4.

    Returns (pdt of t=0, pdt of end, method). Snippet time t maps to PDT pdt0 + t only if the
    stream's own timestamps are continuous. Twitch can restart them between live segments
    (Streamlink drops those discontinuity tags), so the result is checked against the manifest
    duration. On a mismatch each segment is re-based on its own with ffmpeg's concat demuxer
    (method "rebased"); if that still disagrees the extraction fails instead of misaligning.
    """
    sel = [s for s in run if s.end > t0 and s.pdt < t1]
    if not sel:
        raise RuntimeError("no segments in range")
    work.mkdir(parents=True, exist_ok=True)
    expected = sum(s.dur for s in sel)
    ext = "m4s" if sel[0].init_len else "ts"
    raw = work / f"concat.{ext}"
    pdt0 = write_concat(sel, raw)
    _remux(["-i", str(raw)], out_mp4)
    raw.unlink(missing_ok=True)
    got = _duration(out_mp4)
    if abs(got - expected) <= tol:
        return pdt0, sel[-1].end, "bytes"

    segdir = work / "segs"
    segdir.mkdir(exist_ok=True)
    lines = []
    for i, s in enumerate(sel):
        f = segdir / f"{i:05d}.{ext}"
        with open(s.chunk_path, "rb") as fh, open(f, "wb") as out:
            if s.init_len:
                out.write(fh.read(s.init_len))
            fh.seek(s.off)
            out.write(fh.read(s.length))
        lines.append(f"file '{f}'\nduration {s.dur:.3f}\n")
    lst = segdir / "list.txt"
    lst.write_text("".join(lines))
    _remux(["-f", "concat", "-safe", "0", "-i", str(lst)], out_mp4)
    for f in segdir.iterdir():
        f.unlink()
    segdir.rmdir()
    got2 = _duration(out_mp4)
    if abs(got2 - expected) > tol:
        out_mp4.unlink(missing_ok=True)
        raise RuntimeError(f"timeline mismatch: manifest {expected:.2f}s, bytes {got:.2f}s, rebased {got2:.2f}s")
    return pdt0, sel[-1].end, "rebased"
