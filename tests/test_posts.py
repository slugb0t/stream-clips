"""Post desk: caption clean-up, hashtags, scoring, picks, planning and review-site actions."""

import json
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from streamclips import config, db, posts

try:
    from zoneinfo import ZoneInfo

    ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

PCFG = config.DEFAULTS["posts"]
RCFG = {"censor": True}


class CaptionCleanupTest(unittest.TestCase):
    def test_strips_tags_links_mentions_and_long_dashes(self):
        out = posts.sanitize_caption('"He really said that \u2014 no way #gta6 @speed https://x.y/z"', RCFG, 90)
        self.assertEqual(out, "He really said that, no way")

    def test_masks_profanity_and_keeps_emoji(self):
        self.assertEqual(posts.sanitize_caption("this shit is wild \U0001F480", RCFG, 90), "this s*** is wild \U0001F480")

    def test_cuts_at_a_word_boundary(self):
        out = posts.sanitize_caption("one two three four five six seven", RCFG, 16)
        self.assertEqual(out, "one two three")
        self.assertLessEqual(len(out), 16)


class HashtagTest(unittest.TestCase):
    def test_fixed_channel_and_extra_tags_capped(self):
        pc = dict(PCFG, fixed_tags=["#Minecraft"])
        tags = posts.tags_for("examplestreamer_", ["#twitchclips", "#gaming", "#fails"], pc)
        self.assertEqual(tags, ["#Minecraft", "#examplestreamer", "#twitchclips", "#gaming"])

    def test_duplicates_dropped_and_override(self):
        pc = dict(PCFG, fixed_tags=["#Minecraft"], channel_tags={"examplestreamer": "#ExampleStreamer"})
        self.assertEqual(posts.tags_for("examplestreamer", ["#minecraft", "#examplestreamer"], pc),
                         ["#Minecraft", "#ExampleStreamer"])

    def test_no_fixed_tags_by_default(self):
        self.assertEqual(posts.tags_for("examplestreamer", ["#clips"], PCFG), ["#examplestreamer", "#clips"])
        self.assertEqual(posts.default_game(PCFG)["tags"], ["#JustChatting"])
        self.assertEqual(posts.default_game(PCFG, "Minecraft")["activity"], "playing Minecraft")

    def test_compose(self):
        text = posts.compose("he was not ready", ["#GTA6", "#ishowspeed"], "ishowspeed", PCFG)
        self.assertEqual(text, "he was not ready\n\n\U0001F3AE twitch.tv/ishowspeed\n#GTA6 #ishowspeed")


class ScoreAndPickTest(unittest.TestCase):
    def test_score_orders_by_rating_then_chat(self):
        self.assertGreater(posts.score(8, 3), posts.score(5, 3))
        self.assertGreater(posts.score(5, 16), posts.score(5, 2))
        self.assertGreater(posts.score(5, 3, "accept"), posts.score(5, 3))
        self.assertLess(posts.score(5, 3, "reject"), posts.score(5, 3))

    def test_auto_pick_prefers_different_streamers(self):
        rows = [{"candidate_id": "a1", "login": "a", "score": 9}, {"candidate_id": "a2", "login": "a", "score": 8},
                {"candidate_id": "b1", "login": "b", "score": 5}]
        self.assertEqual([r["candidate_id"] for r in posts.pick_auto(rows, 2)], ["a1", "b1"])
        self.assertEqual([r["candidate_id"] for r in posts.pick_auto(rows, 2, {"b"})], ["a1", "a2"])

    def test_next_slot_skips_past_and_full_slots(self):
        now = datetime(2026, 11, 20, 16, 30)
        planned = [{"plan_day": "2026-11-20", "slot": "19:00"}]
        self.assertEqual(posts.next_slot(planned, ["12:00", "16:00", "19:00", "21:30"], now), ("2026-11-20", "21:30"))
        planned.append({"plan_day": "2026-11-20", "slot": "21:30"})
        self.assertEqual(posts.next_slot(planned, ["12:00", "16:00", "19:00", "21:30"], now), ("2026-11-21", "12:00"))


class PromptTest(unittest.TestCase):
    CLIP = {"login": "kaicenat", "display": "KaiCenat", "duration": 41, "peak_ratio": 6.2, "peak_unique": 120,
            "flags": ["raid"], "caption_text": "NO WAY", "transcript": "no way he did that", "chat": ["KEKW", "W"]}

    def test_prompt_carries_material_notes_and_edits(self):
        text = posts.build_user_prompt(self.CLIP, PCFG, ["never say bro"], [("a b", "c")], "funnier")
        for part in ("KaiCenat", "6.2x", "raid", "<streamer>NO WAY</streamer>", "KEKW", "never say bro", "'a b' -> 'c'",
                     "funnier"):
            self.assertIn(part, text)

    def test_schema_limits_hashtags_to_the_pool(self):
        s = posts.schema(PCFG)
        self.assertEqual(s["properties"]["hashtags"]["items"]["enum"], PCFG["hashtag_pool"])
        self.assertEqual(s["properties"]["captions"]["minItems"], PCFG["options"])


class ShortlistTest(unittest.TestCase):
    """Only the best clips of each day wait for review; the rest are held back."""

    T0 = 1795000000.0  # 2026-11-18 morning, UTC

    def row(self, cid, login, score, at, stream="s1", onset=None):
        return {"id": cid, "login": login, "score": score, "stream_id": stream, "created_at": self.T0 + at,
                "media_onset": self.T0 + at if onset is None else onset}

    def test_best_per_day_with_streamer_cap_and_one_per_moment(self):
        utc = timezone.utc
        rows = [self.row("a1", "a", 9, 0), self.row("a2", "a", 8, 60),  # same moment as a1: held back
                self.row("a3", "a", 7, 3600), self.row("a4", "a", 6.5, 7200),  # a4: over the cap of 2
                self.row("b1", "b", 6, 600, "s2"), self.row("b2", "b", 5, 4000, "s2"),  # b2: over the 3 a day
                self.row("c1", "c", 4, 86400, "s3"),  # the next day has room
                self.row("n1", "c", None, 100, "s3")]  # not drafted yet: waits
        self.assertEqual(posts.shortlist_pick(rows, 3, 2, 300, utc), ["a1", "a3", "b1", "c1"])
        self.assertEqual(posts.shortlist_pick(rows, 3, 2, 0, utc), ["a1", "a2", "b1", "c1"])  # no moment rule

    @unittest.skipUnless(HAVE_TZ, "no time zone database")
    def test_review_tab_shows_the_shortlist_and_held_back_the_rest(self):
        from streamclips import postdesk

        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load("/nonexistent.toml")
            cfg["posts"].update(shortlist_per_day=2, shortlist_per_streamer=2)
            conn = db.connect(str(Path(tmp) / "state.db"))
            db.init(conn)
            now = time.time()
            for i, (status, score) in enumerate([("rejected", 9), ("draft", 8), ("draft", 7), ("draft", 6)]):
                conn.execute("INSERT INTO candidates(id,login,stream_id,status,preset,media_onset,created_at) "
                             "VALUES(?,?,?,?,?,?,?)", (f"c{i}", "kai", "s1", "ready", "short", now + 600 * i, now + i))
                conn.execute("INSERT INTO posts(candidate_id,login,status,score) VALUES(?,?,?,?)", (f"c{i}", "kai", status, score))
            self.assertEqual(postdesk.list_ids(conn, {}), ["c1", "c2", "c3"])  # before the first refresh: everything
            posts.refresh_shortlist(conn, cfg)
            # the rejected clip keeps its place, so only one draft waits; the others are held back
            self.assertEqual(postdesk.list_ids(conn, {}), ["c1"])
            self.assertEqual(postdesk.list_ids(conn, {"status": ["held"]}), ["c2", "c3"])
            counts = postdesk.tab_counts(conn, {})
            self.assertEqual((counts["review"], counts["held"], counts["rejected"]), (1, 2, 1))
            self.assertTrue(postdesk.held_back(conn, "c2"))
            self.assertFalse(postdesk.held_back(conn, "c1"))
            cfg["posts"]["shortlist_per_day"] = 0  # off: every draft waits again
            posts.refresh_shortlist(conn, cfg)
            self.assertEqual(postdesk.list_ids(conn, {}), ["c1", "c2", "c3"])
            self.assertEqual(postdesk.tab_counts(conn, {})["held"], 0)
            self.assertIsNone(postdesk.shortlist_info(conn))
            conn.close()

    @unittest.skipUnless(HAVE_TZ, "no time zone database")
    def test_a_draft_whose_video_is_gone_never_moves_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load("/nonexistent.toml")
            cfg["posts"].update(shortlist_per_day=2, shortlist_per_streamer=2)
            conn = db.connect(str(Path(tmp) / "state.db"))
            db.init(conn)
            now = time.time()
            for i, score in enumerate([9, 8, 7]):
                conn.execute("INSERT INTO candidates(id,login,stream_id,status,preset,media_onset,created_at) "
                             "VALUES(?,?,?,?,?,?,?)", (f"c{i}", "kai", "s1", "ready", "short", now + 600 * i, now + i))
                conn.execute("INSERT INTO posts(candidate_id,login,status,score) VALUES(?,?,?,?)", (f"c{i}", "kai", "draft", score))
            self.assertEqual(posts.shortlist(conn, cfg), ["c0", "c1"])
            conn.execute("UPDATE candidates SET purged_at=? WHERE id IN ('c0','c2')", (now,))  # cleaned up
            self.assertEqual(posts.shortlist(conn, cfg), ["c1"])
            conn.close()


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class DeskActionTest(unittest.TestCase):
    """Approve, edit, regenerate and mark posted through the same code the review site uses."""

    def setUp(self):
        from streamclips import postdesk, web

        self.postdesk = postdesk
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(root / "state.db"), media_root=str(root), reports_root=str(root))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        self.app = web.App(cfg)
        self.conn = self.app.conn()
        db.init(self.conn)
        now = time.time()
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at) "
                          "VALUES('c1','ishowspeed','ready','short',?,4.0,?,?)", (str(root / "c1"), now, now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,options,caption,hashtags,score) "
                          "VALUES('c1','ishowspeed',?,?,'draft',?,?,?,6.0)",
                          (now, now, json.dumps(["he was not ready", "train 1, speed 0"]), "he was not ready",
                           json.dumps(["#GTA6", "#ishowspeed"])))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def row(self):
        return self.conn.execute("SELECT * FROM posts WHERE candidate_id='c1'").fetchone()

    def test_approve_with_edit_plans_and_records_the_edit(self):
        ok, _ = self.postdesk.handle_action(self.app, "c1", {"action": ["approve"], "draft": ["train 1, speed 0"],
                                                              "caption": ["train 1, Speed 0 \u2014 rematch?"],
                                                              "hashtags": ["#GTA6 ishowspeed #fails #a #b"]}, "owner")
        self.assertTrue(ok)
        r = self.row()
        self.assertEqual(r["status"], "approved")
        self.assertEqual(r["caption"], "train 1, Speed 0, rematch?")
        self.assertEqual(json.loads(r["hashtags"]), ["#GTA6", "#ishowspeed", "#fails", "#a"])
        self.assertTrue(r["plan_day"] and r["slot"])
        edit = self.conn.execute("SELECT * FROM post_feedback WHERE kind='edit'").fetchone()
        self.assertEqual((edit["before"], edit["after"]), ("train 1, speed 0", "train 1, Speed 0, rematch?"))

    def test_regen_with_style_note_feeds_future_prompts(self):
        self.postdesk.handle_action(self.app, "c1", {"action": "regen", "note": "less cringe", "style": "1"}, "hermes")
        self.assertEqual(self.row()["status"], "regen")
        notes, _ = posts.feedback_context(self.conn, PCFG)
        self.assertEqual(notes, ["less cringe"])
        kinds = {r["kind"] for r in self.conn.execute("SELECT kind FROM post_feedback")}
        self.assertEqual(kinds, {"style", "clip_note"})

    def test_mark_posted_and_stats(self):
        self.postdesk.handle_action(self.app, "c1", {"action": "approve"}, "owner")
        self.postdesk.handle_action(self.app, "c1", {"action": "posted", "platform": "tiktok", "url": "https://t/1"}, "owner")
        self.postdesk.handle_action(self.app, "c1", {"action": "stats", "platform": "tiktok", "views": "1200", "likes": "80"},
                                    "owner")
        r = self.row()
        self.assertEqual(r["status"], "posted")
        self.assertEqual(json.loads(r["posted"])["tiktok"]["url"], "https://t/1")
        snap = self.app.conn().execute("SELECT platform, views, likes FROM post_stats WHERE candidate_id='c1'").fetchone()
        self.assertEqual(tuple(snap), ("tiktok", 1200, 80))  # saved as a snapshot (analytics.py)
        self.assertEqual(json.loads(r["posted"])["tiktok"]["url"], "https://t/1")  # the link stays
        ok, _ = self.postdesk.handle_action(self.app, "c1", {"action": "posted", "platform": "myspace"}, "owner")
        self.assertFalse(ok)


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class DraftFailureTest(unittest.TestCase):
    """A failed request marks that clip and moves on; it must not retry the same clip forever."""

    def test_failed_request_keeps_an_error_row_and_is_not_retried(self):
        from streamclips.llm import LLMRequestFailed

        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load("/nonexistent.toml")
            cfg["paths"].update(state_db=str(Path(tmp) / "state.db"), log_dir=str(Path(tmp) / "nolog"))
            svc = posts.PostService(cfg)
            now = time.time()
            svc.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at,ready_at) "
                             "VALUES('c1','kaicenat','ready','short',?,4.0,?,?,?)", (tmp, now, now, now))

            def boom(*_a, **_k):
                raise LLMRequestFailed("request failed: read timed out")

            svc.llm.chat_json = boom
            clip = dict(PromptTest.CLIP, thumb=str(Path(tmp) / "missing.jpg"))
            svc.draft(svc.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone(), clip, None)
            row = svc.conn.execute("SELECT * FROM posts WHERE candidate_id='c1'").fetchone()
            self.assertEqual(row["status"], "draft")
            self.assertIn("timed out", row["error"])
            self.assertEqual(svc._next_job(), (None, None, None))
            svc.conn.close()

    def test_server_crash_retries_the_clip_once_then_marks_it(self):
        from streamclips.llm import LLMServerCrashed

        with tempfile.TemporaryDirectory() as tmp:
            cfg = config.load("/nonexistent.toml")
            cfg["paths"].update(state_db=str(Path(tmp) / "state.db"), log_dir=str(Path(tmp) / "nolog"))
            svc = posts.PostService(cfg)
            now = time.time()
            svc.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at,ready_at) "
                             "VALUES('c1','kaicenat','ready','short',?,4.0,?,?,?)", (tmp, now, now, now))

            def crash(*_a, **_k):
                raise LLMServerCrashed("llama-server crashed (signal 11) during the request")

            svc.llm.chat_json = crash
            clip = dict(PromptTest.CLIP, thumb=str(Path(tmp) / "missing.jpg"))
            cand = svc.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone()
            svc.draft(cand, clip, None)
            # first crash: the clip is back in line, and Today shows no warning
            self.assertIsNone(svc.conn.execute("SELECT 1 FROM posts WHERE candidate_id='c1'").fetchone())
            self.assertIsNone(db.meta_get(svc.conn, "posts_llm_error"))
            # second crash on the same clip: marked failed like any failed request
            svc.draft(cand, clip, None)
            row = svc.conn.execute("SELECT * FROM posts WHERE candidate_id='c1'").fetchone()
            self.assertEqual(row["status"], "draft")
            self.assertIn("crashed", row["error"])
            self.assertEqual(svc._next_job(), (None, None, None))
            svc.conn.close()


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class SharedServerDraftTest(unittest.TestCase):
    """With a shared model server: the thumbnail follows llm.vision, and new drafts wait while the
    server's other slot is busy unless a posting time is near."""

    ANSWER = {"captions": ["no way"], "hashtags": [], "rating": 6, "reason": "fun"}

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = Path(td.name)

    def service(self, **llm):
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(self.tmp / "state.db"), log_dir=str(self.tmp / "nolog"))
        cfg["llm"].update({"url": "http://127.0.0.1:9", "mmproj": "", **llm})
        svc = posts.PostService(cfg)
        self.addCleanup(svc.conn.close)
        now = time.time()
        svc.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,peak_ratio,media_onset,created_at,ready_at) "
                         "VALUES('c1','kaicenat','ready','short',?,4.0,?,?,?)", (str(self.tmp), now, now, now))
        return svc

    def images_sent(self, svc) -> list:
        thumb = self.tmp / "thumb.jpg"
        thumb.write_bytes(b"\xff\xd8\xff\xe0 not really a jpeg")
        sent = []
        svc.llm.chat_json = lambda _s, _u, _schema, images=None, **_k: sent.append(images) or self.ANSWER
        svc.draft(svc.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone(),
                  dict(PromptTest.CLIP, thumb=str(thumb)), None)
        return sent[0] or []

    def test_thumbnail_follows_the_vision_switch_not_mmproj(self):
        self.assertEqual(len(self.images_sent(self.service(vision=True))), 1)

    def test_no_thumbnail_without_vision(self):
        self.assertEqual(self.images_sent(self.service(vision=False)), [])

    def at_in(self, svc, minutes: float) -> str:
        return (datetime.now(svc.tz) + timedelta(minutes=minutes)).strftime("%H:%M")

    def run_next(self, svc, busy: bool, deadline_in: float, existing=None) -> list:
        svc.pcfg["slots"] = [self.at_in(svc, deadline_in)]
        svc.pcfg["autopick_at"] = self.at_in(svc, deadline_in)
        cand = svc.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone()
        drafted = []
        with mock.patch.object(svc, "_next_job", return_value=(cand, existing, dict(PromptTest.CLIP))), \
                mock.patch.object(svc, "draft", side_effect=lambda c, *_a: drafted.append(c["id"])), \
                mock.patch.object(svc.llm, "busy", return_value=busy):
            svc.draft_next()
        return drafted

    def test_new_draft_waits_while_busy_and_no_post_is_due_soon(self):
        svc = self.service(defer_max_min=60)
        self.assertEqual(self.run_next(svc, busy=True, deadline_in=180), [])
        self.assertTrue(svc.waiting)
        self.assertEqual(self.run_next(svc, busy=False, deadline_in=180), ["c1"])  # quiet again

    def test_new_draft_goes_while_busy_when_a_post_is_due_soon(self):
        self.assertEqual(self.run_next(self.service(defer_max_min=60), busy=True, deadline_in=30), ["c1"])

    def test_review_site_requests_never_wait(self):
        svc = self.service(defer_max_min=60)
        svc.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status) "
                         "VALUES('c1','kaicenat',1,1,'regen')")
        regen = svc.conn.execute("SELECT * FROM posts WHERE candidate_id='c1'").fetchone()
        self.assertEqual(self.run_next(svc, busy=True, deadline_in=180, existing=regen), ["c1"])

    def test_server_away_keeps_the_clip_in_line(self):
        from streamclips.llm import LLMUnavailable

        svc = self.service()

        def away(*_a, **_k):
            raise LLMUnavailable("API key rejected by the shared server (HTTP 401). Check llm.api_key_file")

        svc.llm.chat_json = away
        svc.draft(svc.conn.execute("SELECT * FROM candidates WHERE id='c1'").fetchone(), dict(PromptTest.CLIP), None)
        self.assertIsNone(svc.conn.execute("SELECT 1 FROM posts WHERE candidate_id='c1'").fetchone())  # drafted later
        self.assertIn("API key rejected", db.meta_get(svc.conn, "posts_llm_error")["error"])
        self.assertGreater(svc.backoff_until, time.time() + 200)

    def test_a_switched_off_auto_pick_is_no_deadline(self):
        svc = self.service(defer_max_min=60)
        svc.pcfg["slots"] = [self.at_in(svc, 180)]
        svc.pcfg["autopick_at"] = self.at_in(svc, 30)
        self.assertLess(svc.minutes_to_deadline(), 60)
        svc.pcfg["autopick"] = False
        self.assertGreater(svc.minutes_to_deadline(), 170)

    def test_a_bad_defer_max_min_falls_back_to_60(self):
        svc = self.service(defer_max_min="soon")
        self.assertEqual(self.run_next(svc, busy=True, deadline_in=180), [])
        self.assertEqual(self.run_next(svc, busy=True, deadline_in=30), ["c1"])

    def test_own_server_never_asks_if_busy(self):
        svc = self.service(url="")
        with mock.patch.object(svc.llm, "busy", side_effect=AssertionError("asked")):
            self.assertFalse(svc.should_wait())


class ServerCrashTest(unittest.TestCase):
    """A connection lost because llama-server died is reported as a crash, not a bad request."""

    class Proc:
        def __init__(self, code):
            self.code = code

        def poll(self):
            return None  # still looks alive when the request starts

        def wait(self, timeout=None):
            if self.code is None:
                raise subprocess.TimeoutExpired("llama-server", timeout)
            return self.code

        def terminate(self):
            if self.code is None:
                self.code = -15  # stopped by us

        kill = terminate

    def _ask(self, code):
        import requests

        from streamclips.llm import LocalLLM

        llm = LocalLLM(config.load("/nonexistent.toml")["llm"])
        llm.proc, llm.base = self.Proc(code), "http://127.0.0.1:1"
        with mock.patch("requests.post", side_effect=requests.ConnectionError("Remote end closed connection")):
            llm.chat_json("s", "u", {"type": "object"})

    def test_dead_server_raises_crashed(self):
        from streamclips.llm import LLMServerCrashed

        with self.assertRaises(LLMServerCrashed) as ctx:
            self._ask(-11)
        self.assertIn("signal 11", str(ctx.exception))

    def test_live_server_raises_request_failed(self):
        from streamclips.llm import LLMRequestFailed, LLMServerCrashed

        with self.assertRaises(LLMRequestFailed) as ctx:
            self._ask(None)
        self.assertNotIsInstance(ctx.exception, LLMServerCrashed)


if __name__ == "__main__":
    unittest.main()
