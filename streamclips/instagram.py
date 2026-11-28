"""Instagram Reels publishing through Meta's official Graph API (Instagram API with Facebook Login).

Flow per post: re-mux the rendered clip to the Reels spec (video copied, AAC audio at
`instagram.audio_kbps`, index at the front), create a REELS container with a resumable upload,
send the file straight from this host to rupload.facebook.com, wait until Instagram has
processed it, publish, and read back the permalink. No video ever needs a public link.

The stored credential is a Facebook Page access token (from `clips ig login`). Page tokens
made from a long-lived user token do not expire; they stop working if the Page, the app or
the permissions are removed. The token is never printed or logged.

Per-post state lives in posts.posted["instagram"]; when what goes out is shared with Facebook
(publish.py). The same Page token publishes Facebook Reels (facebook.py) and reads the numbers.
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

from . import db, posts, publish

log = logging.getLogger("clips.instagram")

AUTO_MODES = publish.AUTO_MODES
CAPTION_MAX, HASHTAG_MAX = 2200, 30
# The token's permissions: publishing (Instagram, Facebook Reels) and reading the numbers back.
PERMISSIONS = ("instagram_basic", "instagram_content_publish", "instagram_manage_insights", "pages_show_list",
               "pages_read_engagement", "pages_manage_posts", "pages_manage_engagement", "read_insights")


class InstagramError(RuntimeError):
    """A publishing step failed; the message is safe to show (secrets scrubbed)."""


class ContainerStuck(InstagramError):
    """This container will not take the video any more; a fresh container may."""


# rupload's answer once a container has given up on an upload that failed while processing
NOT_UPLOADABLE = "not in the status to upload"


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
    Error = InstagramError  # facebook.Client raises FacebookError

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
            raise self.Error(self._scrub(f"{method} {url.split('?')[0]} failed: {exc}")) from None
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code >= 400 or "error" in body:
            e = body.get("error", {}) if isinstance(body, dict) else {}
            msg = e.get("error_user_msg") or e.get("message") or (getattr(r, "text", "") or "")[:300]
            code = "/".join(str(x) for x in (e.get("code"), e.get("error_subcode")) if x)
            raise self.Error(self._scrub(f"HTTP {r.status_code} {code}: {msg}".replace("  ", " ")))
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
        """Send the video to the container. Instagram works on the file before it answers; when
        that takes longer than about 30 s it answers ProcessingFailedError and keeps nothing
        (the container stays IN_PROGRESS with 0 bytes, tested 2026-11-27), but sending again to the
        same container then usually finishes in seconds. Sometimes the container refuses the
        second send instead ("not in the status to upload a video"), or every send runs into the
        same 30 s limit: then ContainerStuck, and publish_post starts a fresh container."""
        size = path.stat().st_size
        url = f"{self.c['rupload']}/{self.c['api_version']}/{container}"
        auth = {"Authorization": f"OAuth {self.token}"}
        tries = max(1, int(self.c.get("upload_tries") or 1))
        for n in range(1, tries + 1):
            off = self._uploaded(url, auth, size) if n > 1 else 0
            t0 = time.time()
            try:
                with open(path, "rb") as fh:
                    fh.seek(off)
                    b = self._call("POST", url, data=fh, headers={**auth, "offset": str(off), "file_size": str(size)},
                                   timeout=float(self.c["upload_timeout_s"]))
            except InstagramError as exc:
                if "ProcessingFailedError" not in str(exc):
                    raise InstagramError(f"{exc} (upload try {n} of {tries})") from None
                if NOT_UPLOADABLE in str(exc) or n == tries:
                    if self._finished(container):  # it got there after all
                        log.info("Instagram finished the upload by itself (try %d)", n)
                        return
                    raise ContainerStuck(f"{exc} (upload try {n} of {tries})") from None
                log.warning("Instagram answered ProcessingFailedError after %.0f s (try %d of %d); sending again",
                            time.time() - t0, n, tries)
                time.sleep(float(self.c.get("upload_retry_s") or 0))
                continue
            if b.get("success") is False:
                raise InstagramError(f"upload refused: {self._scrub(b.get('message', ''))}")
            log.info("uploaded %.1f MB to Instagram in %.1f s (try %d)", size / 1e6, time.time() - t0, n)
            return

    def _finished(self, container: str) -> bool:
        try:
            return self.status(container)[0] == "FINISHED"
        except InstagramError:
            return False

    def _uploaded(self, url: str, auth: dict, size: int) -> int:
        """Bytes Instagram already holds for this container (0 when it cannot say)."""
        try:
            off = int(self._call("GET", url, headers=auth).get("offset") or 0)
        except (InstagramError, TypeError, ValueError):
            return 0
        return off if 0 <= off < size else 0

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
    try:  # what the token may do: posting to Instagram and Facebook, reading their numbers
        granted = {p.get("permission") for p in get("me/permissions", access_token=long_user).get("data", [])
                   if p.get("status") == "granted"}
        missing = [p for p in PERMISSIONS if p not in granted]
    except InstagramError:
        missing = None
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
    return {**{k: v for k, v in data.items() if k != "page_token"}, "missing": missing}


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


def fit_kbps(duration_s: float, max_mb: float, audio_kbps: int, cap_kbps: int) -> int:
    """Video bitrate that keeps a clip of this length under max_mb (decimal MB), 10% to spare."""
    budget = max_mb * 8000 * 0.9 / max(float(duration_s), 1.0)
    return int(max(1000, min(cap_kbps, budget - audio_kbps)))


def fit(path: Path, max_mb: float, audio_kbps: int, cap_kbps: int = 10000) -> bool:
    """Re-encode the upload copy smaller when it is over max_mb (older clips rendered before
    render.max_file_mb). Returns True when it re-encoded."""
    if not max_mb or path.stat().st_size <= max_mb * 1e6:
        return False
    pr = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                        capture_output=True, text=True, timeout=60)
    try:
        dur = float(pr.stdout.strip())
    except ValueError:
        raise InstagramError("could not read the video's length") from None
    kbps = fit_kbps(dur, max_mb, audio_kbps, cap_kbps)
    out = path.with_name(path.stem + ".fit.mp4")
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-y", "-i", str(path), "-map", "0:v:0", "-map", "0:a:0?",
           "-c:v", "libx264", "-preset", "medium", "-profile:v", "high", "-pix_fmt", "yuv420p",
           "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.25)}k", "-bufsize", f"{kbps * 2}k", "-g", "120",
           "-c:a", "aac", "-b:a", f"{int(audio_kbps)}k", "-ar", "48000", "-ac", "2",
           "-movflags", "+faststart", "-use_editlist", "0", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise InstagramError(f"could not make the video smaller: {r.stderr.strip()[-300:]}")
    os.replace(out, path)
    if path.stat().st_size > max_mb * 1e6:
        raise InstagramError(f"the video is still over {max_mb:g} MB after re-encoding")
    log.info("upload copy re-encoded at %d kbit/s to stay under %g MB", kbps, max_mb)
    return True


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


# -- per-post state (shared with Facebook: publish.py) -------------------------------
def ig_entry(posted_json) -> dict | None:
    return publish.entry(posted_json, "instagram")


def set_entry(conn, cid: str, entry: dict, **post_fields) -> None:
    publish.set_entry(conn, cid, "instagram", entry, **post_fields)


def request_publish(conn, cid: str, by: str) -> tuple[bool, str]:
    """Owner pressed "Publish to Instagram now": the posts service picks it up within a minute."""
    return publish.request_publish(conn, cid, by, "instagram")


def recover_interrupted(conn, cfg=None) -> None:
    publish.recover_interrupted(conn, "instagram", cfg)


def due(rows: list[dict], now: datetime, icfg: dict, last_auto: float) -> tuple[dict | None, str]:
    return publish.due(rows, now, icfg, last_auto, "instagram")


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
        fit(tmp, float(icfg.get("max_upload_mb") or 0), int(icfg["audio_kbps"]), int(icfg.get("max_video_kbps") or 10000))
        fresh = max(1, int(icfg.get("containers_per_try") or 1))
        for k in range(1, fresh + 1):
            container = client.create_reel(text, cover_offset_ms(clip_dir))
            try:
                client.upload(container, tmp)
                break
            except ContainerStuck as exc:
                if k == fresh:
                    raise InstagramError(f"{exc}; {fresh} containers tried") from None
                log.warning("Instagram container %d of %d will not take the video (%s); starting a fresh one",
                            k, fresh, str(exc)[:160])
                time.sleep(float(icfg.get("upload_retry_s") or 0))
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
              **publish.posted_fields(conn, cid, by, now))
    db.event(conn, "instagram_published", login=cand["login"], detail={"candidate": cid, "media": media, "by": by})
    log.info("published %s on Instagram (%s)", cid, url or media)
    return url


def publish_step(conn, cfg, state: dict) -> bool:
    """One posts-service tick: publish at most one due post. `state` keeps the backoff."""
    return publish.step(conn, cfg, "instagram", state, lambda c, f, cid, by: publish_post(c, f, cid, by))
