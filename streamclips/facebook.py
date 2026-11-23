"""Facebook Reels publishing to the Page linked to the Instagram account, through Meta's official
Reels Publishing API. It uses the same Page token as Instagram (`clips ig login`); the token needs
pages_manage_posts (and pages_read_engagement, read_insights for the numbers).

Flow per post: the same Reels copy of the clip as Instagram (instagram.prepare), then
  1. POST /{page_id}/video_reels upload_phase=start           -> video_id
  2. POST rupload.facebook.com/video-upload/{ver}/{video_id}  the file, straight from this host
  3. POST /{page_id}/video_reels upload_phase=finish, video_state=PUBLISHED, description
  4. GET /{video_id}?fields=status until it is published, then its permalink_url
No video ever needs a public link. Meta allows 30 Reels per Page per 24 hours through the API.
State is in posts.posted["facebook"]; when posts go out is decided in publish.py.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from . import db, instagram, publish

log = logging.getLogger("clips.facebook")


class FacebookError(RuntimeError):
    """A publishing step failed; the message is safe to show (secrets scrubbed)."""


def connected(cfg) -> bool:
    tok = instagram.load_token(cfg["instagram"])
    return bool(tok and tok.get("page_id"))


def ready(cfg) -> bool:
    return bool(cfg["facebook"]["enabled"]) and connected(cfg)


class Client(instagram.Client):
    Error = FacebookError

    def __init__(self, cfg: dict, token: dict | None = None, session=None):
        tok = token or instagram.load_token(cfg["instagram"])
        if not tok or not tok.get("page_id"):
            raise FacebookError("Facebook is not connected: run `clips ig login` (one login for both)")
        super().__init__(dict(cfg["facebook"]), {"page_token": tok["page_token"], "ig_user_id": tok.get("ig_user_id", "")},
                         session)
        self.page = str(tok["page_id"])

    def page_info(self) -> dict:
        return self._call("GET", self._url(self.page), params={"fields": "name,link"})

    def start(self) -> str:
        b = self._call("POST", self._url(f"{self.page}/video_reels"), data={"upload_phase": "start"})
        if not b.get("video_id"):
            raise FacebookError("Facebook returned no video id")
        return str(b["video_id"])

    def upload(self, video_id: str, path: Path) -> None:
        size = path.stat().st_size
        with open(path, "rb") as fh:
            b = self._call("POST", f"{self.c['rupload']}/{self.c['api_version']}/{video_id}", data=fh,
                           headers={"Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(size)},
                           timeout=float(self.c["upload_timeout_s"]))
        if b.get("success") is False:
            raise FacebookError(f"upload refused: {self._scrub(b.get('message', ''))}")

    def finish(self, video_id: str, description: str) -> None:
        b = self._call("POST", self._url(f"{self.page}/video_reels"), data={
            "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED", "description": description})
        if b.get("success") is False:
            raise FacebookError("Facebook did not accept the reel")

    def video_status(self, video_id: str) -> dict:
        return self._call("GET", self._url(video_id), params={"fields": "status"}).get("status") or {}

    def permalink(self, video_id: str) -> str:
        try:
            link = str(self._call("GET", self._url(video_id), params={"fields": "permalink_url"}).get("permalink_url") or "")
        except FacebookError as exc:
            log.warning("published, but the permalink lookup failed: %s", exc)
            return ""
        return f"https://www.facebook.com{link}" if link.startswith("/") else link


def published(st: dict) -> tuple[bool, str]:
    """(done, error) from a video's status: done once the publishing phase is complete."""
    if (st.get("video_status") or "") == "error":
        err = st.get("processing_phase", {}).get("error", {}) or st.get("uploading_phase", {}).get("error", {}) or {}
        return False, f"Facebook could not process the video: {err.get('message') or 'error'}"
    pub = st.get("publishing_phase") or {}
    if pub.get("status") == "error":
        return False, f"Facebook could not publish it: {(pub.get('error') or {}).get('message') or 'error'}"
    return pub.get("status") == "complete" or pub.get("publish_status") == "published", ""


def publish_post(conn, cfg, cid: str, by: str, client: Client | None = None, prepare_fn=instagram.prepare) -> str:
    """Publish one planned post as a Facebook Reel now. Returns the link (may be "" if only the lookup failed)."""
    fcfg, icfg, pcfg = cfg["facebook"], cfg["instagram"], cfg["posts"]
    row = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    cand = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if row is None or cand is None:
        raise FacebookError("no such post")
    prev = publish.entry(row["posted"], "facebook") or {}
    if prev.get("state") == "done":
        raise FacebookError("already on Facebook")
    attempts = int(prev.get("attempts") or 0) + 1
    src = Path(cand["dir"]) / "portrait.mp4"
    tmp = Path(icfg["tmp_dir"]) / f"fb-{cid}.mp4"
    publish.set_entry(conn, cid, "facebook", {"state": "publishing", "at": time.time(), "by": by, "attempts": attempts})
    video_id, finished = "", False
    try:
        client = client or Client(cfg)
        try:
            text = instagram.post_text(row, cand["login"], pcfg)
        except instagram.InstagramError as exc:
            raise FacebookError(str(exc)) from None
        if not src.exists():
            raise FacebookError("the clip's video file is missing")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        try:
            prepare_fn(src, tmp, int(icfg["audio_kbps"]))
        except instagram.InstagramError as exc:
            raise FacebookError(str(exc)) from None
        video_id = client.start()
        client.upload(video_id, tmp)
        client.finish(video_id, text)
        finished = True  # from here it may go live even if a later step fails: never retried by itself
        deadline = time.time() + float(fcfg["process_timeout_s"])
        while True:
            done, err = published(client.video_status(video_id))
            if err:
                raise FacebookError(err[:300])
            if done:
                break
            if time.time() > deadline:
                raise FacebookError("Facebook is still processing the reel; check the Page before trying again")
            time.sleep(float(fcfg["poll_s"]))
    except Exception as exc:  # noqa: BLE001
        err = exc if isinstance(exc, FacebookError) else FacebookError(
            client._scrub(str(exc)) if isinstance(client, Client) else type(exc).__name__)
        publish.set_entry(conn, cid, "facebook", {
            "state": "failed", "at": time.time(), "by": by, "attempts": 99 if finished else attempts,
            "error": f"{err}{'; it may still appear: check the Page before trying again' if finished else ''}",
            **({"id": video_id} if video_id else {})})
        if err is exc:
            raise
        raise err from None
    finally:
        tmp.unlink(missing_ok=True)
    url = client.permalink(video_id)
    now = time.time()
    publish.set_entry(conn, cid, "facebook", {"state": "done", "at": now, "by": by, "attempts": attempts, "id": video_id,
                                              "url": url}, **publish.posted_fields(conn, cid, by, now))
    db.event(conn, "facebook_published", login=cand["login"], detail={"candidate": cid, "video": video_id, "by": by})
    log.info("published %s on Facebook (%s)", cid, url or video_id)
    return url


def publish_step(conn, cfg, state: dict) -> bool:
    """One posts-service tick: publish at most one due post on Facebook."""
    return publish.step(conn, cfg, "facebook", state, lambda c, f, cid, by: publish_post(c, f, cid, by))
