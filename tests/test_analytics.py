"""How posted clips did (analytics.py): reading numbers as people write them, saving snapshots,
scoring against other posted clips, the 48 hour rule, what still needs numbers, mixing results
into the taste table, the caption model's examples, and screenshots read by the model."""

import base64
import json
import tempfile
import time
import unittest
from pathlib import Path

from streamclips import analytics, config, db

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

H = 3600.0
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 200


class ParseTest(unittest.TestCase):
    def test_counts(self):
        p = analytics.parse_count
        cases = {"12.3K": 12300, "12.3k views": 12300, "1,234": 1234, "1.2M": 1200000, "1,2K": 1200, "987": 987,
                 "1 234": 1234, "1.234": 1234, "3B": 3000000000, "0": 0, 42: 42, 7.6: 8}
        for raw, want in cases.items():
            self.assertEqual(p(raw), want, raw)
        for raw in ("", "-", "--", None, "n/a", "views", True, -5):
            self.assertIsNone(p(raw), raw)

    def test_watch_time_and_percent(self):
        s, pc = analytics.parse_seconds, analytics.parse_pct
        self.assertEqual(s("0:07"), 7)
        self.assertEqual(s("1:02:03"), 3723)
        self.assertEqual(s("7.3s"), 7.3)
        self.assertEqual(s("1m 5s"), 65)
        self.assertEqual(s("7,5"), 7.5)
        self.assertIsNone(s(""))
        self.assertEqual(pc("23.4%"), 23.4)
        self.assertEqual(pc("23,4 %"), 23.4)
        self.assertIsNone(pc("140%"))
        self.assertIsNone(pc("-"))

    def test_human(self):
        self.assertEqual([analytics.human(x) for x in (950, 12300, 1200000, 250000)], ["950", "12.3K", "1.2M", "250K"])

    def test_scores_rank_within_each_platform(self):
        def snap(cid, pf, views, likes):
            return {"candidate_id": cid, "platform": pf, "views": views, "likes": likes, "comments": 0, "shares": 0,
                    "reposts": 0, "saves": 0, "engagement": likes / views}
        snaps = {("a", "tiktok"): snap("a", "tiktok", 10000, 1000), ("b", "tiktok"): snap("b", "tiktok", 1000, 10),
                 ("a", "instagram"): snap("a", "instagram", 500, 5), ("b", "instagram"): snap("b", "instagram", 5000, 500)}
        sc = analytics.scores(snaps, 0.7)
        self.assertEqual(sc["a"]["platforms"]["tiktok"], 0.75)  # more views and more engagement of two
        self.assertEqual(sc["a"]["platforms"]["instagram"], 0.25)
        self.assertEqual((sc["a"]["score"], sc["a"]["best"], sc["a"]["views"]), (0.5, "tiktok", 10500))
        self.assertEqual(sc["b"]["best"], "instagram")
        alone = analytics.scores({("a", "tiktok"): snaps[("a", "tiktok")]}, 0.7)
        self.assertEqual(alone["a"]["score"], 0.5)  # nothing to compare with: typical


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        self.cfg = cfg
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        self.now = time.time()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def clip(self, cid, login="kai", status="posted", done_h=100.0, source=None, peak=4.0):
        d = self.root / "candidates" / "d" / cid
        d.mkdir(parents=True, exist_ok=True)
        (d / "thumb.jpg").write_bytes(JPEG)
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,created_at,refined_start,refined_end,source) "
                          "VALUES(?,?,'ready','short',?,?,?,0,30,?)", (cid, login, str(d), peak, self.now - done_h * H, source))
        posted = json.dumps({"done": {"at": self.now - done_h * H, "by": "owner"}}) if status == "posted" else "{}"
        self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_by,status_at,caption,posted,score,llm_score) "
                          "VALUES(?,?,?,?,?,?,?,5,7)", (cid, login, status, "owner", self.now - done_h * H, f"caption {cid}", posted))

    def save(self, cid, by="owner", now=None, **entry):
        return analytics.save(self.conn, self.cfg, cid, [entry], by, now=now or self.now)

    def test_save_marks_the_platform_posted_and_keeps_history(self):
        self.clip("c1", status="approved")
        ok, msg, ids = self.save("c1", platform="tiktok", views="12.3K", likes="1,204", comments="88", posted_day=None)
        self.assertTrue(ok, msg)
        p = self.conn.execute("SELECT status, posted FROM posts WHERE candidate_id='c1'").fetchone()
        self.assertEqual(p["status"], "posted")
        self.assertIn("tiktok", json.loads(p["posted"]))
        self.save("c1", platform="tiktok", views="20K", now=self.now + 10)
        rows = self.conn.execute("SELECT views FROM post_stats WHERE candidate_id='c1' ORDER BY t").fetchall()
        self.assertEqual([r["views"] for r in rows], [12300, 20000])
        self.assertEqual(analytics.latest(self.conn, self.cfg, False)[("c1", "tiktok")]["views"], 20000)
        ok, _ = analytics.delete(self.conn, self.cfg, "c1", ids[0])
        self.assertTrue(ok)
        self.assertFalse(analytics.delete(self.conn, self.cfg, "other", ids[0] + 1)[0])

    def test_save_refuses_bad_input(self):
        self.clip("c1")
        self.clip("r1", status="rejected")
        self.assertFalse(self.save("c1", platform="myspace", views="10")[0])
        self.assertFalse(self.save("c1", platform="tiktok", likes="10")[0])  # views are needed
        self.assertFalse(self.save("c1", platform="tiktok", views="10", posted_day="soon")[0])
        self.assertFalse(self.save("r1", platform="tiktok", views="10")[0])
        self.assertFalse(self.save("nope", platform="tiktok", views="10")[0])

    def test_posted_date_and_the_48_hour_rule(self):
        self.clip("c1", done_h=30)
        self.save("c1", platform="instagram", views="500")
        self.assertEqual(analytics.latest(self.conn, self.cfg, True), {})  # 30 h after posting: early
        self.assertEqual(len(analytics.latest(self.conn, self.cfg, False)), 1)
        day = time.strftime("%Y-%m-%d", time.localtime(self.now - 5 * 86400))
        self.save("c1", platform="facebook", views="900", posted_day=day)
        snap = analytics.latest(self.conn, self.cfg, True)[("c1", "facebook")]
        self.assertTrue(snap["counted"])
        self.assertGreater(snap["age_h"], 48)

    def test_due_lists_posted_clips_without_counted_numbers(self):
        self.clip("old", done_h=100)
        self.clip("fresh", done_h=10)
        self.clip("done", done_h=100)
        self.save("done", platform="tiktok", views="10")
        self.assertEqual([d["id"] for d in analytics.due(self.conn, self.cfg, self.now)], ["old"])

    def fill(self, n, login_of=lambda i: "kai" if i % 2 else "speed", views_of=lambda i: 1000 * (i + 1), start=0):
        for i in range(start, start + n):
            self.clip(f"c{i}", login=login_of(i))
            self.save(f"c{i}", platform="tiktok", views=views_of(i), likes=views_of(i) // 10)

    def test_taste_mixes_results_in_only_after_the_minimum(self):
        from streamclips import taste

        self.fill(9)
        tab = taste.table(self.conn, self.cfg)
        self.assertTrue(all(t["audience_share"] == 0 for t in tab.values()))
        self.assertEqual(tab["kai"]["weight"], tab["kai"]["owner_weight"])
        self.clip("c9", login="kai")
        self.save("c9", platform="tiktok", views=50000, likes=9000)  # the 10th clip, kai's best
        aud = analytics.audience(self.conn, self.cfg)
        self.assertTrue(aud["active"])
        self.assertEqual(aud["n"], 10)
        tab = taste.table(self.conn, self.cfg)
        self.assertGreater(tab["kai"]["audience_share"], 0)
        self.assertGreater(tab["kai"]["weight"], tab["speed"]["weight"])  # kai's clips did better
        self.assertGreater(tab["kai"]["factor"], tab["speed"]["factor"])

    def test_twitch_top_clips_do_not_move_a_streamer(self):
        self.fill(10, login_of=lambda i: "kai")
        for i in range(10):
            self.conn.execute("UPDATE candidates SET source='twitch_top' WHERE id=?", (f"c{i}",))
        aud = analytics.audience(self.conn, self.cfg)
        self.assertTrue(aud["active"])
        self.assertEqual(aud["by_login"], {})

    def test_caption_examples_appear_with_enough_results(self):
        from streamclips import posts

        self.fill(4)
        self.assertEqual(analytics.examples(self.conn, self.cfg, 3), {"best": [], "worst": []})
        self.fill(8, views_of=lambda i: 100 * (i + 1) ** 2, start=4)
        ex = analytics.examples(self.conn, self.cfg, 3)
        self.assertEqual((len(ex["best"]), len(ex["worst"])), (3, 3))
        self.assertIn("TikTok 14.4K views", ex["best"][0])
        clip = {"display": "Kai", "login": "kai", "duration": 30, "peak_ratio": 4.0, "peak_unique": 9,
                "caption_text": "", "transcript": "", "chat": []}
        plain = posts.build_user_prompt(clip, self.cfg["posts"], [], [], "", {})
        mixed = posts.build_user_prompt(clip, self.cfg["posts"], [], [], "", {"audience_best": ex["best"],
                                                                              "audience_worst": ex["worst"]})
        self.assertNotIn("did best with viewers", plain)
        self.assertIn("did best with viewers", mixed)
        self.assertTrue(mixed.startswith(plain))

    def test_results_page_groups_and_tiles(self):
        self.fill(8)
        self.save("c7", platform="instagram", views=100, likes=1)
        out = analytics.results(self.conn, self.cfg, 30, None, self.now)
        tiles = {t["key"]: t for t in out["tiles"]}
        self.assertEqual((tiles["tiktok"]["clips"], tiles["instagram"]["clips"]), (8, 1))
        self.assertEqual((tiles["tiktok"]["best"], tiles["tiktok"]["compared"]), (1, 1))
        self.assertEqual(out["counted"], 8)
        streamers = {g["name"]: g for g in out["groups"]["streamer"]}
        self.assertEqual((streamers["kai"]["clips"], streamers["speed"]["clips"]), (4, 4))
        self.assertTrue(streamers["kai"]["enough"])
        self.assertEqual(out["groups"]["length"][0]["name"], "20 to 35 s")
        self.assertEqual(out["top"][0]["id"], "c7")
        self.assertFalse(out["steering"]["active"])
        only_ig = analytics.results(self.conn, self.cfg, 30, "instagram", self.now)
        self.assertEqual(only_ig["clips"], 1)

    def test_watch_time_counts_where_the_platform_gives_it(self):
        for cid, watch in (("a", "20s"), ("b", "5s"), ("c", None)):
            self.clip(cid)
            self.save(cid, platform="instagram", views=1000, likes=50, avg_watch=None, avg_watch_s=watch)
        sc = analytics.counted_scores(self.conn, self.cfg, self.now)
        self.assertGreater(sc["a"]["score"], sc["b"]["score"])
        self.assertEqual(sc["a"]["hold"], {"instagram": 0.667})
        self.assertEqual(sc["c"]["hold"], {})
        self.cfg["taste"]["audience_hold_weight"] = 0.0
        sc = analytics.counted_scores(self.conn, self.cfg, self.now)
        self.assertEqual(sc["a"]["score"], sc["b"]["score"])
        out = analytics.results(self.conn, self.cfg, 30, None, self.now)
        self.assertEqual({r["id"]: r["platforms"][0]["hold"] for r in out["recent"]}, {"a": 67, "b": 17, "c": None})

    def test_traits_that_do_well_rank_up_a_little(self):
        from streamclips import posts

        self.fill(19, views_of=lambda i: 10000 if i % 2 else 1000)
        self.assertFalse(analytics.traits(self.conn, self.cfg, self.now)["active"])  # 19 clips: off
        self.fill(1, views_of=lambda i: 10000, start=19)
        for i in range(20):  # the clips that did well were short
            self.conn.execute("UPDATE candidates SET refined_end=? WHERE id=?", (15 if i % 2 else 60, f"c{i}"))
        for i in range(4):  # a chat group of 4 is too small to count
            self.conn.execute("UPDATE candidates SET peak_ratio=10 WHERE id=?", (f"c{i}",))
        tab = analytics.traits(self.conn, self.cfg, self.now)
        self.assertTrue(tab["active"])
        self.assertEqual(tab["lift"]["length"]["Under 20 s"]["mult"], 1.15)  # capped at +15%
        self.assertEqual(tab["lift"]["length"]["50 s or more"]["mult"], 0.85)
        self.assertNotIn("Chat 6x or more", tab["lift"]["spike"])
        short = self.conn.execute("SELECT * FROM candidates WHERE id='c5'").fetchone()
        mult, notes = analytics.trait_effect(self.conn, self.cfg, tab, short)
        self.assertEqual(mult, 1.15)
        self.assertTrue(any(n.startswith("Under 20 s: 1.8x typical views (10 clips)") for n in notes))
        self.assertGreater(posts.score(7, 4.0, None, 0.0, mult), posts.score(7, 4.0))
        self.assertEqual(posts.score(0, 1.0, "reject", 0.0, 1.15), posts.score(0, 1.0, "reject"))  # below zero: as is

    def test_best_platform_per_streamer(self):
        self.fill(4, login_of=lambda i: "kai")
        self.assertEqual(analytics.best_on(self.conn, self.cfg), {})  # one platform: nothing to compare
        self.save("c0", platform="instagram", views=90000)
        self.assertEqual(analytics.best_on(self.conn, self.cfg), {})  # one Instagram clip is too few
        self.save("c1", platform="instagram", views=70000)
        self.assertEqual(analytics.best_on(self.conn, self.cfg), {"kai": "Instagram"})

    def test_screenshot_upload_checks(self):
        self.clip("c1")
        ok, msg, rid = analytics.queue_read(self.conn, self.cfg, "c1", "data:image/jpeg;base64," + base64.b64encode(JPEG).decode(), "tiktok")
        self.assertTrue(ok, msg)
        r = self.conn.execute("SELECT * FROM stat_reads WHERE id=?", (rid,)).fetchone()
        self.assertEqual((r["status"], r["platform_hint"]), ("queued", "tiktok"))
        self.assertTrue(Path(r["path"]).is_file())
        self.assertIn("stats", Path(r["path"]).parts)
        bad = [("c1", "data:image/png;base64," + base64.b64encode(JPEG).decode()),
               ("c1", "data:image/jpeg;base64," + base64.b64encode(b"GIF89a....").decode()),
               ("c1", "data:image/jpeg;base64,@@@"),
               ("nope", "data:image/jpeg;base64," + base64.b64encode(JPEG).decode())]
        for cid, img in bad:
            self.assertFalse(analytics.queue_read(self.conn, self.cfg, cid, img, None)[0], img[:30])
        self.cfg["analytics"]["max_upload_mb"] = 0.0001
        self.assertFalse(analytics.queue_read(self.conn, self.cfg, "c1", "data:image/jpeg;base64," + base64.b64encode(JPEG).decode(), None)[0])

    def test_read_step_with_a_fake_model(self):
        from streamclips.llm import LLMUnavailable

        class Model:
            def __init__(self, out=None, exc=None):
                self.out, self.exc, self.calls = out, exc, []

            def chat_json(self, system, user, schema, images, temperature=None, max_tokens=None):
                self.calls.append((user, images))
                if self.exc:
                    raise self.exc
                return self.out

        self.clip("c1")
        img = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
        _, _, rid = analytics.queue_read(self.conn, self.cfg, "c1", img, "instagram")
        m = Model({"platform": "instagram", "views": "12.3K", "likes": "1,204", "comments": "", "shares": "56",
                   "reposts": "", "saves": "7", "avg_watch": "0:07", "full_watch": "23.4%"})
        state: dict = {}
        self.assertTrue(analytics.read_step(self.conn, self.cfg, m, state))
        self.assertIn("from Instagram", m.calls[0][0])
        self.assertTrue(m.calls[0][1][0].startswith("data:image/jpeg;base64,"))
        r = self.conn.execute("SELECT status, result FROM stat_reads WHERE id=?", (rid,)).fetchone()
        res = json.loads(r["result"])
        self.assertEqual(r["status"], "done")
        self.assertEqual((res["views"], res["likes"], res["comments"], res["shares"], res["avg_watch_s"], res["full_watch_pct"]),
                         (12300, 1204, None, 56, 7.0, 23.4))
        self.assertFalse(analytics.read_step(self.conn, self.cfg, m, state))  # nothing left
        view = analytics.clip_view(self.conn, self.cfg, "c1")
        self.assertEqual([x["id"] for x in view["reads"]], [rid])
        ok, _, _ = self.save("c1", platform="instagram", views=res["views"], read_id=rid)
        self.assertTrue(ok)
        self.assertEqual(analytics.clip_view(self.conn, self.cfg, "c1")["reads"], [])  # used: no longer offered
        src = self.conn.execute("SELECT source FROM post_stats WHERE read_id=?", (rid,)).fetchone()[0]
        self.assertEqual(src, "screenshot")

        _, _, r2 = analytics.queue_read(self.conn, self.cfg, "c1", img, None)
        _, _, r3 = analytics.queue_read(self.conn, self.cfg, "c1", img, None)
        down = Model(exc=LLMUnavailable("only 2.0 GB GPU memory free"))
        self.assertTrue(analytics.read_step(self.conn, self.cfg, down, state))  # did not start: queued again
        self.assertEqual(self.conn.execute("SELECT status FROM stat_reads WHERE id=?", (r2,)).fetchone()[0], "queued")
        self.assertTrue(analytics.read_step(self.conn, self.cfg, down, state))  # failed twice: given up
        self.assertFalse(analytics.read_step(self.conn, self.cfg, down, state))  # waiting: the rest fail at once
        rows = {r["id"]: r for r in self.conn.execute("SELECT * FROM stat_reads WHERE id IN (?,?)", (r2, r3))}
        self.assertEqual({r["status"] for r in rows.values()}, {"failed"})
        self.assertIn("Type the numbers", rows[r2]["error"])
        self.assertEqual(len(down.calls), 2)

    def test_a_model_crash_on_start_is_tried_again(self):
        from streamclips.llm import LLMUnavailable

        class Flaky:
            calls = 0

            def chat_json(self, *a, **kw):
                Flaky.calls += 1
                if Flaky.calls == 1:
                    raise LLMUnavailable("llama-server exited with code -6 while loading")
                return {"platform": "tiktok", "views": "1.5K", "likes": "", "comments": "", "shares": "", "reposts": "",
                        "saves": "", "avg_watch": "", "full_watch": ""}

        self.clip("c1")
        img = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
        _, _, rid = analytics.queue_read(self.conn, self.cfg, "c1", img, None)
        state: dict = {}
        while analytics.read_step(self.conn, self.cfg, Flaky(), state):
            pass
        r = self.conn.execute("SELECT status, result FROM stat_reads WHERE id=?", (rid,)).fetchone()
        self.assertEqual((r["status"], json.loads(r["result"])["views"]), ("done", 1500))

    def test_a_model_without_vision_fails_the_read_at_once(self):
        class Blind:
            vision = False

            def chat_json(self, *a, **kw):
                raise AssertionError("asked the model")

        self.clip("c1")
        img = "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()
        _, _, rid = analytics.queue_read(self.conn, self.cfg, "c1", img, None)
        self.assertFalse(analytics.read_step(self.conn, self.cfg, Blind(), {}))
        r = self.conn.execute("SELECT status, error FROM stat_reads WHERE id=?", (rid,)).fetchone()
        self.assertEqual(r["status"], "failed")
        self.assertIn("cannot see images", r["error"])

    def test_classic_stats_form_saves_a_snapshot(self):
        from streamclips import postdesk

        self.clip("c1")

        class App:
            cfg = self.cfg
            conn = staticmethod(lambda: self.conn)

        ok, msg = postdesk.handle_action(App, "c1", {"action": ["stats"], "platform": ["tiktok"], "views": ["900"]}, "owner")
        self.assertTrue(ok, msg)
        self.assertEqual(self.conn.execute("SELECT views FROM post_stats").fetchone()[0], 900)


if __name__ == "__main__":
    unittest.main()
