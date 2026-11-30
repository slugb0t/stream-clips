"""clips-web: private review site (HTTP Basic auth, no TLS: keep it on a private network).

web.allow_from limits which client addresses may connect at all (see config.py); with only the
Proxmox host listed, the site answers tailnet requests relayed by the host and nothing else on the LAN.

The site is the app in web/ (Nuxt, built into the release's webui/ folder by deploy/deploy.sh)
talking to the JSON API in api.py under /api. Media and report files are served as files. The
older server-rendered pages live on under /classic (their links and redirects get the prefix);
without a built app (tests, a dev checkout) they are served at / as before.
"""

from __future__ import annotations

import base64
import hmac
import http.cookies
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

from . import api, db, postdesk, streamerdesk, taste, topclips
from .config import Config

REASONS = [*taste.TAGS_GOOD, *taste.TAGS_BAD]  # shared with the Posts page (the pilot list until 2026-11-20 was a subset)
EVAL_REASONS = [("missed_highlight", "A clip-worthy moment was here"), ("nothing", "Nothing worth clipping")]
WEBUI = Path(__file__).resolve().parent.parent / "webui"  # the built app, next to the package in a release
CLASSIC = "/classic"
TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css", ".json": "application/json",
         ".svg": "image/svg+xml", ".woff2": "font/woff2", ".woff": "font/woff", ".ico": "image/x-icon",
         ".webmanifest": "application/manifest+json", ".html": "text/html; charset=utf-8", ".txt": "text/plain; charset=utf-8"}
ASSET_SUFFIXES = (".js", ".mjs", ".css", ".map", ".json", ".svg", ".png", ".ico", ".woff", ".woff2", ".webmanifest")
_LINK = re.compile(r"""(\b(?:href|action)=)(["']?)/(?!/|media/|reports/|classic(?=[/"'\s>?]|$))""")


def classic_links(text: str, prefix: str = CLASSIC) -> str:
    """Point an old page's site links and form targets at /classic (not media or report files),
    and add a link back to the app."""
    text = _LINK.sub(lambda m: f"{m.group(1)}{m.group(2)}{prefix}/", text)
    return text.replace("<strong>Clips</strong>", '<strong>Clips</strong><a href="/">New app</a>', 1)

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
.col{flex:1 1 320px;min-width:0}label{display:block;margin:4px 0}textarea{font:inherit;font-size:16px;width:100%;min-height:60px;background:var(--card);color:var(--fg);border:1px solid var(--line);border-radius:8px}
button{font:inherit;padding:9px 14px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);margin:4px 6px 4px 0}
button.acc{background:var(--ok);color:#000;border:0}button.rej{background:var(--bad);color:#000;border:0}
pre{white-space:pre-wrap;word-break:break-word;font-size:12px;background:var(--card);padding:8px;border-radius:8px;border:1px solid var(--line)}
.tags{display:flex;flex-wrap:wrap;gap:4px;margin:4px 0 8px}.tag{padding:6px 10px;border:1px solid var(--line);border-radius:14px;
font-size:13px;background:var(--card);margin:0}.tag input{margin-right:6px}.tag:has(input:checked){border-color:var(--acc);color:var(--acc)}
"""


class App:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.media_root = Path(cfg["paths"]["media_root"]).resolve()
        self.reports_root = Path(cfg["paths"]["reports_root"]).resolve()
        self.webui = WEBUI if (WEBUI / "index.html").is_file() else None
        self.tz = ZoneInfo(cfg["run"]["timezone"])
        self._local = threading.local()
        try:
            self.password = Path(cfg["paths"]["web_password_file"]).read_text().strip()
        except OSError:
            self.password = None
        db.init(self.conn())  # new columns and tables, if this service starts first after an upgrade

    def helix(self):
        """The Twitch API for the Streamers page (account check, category search). clips-monitor
        keeps the token fresh; this process only reads it."""
        if getattr(self, "_helix", None) is None:
            from .twitch import Helix, TokenProvider

            tw = self.cfg["twitch"]
            self._helix = Helix(TokenProvider(tw["client_id"], self.cfg["paths"]["token_file"], owner=False),
                                float(tw["helix_timeout_s"]))
        return self._helix

    def login_flow(self):
        """The Twitch login started from Settings' Get started card (`twitch.SiteLogin`)."""
        if getattr(self, "_login_flow", None) is None:
            from .twitch import SiteLogin

            self._login_flow = SiteLogin(self.cfg["paths"]["token_file"], self.cfg["twitch"]["scopes"],
                                         on_login=self._logged_in)
        return self._login_flow

    def _logged_in(self, tok: dict) -> None:
        """Runs in the login thread once the token is stored: Settings shows step 1 done right away,
        and clips-monitor confirms it on its next check."""
        conn = self.conn()
        db.meta_set(conn, "auth_state", {"ok": True, "t": time.time()})
        db.event(conn, "auth_login", detail={"user": tok.get("user_login"), "from": "site"})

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

    def media_url(self, path: str | Path, version: bool = False) -> str:
        """/media/ link; with `version`, "?v=<modified time>" so a file edited in place is fetched again."""
        p = Path(path).resolve()
        try:
            rel = p.relative_to(self.media_root)
        except ValueError:
            return "#"
        url = "/media/" + urllib.parse.quote(str(rel).replace(os.sep, "/"))
        if version:
            try:
                url += f"?v={int(p.stat().st_mtime)}"
            except OSError:
                pass
        return url


def page(title: str, body: str, nav: str = "") -> bytes:
    links = [("/posts", "Posts"), ("/queue", "Queue"), ("/streamers", "Streamers"), ("/review", "Pilot review"),
             ("/eval", "Miss check"), ("/", "Status"), ("/reports", "Reports")]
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
    prefix = ""  # CLASSIC while serving an old page under /classic

    def log_message(self, fmt, *args):  # quiet
        pass

    # -- plumbing ------------------------------------------------------------
    def _allowed(self) -> bool:
        allow = self.app.cfg["web"].get("allow_from") or []
        if allow and self.client_address[0] not in allow:
            self._send(403, b"forbidden", "text/plain")
            return False
        return True

    def _same_origin(self) -> bool:
        """Forms and API writes must come from this site (browsers resend Basic auth cross-site)."""
        src = self.headers.get("Origin") or self.headers.get("Referer") or ""
        if not src:
            return True  # scripts and agents send neither
        host = urllib.parse.urlparse(src).netloc
        return host == self.headers.get("Host", "")

    def _auth(self) -> bool:
        if not self._allowed():
            return False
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

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", cookies: list[str] = ()) -> None:
        if self.prefix and ctype.startswith("text/html"):
            body = classic_links(body.decode(), self.prefix).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        self.wfile.write(body)

    # Remembered list filters (per browser): Posts in "pf", Review in "rf".
    def _cookie(self, name: str) -> str:
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return ""
        return urllib.parse.unquote(jar[name].value) if name in jar else ""

    @staticmethod
    def _set_cookie(name: str, value: str) -> str:
        age = 60 * 86400 if value else 0
        return f"{name}={urllib.parse.quote(value)}; Path=/; Max-Age={age}; SameSite=Lax; HttpOnly"

    def _filters(self, name: str, q: dict, keys: tuple[str, ...]) -> tuple[dict, list[str]]:
        """Filters from the URL (and remember them), else the remembered ones; ?reset=1 forgets."""
        if "reset" in q:
            return {}, [self._set_cookie(name, "")]
        given = {k: q[k][0] for k in keys if q.get(k)}
        if any(k in q for k in keys):
            return {k: [v] for k, v in given.items()}, [self._set_cookie(name, urllib.parse.urlencode(given))]
        saved = urllib.parse.parse_qs(self._cookie(name))
        return {k: v for k, v in saved.items() if k in keys}, []

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json")

    def _redirect(self, to: str) -> None:
        if self.prefix and to.startswith("/") and not to.startswith(("//", "/media/", "/reports/", self.prefix)):
            to = self.prefix + to
        self.send_response(303)
        self.send_header("Location", to)
        self.end_headers()

    def _file(self, root: Path, rel: str, cache: str | None = None) -> None:
        p = (root / urllib.parse.unquote(rel)).resolve()
        if not p.is_relative_to(root) or not p.is_file():
            return self._send(404, b"not found", "text/plain")
        size = p.stat().st_size
        ctype = TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or "application/octet-stream"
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
        if cache:
            self.send_header("Cache-Control", cache)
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
            if path.startswith("/api/"):
                return self._json(*api.route(self.app, "GET", path, q))
            if path.startswith("/media/"):
                return self._file(self.app.media_root, path[len("/media/"):])
            if path.startswith("/reports/"):
                return self._file(self.app.reports_root, path[len("/reports/"):])
            if path == CLASSIC or path.startswith(CLASSIC + "/"):
                self.prefix = CLASSIC
                return self._classic_get(path[len(CLASSIC):] or "/", q)
            if self.app.webui:
                return self._app_file(path)
            return self._classic_get(path, q)
        except Exception as exc:
            if path.startswith("/api/"):
                return self._json(500, {"error": repr(exc)})
            return self._send(500, page("Error", f"<pre>{html.escape(repr(exc))}</pre>"))

    def _app_file(self, path: str) -> None:
        """A file of the built app, else its index.html (the app routes /, /posts, /p/<id> and so on)."""
        root = self.app.webui
        raw = path.lstrip("/")
        rel = urllib.parse.unquote(raw)
        p = (root / rel).resolve() if rel else root
        if rel and p.is_relative_to(root) and p.is_file():
            return self._file(root, raw, "public, max-age=31536000, immutable" if rel.startswith("_nuxt/") else "no-cache")
        if rel.startswith("_nuxt/") or rel.lower().endswith(ASSET_SUFFIXES):
            return self._send(404, b"not found", "text/plain")
        return self._file(root, "index.html", "no-store")

    def _classic_get(self, path: str, q: dict):
        """The older server-rendered pages."""
        if path == "/":
            return self._send(200, self.status_page())
        if path == "/posts":
            lq, cookies = self._filters("pf", q, postdesk.FILTER_KEYS)
            if "offset" in q:
                lq["offset"] = q["offset"]
            return self._send(200, page(*postdesk.list_page(self.app, lq), nav="/posts"), cookies=cookies)
        if path.startswith("/p/"):
            lq, _ = self._filters("pf", {}, postdesk.FILTER_KEYS)
            did, last = q.get("did", [""])[0], q.get("last", [""])[0]
            return self._send(200, page(*postdesk.post_page(self.app, urllib.parse.unquote(path[3:]), lq, did, last),
                                        nav="/posts"))
        if path == "/queue":
            return self._send(200, page(*postdesk.queue_page(self.app), nav="/queue"))
        if path == "/streamers":
            return self._send(200, page(*streamerdesk.page(self.app, q.get("msg", [""])[0][:200]), nav="/streamers"))
        if path == "/review":
            rq, cookies = self._filters("rf", q, ("status", "channel"))
            return self._send(200, self.review_page(rq), cookies=cookies)
        if path.startswith("/c/"):
            return self._send(200, self.candidate_page(path[3:]))
        if path == "/eval":
            return self._send(200, self.eval_page())
        if path.startswith("/e/"):
            return self._send(200, self.eval_detail(path[3:]))
        if path == "/reports":
            return self._send(200, self.reports_page())
        return self._send(404, page("Not found", "<p>Not found</p>"))

    def do_HEAD(self):
        return self.do_GET()

    def do_POST(self):
        if not self._auth():
            return
        if not self._same_origin():
            return self._send(403, b"cross-site request refused", "text/plain")
        path = urllib.parse.urlparse(self.path).path
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        # Screenshot uploads (base64 JPEG) may be a few MB; every other request is small.
        limit = (float(self.app.cfg["analytics"]["max_upload_mb"]) * 4 / 3 + 0.1) * 1e6 if path.endswith("/stats/read") else 1e6
        if not 0 <= n <= limit:
            self.close_connection = True
            if path.startswith("/api/"):
                return self._json(413, {"error": "request too large"})
            return self._send(413, b"request too large", "text/plain")
        raw = self.rfile.read(n).decode()
        if path.startswith("/api/"):
            try:
                body = json.loads(raw or "{}")
            except json.JSONDecodeError:
                return self._json(400, {"error": "invalid JSON"})
            if not isinstance(body, dict):
                return self._json(400, {"error": "expected a JSON object"})
            try:
                return self._json(*api.route(self.app, "POST", path, {}, body))
            except Exception as exc:
                return self._json(500, {"error": repr(exc)})
        if path.startswith(CLASSIC + "/"):
            self.prefix = CLASSIC
            path = path[len(CLASSIC):]
        form = urllib.parse.parse_qs(raw, keep_blank_values=True)
        conn = self.app.conn()
        if path.startswith("/p/"):
            cid = urllib.parse.unquote(path[3:])
            action = form.get("action", [""])[0]
            back = form.get("back", [""])[0]
            # Decide where to go first: the next clip in the remembered list, as it was before this change.
            lq, _ = self._filters("pf", {}, postdesk.FILTER_KEYS)
            nxt = postdesk.next_after(conn, lq, cid) if action in postdesk.MOVE_ON else None
            ok, msg = postdesk.handle_action(self.app, cid, form, api.SOURCE)
            if not ok:
                return self._send(400, page("Error", f"<p>{html.escape(msg)}</p><p><a href='/p/{urllib.parse.quote(cid)}'>Back</a></p>"))
            if back.startswith("/") and not back.startswith("//"):
                return self._redirect(back)
            if action in postdesk.MOVE_ON:
                done = urllib.parse.urlencode({"did": action, "last": cid})
                return self._redirect(f"/p/{urllib.parse.quote(nxt)}?{done}" if nxt else "/posts")
            return self._redirect(f"/p/{urllib.parse.quote(cid)}")
        if path == "/queue/done":
            for cid in form.get("cid", [])[:100]:
                postdesk.handle_action(self.app, cid, {"action": ["done"]}, api.SOURCE)
            return self._redirect("/queue")
        if path == "/streamers":
            ok, msg = streamerdesk.handle(self.app, form, api.SOURCE)
            return self._redirect("/streamers?" + urllib.parse.urlencode({"msg": msg if ok else f"Not done: {msg}"}))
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
        api.save_review(self.app, target, kind, form.get("verdict", [""])[0], form.get("reason", []),
                        form.get("note", [""])[0], float(form.get("opened", ["0"])[0] or 0) or None)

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
            badge = (f"<span class='pill {'ok' if v == 'accept' else 'bad' if v == 'reject' else ''}'>"
                     f"{postdesk.VERDICT_BADGE.get(v, v)}</span>" if v else "")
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

        def rlink(**kw) -> str:
            return "/review?" + urllib.parse.urlencode({k: v for k, v in {"status": status, "channel": login, **kw}.items()})

        filt = " ".join(f"<a class=pill href='{rlink(status=s)}' style='{'border-color:var(--acc)' if s == status else ''}'>"
                        f"{s}</a>" for s in statuses)
        logins = [r[0] for r in conn.execute("SELECT DISTINCT login FROM candidates ORDER BY login")]
        filt += (f" <form method=get action=/review style='display:inline'><input type=hidden name=status value='{html.escape(status)}'>"
                 f"<select name=channel onchange='this.form.submit()'><option value=''>All streamers</option>"
                 + "".join(f"<option {'selected' if x == login else ''}>{html.escape(x)}</option>" for x in logins)
                 + "</select></form>")
        about = ("<p class=mut>The pilot's measurement. Rate each day's random review set as Good clip, Bad clip or "
                 "Not sure, with tags: the pilot report uses these to say how many clips are worth posting per streamer. "
                 "Your ratings here and your Approve or Reject on <a href=/posts>Posts</a> both teach the picker; "
                 "the latest one counts per clip. Captions, approving and posting happen on Posts.</p>")
        body = (f"<h1>Pilot review</h1>{about}{sample_html}<h2>All {html.escape(status)} candidates</h2><p>{filt}</p>"
                f"<div class=grid>{''.join(card(c) for c in cands) or '<p class=mut>None.</p>'}</div>")
        return page("Pilot review", body, "/review")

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
            (f"<p class=mut>Video files deleted by clean-up ({html.escape(c['purge_note'] or '')}, {a.ts(c['purged_at'])}).</p>"
             if c["purged_at"] else
             f"<p class=warn>Not rendered: {html.escape(c['status'])} {html.escape(c['status_reason'] or '')}</p>")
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
        prev_html = "".join(f"<li>{a.ts(r['t'])}: <b>{postdesk.VERDICT_LABEL.get(r['verdict'], r['verdict'])}</b> "
                            f"{html.escape(taste.tag_text(json.loads(r['reasons'] or '[]'), r['note'] or ''))}"
                            f"{' (on Posts)' if r['page'] == 'posts' else ''}</li>" for r in prev)
        ticked = set(json.loads(prev[0]["reasons"] or "[]")) if prev else set()
        rq = urllib.parse.parse_qs(self._cookie("rf"))  # stay inside the Review page's streamer filter
        rlogin = rq.get("channel", [""])[0]
        nxt = conn.execute("SELECT id FROM candidates WHERE status='ready' AND created_at<? AND (?='' OR login=?) "
                           "ORDER BY created_at DESC LIMIT 1", (c["created_at"], rlogin, rlogin)).fetchone()
        def chips(items) -> str:
            return "".join(f"<label class=tag><input type=checkbox name=reason value={k} {'checked' if k in ticked else ''}>"
                           f"{html.escape(t)}</label>" for k, t in items)

        reasons = (f"<b>Good</b><div class=tags>{chips(taste.TAGS_GOOD)}</div>"
                   f"<b>Bad</b><div class=tags>{chips(taste.TAGS_BAD)}</div>")
        form = (f"<form method=post action='/c/{urllib.parse.quote(cid)}/review'><input type=hidden name=opened value={time.time():.0f}>"
                f"<input type=hidden name=next value='{('/c/' + urllib.parse.quote(nxt['id'])) if nxt else '/review'}'>"
                f"{reasons}<textarea name=note placeholder='Note (optional)'></textarea><br>"
                f"<button class=acc name=verdict value=accept>Good clip</button><button class=rej name=verdict value=reject>"
                f"Bad clip</button><button name=verdict value=unsure>Not sure</button></form>")
        story = ""
        if c["preset"] == "short" and c["snippet_t0"] and not topclips.is_top(c):
            story = (f"<form method=post action='/c/{urllib.parse.quote(cid)}/story'><button>Render 60 to 90 s story "
                     f"version</button></form>")
        tw = topclips.info(c)
        made = ([("Twitch top clip", f"\"{tw.get('title', '')}\", {tw.get('views', 0)} views, rank {tw.get('rank')}, "
                                     f"clipped by {tw.get('clipped_by') or 'a viewer'}: {tw.get('url', '')}")] if tw else
                [("Chat onset / peak / end", f"{a.ts(c['chat_onset'])} / {a.ts(c['chat_peak'])} / {a.ts(c['chat_end'])}"),
                 ("Peak", f"x{c['peak_ratio']} ({c['peak_capped']} msgs, {c['peak_unique']} chatters; baseline "
                          f"{c['baseline_capped'] or 0:.1f} / {c['baseline_unique'] or 0:.1f})"),
                 ("Chat to video offset", f"{c['latency_offset'] or 0:.1f}s")])
        fields = [("Channel", c["login"]), ("Status", f"{c['status']} {c['status_reason'] or ''}"), ("Preset", c["preset"]),
                  *made,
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
        body = ("<h1>Miss check</h1><p>Random 60 s windows from recorded time with no chat spike nearby. "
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
