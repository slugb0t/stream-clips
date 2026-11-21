"""Instagram Reels publishing through Meta's official Graph API (Instagram API with Facebook Login).

Flow per post: re-mux the rendered clip to the Reels spec (video copied, AAC audio at
`instagram.audio_kbps`, index at the front), create a REELS container with a resumable upload,
send the file straight from this host to rupload.facebook.com, wait until Instagram has
processed it, publish, and read back the permalink. No video ever needs a public link.

The stored credential is a Facebook Page access token (from `clips ig login`). Page tokens
made from a long-lived user token do not expire; they stop working if the Page, the app or
the permissions are removed. The token is never printed or logged.

Per-post state lives in posts.posted["instagram"]:
  {"state": "queued" | "publishing" | "done" | "failed", "at", "by", "url", "id", "error", "attempts"}
Entries without "state" are manual "Posted on Instagram" marks and count as done.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, posts

log = logging.getLogger("clips.instagram")

AUTO_MODES = {"off": (), "approved": ("approved",), "all": ("approved", "auto_picked")}
CAPTION_MAX, HASHTAG_MAX = 2200, 30


class InstagramError(RuntimeError):
    """A publishing step failed; the message is safe to show (secrets scrubbed)."""


# -- credentials --------------------------------------------------------------------
def load_token(icfg: dict) -> dict | None:
    try:
        data = json.loads(Path(icfg["token_path"]).read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return data if data.get("page_token") and data.get("ig_user_id") else None


def save_token(icfg: dict, data: dict) -> None:
    p = Path(icfg["token_path"])
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".instagram-")
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def connected(icfg: dict) -> bool:
    return Path(icfg["token_path"]).exists()


def ready(cfg) -> bool:
    return bool(cfg["instagram"]["enabled"]) and connected(cfg["instagram"])


# -- API client ---------------------------------------------------------------------
class Client:
    def __init__(self, icfg: dict, token: dict | None = None, session=None):
        self.c = icfg
        tok = token or load_token(icfg)
        if not tok:
            raise InstagramError("Instagram is not connected: run `clips ig login`")
        self.token, self.ig = tok["page_token"], str(tok["ig_user_id"])
        if session is None:
            import requests

            session = requests.Session()
        self.http = session

    def _scrub(self, text: str) -> str:
        return str(text).replace(self.token, "***")

    def _url(self, path: str) -> str:
        return f"{self.c['graph']}/{self.c['api_version']}/{path}"

    def _call(self, method: str, url: str, **kw) -> dict:
        kw.setdefault("timeout", float(self.c["request_timeout_s"]))
        headers = kw.pop("headers", {"Authorization": f"Bearer {self.token}"})
        try:
            r = self.http.request(method, url, headers=headers, **kw)
        except Exception as exc:  # noqa: BLE001  (requests errors can include the URL)
            raise InstagramError(self._scrub(f"{method} {url.split('?')[0]} failed: {exc}")) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "error" in body:
            e = body.get("error", {}) if isinstance(body, dict) else {}
            msg = e.get("error_user_msg") or e.get("message") or (getattr(r, "text", "") or "")[:300]
            code = "/".join(str(x) for x in (e.get("code"), e.get("error_subcode")) if x)
            raise InstagramError(self._scrub(f"HTTP {r.status_code} {code}: {msg}".replace("  ", " ")))
        return body

    def account(self) -> dict:
        return self._call("GET", self._url(self.ig), params={"fields": "username,followers_count,media_count"})

    def quota(self) -> tuple[int, int]:
        b = self._call("GET", self._url(f"{self.ig}/content_publishing_limit"), params={"fields": "quota_usage,config"})
        d = (b.get("data") or [{}])[0]
        return int(d.get("quota_usage") or 0), int((d.get("config") or {}).get("quota_total") or 50)

    def create_reel(self, caption: str, thumb_offset_ms: int) -> str:
        b = self._call("POST", self._url(f"{self.ig}/media"), data={
            "media_type": "REELS", "upload_type": "resumable", "caption": caption,
            "share_to_feed": "true" if self.c.get("share_to_feed", True) else "false",
            "thumb_offset": str(int(thumb_offset_ms))})
        if not b.get("id"):
            raise InstagramError("Instagram returned no container id")
        return str(b["id"])

    def upload(self, container: str, path: Path) -> None:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            b = self._call("POST", f"{self.c['rupload']}/{self.c['api_version']}/{container}", data=fh,
                           headers={"Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(size)},
                           timeout=float(self.c["upload_timeout_s"]))
        if b.get("success") is False:
            raise InstagramError(f"upload refused: {self._scrub(b.get('message', ''))}")

    def status(self, container: str) -> tuple[str, str]:
        b = self._call("GET", self._url(container), params={"fields": "status_code,status"})
        return str(b.get("status_code") or ""), str(b.get("status") or "")

    def publish(self, container: str) -> str:
        b = self._call("POST", self._url(f"{self.ig}/media_publish"), data={"creation_id": container})
        if not b.get("id"):
            raise InstagramError("Instagram returned no media id")
        return str(b["id"])

    def permalink(self, media_id: str) -> str:
        try:
            return str(self._call("GET", self._url(media_id), params={"fields": "permalink"}).get("permalink") or "")
        except InstagramError as exc:
            log.warning("published, but the permalink lookup failed: %s", exc)
            return ""


def login(icfg: dict, app_id: str, app_secret: str, user_token: str, username: str = "", session=None) -> dict:
    """Swap a user token from the Graph API Explorer for a non-expiring Page token and store it."""
    if session is None:
        import requests

        session = requests.Session()
    secrets = [app_secret, user_token]

    def scrub(s) -> str:
        s = str(s)
        for x in secrets:
            s = s.replace(x, "***") if x else s
        return s

    def get(path, **params):
        try:
            r = session.request("GET", f"{icfg['graph']}/{icfg['api_version']}/{path}", params=params,
                                timeout=float(icfg["request_timeout_s"]))
            body = r.json()
        except Exception as exc:  # noqa: BLE001
            raise InstagramError(scrub(f"request to {path} failed: {exc}")) from None
        if r.status_code >= 400 or "error" in body:
            raise InstagramError(scrub(f"{path}: {body.get('error', {}).get('message', r.status_code)}"))
        return body

    long_user = get("oauth/access_token", grant_type="fb_exchange_token", client_id=app_id,
                    client_secret=app_secret, fb_exchange_token=user_token)["access_token"]
    secrets.append(long_user)
    pages = get("me/accounts", access_token=long_user,
                fields="id,name,access_token,instagram_business_account{id,username}").get("data", [])
    linked = [p for p in pages if p.get("instagram_business_account")]
    if username:
        linked = [p for p in linked if p["instagram_business_account"].get("username", "").lower() == username.lower()]
    if not linked:
        raise InstagramError("no Facebook Page with a linked Instagram account was shared with this app; when "
                             "generating the token, allow the Page and the Instagram account")
    page = linked[0]
    data = {"page_token": page["access_token"], "page_id": page["id"], "page_name": page.get("name", ""),
            "ig_user_id": page["instagram_business_account"]["id"],
            "username": page["instagram_business_account"].get("username", ""), "saved_at": time.time()}
    save_token(icfg, data)
    return {k: v for k, v in data.items() if k != "page_token"}


# -- file and caption ---------------------------------------------------------------
def prepare(src: Path, dst: Path, audio_kbps: int) -> Path:
    """Reels upload copy: video stream copied, AAC audio re-encoded, moov atom first, no edit list."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
           "-c:v", "copy", "-c:a", "aac", "-b:a", f"{int(audio_kbps)}k", "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", "-use_editlist", "0", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not dst.exists():
        raise InstagramError(f"could not prepare the video: {r.stderr.strip()[-300:]}")
    return dst


def post_text(row, login_: str, pcfg: dict) -> str:
    tags = json.loads(row["hashtags"] or "[]")[:HASHTAG_MAX]
    text = posts.compose(row["caption"] or "", tags, login_, pcfg)
    if not (row["caption"] or "").strip():
        raise InstagramError("the post has no caption yet")
    return text[:CAPTION_MAX]


def cover_offset_ms(clip_dir: Path) -> int:
    """Same frame as the clip's thumbnail: the chat peak, `post_peak_s` before the end."""
    try:
        ev = json.loads((clip_dir / "evidence.json").read_text())
        return int(max(0.0, float(ev["duration_s"]) - float(ev["post_peak_s"])) * 1000)
    except (OSError, ValueError, KeyError, TypeError):
        return 0


# -- per-post state -----------------------------------------------------------------
def ig_entry(posted_json) -> dict | None:
    try:
        posted = json.loads(posted_json or "{}") if isinstance(posted_json, str) else (posted_json or {})
    except json.JSONDecodeError:
        return None
    e = posted.get("instagram")
    if e is not None and "state" not in e:
        e = dict(e, state="done")
    return e


def set_entry(conn, cid: str, entry: dict, **post_fields) -> None:
    row = conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    posted = json.loads((row["posted"] if row else None) or "{}")
    posted["instagram"] = entry
    db.update(conn, "posts", "candidate_id", cid, posted=json.dumps(posted), updated_at=time.time(), **post_fields)


def request_publish(conn, cid: str, by: str) -> tuple[bool, str]:
    """Owner pressed "Publish to Instagram now": the posts service picks it up within a minute."""
    row = conn.execute("SELECT status, posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    if row is None or row["status"] not in posts.PLANNED:
        return False, "approve the post first"
    e = ig_entry(row["posted"]) or {}
    if e.get("state") in ("done", "publishing", "queued"):
        return False, f"already {e['state']} on Instagram"
    set_entry(conn, cid, {"state": "queued", "at": time.time(), "by": by, "attempts": int(e.get("attempts") or 0)})
    return True, "queued for Instagram; it goes out within a minute or two"


def recover_interrupted(conn) -> None:
    """A publish cut off by a restart may or may not have reached Instagram: never retry it blindly."""
    for r in conn.execute("SELECT candidate_id, posted FROM posts WHERE posted LIKE '%\"publishing\"%'").fetchall():
        e = ig_entry(r["posted"]) or {}
        if e.get("state") == "publishing":
            set_entry(conn, r["candidate_id"], dict(e, state="failed", attempts=99,
                                                    error="interrupted by a restart; check the Instagram profile "
                                                          "before trying again"))


def due(rows: list[dict], now: datetime, icfg: dict, last_auto: float) -> tuple[dict | None, str]:
    """Next post to publish: owner requests first, then (auto mode) the earliest planned post whose
    slot has passed. `rows` are posts rows as dicts with plan_day, slot, status and posted."""
    queued = [r for r in rows if (ig_entry(r["posted"]) or {}).get("state") == "queued"]
    if queued:
        return min(queued, key=lambda r: (ig_entry(r["posted"]) or {}).get("at", 0)), "owner"
    statuses = AUTO_MODES.get(icfg.get("auto_publish", "off"), ())
    if not statuses or now.timestamp() - last_auto < float(icfg["min_gap_min"]) * 60:
        return None, ""
    cands = []
    for r in rows:
        if r["status"] not in statuses or not r["plan_day"] or not r["slot"]:
            continue
        e = ig_entry(r["posted"]) or {}
        if e.get("state") in ("done", "publishing") or int(e.get("attempts") or 0) >= int(icfg["max_attempts"]):
            continue
        at = datetime.strptime(f"{r['plan_day']} {r['slot']}", "%Y-%m-%d %H:%M").replace(tzinfo=now.tzinfo)
        age_h = (now - at).total_seconds() / 3600
        if 0 <= age_h <= float(icfg["max_overdue_h"]):
            cands.append((at, r))
    if not cands:
        return None, ""
    return min(cands, key=lambda x: x[0])[1], "auto"


def publish_post(conn, cfg, cid: str, by: str, client: Client | None = None, prepare_fn=prepare) -> str:
    """Publish one planned post now. Returns the permalink (may be "" if only the lookup failed)."""
    icfg, pcfg = cfg["instagram"], cfg["posts"]
    row = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    cand = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if row is None or cand is None:
        raise InstagramError("no such post")
    prev = ig_entry(row["posted"]) or {}
    if prev.get("state") == "done":
        raise InstagramError("already on Instagram")
    attempts = int(prev.get("attempts") or 0) + 1
    clip_dir = Path(cand["dir"])
    src = clip_dir / "portrait.mp4"
    tmp = Path(icfg["tmp_dir"]) / f"ig-{cid}.mp4"
    set_entry(conn, cid, {"state": "publishing", "at": time.time(), "by": by, "attempts": attempts})
    try:
        client = client or Client(icfg)
        text = post_text(row, cand["login"], pcfg)
        used, total = client.quota()
        if used >= total:
            raise InstagramError(f"Instagram's publishing limit is used up ({used} of {total} in 24 hours)")
        if not src.exists():
            raise InstagramError("the clip's video file is missing")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        prepare_fn(src, tmp, int(icfg["audio_kbps"]))
        container = client.create_reel(text, cover_offset_ms(clip_dir))
        client.upload(container, tmp)
        deadline = time.time() + float(icfg["process_timeout_s"])
        while True:
            code, detail = client.status(container)
            if code == "FINISHED":
                break
            if code in ("ERROR", "EXPIRED"):
                raise InstagramError(f"Instagram could not process the video ({code}): {detail}"[:300])
            if time.time() > deadline:
                raise InstagramError("Instagram is still processing the video; container left to expire unpublished")
            time.sleep(float(icfg["poll_s"]))
        media = client.publish(container)
    except InstagramError as exc:
        set_entry(conn, cid, {"state": "failed", "at": time.time(), "by": by, "attempts": attempts, "error": str(exc)})
        raise
    except Exception as exc:  # noqa: BLE001
        err = InstagramError(client._scrub(str(exc)) if isinstance(client, Client) else type(exc).__name__)
        set_entry(conn, cid, {"state": "failed", "at": time.time(), "by": by, "attempts": attempts, "error": str(err)})
        raise err from None
    finally:
        tmp.unlink(missing_ok=True)
    url = client.permalink(media)
    now = time.time()
    set_entry(conn, cid, {"state": "done", "at": now, "by": by, "attempts": attempts, "id": media, "url": url},
              status="posted", status_by=by, status_at=now)
    db.event(conn, "instagram_published", login=cand["login"], detail={"candidate": cid, "media": media, "by": by})
    log.info("published %s on Instagram (%s)", cid, url or media)
    return url


def publish_step(conn, cfg, state: dict) -> bool:
    """One posts-service tick: publish at most one due post. `state` keeps last_auto and backoff."""
    icfg = cfg["instagram"]
    if not ready(cfg):
        return False
    rows = [dict(r) for r in conn.execute(
        f"SELECT candidate_id, status, plan_day, slot, posted FROM posts WHERE status IN "
        f"({','.join('?' * len(posts.PLANNED))})", posts.PLANNED)]
    now = datetime.now(ZoneInfo(cfg["run"]["timezone"]))
    last_auto = float(db.meta_get(conn, "instagram_last_auto", 0) or 0)
    row, why = due(rows, now, icfg, last_auto)
    # after a failure, automatic posts pause; a button press by the owner always goes through
    if row is None or (why == "auto" and time.time() < state.get("backoff_until", 0)):
        return False
    by = (ig_entry(row["posted"]) or {}).get("by", "auto") if why == "owner" else "auto"
    try:
        publish_post(conn, cfg, row["candidate_id"], by)
        db.meta_set(conn, "instagram_error", None)
        if why == "auto":
            db.meta_set(conn, "instagram_last_auto", time.time())
    except InstagramError as exc:
        log.warning("Instagram publish failed for %s: %s", row["candidate_id"], exc)
        db.meta_set(conn, "instagram_error", {"t": time.time(), "candidate": row["candidate_id"], "error": str(exc)[:300]})
        state["backoff_until"] = time.time() + 1800
    return True
