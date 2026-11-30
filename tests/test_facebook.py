"""Facebook Reels against a fake Graph API, and what Instagram and Facebook share (publish.py):
Done before the slot still posts, the video stays until the automatic posts are out."""

import json
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from streamclips import cleanup, config, db, facebook, publish

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("UTC")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

TOKEN = "PAGE-TOKEN-SECRET-456"
FILES = ("portrait.mp4", "portrait_clean.mp4", "snippet.mp4", "thumb.jpg")


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Answers like the Reels Publishing API; records every call."""

    def __init__(self, statuses=None, fail_on=None):
        self.calls, self.fail_on = [], fail_on
        self.statuses = list(statuses if statuses is not None else [
            {"video_status": "processing", "publishing_phase": {"status": "not_started"}},
            {"video_status": "ready", "publishing_phase": {"status": "complete", "publish_status": "published"}}])

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        if hasattr(data, "read"):
            data = data.read()
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "params": params or {}, "data": data})
        if self.fail_on and self.fail_on in url:
            raise ConnectionError(f"connection reset while calling {url}?access_token={TOKEN}")
        if url.endswith("/P1/video_reels") and data["upload_phase"] == "start":
            return FakeResponse(body={"video_id": "V1", "upload_url": "https://rupload.facebook.com/video-upload/v27.0/V1"})
        if "rupload" in url:
            return FakeResponse(body={"success": True})
        if url.endswith("/P1/video_reels") and data["upload_phase"] == "finish":
            return FakeResponse(body={"success": True})
        if url.endswith("/V1") and params.get("fields") == "status":
            return FakeResponse(body={"status": self.statuses.pop(0) if self.statuses else self.last()})
        if url.endswith("/V1") and params.get("fields") == "permalink_url":
            return FakeResponse(body={"permalink_url": "/reel/123"})
        return FakeResponse(404, {"error": {"message": "unexpected call", "code": 100}})

    def last(self):
        return {"video_status": "ready", "publishing_phase": {"status": "complete"}}


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class FacebookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["run"]["timezone"] = "UTC"
        self.cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root / "reports"))
        self.cfg["instagram"].update(tmp_dir=str(root / "tmp"), token_path=str(root / "meta.json"))
        self.cfg["facebook"].update(enabled=True, poll_s=0)
        from streamclips import instagram

        instagram.save_token(self.cfg["instagram"], {"page_token": TOKEN, "page_id": "P1", "ig_user_id": "IG9"})
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        self.clip = root / "candidates" / "c1"
        self.clip.mkdir(parents=True)
        for n in FILES:
            (self.clip / n).write_bytes(b"\x00" * 4096)
        (self.clip / "evidence.json").write_text(json.dumps({"duration_s": 65.0, "post_peak_s": 34.0}))
        now = time.time()
        slot = datetime.now(ZoneInfo("UTC")) - timedelta(minutes=10)
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at,ready_at) "
                          "VALUES('c1','ishowspeed','ready','short',?,4.0,?,?,?)", (str(self.clip), now, now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_at,caption,hashtags,"
                          "plan_day,slot) VALUES('c1','ishowspeed',?,?,'approved',?,?,?,?,?)",
                          (now, now, now, "speed coaching the gym npc", json.dumps(["#GTA6"]), slot.strftime("%Y-%m-%d"),
                           slot.strftime("%H:%M")))
        self.client = lambda s: facebook.Client(self.cfg, {"page_token": TOKEN, "page_id": "P1"}, s)
        self.copy = lambda a, b, k: Path(b).write_bytes(Path(a).read_bytes())

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def post(self):
        return self.conn.execute("SELECT * FROM posts WHERE candidate_id='c1'").fetchone()

    def test_publishes_a_reel_and_records_the_link(self):
        s = FakeSession()
        url = facebook.publish_post(self.conn, self.cfg, "c1", "owner", self.client(s), prepare_fn=self.copy)
        self.assertEqual(url, "https://www.facebook.com/reel/123")
        kinds = [(c["method"], c["url"].rsplit("/", 1)[-1]) for c in s.calls]
        self.assertEqual(kinds[:3], [("POST", "video_reels"), ("POST", "V1"), ("POST", "video_reels")])
        up = s.calls[1]
        self.assertEqual(up["url"], "https://rupload.facebook.com/video-upload/v27.0/V1")
        self.assertEqual((up["headers"]["Authorization"], up["headers"]["offset"], up["headers"]["file_size"]),
                         (f"OAuth {TOKEN}", "0", "4096"))
        fin = s.calls[2]["data"]
        self.assertEqual((fin["video_id"], fin["video_state"]), ("V1", "PUBLISHED"))
        self.assertIn("speed coaching the gym npc", fin["description"])
        e = publish.entry(self.post()["posted"], "facebook")
        self.assertEqual((e["state"], e["id"], e["url"]), ("done", "V1", url))
        self.assertEqual((self.post()["status"], self.post()["planned_as"]), ("posted", "approved"))
        self.assertIsNone(publish.entry(self.post()["posted"], "instagram"))
        self.assertEqual(list(Path(self.cfg["instagram"]["tmp_dir"]).iterdir()), [])
        with self.assertRaises(facebook.FacebookError):  # never twice
            facebook.publish_post(self.conn, self.cfg, "c1", "auto", self.client(FakeSession()), prepare_fn=self.copy)

    def test_failures_keep_the_token_out_and_never_retry_after_finish(self):
        with self.assertRaises(facebook.FacebookError) as cm:
            facebook.publish_post(self.conn, self.cfg, "c1", "auto", self.client(FakeSession(fail_on="rupload")),
                                  prepare_fn=self.copy)
        self.assertNotIn(TOKEN, str(cm.exception))
        e = publish.entry(self.post()["posted"], "facebook")
        self.assertEqual((e["state"], e["attempts"]), ("failed", 1))
        self.assertNotIn(TOKEN, self.post()["posted"])
        bad = FakeSession(statuses=[{"video_status": "ready", "publishing_phase": {"status": "error",
                                                                                   "error": {"message": "copyright"}}}])
        with self.assertRaises(facebook.FacebookError):
            facebook.publish_post(self.conn, self.cfg, "c1", "auto", self.client(bad), prepare_fn=self.copy)
        e = publish.entry(self.post()["posted"], "facebook")
        self.assertEqual((e["state"], e["attempts"], e["id"]), ("failed", 99, "V1"))
        self.assertIn("check the Page", e["error"])
        self.cfg["facebook"]["auto_publish"] = "approved"
        self.assertEqual(publish.pending(self.cfg, self.post()), [])  # no automatic retry after that

    def test_done_before_the_slot_still_posts_and_keeps_the_video_until_then(self):
        from streamclips import postdesk, web

        self.cfg["facebook"]["auto_publish"] = "approved"
        app = web.App(self.cfg)
        ok, msg = postdesk.handle_action(app, "c1", {"action": "done"}, "owner")
        self.assertTrue(ok)
        self.assertIn("once Facebook posted it", msg)
        self.assertTrue((self.clip / "portrait.mp4").exists())
        self.assertEqual((self.post()["status"], self.post()["planned_as"]), ("posted", "approved"))
        cleanup.run(self.conn, self.cfg)
        self.assertTrue((self.clip / "portrait.mp4").exists())
        rows = [dict(self.post())]
        row, why = publish.due(rows, datetime.now(ZoneInfo("UTC")), self.cfg["facebook"], 0, "facebook")
        self.assertEqual((row["candidate_id"], why), ("c1", "auto"))
        facebook.publish_post(self.conn, self.cfg, "c1", "auto", self.client(FakeSession()), prepare_fn=self.copy)
        self.assertEqual(publish.pending(self.cfg, self.post()), [])
        st = cleanup.run(self.conn, self.cfg)
        self.assertEqual(st["by_reason"], {"done": 1})
        self.assertFalse((self.clip / "portrait.mp4").exists())

    def test_pending_rules(self):
        p = dict(self.post())
        self.assertEqual(publish.pending(self.cfg, p), [])  # auto off
        self.cfg["facebook"]["auto_publish"] = "approved"
        self.assertEqual(publish.pending(self.cfg, p), ["facebook"])
        self.assertEqual(publish.pending(self.cfg, dict(p, status="auto_picked")), [])  # approved only
        self.cfg["facebook"]["auto_publish"] = "all"
        self.assertEqual(publish.pending(self.cfg, dict(p, status="posted", planned_as="auto_picked")), ["facebook"])
        self.assertEqual(publish.pending(self.cfg, dict(p, plan_day="2026-01-01")), [])  # too late
        tired = json.dumps({"facebook": {"state": "failed", "attempts": self.cfg["facebook"]["max_attempts"]}})
        self.assertEqual(publish.pending(self.cfg, dict(p, posted=tired)), [])
        self.cfg["facebook"]["auto_publish"] = "off"
        asked = json.dumps({"facebook": {"state": "queued", "at": 1}})
        self.assertEqual(publish.pending(self.cfg, dict(p, posted=asked)), ["facebook"])  # the owner asked
        self.cfg["facebook"]["enabled"] = False
        self.assertEqual(publish.pending(self.cfg, dict(p, posted=asked)), [])

    def test_instagram_done_does_not_stop_facebook(self):
        self.cfg["facebook"]["auto_publish"] = "approved"
        publish.set_entry(self.conn, "c1", "instagram", {"state": "done", "at": time.time(), "by": "auto", "id": "M1"},
                          **publish.posted_fields(self.conn, "c1", "auto", time.time()))
        row, why = publish.due([dict(self.post())], datetime.now(ZoneInfo("UTC")), self.cfg["facebook"], 0, "facebook")
        self.assertEqual((row["candidate_id"], why), ("c1", "auto"))
        self.assertIsNone(publish.due([dict(self.post())], datetime.now(ZoneInfo("UTC")),
                                      dict(self.cfg["instagram"], auto_publish="approved"), 0, "instagram")[0])

    def test_owner_request_and_service_step(self):
        ok, msg = publish.request_publish(self.conn, "c1", "owner", "facebook")
        self.assertTrue(ok)
        self.assertIn("Facebook", msg)
        calls = []
        self.assertTrue(publish.step(self.conn, self.cfg, "facebook", {}, lambda c, f, cid, by: calls.append((cid, by))))
        self.assertEqual(calls, [("c1", "owner")])
        publish.set_entry(self.conn, "c1", "facebook", {"state": "publishing", "at": time.time(), "by": "auto"})
        publish.recover_interrupted(self.conn, "facebook")
        e = publish.entry(self.post()["posted"], "facebook")
        self.assertEqual((e["state"], e["attempts"]), ("failed", 99))


if __name__ == "__main__":
    unittest.main()
