"""The nudity check: its answers, the auto-pick that asks for it, and publishing that waits for it."""

import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from streamclips import config, db, eventlog, posts, publish, safety
from streamclips.llm import LLMRequestFailed, LLMUnavailable

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False


class FakeLLM:
    """Answers in order (the last one repeats); an exception is raised instead."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def chat_json(self, system, user, schema, images=None, temperature=None, max_tokens=None):
        self.calls.append(images)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, dict) else {"verdict": a, "what": "because"}


def fake_frames(n):
    def make(video, work, scfg):
        out = [work / f"f{i}.jpg" for i in range(n)]
        for p in out:
            p.write_bytes(b"jpg")
        return out
    return make


class CheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.video = Path(self.tmp.name) / "portrait.mp4"
        self.video.write_bytes(b"video")
        self.scfg = dict(config.DEFAULTS["safety"], frames_per_request=4)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, llm, n=10):
        with mock.patch.object(safety, "frames", fake_frames(n)):
            return safety.check(llm, self.video, self.scfg)

    def test_every_frame_is_looked_at_before_it_counts_as_clear(self):
        llm = FakeLLM("clear")
        got = self.check(llm)
        self.assertEqual((got["verdict"], got["frames"]), ("clear", 10))
        self.assertEqual([len(c) for c in llm.calls], [4, 4, 2])
        self.assertEqual(got["file"], safety.signature(self.video))

    def test_one_bad_group_holds_the_clip(self):
        self.assertEqual(self.check(FakeLLM("clear", "nudity", "clear"))["verdict"], "nudity")
        self.assertEqual(self.check(FakeLLM("unsure", "clear"))["verdict"], "unsure")
        self.assertEqual(self.check(FakeLLM("unsure", "nudity"))["verdict"], "nudity")

    def test_a_check_that_goes_wrong_is_never_clear(self):
        for bad in (LLMRequestFailed("timeout"), {"verdict": "fine"}, {}, RuntimeError("no answer")):
            self.assertEqual(self.check(FakeLLM("clear", bad))["verdict"], "failed", bad)
        with mock.patch.object(safety, "frames", side_effect=RuntimeError("only 3 of 60 frames could be read")):
            self.assertEqual(safety.check(FakeLLM("clear"), self.video, self.scfg)["verdict"], "failed")
        self.video.unlink()
        self.assertEqual(self.check(FakeLLM("clear"))["verdict"], "failed")

    def test_a_model_that_cannot_run_is_no_answer(self):
        with self.assertRaises(LLMUnavailable):
            self.check(FakeLLM(LLMUnavailable("no GPU memory")))

    def test_a_video_replaced_during_the_check_is_not_clear(self):
        def swap(*_a, **_k):
            self.video.write_bytes(b"another video")
            return {"verdict": "clear", "what": ""}
        llm = mock.Mock(chat_json=swap)
        self.assertEqual(self.check(llm)["verdict"], "failed")

    def test_an_answer_only_counts_for_its_own_file(self):
        stored = json.dumps(self.check(FakeLLM("clear")))
        self.assertTrue(safety.is_clear(stored, self.tmp.name))
        self.video.write_bytes(b"rendered again")
        self.assertFalse(safety.is_clear(stored, self.tmp.name))
        for junk in (None, "", "no json", "[]", "{}"):
            self.assertFalse(safety.is_clear(junk, self.tmp.name))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe") and shutil.which("nice"), "needs ffmpeg")
    def test_frames_cover_the_whole_video(self):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=d=7:s=90x160:r=30",
                        str(self.video)], check=True)
        with tempfile.TemporaryDirectory() as w:
            self.assertEqual(len(safety.frames(self.video, Path(w), self.scfg)), 14)
        with tempfile.TemporaryDirectory() as w:
            self.assertEqual(len(safety.frames(self.video, Path(w), dict(self.scfg, max_frames=3))), 3)


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root),
                            log_dir=str(self.root / "nolog"))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        self.cfg = cfg
        self.svc = posts.PostService(cfg)
        self.conn = self.svc.conn
        db.meta_set(self.conn, "autopost", {"mode": "always", "per_day": 2, "pick_at": "00:00",
                                            "platforms": ["instagram"], "times": ["23:58", "23:59"]})
        for p in (mock.patch.object(safety, "frames", fake_frames(2)), mock.patch.object(publish, "ready", lambda c, k: True)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, cid, score=5.0, status="draft", login=None, **extra):
        d = self.root / cid
        d.mkdir()
        (d / "evidence.json").write_text(json.dumps({"transcript": "what a play"}))
        (d / "portrait.mp4").write_bytes(cid.encode())
        now = time.time()
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,flags,created_at) VALUES(?,?,'ready','short',?,'[]',?)",
                          (cid, login or cid, str(d), now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,status_at,score) "
                          "VALUES(?,?,?,?,?,'model',?,?)", (cid, login or cid, now, now, status, now, score))
        if extra:
            db.update(self.conn, "posts", "candidate_id", cid, **extra)

    def post(self, cid):
        return self.conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()

    def test_the_pick_skips_a_held_clip_and_takes_the_next_best(self):
        for cid, score in (("a", 9), ("b", 8), ("c", 7)):
            self.add(cid, score)
        self.svc.llm = FakeLLM("nudity", "clear")
        self.assertEqual(self.svc.autopick_if_due(), ["b", "c"])
        self.assertEqual(self.post("a")["status"], "draft")
        self.assertEqual(json.loads(self.post("a")["safety"])["verdict"], "nudity")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM events WHERE kind='safety_held'").fetchone()[0], 1)

    def test_the_pick_waits_for_the_model_and_is_not_used_up(self):
        self.add("a")
        self.svc.llm = FakeLLM(LLMUnavailable("no GPU memory"))
        now = time.time()
        self.assertEqual(self.svc.autopick_if_due(now), [])
        self.assertEqual(self.post("a")["status"], "draft")
        self.assertIsNotNone(db.meta_get(self.conn, "safety_error"))
        self.svc.llm = FakeLLM("clear")
        self.assertEqual(self.svc.autopick_if_due(now + 60), [])  # pauses first
        self.svc.pick_backoff_until = 0
        self.assertEqual(self.svc.autopick_if_due(now), ["a"])
        self.assertIsNone(db.meta_get(self.conn, "safety_error"))

    def test_nothing_is_picked_when_every_clip_is_held(self):
        self.add("a")
        self.add("b")
        self.svc.llm = FakeLLM("unsure")
        self.assertEqual(self.svc.autopick_if_due(), [])

    def test_switched_off_picks_without_a_check(self):
        self.cfg["safety"]["enabled"] = False
        self.add("a")
        self.svc.llm = FakeLLM(AssertionError("must not be asked"))
        self.assertEqual(self.svc.autopick_if_due(), ["a"])

    def publish(self):
        sent = []
        publish.step(self.conn, self.cfg, "instagram", {}, lambda conn, cfg, cid, by: sent.append(cid))
        return sent

    def planned(self, cid, status, **extra):
        # a slot that has passed: yesterday's last one
        day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400))
        self.add(cid, status=status, plan_day=day, slot="12:00", **extra)

    def test_an_auto_pick_goes_out_only_with_a_clear_check_of_its_file(self):
        self.planned("a", "auto_picked")
        self.assertEqual(self.publish(), [])
        self.assertTrue(safety.step(self.conn, self.cfg, FakeLLM("clear"), {}))
        self.assertEqual(self.publish(), ["a"])
        (self.root / "a" / "portrait.mp4").write_bytes(b"edited since")
        db.meta_set(self.conn, "instagram_last_auto", 0)
        self.assertEqual(self.publish(), [])

    def test_a_held_plan_goes_back_to_the_drafts(self):
        self.planned("a", "auto_picked")
        self.assertTrue(safety.step(self.conn, self.cfg, FakeLLM("nudity"), {}))
        self.assertEqual((self.post("a")["status"], self.post("a")["plan_day"]), ("draft", None))
        self.assertEqual(self.publish(), [])

    def test_a_clip_out_on_one_platform_still_needs_the_check_on_the_next(self):
        self.planned("a", "posted", planned_as="auto_picked", posted=json.dumps({"facebook": {"state": "done"}}))
        self.assertEqual(self.publish(), [])
        self.assertTrue(safety.step(self.conn, self.cfg, FakeLLM("clear"), {}))
        self.assertEqual(self.publish(), ["a"])

    def test_the_owners_choices_need_no_check(self):
        self.planned("a", "approved")
        self.assertEqual(self.publish(), ["a"])
        self.planned("b", "auto_picked", posted=json.dumps({"instagram": {"state": "queued", "by": "owner", "at": 1}}))
        self.assertEqual(self.publish(), ["b"])

    def test_step_waits_when_the_model_cannot_run(self):
        self.planned("a", "auto_picked")
        state = {}
        self.assertFalse(safety.step(self.conn, self.cfg, FakeLLM(LLMUnavailable("away")), state))
        self.assertGreater(state["backoff_until"], time.time())
        self.assertEqual(self.post("a")["status"], "auto_picked")
        self.assertEqual(self.publish(), [])


if __name__ == "__main__":
    unittest.main()
