"""The clip editor (editor.py): checking an edit, caption lines and their words, retiming after
cuts, rendering an edit with ffmpeg and undoing it, switching the layout, and what it changes
elsewhere (the length Results use, publishing waits, clean-up keeps the source)."""

import json
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from streamclips import analytics, cleanup, config, db, editor, publish

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
W, H = 270, 480  # small portrait renders keep the test fast


def words_of(text: str, start: float, step: float = 0.4) -> list[dict]:
    return [{"word": " " + t, "start": round(start + i * step, 3), "end": round(start + (i + 1) * step - 0.05, 3)}
            for i, t in enumerate(text.split())]


def probe_len(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return float(out.strip())


def make_video(path: Path, dur: float, size: str, rate: int = 30) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate={rate}",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", f"{dur}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)


class HelpersTest(unittest.TestCase):
    def test_normalize_sorts_merges_and_refuses(self):
        e, err = editor.normalize({"segments": [[7, 11], [1, 5], [5.02, 6]], "texts": {"0": "  a  b "}}, 12.0, 3)
        self.assertEqual(err, "")
        self.assertEqual(e["segments"], [[1.0, 6.0], [7.0, 11.0]])  # touching parts become one
        self.assertEqual(e["texts"], {"0": "a b"})
        self.assertIsNone(e["layout"])
        self.assertEqual(editor.normalize({"segments": [[0, 5], [4, 8]]}, 12.0, 1)[1], "parts overlap")
        self.assertIn("shorter than", editor.normalize({"segments": [[0, 2]]}, 12.0, 1)[1])
        self.assertEqual(editor.normalize({"texts": {"5": "x"}}, 12.0, 3)[1], "unknown caption line")
        self.assertEqual(editor.normalize({"layout": "sideways"}, 12.0, 1)[1], "unknown layout")
        many = [[i, i + 0.5] for i in range(13)]
        self.assertIn("at most", editor.normalize({"segments": many}, 20.0, 1)[1])
        e, _ = editor.normalize({"segments": [[-3, 99]]}, 12.0, 1)  # clamped to the clip
        self.assertEqual(e["segments"], [[0.0, 12.0]])
        self.assertTrue(editor.is_noop(e, 12.0))

    def test_retime_and_map_time(self):
        ws = words_of("one two three four five six", 0.5, 1.0)  # starts 0.5, 1.5, ... 5.5
        segs = [[1.0, 3.0], [5.0, 8.0]]
        out = editor.retime(ws, segs)
        self.assertEqual([w["word"].strip() for w in out], ["two", "three", "six"])
        self.assertEqual([w["start"] for w in out], [0.5, 1.5, 2.5])
        self.assertAlmostEqual(editor.map_time(2.0, segs), 1.0)
        self.assertAlmostEqual(editor.map_time(4.0, segs), 2.0)  # cut out: where the next part starts
        self.assertAlmostEqual(editor.map_time(6.0, segs), 3.0)
        self.assertAlmostEqual(editor.map_time(0.2, segs), 0.0)
        self.assertAlmostEqual(editor.length(segs), 5.0)

    def test_lines_and_corrected_text(self):
        cfg = config.load("/nonexistent.toml")
        rcfg = cfg.render_for("kai")
        ws = words_of("bro said what is going on here", 0.2) + words_of("no way. that is crazy", 4.0)
        for style in ("gamer", "classic"):
            ls = editor.lines(ws, 10.0, style, rcfg)
            self.assertEqual([j for g in ls for j in g["idx"]], list(range(len(ws))), style)  # every word, in order
            self.assertEqual(" ".join(g["text"] for g in ls), " ".join(w["word"].strip() for w in ws), style)
        ls = editor.lines(ws, 10.0, "gamer", rcfg)
        first = ls[0]
        same = " ".join(["BRO"] + first["text"].split()[1:])
        out = editor.apply_texts(ws, ls, {"0": same}, rcfg)
        self.assertEqual(out[0]["word"], " BRO")
        self.assertEqual((out[0]["start"], out[0]["end"]), (ws[0]["start"], ws[0]["end"]))  # same count: same timing
        out = editor.apply_texts(ws, ls, {"0": "a shit day"}, rcfg)
        new = out[:3]
        self.assertEqual([w["word"].strip() for w in new], ["a", "s***", "day"])  # masked like recognised words
        self.assertAlmostEqual(new[0]["start"], ws[first["idx"][0]]["start"])
        self.assertAlmostEqual(new[-1]["end"], ws[first["idx"][-1]]["end"])
        self.assertEqual(len(out), len(ws) - len(first["idx"]) + 3)
        out = editor.apply_texts(ws, ls, {"0": ""}, rcfg)  # an emptied line is gone
        self.assertEqual(len(out), len(ws) - len(first["idx"]))

    def test_words_from_an_older_clip_srt(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "captions.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhello there\n\n"
                                            "2\n00:00:03,500 --> 00:00:04,100\nbye\n", encoding="utf-8")
            ws, style = editor.load_words(d, {"render": {"caption_style": "gamer"}})
            self.assertEqual(style, "gamer")
            self.assertEqual([(w["word"], w["start"], w["end"]) for w in ws],
                             [(" hello", 1.0, 1.5), (" there", 1.5, 2.0), (" bye", 3.5, 4.1)])


class EditorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["run"]["timezone"] = "UTC"
        cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), work_root=str(root / "work"),
                            reports_root=str(root / "reports"))
        cfg["render"].update(encoder="libx264", width=W, height=H)
        cfg["layout"].update(cam_height_min=120, cam_height_max=240)
        cfg["instagram"]["token_path"] = str(root / "meta.json")
        self.cfg = cfg
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        self.d = root / "candidates" / "c1"
        self.d.mkdir(parents=True)
        now = time.time()
        self.conn.execute("INSERT INTO candidates(id,login,stream_id,status,preset,dir,peak_ratio,media_onset,created_at,"
                          "ready_at,refined_start,refined_end,snippet_t0) "
                          "VALUES('c1','kai','s1','ready','short',?,4.0,?,?,?,100,112,90)", (str(self.d), now, now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,caption) "
                          "VALUES('c1','kai',?,?,'draft','cap')", (now, now))
        ws = words_of("bro said what is going on", 0.5) + words_of("no way that is crazy", 6.0)
        editor.save_words(self.d, "", [dict(w, start=w["start"] + 100, end=w["end"] + 100) for w in ws], 100, 112, "gamer")
        (self.d / "meta.json").write_text(json.dumps({"render": {"layout": "fullwidth_blur", "caption_style": "gamer",
                                                                 "fps": 30}}))
        (self.d / "evidence.json").write_text(json.dumps({"duration_s": 12.0, "post_peak_s": 3.0, "pre_roll_s": 2.0,
                                                          "caption_text": "x", "transcript": "x"}))
        (self.d / "captions.srt").write_text("1\n00:00:00,500 --> 00:00:01,000\nbro\n", encoding="utf-8")
        (self.d / "captions.ass").write_text("[Script Info]\n", encoding="utf-8")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def cand(self):
        return self.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone()

    def edit_row(self):
        return self.conn.execute("SELECT * FROM clip_edits WHERE candidate_id='c1'").fetchone()

    def files(self):
        make_video(self.d / "portrait.mp4", 12, f"{W}x{H}")
        make_video(self.d / "portrait_clean.mp4", 12, f"{W}x{H}")
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(self.d / "portrait.mp4"), "-frames:v", "1",
                        str(self.d / "thumb.jpg")], check=True)

    def test_requests_are_checked(self):
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[0, 12]]}, "owner")
        self.assertEqual((ok, msg), (False, "nothing to change"))
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[0, 12]], "layout": "webcam"}, "owner")
        self.assertFalse(ok)
        self.assertIn("no webcam measured", msg)
        self.assertFalse(editor.request_undo(self.conn, "c1", "owner")[0])
        publish.set_entry(self.conn, "c1", "instagram", {"state": "queued", "at": time.time(), "by": "owner"})
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[1, 9]]}, "owner")
        self.assertFalse(ok)
        self.assertIn("being published on Instagram", msg)
        publish.set_entry(self.conn, "c1", "instagram", {"state": "failed", "at": time.time(), "by": "owner"})
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[1, 9]]}, "owner")
        self.assertTrue(ok, msg)
        self.assertEqual(self.edit_row()["state"], "queued")
        self.assertFalse(editor.request(self.conn, self.cfg, "c1", {"segments": [[1, 8]]}, "owner")[0])  # one at a time

    def test_publishing_waits_for_an_edit_and_clean_up_keeps_it(self):
        self.cfg["instagram"]["enabled"] = True
        from streamclips import instagram

        instagram.save_token(self.cfg["instagram"], {"page_token": "T", "page_id": "P1", "ig_user_id": "IG9"})
        self.conn.execute("UPDATE posts SET status='approved' WHERE candidate_id='c1'")
        publish.request_publish(self.conn, "c1", "owner", "instagram")
        self.conn.execute("INSERT INTO clip_edits(candidate_id,state,edit,requested_at) VALUES('c1','rendering','{}',?)",
                          (time.time(),))
        calls = []
        self.assertFalse(publish.step(self.conn, self.cfg, "instagram", {}, lambda *a: calls.append(a)))
        self.conn.execute("UPDATE clip_edits SET state='done' WHERE candidate_id='c1'")
        self.assertTrue(publish.step(self.conn, self.cfg, "instagram", {}, lambda *a: calls.append(a)))
        self.assertEqual(len(calls), 1)

    def test_clean_up_rules(self):
        self.assertIn("portrait.orig.mp4", cleanup.video_files("short"))
        self.assertNotIn("portrait.orig.mp4", cleanup.video_files("story"))
        ccfg = self.cfg["cleanup"]
        now = time.time()
        old = now - (float(ccfg["source_after_h"]) + 1) * 3600
        row = {"status": "ready", "preset": "short", "ready_at": old, "created_at": old}
        self.assertEqual(cleanup.plan(dict(row, p_status="draft"), now, ccfg)[0], list(cleanup.SOURCE))
        self.assertEqual(cleanup.plan(dict(row, p_status="approved", p_status_at=old), now, ccfg), ([], None))
        for n in ("portrait.mp4", "snippet.mp4"):
            (self.d / n).write_bytes(b"x" * 10)
        self.conn.execute("UPDATE candidates SET ready_at=?, created_at=? WHERE id='c1'", (old, old))
        self.conn.execute("INSERT INTO clip_edits(candidate_id,state,edit,requested_at) VALUES('c1','queued','{}',?)", (now,))
        cleanup.run(self.conn, self.cfg)
        self.assertTrue((self.d / "snippet.mp4").exists())  # the edit is still rendering
        self.conn.execute("DELETE FROM clip_edits")
        cleanup.run(self.conn, self.cfg)
        self.assertFalse((self.d / "snippet.mp4").exists())

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_edit_then_undo(self):
        self.files()
        before = (self.d / "portrait.mp4").read_bytes()
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[0, 4], [6, 10]], "texts": {"0": "BRO said it"}},
                                 "owner")
        self.assertTrue(ok, msg)
        self.assertTrue(editor.step(self.conn, self.cfg))
        row = self.edit_row()
        self.assertEqual(row["state"], "done", row["error"])
        self.assertAlmostEqual(probe_len(self.d / "portrait.mp4"), 8.0, delta=0.15)
        self.assertAlmostEqual(probe_len(self.d / "portrait_clean.mp4"), 8.0, delta=0.15)
        self.assertAlmostEqual(probe_len(self.d / "portrait.orig.mp4"), 12.0, delta=0.15)
        ev = json.loads((self.d / "evidence.json").read_text())
        self.assertEqual(ev["duration_s"], 8.0)
        self.assertEqual(ev["post_peak_s"], 1.0)  # the peak at 9 s of 12 is at 7 s of 8
        self.assertIn("BRO said it", ev["caption_text"])
        self.assertIn("BRO said it", (self.d / "captions.srt").read_text())
        self.assertEqual(self.cand()["edited_dur"], 8.0)
        self.assertEqual(analytics.clip_len(self.cand()), 8.0)
        self.assertEqual(analytics.durations(self.conn, ["c1"]), {"c1": 8.0})
        self.assertEqual(sorted(p.name for p in self.d.glob("*.edit.*")), [])
        self.assertFalse(list(Path(self.cfg["paths"]["work_root"]).glob("edit-*")))
        # the editor page: the uncut original as the base, the saved edit filled in
        got = editor.info(self.conn, self.cfg, "c1", lambda p: str(p))
        self.assertTrue(got["base_url"].endswith("portrait.orig.mp4"))
        self.assertEqual(got["edit"]["segments"], [[0.0, 4.0], [6.0, 10.0]])
        self.assertEqual(got["lines"][0]["text"], "BRO said it")
        self.assertNotIn("filmstrip_url", got)
        # the timeline: thumbnails and sound wave of the uncut clip, made once and kept
        tl = editor.timeline(self.conn, self.cfg, "c1", lambda p: str(p))
        self.assertTrue(Path(tl["url"]).exists())
        self.assertEqual(tl["url"], str(self.d / "timeline.jpg"))
        self.assertGreaterEqual(tl["frames"], 11)  # about one a second of 12 s
        self.assertEqual(tl["rate"], 1.0)
        self.assertEqual(tl["peaks_per_s"], 20)
        self.assertAlmostEqual(len(tl["peaks"]), 240, delta=3)
        self.assertGreater(max(tl["peaks"]), 0.5)  # the test tone is loud
        self.assertNotIn("key", tl)
        made = (self.d / "timeline.json").stat().st_mtime_ns
        self.assertEqual(editor.timeline(self.conn, self.cfg, "c1", lambda p: str(p))["frames"], tl["frames"])
        self.assertEqual((self.d / "timeline.json").stat().st_mtime_ns, made)  # kept, not made again
        self.assertFalse(list(self.d.glob(".timeline-*")))
        self.assertIn("timeline.jpg", cleanup.video_files("short"))
        ok, msg = editor.request_undo(self.conn, "c1", "owner")
        self.assertTrue(ok, msg)
        self.assertTrue(editor.step(self.conn, self.cfg))
        self.assertEqual((self.d / "portrait.mp4").read_bytes(), before)
        self.assertFalse((self.d / "portrait.orig.mp4").exists())
        self.assertIsNone(self.cand()["edited_dur"])
        self.assertIsNone(self.edit_row())
        self.assertEqual(json.loads((self.d / "evidence.json").read_text())["duration_s"], 12.0)

    @unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
    def test_switching_to_the_webcam_layout(self):
        self.files()
        make_video(self.d / "snippet.mp4", 30, "640x360")
        now = time.time()
        self.conn.execute("INSERT INTO layouts(login,stream_id,t,measured_at,kind,box) VALUES('kai','s1',?,?,'webcam',?)",
                          (now - 60, now - 60, json.dumps([0.7, 0.05, 0.25, 0.3])))
        got = editor.info(self.conn, self.cfg, "c1", lambda p: str(p))
        self.assertEqual({x["key"]: x["ok"] for x in got["layouts"]}, {"whole": True, "webcam": True})
        self.assertEqual(got["layout_now"]["key"], "whole")
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[2, 10]], "layout": "webcam"}, "owner")
        self.assertTrue(ok, msg)
        self.assertIn("minute and a half", msg)
        editor.step(self.conn, self.cfg)
        row = self.edit_row()
        self.assertEqual((row["state"], row["base_layout"]), ("done", "webcam"), row["error"])
        self.assertAlmostEqual(probe_len(self.d / "portrait.layout.mp4"), 12.0, delta=0.15)
        self.assertAlmostEqual(probe_len(self.d / "portrait.mp4"), 8.0, delta=0.15)
        got = editor.info(self.conn, self.cfg, "c1", lambda p: str(p))
        self.assertTrue(got["base_url"].endswith("portrait.layout.mp4"))
        self.assertEqual(got["base_layout"], "webcam")
        # back to the layout it was rendered in: the other-layout copy goes
        ok, msg = editor.request(self.conn, self.cfg, "c1", {"segments": [[2, 10]], "layout": "whole"}, "owner")
        self.assertTrue(ok, msg)
        editor.step(self.conn, self.cfg)
        self.assertEqual(self.edit_row()["state"], "done")
        self.assertFalse((self.d / "portrait.layout.mp4").exists())
        # a render from scratch (layout re-check, `clips rerender`) drops the edit
        editor.forget(self.conn, self.cand())
        self.assertIsNone(self.edit_row())
        self.assertFalse((self.d / "portrait.orig.mp4").exists())


@unittest.skipUnless(HAVE_FFMPEG, "needs ffmpeg")
class ApiTest(unittest.TestCase):
    def test_get_and_save(self):
        from streamclips import api, web

        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            cfg = config.load("/nonexistent.toml")
            cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root / "reports"))
            app = web.App(cfg)
            conn = app.conn()
            d = root / "candidates" / "c1"
            d.mkdir(parents=True)
            make_video(d / "portrait.mp4", 6, f"{W}x{H}")
            (d / "meta.json").write_text(json.dumps({"render": {"layout": "fullwidth_blur", "caption_style": "gamer"}}))
            editor.save_words(d, "", words_of("hello there friend", 1.0), 0, 6, "gamer")
            conn.execute("INSERT INTO candidates(id,login,status,preset,dir,created_at,refined_start,refined_end) "
                         "VALUES('c1','kai','ready','short',?,?,0,6)", (str(d), time.time()))
            code, got = api.route(app, "GET", "/api/edit/c1", {})
            self.assertEqual(code, 200)
            self.assertEqual([x["text"] for x in got["lines"]], ["hello there friend"])
            self.assertIn("?v=", got["base_url"])
            code, got = api.route(app, "POST", "/api/edit/c1", {}, {"action": "save", "segments": [[0, 1]]})
            self.assertEqual(code, 400)
            self.assertIn("shorter than", got["message"])
            code, got = api.route(app, "POST", "/api/edit/c1", {}, {"action": "save", "segments": [[0, 5]]})
            self.assertEqual(code, 200, got)
            self.assertEqual(got["edit"]["state"], "queued")
            conn.close()


if __name__ == "__main__":
    unittest.main()
