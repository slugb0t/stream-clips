"""clips-web: private review site (HTTP Basic auth, no TLS: keep it on a private network)."""

from __future__ import annotations

import base64
import hmac
import html
import json
import mimetypes
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db
from .config import Config

REASONS = [
    ("good_setup_payoff", "Setup and payoff both there"),
    ("no_setup", "Missing setup"),
    ("no_payoff", "Missing payoff"),
    ("timing_early", "Starts or ends too early"),
    ("timing_late", "Starts or ends too late"),
    ("bad_crop", "Layout or crop wrong"),
    ("caption_errors", "Caption errors"),
    ("audio_issue", "Audio problem"),
    ("boring", "Not interesting"),
    ("off_topic", "Not GTA VI content"),
    ("duplicate", "Duplicate of another clip"),
    ("chat_only", "Chat event, nothing on screen"),
]
EVAL_REASONS = [("missed_highlight", "A clip-worthy moment was here"), ("nothing", "Nothing worth clipping")]

CSS = """
:root{--bg:#0f1115;--fg:#e8e8ea;--mut:#9aa0a6;--card:#191c22;--line:#2a2e36;--acc:#7cc4ff;--ok:#5fd38d;--bad:#ff7b7b;--warn:#f5c26b}
@media (prefers-color-scheme: light){:root{--bg:#f6f7f9;--fg:#15171a;--mut:#5f6368;--card:#fff;--line:#dfe2e6;--acc:#0b63c5;--ok:#1a8f4c;--bad:#c62828;--warn:#9a6700}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.45 -apple-system,system-ui,Segoe UI,Roboto,sans-serif}
header{padding:12px 16px;border-bottom:1px solid var(--line);display:flex;gap:14px;flex-wrap:wrap;align-items:center}
header a{color:var(--fg);text-decoration:none;font-weight:600}header a.on{color:var(--acc)}
main{padding:12px 16px;max-width:1100px;margin:0 auto}h1,h2{font-size:18px;margin:18px 0 8px}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{padding:6px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.wrap{overflow-x:auto}.mut{color:var(--mut)}.ok{color:var(--ok)}.bad{color:var(--bad)}.warn{color:var(--warn)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow:hidden}
.card img{width:100%;aspect-ratio:9/16;object-fit:cover;display:block;background:#000}.card .b{padding:8px;font-size:12px}
.card a{color:inherit;text-decoration:none}.pill{display:inline-block;padding:1px 7px;border-radius:9px;border:1px solid var(--line);font-size:11px}
video{width:100%;max-width:420px;background:#000;border-radius:10px}.row{display:flex;gap:16px;flex-wrap:wrap}
.col{flex:1 1 320px;min-width:0}label{display:block;margin:4px 0}textarea{width:100%;min-height:60px;background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px}
button{font:inherit;padding:9px 14px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);margin:4px 6px 4px 0}
button.acc{background:var(--ok);color:#000;border:0}button.rej{background:var(--bad);color:#000;border:0}
pre{white-space:pre-wrap;word-break:break-word;font-size:12px;background:var(--card);padding:8px;border-radius:8px;border:1px solid var(--line)}
"""


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.media_root = Path(cfg["paths"]["media_root"]).resolve()
        self.reports_root = Path(cfg["paths"]["reports_root"]).resolve()
        self.tz = ZoneInfo(cfg["run"]["timezone"])
        self._local = threading.local()
        try:
            self.password = Path(cfg["paths"]["web_password_file"]).read_text().strip()
        except OSError:
            self.password = None

    def conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            c = db.connect(self.cfg["paths"]["state_db"])
            self._local.conn = c
        return c

    def ts(self, t, fmt="%m-%d %H:%M:%S") -> str:
        if not t:
            return "-"
        return datetime.fromtimestamp(t, self.tz).strftime(fmt)

    def media_url(self, path: str | Path) -> str:
        p = Path(path).resolve()
        try:
            rel = p.relative_to(self.media_root)
        except ValueError:
            return "#"
        return "/media/" + urllib.parse.quote(str(rel).replace(os.sep, "/"))


def page(title: str, body: str, nav: str = "") -> bytes:
    links = [("/", "Status"), ("/review", "Review"), ("/eval", "Miss check"), ("/reports", "Reports")]
    nav_html = "".join(f'<a href="{h}" class="{"on" if h == nav else ""}">{t}</a>' for h, t in links)
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8><meta name=viewport content='width=device-width,"
            f"initial-scale=1'><title>{html.escape(title)}</title><style>{CSS}</style></head><body><header>"
            f"<strong>Clips</strong>{nav_html}</header><main>{body}</main></body></html>").encode()


def run_day(conn, t: float | None = None):
    run = db.active_run(conn) or conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    if not run:
        return None, None
    t = t or time.time()
    return run, int((t - run["started_at"]) // 86400) + 1


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "clips"

    def log_message(self, fmt, *args):  # quiet
        pass

    # -- plumbing ------------------------------------------------------------
    def _auth(self) -> bool:
        if not self.app.password:
            self._send(503, b"web password file missing", "text/plain")
            return False
        h = self.headers.get("Authorization", "")
        if h.startswith("Basic "):
            try:
                user, _, pw = base64.b64decode(h[6:]).decode().partition(":")
                if hmac.compare_digest(user, self.app.cfg["web"]["user"]) and hmac.compare_digest(pw, self.app.password):
                    return True
            except Exception:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="clips"')
        self.end_headers()
        return False

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, to: str) -> None:
        self.send_response(303)
        self.send_header("Location", to)
        self.end_headers()

    def _file(self, root: Path, rel: str) -> None:
        p = (root / urllib.parse.unquote(rel)).resolve()
        if not str(p).startswith(str(root)) or not p.is_file():
            return self._send(404, b"not found", "text/plain")
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if p.suffix in (".srt", ".ass", ".txt", ".md", ".jsonl"):
            ctype = "text/plain; charset=utf-8"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        code = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                code = 206
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        if "download" in (urllib.parse.urlparse(self.path).query or ""):
            self.send_header("Content-Disposition", f'attachment; filename="{p.name}"')
        self.end_headers()
        with open(p, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                buf = fh.read(min(1 << 20, left))
                if not buf:
                    break
                try:
                    self.wfile.write(buf)
                except (BrokenPipeError, ConnectionResetError):
                    return
                left -= len(buf)

    # -- routing ---------------------------------------------------------------
    def do_GET(self):
        if not self._auth():
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        try:
            if path == "/":
                return self._send(200, self.status_page())
            if path == "/api/status":
                return self._send(200, json.dumps(status_json(self.app)).encode(), "application/json")
            if path == "/review":
                return self._send(200, self.review_page(q))
            if path.startswith("/c/"):
                return self._send(200, self.candidate_page(path[3:]))
            if path == "/eval":
                return self._send(200, self.eval_page())
            if path.startswith("/e/"):
                return self._send(200, self.eval_detail(path[3:]))
            if path == "/reports":
                return self._send(200, self.reports_page())
            if path.startswith("/reports/"):
                return self._file(self.app.reports_root, path[len("/reports/"):])
            if path.startswith("/media/"):
                return self._file(self.app.media_root, path[len("/media/"):])
            return self._send(404, page("Not found", "<p>Not found</p>"))
        except Exception as exc:
            return self._send(500, page("Error", f"<pre>{html.escape(repr(exc))}</pre>"))

    def do_HEAD(self):
        return self.do_GET()

    def do_POST(self):
        if not self._auth():
            return
        n = int(self.headers.get("Content-Length") or 0)
        form = urllib.parse.parse_qs(self.rfile.read(n).decode())
        path = urllib.parse.urlparse(self.path).path
        conn = self.app.conn()
        if path.startswith("/c/") and path.endswith("/review"):
            cid = path[3:-len("/review")]
            self._save_review(conn, cid, "candidate", form)
            nxt = form.get("next", [""])[0]
            return self._redirect(nxt if nxt.startswith("/") else f"/c/{urllib.parse.quote(cid)}")
        if path.startswith("/c/") and path.endswith("/story"):
            cid = path[3:-len("/story")]
            from .worker import Worker

            w = Worker.__new__(Worker)
            w.cfg, w.conn = self.app.cfg, conn
            try:
                new_id = w.enqueue_story(cid)
                db.event(conn, "story_requested", detail={"parent": cid})
                return self._redirect(f"/c/{urllib.parse.quote(new_id)}")
            except ValueError as exc:
                return self._send(400, page("Error", f"<p>{html.escape(str(exc))}</p>"))
        if path.startswith("/e/") and path.endswith("/review"):
            eid = path[3:-len("/review")]
            self._save_review(conn, eid, "eval", form)
            return self._redirect("/eval")
        return self._send(404, b"not found", "text/plain")

    def _save_review(self, conn, target: str, kind: str, form: dict) -> None:
        verdict = form.get("verdict", [""])[0]
        if verdict not in ("accept", "reject", "unsure", "missed", "nothing"):
            return
        opened = float(form.get("opened", ["0"])[0] or 0)
        seconds = round(time.time() - opened, 1) if opened else None
        conn.execute("INSERT INTO reviews(target_id,kind,t,verdict,reasons,note,seconds) VALUES(?,?,?,?,?,?,?)",
                     (target, kind, time.time(), verdict, json.dumps(form.get("reason", [])),
                      form.get("note", [""])[0][:2000], seconds))

    # -- pages -------------------------------------------------------------------
    def status_page(self) -> bytes:
        a = self.app
        conn = a.conn()
        now = time.time()
        st = status_json(a, conn)
        run = st["run"]
        hdr = (f"<p>Run <b>{html.escape(run['run_id'])}</b>, day {run['day']} of {a.cfg['run']['days']}: "
               f"{a.ts(run['started_at'], '%Y-%m-%d %H:%M')} to {a.ts(run['planned_end'], '%Y-%m-%d %H:%M')} ({html.escape(a.cfg['run']['timezone'])})</p>"
               if run else "<p class=warn>No pilot run started yet (acceptance phase).</p>")
        svc = " ".join(f"<span class='pill {'ok' if v is not None and v < 120 else 'bad'}'>{k}: "
                       f"{'-' if v is None else f'{v:.0f}s'}</span>" for k, v in st["heartbeats_age_s"].items())
        auth = st["auth"]
        hdr += f"<p>{svc} <span class='pill {'ok' if auth.get('ok') else 'bad'}'>twitch auth</span></p>"
        rows = []
        for c in st["channels"]:
            seg_age = c["last_segment_age_s"]
            chat_age = c["last_chat_age_s"]
            cls = {"recording": "ok", "waiting_capacity": "warn", "metadata_stale": "bad", "unresolved": "bad",
                   "starting": "warn"}.get(c["state"], "mut")
            rows.append(
                f"<tr><td><b>{html.escape(c['login'])}</b></td><td class={cls}>{c['state']}</td>"
                f"<td>{html.escape(c['game'] or '-')}</td><td>{c['viewers'] or '-'}</td>"
                f"<td>{c['quality'] or '-'} {'' if seg_age is None else f'({seg_age:.0f}s ago)'}</td>"
                f"<td>{'-' if chat_age is None else f'{chat_age:.0f}s ago'}</td>"
                f"<td>{'-' if c['latency_s'] is None else f'{c['latency_s']:.1f}s'}</td></tr>")
        table = ("<div class=wrap><table><tr><th>Channel</th><th>State</th><th>Category</th><th>Viewers</th>"
                 "<th>Video</th><th>Chat</th><th>Latency</th></tr>" + "".join(rows) + "</table></div>")
        counts = " ".join(f"<span class=pill>{k}: {v}</span>" for k, v in st["candidates_24h"].items())
        disk = st["disk"]
        ev_rows = "".join(
            f"<tr><td class=mut>{a.ts(e['t'])}</td><td>{html.escape(e['login'] or '')}</td><td>{html.escape(e['kind'])}</td>"
            f"<td class=mut>{html.escape((e['detail'] or '')[:140])}</td></tr>"
            for e in conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 25"))
        body = (f"<h1>Status</h1>{hdr}{table}<h2>Candidates, last 24 h</h2><p>{counts or 'none'}</p>"
                f"<h2>Disk</h2><p>Raw video {disk['raw_gb']:.1f} GB of {disk['raw_quota_gb']} GB quota; media volume used "
                f"{disk['media_used_gb']:.1f} GB. Oldest queued job: {st['oldest_queued_age_s'] or 0:.0f}s.</p>"
                f"<h2>Recent events</h2><div class=wrap><table>{ev_rows}</table></div>")
        return page("Clips status", body, "/")

    def review_page(self, q: dict) -> bytes:
        a = self.app
        conn = a.conn()
        status = q.get("status", ["ready"])[0]
        login = q.get("channel", [""])[0]
        run, day = run_day(conn)
        sql = "SELECT * FROM candidates WHERE status=?"
        args: list = [status]
        if login:
            sql += " AND login=?"
            args.append(login)
        sql += " ORDER BY created_at DESC LIMIT 120"
        cands = conn.execute(sql, args).fetchall()
        rated = {r["target_id"]: r["verdict"] for r in conn.execute(
            "SELECT target_id, verdict FROM reviews WHERE kind='candidate' ORDER BY t")}

        def card(c):
            prefix = "" if c["preset"] == "short" else f"{c['preset']}_"
            thumb = a.media_url(Path(c["dir"]) / f"{prefix}thumb.jpg") if c["status"] == "ready" else ""
            dur = (c["refined_end"] or c["clamp_end"] or c["src_end"] or 0) - (c["refined_start"] or c["clamp_start"] or c["src_start"] or 0)
            v = rated.get(c["id"])
            badge = f"<span class='pill {'ok' if v == 'accept' else 'bad' if v == 'reject' else ''}'>{v}</span>" if v else ""
            img = f"<img loading=lazy src='{thumb}'>" if thumb else ""
            return (f"<div class=card><a href='/c/{urllib.parse.quote(c['id'])}'>{img}<div class=b><b>{html.escape(c['login'])}</b>"
                    f" {badge}<br>{a.ts(c['media_onset'])} · {dur:.0f}s · x{c['peak_ratio'] or 0:.1f}"
                    f"{' · ' + c['preset'] if c['preset'] != 'short' else ''}</div></a></div>")

        sample_html = ""
        if run and day:
            samp = conn.execute("SELECT * FROM candidates WHERE daily_sample=? AND run_id=? ORDER BY media_onset",
                                (day, run["run_id"])).fetchall()
            done = sum(1 for c in samp if c["id"] in rated)
            sample_html = (f"<h2>Today's review set (day {day}): {done} of {len(samp)} rated</h2>"
                           f"<div class=grid>{''.join(card(c) for c in samp) or '<p class=mut>Not picked yet.</p>'}</div>")
        statuses = ["ready", "queued", "processing", "deferred", "media_ready", "detected", "excluded", "failed"]
        filt = " ".join(f"<a class=pill href='/review?status={s}'>{s}</a>" for s in statuses)
        body = (f"<h1>Review</h1>{sample_html}<h2>All {html.escape(status)} candidates</h2><p>{filt}</p>"
                f"<div class=grid>{''.join(card(c) for c in cands) or '<p class=mut>None.</p>'}</div>")
        return page("Review", body, "/review")

    def candidate_page(self, cid: str) -> bytes:
        a = self.app
        conn = a.conn()
        cid = urllib.parse.unquote(cid)
        c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
        if c is None:
            return page("Not found", "<p>No such candidate.</p>")
        d = Path(c["dir"])
        prefix = "" if c["preset"] == "short" else f"{c['preset']}_"
        vid = d / f"{prefix}portrait.mp4"
        video = (f"<video controls playsinline preload=metadata src='{a.media_url(vid)}'></video>"
                 f"<p><a href='{a.media_url(vid)}?download=1'>Download captioned</a> · "
                 f"<a href='{a.media_url(d / f'{prefix}portrait_clean.mp4')}?download=1'>clean</a> · "
                 f"<a href='{a.media_url(d / f'{prefix}captions.srt')}'>SRT</a> · "
                 f"<a href='{a.media_url(d / f'{prefix}post.txt')}'>post text</a> · "
                 f"<a href='{a.media_url(d / 'snippet.mp4')}'>source snippet</a></p>") if vid.exists() else \
            f"<p class=warn>Not rendered: {html.escape(c['status'])} {html.escape(c['status_reason'] or '')}</p>"
        transcript = ""
        try:
            ev = json.loads((d / f"{prefix}evidence.json").read_text())
            transcript = html.escape(ev.get("transcript", ""))
        except (OSError, json.JSONDecodeError):
            pass
        chat = ""
        try:
            ex = json.loads((d / "chat.json").read_text()).get("excerpt", [])
            chat = "\n".join(f"{a.ts(m['t'], '%H:%M:%S')} {m['n']}: {m['m']}" for m in ex[-50:])
        except (OSError, json.JSONDecodeError):
            pass
        prev = conn.execute("SELECT * FROM reviews WHERE target_id=? ORDER BY t DESC", (cid,)).fetchall()
        prev_html = "".join(f"<li>{a.ts(r['t'])}: <b>{r['verdict']}</b> {html.escape(', '.join(json.loads(r['reasons'] or '[]')))}"
                            f" {html.escape(r['note'] or '')}</li>" for r in prev)
        nxt = conn.execute("SELECT id FROM candidates WHERE status='ready' AND created_at<? ORDER BY created_at DESC LIMIT 1",
                           (c["created_at"],)).fetchone()
        reasons = "".join(f"<label><input type=checkbox name=reason value={k}> {html.escape(t)}</label>" for k, t in REASONS)
        form = (f"<form method=post action='/c/{urllib.parse.quote(cid)}/review'><input type=hidden name=opened value={time.time():.0f}>"
                f"<input type=hidden name=next value='{('/c/' + urllib.parse.quote(nxt['id'])) if nxt else '/review'}'>"
                f"{reasons}<textarea name=note placeholder='Note (optional)'></textarea><br>"
                f"<button class=acc name=verdict value=accept>Accept</button><button class=rej name=verdict value=reject>Reject</button>"
                f"<button name=verdict value=unsure>Unsure</button></form>")
        story = ""
        if c["preset"] == "short" and c["snippet_t0"]:
            story = (f"<form method=post action='/c/{urllib.parse.quote(cid)}/story'><button>Render 60 to 90 s story "
                     f"version</button></form>")
        fields = [("Channel", c["login"]), ("Status", f"{c['status']} {c['status_reason'] or ''}"), ("Preset", c["preset"]),
                  ("Chat onset / peak / end", f"{a.ts(c['chat_onset'])} / {a.ts(c['chat_peak'])} / {a.ts(c['chat_end'])}"),
                  ("Peak", f"x{c['peak_ratio']} ({c['peak_capped']} msgs, {c['peak_unique']} chatters; baseline "
                           f"{c['baseline_capped']:.1f} / {c['baseline_unique']:.1f})"),
                  ("Chat to video offset", f"{c['latency_offset']:.1f}s"),
                  ("Original source", f"{a.ts(c['src_start'])} to {a.ts(c['src_end'])}"),
                  ("Clamped", f"{a.ts(c['clamp_start'])} to {a.ts(c['clamp_end'])}"),
                  ("Refined", f"{a.ts(c['refined_start'])} to {a.ts(c['refined_end'])}"),
                  ("Flags", c["flags"]), ("Run / config / revision", f"{c['run_id']} / {c['config_hash']} / {c['revision']}"),
                  ("Timing", f"extract {c['extract_s']}s, ASR {c['asr_s']}s, render {c['render_s']}s, "
                             f"ready {((c['ready_at'] or 0) - (c['created_at'] or 0)):.0f}s after detection"),
                  ("Error", c["error"] or "")]
        ftable = "".join(f"<tr><th>{k}</th><td>{html.escape(str(v))}</td></tr>" for k, v in fields)
        body = (f"<h1>{html.escape(cid)}</h1><div class=row><div class=col>{video}{story}</div><div class=col>"
                f"<h2>Rate</h2>{form}<ul>{prev_html}</ul><h2>Transcript</h2><p>{transcript or '<span class=mut>none</span>'}</p>"
                f"</div></div><h2>Details</h2><div class=wrap><table>{ftable}</table></div>"
                f"<h2>Chat around the spike</h2><pre>{html.escape(chat) or 'none'}</pre>")
        return page(cid, body, "/review")

    def eval_page(self) -> bytes:
        a = self.app
        conn = a.conn()
        rated = {r["target_id"]: r["verdict"] for r in conn.execute("SELECT target_id, verdict FROM reviews WHERE kind='eval'")}
        rows = conn.execute("SELECT * FROM eval_windows ORDER BY created_at DESC LIMIT 100").fetchall()
        items = "".join(f"<tr><td><a href='/e/{urllib.parse.quote(e['id'])}'>{html.escape(e['login'])}</a></td>"
                        f"<td>{a.ts(e['t_start'])}</td><td>{rated.get(e['id'], '<span class=warn>unrated</span>')}</td></tr>"
                        for e in rows)
        body = ("<h1>Miss check</h1><p>Random 60 s windows from recorded GTA VI time with no chat spike nearby. "
                "Mark any that contain a moment worth clipping: that measures what the detector misses.</p>"
                f"<div class=wrap><table><tr><th>Channel</th><th>Start ({html.escape(a.cfg['run']['timezone'])})</th><th>Rating</th></tr>{items}</table></div>")
        return page("Miss check", body, "/eval")

    def eval_detail(self, eid: str) -> bytes:
        a = self.app
        conn = a.conn()
        eid = urllib.parse.unquote(eid)
        e = conn.execute("SELECT * FROM eval_windows WHERE id=?", (eid,)).fetchone()
        if e is None:
            return page("Not found", "<p>No such window.</p>")
        vid = Path(e["dir"]) / "window.mp4"
        form = (f"<form method=post action='/e/{urllib.parse.quote(eid)}/review'><input type=hidden name=opened value={time.time():.0f}>"
                f"<textarea name=note placeholder='What was missed? (optional)'></textarea><br>"
                f"<button class=rej name=verdict value=missed>Missed highlight</button>"
                f"<button class=acc name=verdict value=nothing>Nothing worth clipping</button>"
                f"<button name=verdict value=unsure>Unsure</button></form>")
        body = (f"<h1>{html.escape(e['login'])} {a.ts(e['t_start'])}</h1><video controls playsinline preload=metadata "
                f"src='{a.media_url(vid)}'></video>{form}<p class=mut>{html.escape(e['sample_rule'] or '')}</p>")
        return page("Miss check", body, "/eval")

    def reports_page(self) -> bytes:
        a = self.app
        items = []
        if a.reports_root.exists():
            for p in sorted(a.reports_root.rglob("*"), reverse=True):
                if p.is_file() and p.suffix in (".md", ".json", ".html"):
                    rel = p.relative_to(a.reports_root).as_posix()
                    items.append(f"<li><a href='/reports/{urllib.parse.quote(rel)}'>{html.escape(rel)}</a></li>")
        return page("Reports", f"<h1>Reports</h1><ul>{''.join(items) or '<li>none yet</li>'}</ul>", "/reports")


def status_json(app: App, conn=None) -> dict:
    conn = conn or app.conn()
    now = time.time()
    run, day = run_day(conn)
    hb = {k: (now - v if v else None) for k, v in (
        ("monitor", db.meta_get(conn, "monitor_heartbeat")), ("chat", db.meta_get(conn, "chat_heartbeat")),
        ("worker", db.meta_get(conn, "worker_heartbeat")))}
    chans = []
    for c in conn.execute("SELECT * FROM channels WHERE enabled=1 ORDER BY cfg_order"):
        chans.append({"login": c["login"], "state": c["state"], "game": c["game_name"], "viewers": c["viewers"],
                      "stream_id": c["stream_id"], "desired": bool(c["desired_capture"]), "quality": c["rec_quality"],
                      "last_segment_age_s": (now - c["rec_last_segment"]) if c["desired_capture"] and c["rec_last_segment"] else None,
                      "last_chat_age_s": (now - c["chat_last_msg"]) if c["desired_capture"] and c["chat_last_msg"] else None,
                      "latency_s": c["latency_s"], "meta_age_s": (now - c["meta_fresh_at"]) if c["meta_fresh_at"] else None,
                      "broadcaster_id": c["broadcaster_id"], "resolve_note": c["resolve_note"]})
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM candidates WHERE created_at>? GROUP BY status", (now - 86400,))}
    oldest = conn.execute("SELECT MIN(queued_at) FROM candidates WHERE status='queued'").fetchone()[0]
    raw = conn.execute("SELECT COALESCE(SUM(bytes),0) FROM chunks WHERE deleted=0").fetchone()[0]
    try:
        stv = os.statvfs(app.cfg["paths"]["media_root"])
        used = (stv.f_blocks - stv.f_bfree) * stv.f_frsize
    except OSError:
        used = 0
    return {
        "now": now,
        "run": ({"run_id": run["run_id"], "started_at": run["started_at"], "planned_end": run["planned_end"],
                 "ended_at": run["ended_at"], "day": day} if run else None),
        "heartbeats_age_s": hb,
        "auth": db.meta_get(conn, "auth_state", {}) or {},
        "category": db.meta_get(conn, "category"),
        "channels": chans,
        "candidates_24h": counts,
        "oldest_queued_age_s": (now - oldest) if oldest else None,
        "disk": {"raw_gb": raw / 1e9, "raw_quota_gb": app.cfg["retention"]["raw_quota_gb"], "media_used_gb": used / 1e9},
    }


def serve(cfg: Config) -> None:
    Handler.app = App(cfg)
    port = int(os.environ.get("CLIPS_WEB_PORT") or cfg["web"]["port"])
    srv = ThreadingHTTPServer((cfg["web"]["bind"], port), Handler)
    srv.daemon_threads = True
    srv.serve_forever()
