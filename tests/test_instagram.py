"""Instagram publishing against a fake Graph API: request shapes, state handling, scheduling, secrets."""

import json
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from streamclips import config, db, instagram

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

TOKEN = "PAGE-TOKEN-SECRET-123"


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class FakeSession:
    """Answers like the Graph API; records every call."""

    def __init__(self, statuses=("IN_PROGRESS", "FINISHED"), fail_on=None):
        self.calls, self.statuses, self.fail_on = [], list(statuses), fail_on

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        if hasattr(data, "read"):
            data = data.read()
        self.calls.append({"method": method, "url": url, "headers": headers or {}, "params": params or {}, "data": data})
        if self.fail_on and self.fail_on in url:
            raise ConnectionError(f"connection reset while calling {url}?access_token={TOKEN}")
        if url.endswith("/content_publishing_limit"):
            return FakeResponse(body={"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]})
        if url.endswith("/media") and method == "POST":
            return FakeResponse(body={"id": "C1", "uri": "https://rupload.facebook.com/ig-api-upload/v27.0/C1"})
        if "rupload" in url:
            return FakeResponse(body={"success": True, "message": "Upload successful."})
        if url.endswith("/C1"):
            return FakeResponse(body={"status_code": self.statuses.pop(0) if self.statuses else "FINISHED"})
        if url.endswith("/media_publish"):
            return FakeResponse(body={"id": "M1"})
        if url.endswith("/M1"):
            return FakeResponse(body={"permalink": "https://www.instagram.com/reel/abc/"})
        return FakeResponse(404, {"error": {"message": "unexpected call", "code": 100}})


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"]["state_db"] = str(root / "state.db")
        self.cfg["instagram"].update(enabled=True, poll_s=0, tmp_dir=str(root / "tmp"), token_path=str(root / "ig.json"))
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        clip = root / "clip"
        clip.mkdir()
        (clip / "portrait.mp4").write_bytes(b"\x00" * 4096)
        (clip / "evidence.json").write_text(json.dumps({"duration_s": 65.0, "post_peak_s": 34.0}))
        now = time.time()
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                          "VALUES('c1','ishowspeed','ready','short',?,4.0,?,?)", (str(clip), now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,caption,hashtags,plan_day,slot) "
                          "VALUES('c1','ishowspeed',?,?,'approved',?,?,'2026-11-19','19:00')",
                          (now, now, "speed coaching the gym npc", json.dumps(["#GTA6", "#ishowspeed"])))
        self.client = lambda s: instagram.Client(self.cfg["instagram"], {"page_token": TOKEN, "ig_user_id": "IG9"}, s)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def entry(self):
        return instagram.ig_entry(self.conn.execute("SELECT posted FROM posts WHERE candidate_id='c1'").fetchone()[0])

    def test_publishes_with_direct_upload_and_records_the_link(self):
        s = FakeSession()
        url = instagram.publish_post(self.conn, self.cfg, "c1", "owner", self.client(s), prepare_fn=lambda a, b, k: shutil.copy(a, b))
        self.assertEqual(url, "https://www.instagram.com/reel/abc/")
        create = next(c for c in s.calls if c["url"].endswith("/IG9/media"))
        self.assertTrue(create["url"].startswith("https://graph.facebook.com/v27.0/"))
        self.assertEqual((create["data"]["media_type"], create["data"]["upload_type"]), ("REELS", "resumable"))
        self.assertEqual(create["data"]["thumb_offset"], "31000")  # the chat peak, same frame as the thumbnail
        self.assertIn("speed coaching the gym npc\n\n", create["data"]["caption"])
        self.assertIn("twitch.tv/ishowspeed\n#GTA6 #ishowspeed", create["data"]["caption"])
        up = next(c for c in s.calls if "rupload" in c["url"])
        self.assertEqual(up["url"], "https://rupload.facebook.com/ig-api-upload/v27.0/C1")
        self.assertEqual((up["headers"]["Authorization"], up["headers"]["offset"], up["headers"]["file_size"]),
                         (f"OAuth {TOKEN}", "0", "4096"))
        self.assertEqual(len(up["data"]), 4096)
        pub = next(c for c in s.calls if c["url"].endswith("/media_publish"))
        self.assertEqual(pub["data"], {"creation_id": "C1"})
        e = self.entry()
        self.assertEqual((e["state"], e["id"], e["url"], e["by"]), ("done", "M1", url, "owner"))
        self.assertEqual(self.conn.execute("SELECT status FROM posts").fetchone()[0], "posted")
        self.assertEqual(list(Path(self.cfg["instagram"]["tmp_dir"]).iterdir()), [])  # upload copy removed
        with self.assertRaises(instagram.InstagramError):  # never twice
            instagram.publish_post(self.conn, self.cfg, "c1", "auto", self.client(FakeSession()), prepare_fn=lambda a, b, k: shutil.copy(a, b))

    def test_failure_is_recorded_and_the_token_never_leaks(self):
        with self.assertRaises(instagram.InstagramError) as cm:
            instagram.publish_post(self.conn, self.cfg, "c1", "auto", self.client(FakeSession(fail_on="rupload")),
                                   prepare_fn=lambda a, b, k: shutil.copy(a, b))
        self.assertNotIn(TOKEN, str(cm.exception))
        e = self.entry()
        self.assertEqual((e["state"], e["attempts"]), ("failed", 1))
        self.assertNotIn(TOKEN, e["error"])
        self.assertNotIn(TOKEN, self.conn.execute("SELECT posted FROM posts").fetchone()[0])

    def test_processing_error_stops_before_publishing(self):
        s = FakeSession(statuses=("IN_PROGRESS", "ERROR"))
        with self.assertRaises(instagram.InstagramError):
            instagram.publish_post(self.conn, self.cfg, "c1", "auto", self.client(s), prepare_fn=lambda a, b, k: shutil.copy(a, b))
        self.assertFalse(any(c["url"].endswith("/media_publish") for c in s.calls))
        self.assertEqual(self.entry()["state"], "failed")

    def test_owner_request_and_restart_recovery(self):
        ok, _ = instagram.request_publish(self.conn, "c1", "owner")
        self.assertTrue(ok)
        self.assertEqual(self.entry()["state"], "queued")
        self.assertFalse(instagram.request_publish(self.conn, "c1", "owner")[0])
        instagram.set_entry(self.conn, "c1", {"state": "publishing", "at": time.time(), "by": "auto"})
        instagram.recover_interrupted(self.conn)
        e = self.entry()
        self.assertEqual(e["state"], "failed")
        self.assertIn("check the Instagram profile", e["error"])

    def test_login_stores_the_page_token_and_returns_no_secret(self):
        class LoginSession:
            def request(self, method, url, params=None, timeout=None):
                if url.endswith("/oauth/access_token"):
                    return FakeResponse(body={"access_token": "LONG-USER"})
                if url.endswith("/me/permissions"):
                    return FakeResponse(body={"data": [{"permission": p, "status": "granted"} for p in instagram.PERMISSIONS
                                                       if p != "pages_manage_posts"]
                                            + [{"permission": "pages_manage_posts", "status": "declined"}]})
                return FakeResponse(body={"data": [
                    {"id": "P0", "name": "Other page", "access_token": "X"},
                    {"id": "P1", "name": "Example Clips", "access_token": TOKEN,
                     "instagram_business_account": {"id": "IG9", "username": "exampleclips"}}]})

        info = instagram.login(self.cfg["instagram"], "app", "app-secret", "short", session=LoginSession())
        self.assertEqual((info["username"], info["page_name"], info["missing"]), ("exampleclips", "Example Clips", ["pages_manage_posts"]))
        self.assertNotIn(TOKEN, json.dumps(info))
        stored = instagram.load_token(self.cfg["instagram"])
        self.assertEqual((stored["page_token"], stored["ig_user_id"]), (TOKEN, "IG9"))

    @unittest.skipUnless(HAVE_TZ, "no time zone database")
    def test_service_step_handles_owner_requests_and_pauses_only_automatic_posts(self):
        instagram.save_token(self.cfg["instagram"], {"page_token": TOKEN, "ig_user_id": "IG9"})
        self.cfg["instagram"]["auto_publish"] = "approved"
        self.conn.execute("UPDATE posts SET plan_day=?, slot='00:00'",
                          (datetime.now(ZoneInfo(self.cfg["run"]["timezone"])).strftime("%Y-%m-%d"),))
        state = {"backoff_until": time.time() + 600}
        with mock.patch.object(instagram, "publish_post") as pub:
            self.assertFalse(instagram.publish_step(self.conn, self.cfg, state))  # automatic, paused
            instagram.request_publish(self.conn, "c1", "owner")
            self.assertTrue(instagram.publish_step(self.conn, self.cfg, state))  # owner, not paused
            pub.assert_called_once_with(self.conn, self.cfg, "c1", "owner")
            self.cfg["instagram"]["enabled"] = False
            pub.reset_mock()
            self.assertFalse(instagram.publish_step(self.conn, self.cfg, {}))  # switched off: nothing
            pub.assert_not_called()


class DueTest(unittest.TestCase):
    TZ = timezone(timedelta(hours=-8))
    ICFG = dict(config.DEFAULTS["instagram"], auto_publish="approved")

    def row(self, cid, status="approved", day="2026-11-19", slot="19:00", posted=None):
        return {"candidate_id": cid, "status": status, "plan_day": day, "slot": slot,
                "posted": json.dumps(posted) if posted else None}

    def test_owner_requests_come_first_even_when_auto_is_off(self):
        rows = [self.row("a"), self.row("b", posted={"instagram": {"state": "queued", "at": 1}})]
        now = datetime(2026, 11, 19, 20, 0, tzinfo=self.TZ)
        self.assertEqual(instagram.due(rows, now, dict(self.ICFG, auto_publish="off"), 0)[0]["candidate_id"], "b")
        self.assertEqual(instagram.due([self.row("a")], now, dict(self.ICFG, auto_publish="off"), 0), (None, ""))

    def test_auto_picks_the_earliest_passed_slot_and_respects_mode_gap_and_age(self):
        now = datetime(2026, 11, 19, 21, 45, tzinfo=self.TZ)
        rows = [self.row("late", slot="21:30"), self.row("early", slot="19:00"), self.row("future", slot="23:00"),
                self.row("auto", status="auto_picked", slot="12:00"),
                self.row("done", slot="16:00", posted={"instagram": {"url": "x"}}),
                self.row("tired", slot="16:00", posted={"instagram": {"state": "failed", "attempts": self.ICFG["max_attempts"]}}),
                self.row("old", day="2026-11-10", slot="12:00")]
        self.assertEqual(instagram.due(rows, now, self.ICFG, 0)[0]["candidate_id"], "early")
        self.assertEqual(instagram.due(rows, now, dict(self.ICFG, auto_publish="all"), 0)[0]["candidate_id"], "auto")
        self.assertEqual(instagram.due(rows, now, self.ICFG, now.timestamp() - 60), (None, ""))  # too soon after the last


class FitTest(unittest.TestCase):
    def test_bitrate_keeps_the_file_under_the_limit(self):
        self.assertEqual(instagram.fit_kbps(62.4, 95, 128, 10000), 10000)  # a minute fits at the cap
        k = instagram.fit_kbps(180, 95, 128, 10000)  # three minutes: lower
        self.assertLess((k + 128) * 180 / 8000, 95)
        self.assertEqual(instagram.fit_kbps(3600, 95, 128, 10000), 1000)  # never below 1 Mbit/s

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_large_copy_is_reencoded_small_one_kept(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "ig.mp4"
            subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=360x640:rate=30",
                            "-f", "lavfi", "-i", "sine=frequency=440", "-t", "4", "-c:v", "libx264", "-b:v", "8M",
                            "-c:a", "aac", "-shortest", str(path)], check=True)
            before = path.stat().st_size
            self.assertFalse(instagram.fit(path, 50, 128))  # under the limit: untouched
            self.assertEqual(path.stat().st_size, before)
            limit = before / 1e6 * 0.6
            self.assertTrue(instagram.fit(path, limit, 64, 10000))
            self.assertLess(path.stat().st_size, limit * 1e6)
            self.assertEqual(list(Path(d).iterdir()), [path])



class UploadRetryTest(unittest.TestCase):
    """Instagram answers ProcessingFailedError when its work on an upload runs long; the upload
    is sent again to the same container."""

    class Rupload:
        def __init__(self, fails, offset=0):
            self.fails, self.offset, self.calls = fails, offset, []

        def request(self, method, url, headers=None, data=None, timeout=None, **kw):
            sent = data.read() if hasattr(data, "read") else data
            self.calls.append((method, url, dict(headers or {}), sent))
            if method == "GET":
                return FakeResponse(body={"dc": "x", "offset": self.offset})
            if self.fails:
                self.fails -= 1
                return FakeResponse(400, {"debug_info": {"retriable": False, "type": "ProcessingFailedError",
                                                         "message": "Request processing failed"}})
            return FakeResponse(body={"success": True, "message": "Upload Successful."})

    def run_upload(self, session, tries=4):
        cfg = config.load("/nonexistent.toml")
        cfg["instagram"].update(upload_tries=tries, upload_retry_s=0)
        client = instagram.Client(cfg["instagram"], {"page_token": TOKEN, "ig_user_id": "IG9"}, session)
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "ig.mp4"
            f.write_bytes(bytes(range(100)) * 10)
            client.upload("C1", f)

    def test_sent_again_to_the_same_container(self):
        s = self.Rupload(fails=2)
        self.run_upload(s)
        posts = [c for c in s.calls if c[0] == "POST"]
        self.assertEqual(len(posts), 3)
        self.assertEqual({c[1] for c in s.calls}, {"https://rupload.facebook.com/ig-api-upload/v27.0/C1"})
        self.assertTrue(all(c[2]["offset"] == "0" and c[2]["file_size"] == "1000" and len(c[3]) == 1000 for c in posts))
        self.assertEqual(sum(1 for c in s.calls if c[0] == "GET"), 2)  # asks what it holds before each retry

    def test_continues_from_what_instagram_holds(self):
        s = self.Rupload(fails=1, offset=600)
        self.run_upload(s)
        last = [c for c in s.calls if c[0] == "POST"][-1]
        self.assertEqual((last[2]["offset"], len(last[3])), ("600", 400))

    def test_gives_up_after_the_last_try_without_the_token(self):
        s = self.Rupload(fails=9)
        with self.assertRaises(instagram.InstagramError) as cm:
            self.run_upload(s, tries=3)
        self.assertIn("ProcessingFailedError", str(cm.exception))
        self.assertIn("try 3 of 3", str(cm.exception))
        self.assertNotIn(TOKEN, str(cm.exception))
        self.assertEqual(sum(1 for c in s.calls if c[0] == "POST"), 3)

    def test_other_errors_are_not_retried(self):
        class Refuse(self.Rupload):
            def request(self, method, url, **kw):
                self.calls.append((method, url))
                return FakeResponse(400, {"error": {"message": "Invalid OAuth access token", "code": 190}})

        s = Refuse(fails=0)
        with self.assertRaises(instagram.InstagramError):
            self.run_upload(s)
        self.assertEqual(len(s.calls), 1)
        self.assertEqual(config.load("/nonexistent.toml")["instagram"]["max_upload_mb"], 95)

if __name__ == "__main__":
    unittest.main()
