"""End-to-end timing test against a synthetic Twitch-style live HLS source (run on the service host).

Builds 2 s TS segments whose frames show their own media time, serves a sliding live
playlist with EXT-X-PROGRAM-DATE-TIME, an ad break, missing segments and a discontinuity
tag, records it with the real Recorder, then runs the real Worker on hand-made candidates.
Prints gap/chunk facts and writes first frames of rendered clips for visual timing checks.
"""

import json
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, "/opt/clips/current")
from streamclips import config, db, render  # noqa: E402
from streamclips.media import run_ffmpeg  # noqa: E402
from streamclips.recorder import Recorder  # noqa: E402

ROOT = Path("/var/cache/clips/work/synthtest")
SEG = 2.0
N = 60
ADS = set(range(20, 25))       # segments 20-24 are ads (EXTINF title contains "Amazon")
MISSING = (40, 41)             # server stalls, then its window jumps past these: a real sequence gap
DISC_AT = 30                   # discontinuity tag between live segments (Streamlink ignores it on Twitch)
PTS_SHIFT = 5.0                # segments >= DISC_AT get +5 s stream timestamps (under ffmpeg's 10 s auto-fix)
STEP = 0.5                     # one new segment every 0.5 s (accelerated)
T0 = time.time() - 600         # PDT of segment 0


def build_segments(d: Path) -> None:
    font = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"
    if not (d / "seg_059.ts").exists():
        d.mkdir(parents=True, exist_ok=True)
        run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=60", "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000",
                    "-t", str(N * SEG), "-vf", f"drawtext=fontfile={font}:text='%{{pts\\:hms}}':fontsize=110:fontcolor=white:"
                    "box=1:boxcolor=black@0.8:x=60:y=420", "-c:v", "h264_nvenc", "-preset", "p4", "-g", "120", "-bf", "0",
                    "-c:a", "aac", "-f", "segment", "-segment_time", "2", "-segment_format", "mpegts", "-reset_timestamps", "0",
                    str(d / "seg_%03d.ts")], timeout=600)
    if not (d / "shifted.ok").exists():
        for n in range(DISC_AT, N):
            src, tmp = d / f"seg_{n:03d}.ts", d / f"seg_{n:03d}.tmp.ts"
            run_ffmpeg(["-copyts", "-i", str(src), "-map", "0", "-c", "copy", "-output_ts_offset", str(PTS_SHIFT),
                        "-muxdelay", "0", "-muxpreload", "0", "-f", "mpegts", str(tmp)])
            tmp.replace(src)
        (d / "shifted.ok").write_text("1")


class Live:
    start = None
    def playlist(self) -> str:
        avail = min(N, int((time.time() - self.start) / STEP) + 6)
        if MISSING[0] < avail <= MISSING[-1] + 1:
            avail = MISSING[0]                      # stall: the missing segments never reach the edge
        first = max(0, avail - 6)
        if avail > MISSING[-1] + 1:
            first = max(first, MISSING[-1] + 1)     # then jump past them
        lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{int(SEG)}", f"#EXT-X-MEDIA-SEQUENCE:{first}"]
        for n in range(first, avail):
            if n == DISC_AT:
                lines.append("#EXT-X-DISCONTINUITY")
            pdt = datetime.fromtimestamp(T0 + n * SEG, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
            lines.append(f"#EXT-X-PROGRAM-DATE-TIME:{pdt}")
            lines.append(f"#EXTINF:{SEG:.3f},{'Amazon|ad' if n in ADS else 'live'}")
            lines.append(f"seg_{n:03d}.ts")
        if avail >= N:
            lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"


def serve(d: Path, live: Live) -> int:
    class H(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(d), **k)
        def log_message(self, *a):
            pass
        def do_GET(self):
            if self.path.startswith("/live.m3u8"):
                body = live.playlist().encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            return super().do_GET()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def main():
    shutil.rmtree(ROOT / "run", ignore_errors=True)
    segdir = ROOT / "src"
    build_segments(segdir)
    cfg = config.load()
    cfg["paths"]["state_db"] = str(ROOT / "run" / "state.db")
    cfg["paths"]["media_root"] = str(ROOT / "run" / "media")
    cfg["paths"]["work_root"] = str(ROOT / "run" / "work")
    cfg["capture"]["chunk_seconds"] = 20
    conn = db.connect(cfg["paths"]["state_db"])
    db.init(conn)
    conn.execute("INSERT INTO channels(login,enabled,broadcaster_id,live,stream_id,desired_capture,state) "
                 "VALUES('synthtest',1,'0',1,'s1',1,'recording')")
    live = Live()
    port = serve(segdir, live)

    class FakeStream:
        url = f"http://127.0.0.1:{port}/live.m3u8"

    rec = Recorder(cfg, "synthtest")

    def fake_resolve():
        from streamlink import Streamlink
        return Streamlink(), FakeStream(), "synthetic"

    rec._resolve = fake_resolve
    live.start = time.time()
    t = time.time()
    reason = rec.record("s1")
    print(f"recorder stopped: {reason} after {time.time() - t:.1f}s")
    chunks = conn.execute("SELECT id, pdt_start, pdt_end, n_segments, bytes FROM chunks ORDER BY pdt_start").fetchall()
    print("chunks (media time = PDT - T0):")
    for c in chunks:
        print(f"  chunk {c['id']}: {c['pdt_start'] - T0:6.1f} .. {c['pdt_end'] - T0:6.1f}  segs={c['n_segments']}")
    print("gaps:")
    for g in conn.execute("SELECT * FROM gaps ORDER BY t_start"):
        print(f"  {g['kind']:5} {g['t_start'] - T0:6.1f} .. {g['t_end'] - T0:6.1f}  {g['reason']}")
    r = conn.execute("SELECT * FROM recordings").fetchone()
    print(f"recording: segments={r['segments']} ad_segments={r['ad_segments']} failed={r['failed_segments']}")

    # Candidates: one inside continuous media, one whose window spans the missing-segment gap,
    # one whose onset falls inside the ad break (must fail explicitly).
    conn.execute("INSERT INTO eligible_intervals(login,stream_id,game_id,prev_kind,first_obs,last_obs,closed,close_reason) "
                 "VALUES('synthtest','s1','X','stream_start',?,?,1,'offline')", (T0, T0 + N * SEG))
    # gapshort: 19 s after the gap, onset 2 s in -> allowed (>= min_len/2) but flagged short_setup.
    # gapok: 23 s after the gap, onset 6 s in -> clamped and rendered (also short_setup).
    tests = {"cont": (60.0, 64.0), "gapshort": (86.0, 88.0), "gapok": (90.0, 92.0), "inad": (44.0, 46.0)}
    for name, (onset, peak) in tests.items():
        s, e = onset - 25, peak + 15
        conn.execute(
            "INSERT INTO candidates(id,login,stream_id,run_id,created_at,config_hash,revision,preset,chat_onset,chat_peak,chat_end,"
            "peak_ratio,peak_capped,peak_unique,baseline_capped,baseline_unique,n_msgs,latency_offset,media_onset,media_peak,"
            "src_start,src_end,flags,status,dir) VALUES(?,?,?,?,?,?,?,'short',?,?,?,4,40,30,5,4,100,0,?,?,?,?,'[]','detected',?)",
            (f"synth-{name}", "synthtest", "s1", "test", time.time() - 1000, "test", "test", T0 + onset, T0 + peak, T0 + peak + 5,
             T0 + onset, T0 + peak, T0 + s, T0 + e, str(ROOT / "run" / "media" / "candidates" / name)))
    from streamclips.worker import Worker
    w = Worker(cfg)
    w.promote()
    while w.extract_one():
        pass
    while w.process_one():
        pass
    print("candidates:")
    for c in conn.execute("SELECT * FROM candidates ORDER BY id"):
        line = f"  {c['id']:12} {c['status']:8} {c['status_reason'] or ''} flags={c['flags']}"
        if c["clamp_start"]:
            line += f" clamp={c['clamp_start'] - T0:.1f}..{c['clamp_end'] - T0:.1f}"
        if c["refined_start"]:
            line += f" refined={c['refined_start'] - T0:.1f}..{c['refined_end'] - T0:.1f}"
        if c["snippet_t0"]:
            line += f" snippet0={c['snippet_t0'] - T0:.1f}"
        print(line)
        if c["status"] == "ready":
            d = Path(c["dir"])
            length = c["refined_end"] - c["refined_start"]
            render.frame(d / "portrait_clean.mp4", 0.05, ROOT / f"first_{c['id']}.jpg", 540)
            render.frame(d / "portrait_clean.mp4", length - 0.1, ROOT / f"last_{c['id']}.jpg", 540)
            print(f"    expected labels: first ~ {c['refined_start'] - T0:.2f}s, last ~ {c['refined_end'] - T0 - 0.1:.2f}s; "
                  f"ASR {c['asr_s']}s render {c['render_s']}s")


if __name__ == "__main__":
    main()
