"""Owner controls: recording-slot choices, taste from ratings, approvals and rejections, clip
clean-up, Done and ratings on the post desk, remembered filters."""

import json
import tempfile
import time
import unittest
from pathlib import Path

from streamclips import cleanup, config, control, db, eligibility, posts, taste

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

try:
    import requests  # noqa: F401  (the monitor imports the Twitch client)

    HAVE_REQUESTS = True
except ImportError:
    HAVE_REQUESTS = False

H = 3600.0


class AdmitTest(unittest.TestCase):
    ORDER = {"a": 0, "b": 1, "c": 2, "d": 3}

    def test_favorite_takes_a_slot_from_an_auto_streamer_but_equals_never_preempt(self):
        cov = {"a": 100, "b": 5000, "c": 10}
        desired, waiting = eligibility.admit(["a", "b", "c"], {"a", "b"}, 2, cov, self.ORDER, rank={"c": 1})
        self.assertEqual(desired, {"a", "c"})  # b had the most recorded time, so b makes room
        self.assertEqual(waiting, ["b"])
        desired, _ = eligibility.admit(["a", "b", "c"], {"a", "b"}, 2, cov, self.ORDER)
        self.assertEqual(desired, {"a", "b"})  # no owner choice: running recordings keep going

    def test_record_now_beats_a_favorite_and_a_favorite_is_not_bumped_by_a_favorite(self):
        desired, _ = eligibility.admit(["a", "b", "c"], {"a", "b"}, 2, {}, self.ORDER, rank={"a": 1, "b": 1, "c": 0})
        self.assertIn("c", desired)
        desired, _ = eligibility.admit(["a", "b", "c"], {"a", "b"}, 2, {}, self.ORDER, rank={"a": 1, "b": 1, "c": 1})
        self.assertEqual(desired, {"a", "b"})

    def test_taste_factor_shares_free_slots(self):
        # same recorded time; the streamer you approve more waits less
        desired, waiting = eligibility.admit(["a", "b"], set(), 1, {"a": 3600, "b": 3600}, self.ORDER,
                                             factor={"a": 0.5, "b": 1.5})
        self.assertEqual((desired, waiting), ({"b"}, ["a"]))


class TasteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config.load("/nonexistent.toml")
        self.conn = db.connect(str(Path(self.tmp.name) / "state.db"))
        db.init(self.conn)
        now = time.time()
        for i, (login, status, by) in enumerate([("kai", "rejected", "owner")] * 9 + [("kai", "approved", "owner")] * 4
                                                + [("peanut", "approved", "owner")] * 3 + [("peanut", "auto_picked", "auto"),
                                                                                           ("peanut", "draft", "model")]):
            cid = f"{login}-{i}"
            self.conn.execute("INSERT INTO candidates(id,login,status,preset,peak_ratio,created_at) VALUES(?,?,?,?,?,?)",
                              (cid, login, "ready", "short", 4.0, now))
            self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_by,status_at,llm_score,llm_reason,caption) "
                              "VALUES(?,?,?,?,?,?,?,?)", (cid, login, status, by, now + i, 8, f"what happened {i}", "cap"))
        self.conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,text,reasons) VALUES(?,?,?,?,?,?)",
                          ("kai-8", now, "owner", "reject", "", json.dumps(["boring", "needs_context"])))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_weights_from_owner_decisions_only(self):
        t = taste.table(self.conn, self.cfg)
        self.assertEqual((t["kai"]["approved"], t["kai"]["rejected"]), (4, 9))
        self.assertEqual((t["peanut"]["approved"], t["peanut"]["rejected"]), (3, 0))  # auto-pick and draft ignored
        self.assertAlmostEqual(t["kai"]["weight"], 6 / 17, places=3)
        self.assertLess(t["kai"]["factor"], 1.0)
        self.assertGreater(t["peanut"]["factor"], 1.0)
        self.assertEqual(taste.channel_budget(6, t["kai"]["factor"]), 4)
        self.assertEqual(taste.channel_budget(6, 0.01), 1)
        self.assertEqual(taste.factor_for(self.conn, self.cfg, "nobody"), 1.0)

    def test_the_latest_judgment_counts_and_ratings_carry_tags(self):
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,created_at) VALUES('x1','new','ready','short',0)")
        self.conn.execute("INSERT INTO reviews(target_id,kind,t,verdict) VALUES('x1','candidate',1,'reject')")
        self.assertTrue(taste.save_review(self.conn, "kai-0", "accept", ["funny", "bogus"], "", "posts"))  # was rejected
        self.assertFalse(taste.save_review(self.conn, "kai-0", "accept", ["funny"], "", "posts"))  # same again: no new row
        self.assertTrue(taste.save_review(self.conn, "kai-1", "unsure", ["drags"], "", "review"))  # not sure: still bad
        self.assertFalse(taste.save_review(self.conn, "kai-2", "maybe", [], "", "posts"))
        d = taste.decisions(self.conn)
        self.assertEqual(d["new"], {"approved": 0, "rejected": 1})
        self.assertEqual(d["kai"], {"approved": 5, "rejected": 8})
        lab = taste.labeled(self.conn)
        self.assertEqual((lab["kai-0"]["good"], lab["kai-0"]["tags"]), (True, ["funny"]))
        self.assertEqual((lab["kai-1"]["good"], lab["kai-1"]["tags"]), (False, ["drags"]))  # the tags still count
        s = taste.summary(self.conn)
        self.assertEqual((s["good"]["funny"], s["bad"]["drags"], s["bad"]["boring"]), (1, 1, 1))
        ex = taste.examples(self.conn, 20)
        self.assertIn("Funny (1)", ex["summary"])
        self.assertIn("kai: what happened 0 (why: Funny)", ex["approved"])
        clip = {"login": "kai", "display": "Kai", "duration": 20, "peak_ratio": 4.0, "peak_unique": 9, "caption_text": "",
                "transcript": "", "chat": []}
        prompt = posts.build_user_prompt(clip, self.cfg["posts"], [], [], "", ex)
        self.assertIn("What the owner rates clips on: In the 8 clips the owner liked", prompt)

    def test_rescore_ranks_the_approved_streamer_higher_and_examples_carry_reasons(self):
        self.assertEqual(taste.rescore(self.conn, self.cfg), 9)  # open posts with a rating: 7 approved, 1 auto-pick, 1 draft
        s = dict(self.conn.execute("SELECT login, MAX(score) FROM posts WHERE status IN ('approved','auto_picked') GROUP BY login"))
        self.assertGreater(s["peanut"], s["kai"])
        ex = taste.examples(self.conn, 3)
        self.assertEqual(len(ex["rejected"]), 3)
        self.assertIn("kai: what happened 8 (why: Boring, nothing happens, Needs context to get it)", ex["rejected"])
        self.assertTrue(all(x.startswith("peanut:") for x in ex["approved"]))


class CleanupTest(unittest.TestCase):
    CC = config.DEFAULTS["cleanup"]

    def c(self, **kw):
        base = {"status": "ready", "preset": "short", "ready_at": 0.0, "created_at": 0.0,
                "p_status": None, "p_status_at": None, "p_posted": None}
        base.update(kw)
        return base

    def test_policy(self):
        full = ["portrait.mp4", "portrait_clean.mp4", "portrait.orig.mp4", "portrait_clean.orig.mp4", "portrait.layout.mp4",
                "portrait_clean.layout.mp4", "filmstrip.jpg", "timeline.jpg", "timeline.json", "snippet.mp4",
                "portrait.prev.mp4"]  # with the editor's copies
        src = ["snippet.mp4", "portrait.prev.mp4"]
        plan = cleanup.plan
        self.assertEqual(plan(self.c(p_status="posted", p_status_at=10, p_posted='{"done": {}}'), 11, self.CC), (full, "done"))
        self.assertEqual(plan(self.c(p_status="rejected", p_status_at=0), 0.9 * H, self.CC), ([], None))
        self.assertEqual(plan(self.c(p_status="rejected", p_status_at=0), 1.1 * H, self.CC), (full, "rejected"))
        self.assertEqual(plan(self.c(p_status="draft", held=True), 23 * H, self.CC), ([], None))
        self.assertEqual(plan(self.c(p_status="draft", held=True), 25 * H, self.CC), (full, "held_back"))
        self.assertEqual(plan(self.c(p_status="approved", held=True), 500 * H, self.CC), ([], None))
        self.assertEqual(plan(self.c(p_status="draft", held=True), 900 * H, self.CC, protected=True), ([], None))
        self.assertEqual(plan(self.c(p_status="approved"), 500 * H, self.CC), ([], None))  # video and source kept until Done
        self.assertEqual(plan(self.c(p_status="draft"), 30 * H, self.CC), (src, None))
        self.assertEqual(plan(self.c(p_status="draft"), 73 * H, self.CC), (full, "unreviewed"))
        self.assertEqual(plan(self.c(status="deferred"), 73 * H, self.CC), (full, "unreviewed"))
        self.assertEqual(plan(self.c(status="queued"), 900 * H, self.CC), ([], None))
        self.assertEqual(plan(self.c(p_status="draft"), 900 * H, self.CC, protected=True), ([], None))
        self.assertEqual(plan(self.c(p_status="draft"), 73 * H, self.CC, child_busy=True),
                         (full[:-2], "unreviewed"))  # story render still needs the snippet
        self.assertEqual(plan(self.c(preset="story"), 73 * H, self.CC),
                         (["story_portrait.mp4", "story_portrait_clean.mp4"], "unreviewed"))

    def test_run_deletes_only_videos_inside_the_media_root_and_keeps_the_review_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config.load("/nonexistent.toml")
            cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root / "media"))
            conn = db.connect(cfg["paths"]["state_db"])
            db.init(conn)
            now = time.time()
            conn.execute("INSERT INTO runs(run_id,started_at,planned_end) VALUES('r',?,?)", (now - 100 * H, now + 100 * H))
            dirs = {}
            for cid, sample in (("old", None), ("sampled", 1), ("outside", None), ("rated_posts", None), ("rated_review", None)):
                d = (root / "elsewhere" / cid) if cid == "outside" else (root / "media" / "candidates" / "d" / cid)
                d.mkdir(parents=True)
                for n in ("portrait.mp4", "portrait_clean.mp4", "snippet.mp4", "thumb.jpg", "evidence.json"):
                    (d / n).write_bytes(b"x" * 1000)
                dirs[cid] = d
                conn.execute("INSERT INTO candidates(id,login,status,preset,dir,ready_at,created_at,run_id,daily_sample) "
                             "VALUES(?,?,?,?,?,?,?,?,?)", (cid, "kai", "ready", "short", str(d), now - 80 * H, now - 80 * H, "r", sample))
            taste.save_review(conn, "rated_posts", "reject", [], "", "posts")  # a Posts rating does not keep a clip
            taste.save_review(conn, "rated_review", "reject", [], "", "review")  # a pilot rating does
            dry = cleanup.run(conn, cfg, dry_run=True)
            self.assertEqual((dry["clips"], dry["bytes"]), (2, 6000))
            self.assertTrue((dirs["old"] / "portrait.mp4").exists())
            stats = cleanup.run(conn, cfg)
            self.assertEqual(stats["by_reason"], {"unreviewed": 2})
            self.assertEqual(len(list(dirs["rated_review"].iterdir())), 5)
            self.assertEqual(sorted(p.name for p in dirs["old"].iterdir()), ["evidence.json", "thumb.jpg"])
            self.assertEqual(len(list(dirs["sampled"].iterdir())), 5)  # the run's review set stays
            self.assertEqual(len(list(dirs["outside"].iterdir())), 5)  # never outside media_root/candidates
            row = conn.execute("SELECT purged_at, purge_note FROM candidates WHERE id='old'").fetchone()
            self.assertEqual(row["purge_note"], "unreviewed")
            self.assertEqual(cleanup.run(conn, cfg)["clips"], 0)  # nothing twice
            conn.close()

    def test_held_back_drafts_go_after_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = config.load("/nonexistent.toml")
            cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root / "media"))
            conn = db.connect(cfg["paths"]["state_db"])
            db.init(conn)
            now = time.time()
            dirs = {}
            for cid in ("on_list", "held"):
                d = root / "media" / "candidates" / "d" / cid
                d.mkdir(parents=True)
                for n in ("portrait.mp4", "portrait_clean.mp4", "snippet.mp4", "thumb.jpg"):
                    (d / n).write_bytes(b"x" * 1000)
                dirs[cid] = d
                conn.execute("INSERT INTO candidates(id,login,status,preset,dir,ready_at,created_at) "
                             "VALUES(?,'kai','ready','short',?,?,?)", (cid, str(d), now - 30 * H, now - 30 * H))
                conn.execute("INSERT INTO posts(candidate_id,login,status,score) VALUES(?,'kai','draft',5)", (cid,))
            self.assertEqual(cleanup.run(conn, cfg, dry_run=True)["clips"], 0)  # shortlist off: every draft waits 72 h
            db.meta_set(conn, "posts_shortlist", {"ids": ["on_list"], "per_day": 15})
            self.assertEqual(cleanup.run(conn, cfg)["by_reason"], {"held_back": 1})
            self.assertEqual(sorted(p.name for p in dirs["held"].iterdir()), ["thumb.jpg"])
            self.assertEqual(sorted(p.name for p in dirs["on_list"].iterdir()),
                             ["portrait.mp4", "portrait_clean.mp4", "thumb.jpg"])  # only the source went
            conn.close()


@unittest.skipUnless(HAVE_REQUESTS, "runtime packages not installed")
class ControlTest(unittest.TestCase):
    """The owner's choices through the monitor's real admission step."""

    def setUp(self):
        from streamclips.monitor import Monitor

        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"]["state_db"] = str(Path(self.tmp.name) / "state.db")
        self.cfg["capture"]["max_recordings"] = 2
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        self.mon = Monitor.__new__(Monitor)
        self.mon.cfg, self.mon.conn = self.cfg, self.conn
        now = time.time()
        for i, login in enumerate(("a", "b", "c")):
            self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,state,live,stream_id,meta_fresh_at,desired_capture) "
                              "VALUES(?,?,1,'eligible',1,?,?,0)", (login, i, f"s-{login}", now))
        self.mon.admit()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def state(self):
        return {r["login"]: (r["state"], r["desired_capture"]) for r in self.conn.execute("SELECT * FROM channels")}

    def test_swap_skip_never_and_expiry(self):
        self.assertEqual(self.state()["c"], ("waiting_capacity", 0))
        ok, _ = control.swap(self.conn, "c", "a", "owner")
        self.assertTrue(ok)
        self.mon.admit()
        st = self.state()
        self.assertEqual((st["a"], st["c"][1]), (("skipped_by_owner", 0), 1))
        self.conn.execute("UPDATE channels SET stream_id='s-a2' WHERE login='a'")  # a's next stream
        self.mon.admit()
        self.assertEqual(self.state()["a"][0], "waiting_capacity")
        self.assertIsNone(control.load(self.conn)["a"]["skip"])
        control.set_mode(self.conn, "b", "never", "owner")
        self.mon.admit()
        st = self.state()
        self.assertEqual(st["b"], ("off_by_owner", 0))
        self.assertEqual({k for k, v in st.items() if v[1]}, {"a", "c"})
        self.assertFalse(control.swap(self.conn, "b", "zzz", "owner")[0])
        self.assertFalse(control.set_mode(self.conn, "a", "sometimes", "owner")[0])


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class DoneAndFiltersTest(unittest.TestCase):
    def setUp(self):
        from streamclips import postdesk, web

        self.postdesk, self.web = postdesk, web
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        self.app = web.App(cfg)
        self.conn = self.app.conn()
        now = time.time()
        self.dirs = {}
        for i, (cid, login, status, score) in enumerate([("c1", "kai", "approved", 5.0), ("c2", "kai", "draft", 9.0),
                                                        ("c3", "speed", "draft", 7.0), ("c4", "kai", "draft", 6.0)]):
            d = root / "candidates" / cid
            d.mkdir(parents=True)
            for n in ("portrait.mp4", "portrait_clean.mp4", "snippet.mp4", "thumb.jpg"):
                (d / n).write_bytes(b"x" * 100)
            self.dirs[cid] = d
            self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                              "VALUES(?,?,'ready','short',?,4.0,?,?)", (cid, login, str(d), now - i, now))
            self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,caption,hashtags,"
                              "score,llm_score,plan_day,slot) VALUES(?,?,?,?,?,'owner','cap','[]',?,8,?,?)",
                              (cid, login, now, now, status, score, "2026-11-20" if status == "approved" else None,
                               "12:00" if status == "approved" else None))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_done_marks_posted_deletes_video_and_leaves_the_queue(self):
        ok, msg = self.postdesk.handle_action(self.app, "c1", {"action": ["done"]}, "owner")
        self.assertTrue(ok, msg)
        self.assertEqual(sorted(p.name for p in self.dirs["c1"].iterdir()), ["thumb.jpg"])
        p = self.conn.execute("SELECT status, posted FROM posts WHERE candidate_id='c1'").fetchone()
        self.assertEqual(p["status"], "posted")
        self.assertIn("done", json.loads(p["posted"]))
        _, body = self.postdesk.queue_page(self.app)
        self.assertNotIn("/p/c1", body)
        self.assertFalse(self.postdesk.handle_action(self.app, "c1", {"action": ["approve"]}, "owner")[0])
        self.assertFalse(self.postdesk.handle_action(self.app, "c2", {"action": ["done"]}, "owner")[0])  # not approved

    def test_reject_reasons_are_stored_and_shift_the_taste(self):
        ok, _ = self.postdesk.handle_action(self.app, "c2", {"action": ["reject"], "reason": ["boring", "bogus"],
                                                              "reject_note": ["too dark"]}, "owner")
        self.assertTrue(ok)
        fb = self.conn.execute("SELECT text, reasons FROM post_feedback WHERE kind='reject'").fetchone()
        self.assertEqual((fb["text"], json.loads(fb["reasons"])), ("too dark", ["boring"]))
        self.assertEqual(taste.decisions(self.conn)["kai"], {"approved": 1, "rejected": 1})

    def test_one_set_of_buttons_saves_the_feedback(self):
        act = self.postdesk.handle_action
        ok, msg = act(self.app, "c3", {"action": ["save"], "tag": ["funny"]}, "owner")  # a draft: tags wait for a decision
        self.assertTrue(ok, msg)
        self.assertIsNone(taste.latest_review(self.conn, "c3"))
        ok, msg = act(self.app, "c3", {"action": ["approve"], "tag": ["funny", "bogus"], "rate_note": ["the jump"]}, "owner")
        self.assertTrue(ok, msg)
        r = taste.latest_review(self.conn, "c3")
        self.assertEqual((r["verdict"], json.loads(r["reasons"]), r["note"], r["page"]), ("accept", ["funny"], "the jump", "posts"))
        self.assertTrue(act(self.app, "c4", {"action": ["reject"], "tag": ["drags"]}, "owner")[0])
        self.assertEqual(taste.latest_review(self.conn, "c4")["verdict"], "reject")
        self.assertTrue(act(self.app, "c2", {"action": ["approve"]}, "owner")[0])
        self.assertIsNone(taste.latest_review(self.conn, "c2"))  # no tags: the approval alone is the judgment
        self.assertTrue(act(self.app, "c1", {"action": ["save"], "tag": ["good_cut"]}, "owner")[0])  # approved earlier
        self.assertEqual(json.loads(taste.latest_review(self.conn, "c1")["reasons"]), ["good_cut"])
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,media_onset,created_at) "
                          "VALUES('c5','kai','ready','short',?,?,0)", (str(self.dirs["c4"].parent / "c5"), time.time()))
        self.assertTrue(act(self.app, "c5", {"action": ["reject"], "tag": ["boring"]}, "owner")[0])  # no draft yet
        self.assertEqual(self.conn.execute("SELECT status FROM posts WHERE candidate_id='c5'").fetchone()[0], "rejected")
        lab = taste.labeled(self.conn)
        self.assertEqual({k: v["good"] for k, v in lab.items()},
                         {"c1": True, "c2": True, "c3": True, "c4": False, "c5": False})
        _, body = self.postdesk.post_page(self.app, "c3")  # approved: Save, Reject, Back to drafts; no rating buttons
        self.assertIn("value=funny checked", body)
        self.assertIn("Saved when you press Save", body)
        self.assertNotIn("value=approve>", body)
        self.assertNotIn("rate_good", body)
        for k in ("save", "reject", "unplan"):
            self.assertIn(f"value={k}>", body)
        _, body = self.postdesk.post_page(self.app, "c5")  # rejected: Approve and Save only
        self.assertIn("value=approve>", body)
        self.assertNotIn("value=reject>", body)

    def test_neighbors_follow_the_filtered_sorted_list(self):
        q = {"status": ["review"], "channel": ["kai"], "sort": ["score"]}
        self.assertEqual(self.postdesk.list_ids(self.conn, q), ["c2", "c4"])
        self.assertEqual(self.postdesk.neighbors(self.conn, q, "c2"), (None, "c4", 1, 2))
        self.assertEqual(self.postdesk.next_after(self.conn, q, "c4"), "c2")
        self.assertEqual(self.postdesk.neighbors(self.conn, {}, "c1"), (None, "c2", None, 3))  # approved: not in review

    def test_filters_are_remembered_in_a_cookie(self):
        h = self.web.Handler.__new__(self.web.Handler)
        h.headers = {}
        lq, cookies = h._filters("pf", {"channel": ["kai"], "sort": ["new"]}, self.postdesk.FILTER_KEYS)
        self.assertEqual(lq, {"channel": ["kai"], "sort": ["new"]})
        h.headers = {"Cookie": cookies[0].split(";")[0]}
        self.assertEqual(h._filters("pf", {}, self.postdesk.FILTER_KEYS), ({"channel": ["kai"], "sort": ["new"]}, []))
        lq, cookies = h._filters("pf", {"reset": ["1"]}, self.postdesk.FILTER_KEYS)
        self.assertEqual(lq, {})
        self.assertIn("Max-Age=0", cookies[0])


if __name__ == "__main__":
    unittest.main()
