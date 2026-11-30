"""Discord messages (notify.py), tries between failures (publish.step) and fresh Instagram
containers when one will not take the video."""

import json
import os
import shutil
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from streamclips import config, db, instagram, notify, publish

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

TOKEN = "PAGE-TOKEN-SECRET-789"
HOOK = "https://discord.com/api/webhooks/123456789/AbC-def_GHI"
PFE = {"debug_info": {"retriable": False, "type": "ProcessingFailedError", "message": "Request processing failed"}}
REFUSED = {"debug_info": {"retriable": False, "type": "ProcessingFailedError", "message": json.dumps(
    {"success": False, "error": {"message": "The ig container is not in the status to upload a video"}})}}


class FakeResponse:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body if body is not None else {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


class Hook:
    """Stands in for requests: records what was posted to the webhook."""

    def __init__(self, status=204, boom=False):
        self.sent, self.status, self.boom = [], status, boom

    def post(self, url, json=None, timeout=None):
        if self.boom:
            raise ConnectionError(f"connection reset while calling {url}")
        self.sent.append((url, json))
        return FakeResponse(self.status)


def base_cfg(root: Path):
    cfg = config.load("/nonexistent.toml")
    cfg["notify"].update(webhook_path=str(root / "discord.json"), site_url="http://pve.example:8090/")
    return cfg


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = base_cfg(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_discord_webhooks_are_stored(self):
        for bad in ("http://discord.com/api/webhooks/1/x", "https://example.com/api/webhooks/1/x", "", "hello"):
            with self.assertRaises(ValueError):
                notify.save_webhook(self.cfg["notify"], bad)
        self.assertFalse(notify.ready(self.cfg))
        notify.save_webhook(self.cfg["notify"], f"  {HOOK}\n")
        self.assertEqual(notify.load_webhook(self.cfg["notify"]), HOOK)
        self.assertTrue(notify.ready(self.cfg))
        if os.name == "posix":
            self.assertEqual(os.stat(self.cfg["notify"]["webhook_path"]).st_mode & 0o777, 0o600)
        notify.remove_webhook(self.cfg["notify"])
        self.assertFalse(notify.ready(self.cfg))

    def test_send_posts_plain_text_without_mentions(self):
        notify.save_webhook(self.cfg["notify"], HOOK)
        h = Hook()
        self.assertTrue(notify.send(self.cfg, "x" * 3000 + " @everyone", session=h))
        url, body = h.sent[0]
        self.assertEqual(url, HOOK)
        self.assertEqual(body["allowed_mentions"], {"parse": []})
        self.assertEqual((len(body["content"]), body["username"]), (notify.MAX_CHARS, "clips"))

    def test_nothing_is_sent_without_a_webhook_or_when_off(self):
        h = Hook()
        self.assertFalse(notify.send(self.cfg, "hi", session=h))
        notify.save_webhook(self.cfg["notify"], HOOK)
        self.cfg["notify"]["enabled"] = False
        self.assertFalse(notify.send(self.cfg, "hi", session=h))
        self.assertFalse(notify.wants(self.cfg, "failed"))
        self.assertEqual(h.sent, [])
        self.assertTrue(notify.send(self.cfg, "test", session=h, force=True))  # `clips notify test`

    def test_failed_send_never_raises_or_logs_the_webhook(self):
        notify.save_webhook(self.cfg["notify"], HOOK)
        for h in (Hook(status=404), Hook(boom=True)):
            with self.assertLogs("clips.notify", "WARNING") as logs:
                self.assertFalse(notify.send(self.cfg, "hi", session=h))
            self.assertNotIn("AbC-def_GHI", "\n".join(logs.output))

    def test_short_errors(self):
        self.assertEqual(notify.short_error(f"HTTP 400 : {json.dumps(REFUSED)} (upload try 3 of 3)"),
                         "Instagram did not finish processing the upload")
        self.assertIn("restart", notify.short_error("interrupted by a restart; check the Instagram profile"))
        self.assertEqual(notify.short_error("x" * 500), "x" * 200)
        self.assertEqual(notify.link(self.cfg, "c1"), "http://pve.example:8090/p/c1")
        self.cfg["notify"]["site_url"] = ""
        self.assertEqual(notify.link(self.cfg, "c1"), "")


class RetryWaitTest(unittest.TestCase):
    def test_waits_grow_and_the_last_repeats(self):
        p = {"retry_after_min": [10, 30, 60]}
        self.assertEqual([publish.retry_wait_s(p, n) for n in (0, 1, 2, 3, 4, 99)], [600, 600, 1800, 3600, 3600, 3600])
        self.assertEqual(publish.retry_wait_s({}, 2), 1800)  # older configs: the old fixed half hour
        self.assertEqual((config.DEFAULTS["instagram"]["max_attempts"], config.DEFAULTS["facebook"]["max_attempts"]), (4, 4))


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class StepTest(unittest.TestCase):
    """publish.step after a failed try: when the next one comes, and what the owner hears."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = base_cfg(root)
        self.cfg["paths"]["state_db"] = str(root / "state.db")
        self.cfg["instagram"].update(enabled=True, auto_publish="approved", token_path=str(root / "ig.json"))
        instagram.save_token(self.cfg["instagram"], {"page_token": TOKEN, "ig_user_id": "IG9"})
        notify.save_webhook(self.cfg["notify"], HOOK)
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        now = time.time()
        self.day = datetime.now(ZoneInfo(self.cfg["run"]["timezone"])).strftime("%Y-%m-%d")
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                          "VALUES('c1','granny','ready','short',?,4.0,?,?)", (str(root), now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,caption,hashtags,plan_day,slot) "
                          "VALUES('c1','granny',?,?,'approved','cap','[]',?,'00:00')", (now, now, self.day))
        self.sent = []
        p = mock.patch.object(notify, "send", side_effect=lambda cfg, text, **kw: self.sent.append(text) or True)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def failing(self, by="auto"):
        def fn(conn, cfg, cid, by_):
            e = publish.entry(conn.execute("SELECT posted FROM posts WHERE candidate_id=?", (cid,)).fetchone()[0],
                              "instagram") or {}
            n = int(e.get("attempts") or 0) + 1
            publish.set_entry(conn, cid, "instagram", {"state": "failed", "at": time.time(), "by": by_, "attempts": n,
                                                       "error": "HTTP 400 : ProcessingFailedError (upload try 3 of 3)"})
            raise instagram.InstagramError("HTTP 400 : ProcessingFailedError (upload try 3 of 3)")
        return fn

    def test_tries_left_wait_the_schedule_and_stay_quiet_by_default(self):
        state = {}
        t0 = time.time()
        self.assertTrue(publish.step(self.conn, self.cfg, "instagram", state, self.failing()))
        self.assertAlmostEqual(state["backoff_until"] - t0, 600, delta=5)
        self.assertEqual(self.sent, [])  # "retry" is not in notify.events by default
        self.cfg["notify"]["events"] = ["failed", "retry"]
        state = {}
        publish.step(self.conn, self.cfg, "instagram", state, self.failing())
        self.assertAlmostEqual(state["backoff_until"] - t0, 1800, delta=5)
        self.assertIn("Instagram: try 2 of 4 failed** for the granny clip planned for", self.sent[0])
        self.assertIn("Next try about", self.sent[0])
        self.assertIn("http://pve.example:8090/p/c1", self.sent[0])

    def test_last_try_tells_the_owner_once_and_lets_the_next_post_go_soon(self):
        publish.set_entry(self.conn, "c1", "instagram", {"state": "failed", "attempts": 3, "by": "auto"})
        publish.set_entry(self.conn, "c1", "facebook", {"state": "done", "attempts": 1, "by": "auto"})
        state = {}
        t0 = time.time()
        publish.step(self.conn, self.cfg, "instagram", state, self.failing())
        self.assertAlmostEqual(state["backoff_until"] - t0, 600, delta=5)
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]
        self.assertIn("**Instagram: post failed** for the granny clip planned for", msg)
        self.assertIn("Tried 4 times, no more automatic tries. (Facebook: posted)", msg)
        self.assertIn("Instagram did not finish processing the upload.", msg)
        self.assertNotIn(TOKEN, msg)
        state = {}
        self.assertFalse(publish.step(self.conn, self.cfg, "instagram", state, self.failing()))  # out of tries
        self.assertEqual(len(self.sent), 1)

    def test_owner_press_that_fails_with_automatic_posting_off(self):
        self.cfg["instagram"]["auto_publish"] = "off"
        publish.request_publish(self.conn, "c1", "owner", "instagram")
        publish.step(self.conn, self.cfg, "instagram", {}, self.failing())
        self.assertEqual(len(self.sent), 1)
        self.assertIn("**Instagram: Publish now failed** for the granny clip", self.sent[0])
        self.assertIn("Press it again", self.sent[0])

    def test_published_and_restart_messages(self):
        self.cfg["notify"]["events"] = ["failed", "published"]

        def ok(conn, cfg, cid, by):
            publish.set_entry(conn, cid, "instagram", {"state": "done", "attempts": 2, "by": by,
                                                       "url": "https://www.instagram.com/reel/x/"})
        publish.step(self.conn, self.cfg, "instagram", {}, ok)
        self.assertEqual(self.sent, ["Posted on Instagram after 2 tries: the granny clip planned for "
                                     f"{datetime.strptime(self.day, '%Y-%m-%d').strftime('%a')} 00:00. "
                                     "https://www.instagram.com/reel/x/"])
        self.sent.clear()
        publish.set_entry(self.conn, "c1", "facebook", {"state": "publishing", "attempts": 1, "by": "auto"})
        publish.recover_interrupted(self.conn, "facebook", self.cfg)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("**Facebook: post failed**", self.sent[0])
        self.assertIn("a restart cut the upload off", self.sent[0])
        self.assertNotIn("Tried", self.sent[0])


class ContainerSession:
    """Graph API + rupload where the first container(s) refuse the video."""

    def __init__(self, refusing=1, finished_after_refusal=False):
        self.refusing, self.finished_after_refusal = refusing, finished_after_refusal
        self.containers, self.calls = [], []

    def request(self, method, url, headers=None, params=None, data=None, timeout=None):
        if hasattr(data, "read"):
            data = data.read()
        self.calls.append((method, url))
        if url.endswith("/content_publishing_limit"):
            return FakeResponse(body={"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]})
        if url.endswith("/IG9/media") and method == "POST":
            self.containers.append(f"C{len(self.containers) + 1}")
            return FakeResponse(body={"id": self.containers[-1]})
        if "rupload" in url:
            cid = url.rsplit("/", 1)[1]
            if method == "GET":
                return FakeResponse(body={"offset": 0})
            if int(cid[1:]) <= self.refusing:
                first = sum(1 for m, u in self.calls if m == "POST" and u == url) == 1
                return FakeResponse(400, PFE if first else REFUSED)
            return FakeResponse(body={"success": True})
        if url.endswith("/media_publish"):
            return FakeResponse(body={"id": "M1"})
        if url.endswith("/M1"):
            return FakeResponse(body={"permalink": "https://www.instagram.com/reel/abc/"})
        cid = url.rsplit("/", 1)[1]
        if cid.startswith("C"):
            stuck = int(cid[1:]) <= self.refusing and not self.finished_after_refusal
            return FakeResponse(body={"status_code": "IN_PROGRESS" if stuck else "FINISHED"})
        return FakeResponse(404, {"error": {"message": "unexpected call", "code": 100}})


class FreshContainerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"]["state_db"] = str(root / "state.db")
        self.cfg["instagram"].update(enabled=True, poll_s=0, upload_retry_s=0, tmp_dir=str(root / "tmp"),
                                     token_path=str(root / "ig.json"))
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        clip = root / "clip"
        clip.mkdir()
        (clip / "portrait.mp4").write_bytes(b"\x00" * 2048)
        now = time.time()
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                          "VALUES('c1','granny','ready','short',?,4.0,?,?)", (str(clip), now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,caption,hashtags,plan_day,slot) "
                          "VALUES('c1','granny',?,?,'approved','cap','[]','2026-11-27','19:00')", (now, now))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def publish(self, s):
        client = instagram.Client(self.cfg["instagram"], {"page_token": TOKEN, "ig_user_id": "IG9"}, s)
        return instagram.publish_post(self.conn, self.cfg, "c1", "auto", client, prepare_fn=lambda a, b, k: shutil.copy(a, b))

    def test_refused_container_is_dropped_for_a_fresh_one(self):
        s = ContainerSession(refusing=1)
        self.assertEqual(self.publish(s), "https://www.instagram.com/reel/abc/")
        self.assertEqual(s.containers, ["C1", "C2"])
        c1_posts = [u for m, u in s.calls if m == "POST" and u.endswith("/C1") and "rupload" in u]
        self.assertEqual(len(c1_posts), 2)  # no more sends once it refused
        self.assertIn(("POST", "https://graph.facebook.com/v27.0/IG9/media_publish"), s.calls)

    def test_refusal_after_instagram_finished_by_itself_is_a_success(self):
        s = ContainerSession(refusing=1, finished_after_refusal=True)
        self.publish(s)
        self.assertEqual(s.containers, ["C1"])

    def test_gives_up_after_containers_per_try_and_counts_one_try(self):
        s = ContainerSession(refusing=9)
        with self.assertRaises(instagram.InstagramError) as cm:
            self.publish(s)
        self.assertEqual(s.containers, ["C1", "C2", "C3"])
        self.assertIn("3 containers tried", str(cm.exception))
        self.assertNotIn(TOKEN, str(cm.exception))
        e = publish.entry(self.conn.execute("SELECT posted FROM posts").fetchone()[0], "instagram")
        self.assertEqual((e["state"], e["attempts"]), ("failed", 1))
        self.assertFalse(any(u.endswith("/media_publish") for m, u in s.calls))


if __name__ == "__main__":
    unittest.main()
