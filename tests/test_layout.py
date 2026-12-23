"""Webcam layout: boxes from the model, the per-clip choice and its face check, when to measure,
measuring with a fake model, and re-rendering clips after a layout change."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from streamclips import config, db, layout
from streamclips.llm import LLMUnavailable

SPEED = [0.0, 0.425, 0.202, 0.226]  # ishowspeed, measured 2026-11-20
CASEOH = [0.0, 0.125, 0.21, 0.282]


class BoxTest(unittest.TestCase):
    LC = config.DEFAULTS["layout"]
    BASE = {"layout": "fullwidth_blur", "default_layout": "fullwidth_blur", "width": 1080, "height": 1920,
            "game_center_x": 0.4}

    def test_boxes(self):
        self.assertEqual(layout.to_frac([0, 425, 202, 651]), SPEED)
        self.assertIsNone(layout.to_frac([0, 0, 10, 10]))  # too small for a webcam
        self.assertIsNone(layout.to_frac([0, 0, 1000, 1000]))  # the whole frame
        self.assertIsNone(layout.to_frac("nope"))
        self.assertAlmostEqual(layout.iou(SPEED, SPEED), 1.0)
        self.assertEqual(layout.iou(SPEED, [0.5, 0.0, 0.1, 0.1]), 0.0)
        self.assertEqual(layout.where(SPEED), "middle left")
        self.assertEqual(layout.where(CASEOH), "top left")

    def test_apply(self):
        r = layout.apply(self.BASE, {"kind": "webcam", "box": json.dumps(CASEOH)}, self.LC)
        self.assertEqual((r["layout"], r["facecam"], r["facecam_height"]), ("gameplay_facecam", CASEOH, 814))
        self.assertEqual(r["game_center_x"], 0.4)
        wide = layout.apply(self.BASE, {"kind": "webcam", "box": json.dumps([0, 0, 0.3, 0.1])}, self.LC)
        self.assertEqual(wide["facecam_height"], 560)  # a very wide webcam: the band stays usable
        av = layout.apply({**self.BASE, "facecam": SPEED}, {"kind": "avatar", "box": json.dumps(SPEED)}, self.LC)
        self.assertEqual(av["layout"], "fullwidth_blur")
        self.assertNotIn("facecam", av)
        av2 = layout.apply(self.BASE, {"kind": "avatar", "box": json.dumps(SPEED)}, {**self.LC, "avatar_layout": "gameplay_facecam"})
        self.assertEqual(av2["layout"], "gameplay_facecam")
        self.assertEqual(layout.apply(self.BASE, {"kind": "none", "box": None}, self.LC)["layout"], "fullwidth_blur")
        self.assertEqual(layout.apply(self.BASE, {"kind": "fullscreen_camera", "box": None}, self.LC)["layout"], "center_crop")


class DbCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root))
        self.cfg["render"]["channels"] = {}
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def measured(self, t, kind, box=None, stream="s1", login="kai", confirmed=None):
        row = layout._store(self.conn, login, stream, "test", t=t, kind=kind, box=box)
        if confirmed:
            self.conn.execute("UPDATE layouts SET confirmed_until=? WHERE id=?", (confirmed, row["id"]))
        return row


class ChoiceTest(DbCase):
    CAND = {"id": "kai-1", "login": "kai", "stream_id": "s1", "media_onset": 200.0, "created_at": 200.0}

    def choose(self, share):
        return layout.render_settings(self.conn, self.cfg, self.CAND, lambda box: share)

    def requests(self):
        return [r[0] for r in self.conn.execute("SELECT login FROM layout_requests")]

    def test_nothing_measured_uses_the_settings(self):
        r, info = self.choose(0.0)
        self.assertEqual((r.get("layout", r["default_layout"]), info["from"]), ("fullwidth_blur", "settings"))
        self.assertEqual(self.requests(), [])
        self.cfg["render"]["channels"]["kai"] = {"layout": "gameplay_facecam", "facecam": SPEED}
        r, info = self.choose(0.9)
        self.assertEqual((r["layout"], r["facecam"], info["from"]), ("gameplay_facecam", SPEED, "settings"))
        r, info = self.choose(0.0)  # the box from the settings shows no face any more
        self.assertEqual((r["layout"], info["from"]), ("fullwidth_blur", "fallback"))
        self.assertEqual(self.requests(), ["kai"])

    def test_measured_webcam_is_checked_on_the_clip(self):
        m = self.measured(100.0, "webcam", CASEOH)
        r, info = self.choose(0.8)
        self.assertEqual((r["layout"], r["facecam"], info["id"]), ("gameplay_facecam", CASEOH, m["id"]))
        self.assertEqual(self.conn.execute("SELECT confirmed_until FROM layouts").fetchone()[0], 200.0)
        r, info = self.choose(0.0)  # moved or away: whole stream, and a new measurement is asked for
        self.assertEqual((r["layout"], info["from"]), ("fullwidth_blur", "fallback"))
        self.assertEqual(self.requests(), ["kai"])

    def test_a_check_beats_a_measurement_that_cannot_be_checked(self):
        self.measured(100.0, "webcam", CASEOH, confirmed=150.0)
        self.measured(300.0, "none")  # webcam gone by then; the clip at 200 is in between
        r, info = self.choose(0.8)
        self.assertEqual(r["layout"], "gameplay_facecam")
        r, info = self.choose(0.0)
        self.assertEqual((r["layout"], info["from"], info["kind"]), ("fullwidth_blur", "measured", "none"))
        self.assertEqual(self.requests(), [])  # the newer measurement already explains it

    def test_switches_and_options(self):
        a = self.measured(100.0, "webcam", CASEOH)
        self.measured(300.0, "webcam", [0.0, 0.126, 0.21, 0.28])
        self.assertEqual([o["id"] for o in layout.options(self.conn, "kai", "s1", 200.0)], [a["id"]])  # same layout
        b = self.measured(500.0, "webcam", SPEED, stream="s0")
        self.assertEqual([o["id"] for o in layout.options(self.conn, "kai", "s9", 200.0)], [b["id"]])  # never measured
        r, info = layout.render_settings(self.conn, self.cfg, {**self.CAND, "stream_id": "s9"}, lambda box: 0.0)
        self.assertEqual(info["from"], "fallback")  # the other stream's webcam is not in this one
        self.cfg["render"]["channels"]["kai"] = {"auto_layout": False}
        self.assertEqual(self.choose(0.0)[1], {"from": "settings"})
        self.cfg["render"]["channels"]["kai"] = {}
        self.cfg["layout"]["enabled"] = False
        self.assertEqual(self.choose(0.0)[1], {"from": "settings"})


class DueTest(DbCase):
    def setUp(self):
        super().setUp()
        self.now = time.time()
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture,rec_state,stream_id,rec_last_segment) "
                          "VALUES('kai',0,1,1,'recording','s1',?)", (self.now,))
        self.conn.execute("INSERT INTO recordings(login,stream_id,started_at) VALUES('kai','s1',?)", (self.now - 1000,))

    def reasons(self, now):
        return [r for _, _, r in layout.due(self.conn, self.cfg, now)]

    def test_when_to_measure(self):
        self.assertEqual(self.reasons(self.now), ["stream started"])
        self.measured(self.now, "webcam", CASEOH)
        self.assertEqual(self.reasons(self.now + 1), [])
        self.assertEqual(self.reasons(self.now + 31 * 60 + 5), [])  # the recording went quiet: no fresh segment
        self.conn.execute("UPDATE channels SET rec_last_segment=?", (self.now + 31 * 60,))
        self.assertEqual(self.reasons(self.now + 31 * 60 + 5), ["regular check"])
        layout.request(self.conn, "kai", "no face in the webcam box on clip x")
        self.conn.execute("UPDATE layout_requests SET t=?", (self.now + 10,))
        self.assertEqual(self.reasons(self.now + 20), ["no face in the webcam box on clip x"])
        self.conn.execute("INSERT INTO recordings(login,stream_id,started_at) VALUES('kai','s1',?)", (self.now + 30,))
        self.assertEqual(self.reasons(self.now + 40), ["recording started"])
        self.conn.execute("UPDATE channels SET stream_id='s2'")
        self.assertEqual(self.reasons(self.now + 40), ["stream started"])
        layout._store(self.conn, "kai", "s2", "test", error="no recorded video to look at yet")
        self.assertEqual(self.reasons(time.time() + 60), [])  # a failed try waits retry_min
        self.assertEqual(self.reasons(time.time() + 6 * 60), ["stream started"])


class FakeLLM:
    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = []

    def chat_json(self, system, user, schema, images=None, temperature=None, max_tokens=None):
        self.calls.append(temperature)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


class MeasureTest(DbCase):
    def setUp(self):
        super().setUp()
        self.saved = (layout.live_frames, layout.annotate, layout.face_share_images)

        def frames(conn, login, stream_id, work, n, spacing=3):
            out = []
            for i in range(n):
                f = work / f"frame{i}.jpg"
                f.write_bytes(b"jpg")
                out.append((1000.0 + i, f))
            return out

        layout.live_frames = frames
        layout.annotate = lambda jpg, box, out: out.write_bytes(b"annotated")
        layout.face_share_images = lambda images, box, model: 2 / 3

    def tearDown(self):
        layout.live_frames, layout.annotate, layout.face_share_images = self.saved
        super().tearDown()

    def test_majority_and_median(self):
        llm = FakeLLM([{"kind": "webcam", "box": [0, 425, 202, 651], "note": "a"},
                       {"kind": "webcam", "box": [0, 427, 204, 649], "note": "b"},
                       {"kind": "none", "box": [0, 0, 0, 0], "note": "cutscene"}])
        row = layout.measure(self.conn, self.cfg, llm, "kai", "s1", "stream started")
        self.assertEqual((row["kind"], json.loads(row["votes"])), ("webcam", {"webcam": 2, "none": 1}))
        self.assertEqual(json.loads(row["box"]), [0.0, 0.426, 0.203, 0.224])
        self.assertEqual((row["face_share"], row["t"]), (0.67, 1001.0))
        self.assertTrue(Path(row["frame"]).exists())
        self.assertEqual(llm.calls, [0.1, 0.1, 0.1])  # low temperature for measuring
        self.assertFalse((self.root / "layouts" / "kai" / "work").exists())

    def test_no_usable_answer_and_no_video(self):
        llm = FakeLLM([{"kind": "webcam", "box": [0, 0, 5, 5], "note": ""}] * 3)
        self.assertEqual(layout.measure(self.conn, self.cfg, llm, "kai", "s1", "x")["error"], "no usable answer from the model")
        layout.live_frames = lambda *a, **k: []
        self.assertIn("no recorded video", layout.measure(self.conn, self.cfg, llm, "kai", "s1", "x")["error"])

    def test_step_backs_off_when_the_model_is_unavailable(self):
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture,rec_state,stream_id,rec_last_segment) "
                          "VALUES('kai',0,1,1,'recording','s1',?)", (time.time(),))
        state = {}
        self.assertFalse(layout.step(self.conn, self.cfg, FakeLLM([LLMUnavailable("no GPU memory")]), state))
        self.assertGreater(state["backoff_until"], time.time())
        self.assertFalse(layout.step(self.conn, self.cfg, FakeLLM([]), state))  # waits
        state.clear()
        layout.request(self.conn, "kai", "asked")
        llm = FakeLLM([{"kind": "none", "box": [0, 0, 0, 0], "note": ""}] * 3)
        self.assertTrue(layout.step(self.conn, self.cfg, llm, state))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM layout_requests").fetchone()[0], 0)

    def test_step_skips_quietly_without_vision(self):
        self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,desired_capture,rec_state,stream_id,rec_last_segment) "
                          "VALUES('kai',0,1,1,'recording','s1',?)", (time.time(),))
        self.measured(time.time() - 7200, "webcam", CASEOH)
        layout.request(self.conn, "kai", "asked")
        llm = FakeLLM([])  # any question would fail: the answers list is empty
        llm.vision = False
        state = {}
        self.assertFalse(layout.step(self.conn, self.cfg, llm, state))
        self.assertFalse(layout.step(self.conn, self.cfg, llm, state))
        self.assertEqual(llm.calls, [])
        rows = self.conn.execute("SELECT kind, error FROM layouts").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("webcam", None)])  # no failed rows, the last layout stays
        self.assertNotIn("backoff_until", state)


class ReconcileTest(DbCase):
    def clip(self, cid, onset, post=None, lay="fullwidth_blur", box=None, snippet=True):
        d = self.root / "candidates" / cid
        d.mkdir(parents=True)
        (d / "meta.json").write_text(json.dumps({"render": {"layout": lay, "facecam": box}}))
        if snippet:
            (d / "snippet.mp4").write_bytes(b"x")
        self.conn.execute("INSERT INTO candidates(id,login,stream_id,status,preset,dir,media_onset,created_at) "
                          "VALUES(?,'kai','s1','ready','short',?,?,?)", (cid, str(d), onset, time.time()))
        if post:
            self.conn.execute("INSERT INTO posts(candidate_id,login,status) VALUES(?,'kai',?)", (cid, post))

    def test_only_undecided_clips_with_another_layout_render_again(self):
        self.measured(100.0, "none", confirmed=150.0)
        self.clip("old", 120.0)  # before the old layout was last confirmed
        self.clip("draft", 200.0, "draft")
        self.clip("nopost", 210.0)
        self.clip("approved", 220.0, "approved")
        self.clip("already", 230.0, "draft", "gameplay_facecam", [0.0, 0.126, 0.21, 0.28])
        self.clip("gone", 240.0, snippet=False)
        new = self.measured(300.0, "webcam", CASEOH)
        self.assertEqual(layout.reconcile(self.conn, self.cfg, new), 2)
        queued = {r[0] for r in self.conn.execute("SELECT id FROM candidates WHERE status='queued'")}
        self.assertEqual(queued, {"draft", "nopost"})
        again = self.measured(400.0, "webcam", [0.0, 0.124, 0.21, 0.283])
        self.assertEqual(layout.reconcile(self.conn, self.cfg, again), 0)  # same layout: nothing to do


if __name__ == "__main__":
    unittest.main()
