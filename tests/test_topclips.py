"""Twitch top clips: broadcast times, moments, the rank 50 to 100 pool, picking, the daily
schedule, queueing for the worker, and keeping them out of the pilot numbers and budgets."""

import json
import random
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from streamclips import config, db, posts, report, taste, topclips

GTA = "1867279146"
try:
    ZoneInfo("UTC")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clip(cid, login, views, start, dur=30.0, exact=True):
    return {"id": cid, "login": login, "view_count": views, "duration": dur, "start": start, "end": start + dur,
            "exact": exact, "title": f"title {cid}", "url": f"https://clips.twitch.tv/{cid}", "created_at": iso(start + dur),
            "creator_name": "viewer"}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root))
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()


class PureTest(unittest.TestCase):
    def test_window(self):
        c = {"duration": 30, "vod_offset": 100, "video_id": "v1", "created_at": "2026-11-20T10:00:00Z"}
        self.assertEqual(topclips.window(c, {"v1": 1000.0}), (1100.0, 1130.0, True))
        end = datetime(2026, 11, 20, 10, tzinfo=timezone.utc).timestamp() - topclips.LATENCY_S
        self.assertEqual(topclips.window({**c, "vod_offset": None}, {"v1": 1000.0}), (end - 30, end, False))

    def test_moments(self):
        ms = topclips.moments([clip("a", "kai", 50, 1000), clip("b", "kai", 900, 1010), clip("c", "xqc", 70, 1000),
                               clip("d", "kai", 10, 5000)])
        self.assertEqual([(m["clip"]["id"], m["members"], m["rank"]) for m in ms],
                         [("b", ["b", "a"], 1), ("c", ["c"], 2), ("d", ["d"], 3)])


class ChooseTest(Case):
    def ranked(self, n=120):
        logins = ["kai", "xqc", "speed", "ludwig", "caseoh_"]
        return topclips.moments([clip(f"c{i}", logins[i % 5], 10000 - i, 10000.0 * i) for i in range(n)])

    def test_pool_is_ranks_50_to_100(self):
        picked, st = topclips.choose(self.conn, self.cfg, self.ranked(), random.Random(1))
        self.assertEqual((st["moments"], st["pool"], len(picked)), (120, 51, 5))
        self.assertTrue(all(50 <= m["rank"] <= 100 for m in picked))
        per = {}
        for m in picked:
            per[m["clip"]["login"]] = per.get(m["clip"]["login"], 0) + 1
        self.assertLessEqual(max(per.values()), 2)
        few, st = topclips.choose(self.conn, self.cfg, self.ranked(52), random.Random(1))
        self.assertEqual((st["pool"], len(few)), (3, 3))  # fewer moments than rank 100: what is there

    def test_skips_used_ours_and_short(self):
        ranked = self.ranked()
        self.cfg["topclips"].update(rank_from=50, rank_to=53, picks=5, max_per_streamer=5)
        r50, r51, r52, r53 = (ranked[i]["clip"] for i in range(49, 53))
        self.conn.execute("INSERT INTO candidates(id,login,source,source_ref,source_info) VALUES('x','kai',?,'other',?)",
                          (topclips.SOURCE, json.dumps({"same_moment": [r50["id"]]})))
        self.conn.execute("INSERT INTO candidates(id,login,src_start,src_end) VALUES('own',?,?,?)",
                          (r51["login"], r51["start"] + 5, r51["start"] + 20))
        r52["duration"] = 6
        picked, st = topclips.choose(self.conn, self.cfg, ranked, random.Random(1))
        self.assertEqual([m["clip"]["id"] for m in picked], [r53["id"]])
        self.assertEqual(st["skipped"], {"used": 1, "ours": 1, "short": 1, "long": 0})


class FakeHelix:
    def __init__(self, clips):
        self.clips = clips
        self.calls = []

    def _get(self, endpoint, params):
        self.calls.append(endpoint)
        if endpoint == "clips":
            return {"data": self.clips.get(params["broadcaster_id"], []), "pagination": {}}
        if endpoint == "videos":
            return {"data": [{"id": "v1", "created_at": "2026-11-20T08:00:00Z"}]}
        raise AssertionError(endpoint)


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class RunTest(Case):
    def setUp(self):
        super().setUp()
        self.saved = topclips.download
        self.got = []

        def fake_download(url, out, timeout=300):
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"mp4")
            self.got.append(url)
            return 28.5

        topclips.download = fake_download
        db.meta_set(self.conn, "category", {"id": GTA, "name": "Grand Theft Auto VI"})
        for i, login in enumerate(("kai", "xqc", "nope")):
            self.conn.execute("INSERT INTO channels(login,cfg_order,enabled,broadcaster_id) VALUES(?,?,1,?)",
                              (login, i, f"b{i}"))
        self.conn.execute("INSERT INTO channel_prefs(login,mode) VALUES('nope','never')")
        now = time.time()

        def twitch(cid, views, game=GTA, offset=None):
            return {"id": cid, "view_count": views, "duration": 30.0, "game_id": game, "title": f"t {cid}",
                    "url": f"https://clips.twitch.tv/{cid}", "created_at": iso(now - 3600 + offset if offset else now - 600 * views),
                    "creator_name": "viewer", "video_id": "v1" if offset else "", "vod_offset": offset}

        self.helix = FakeHelix({
            "b0": [twitch(f"k{i}", i + 1) for i in range(60)] + [twitch("gta5", 999999, game="32982")],
            "b1": [twitch("x1", 500, offset=120)],
            "b2": [twitch("never1", 5000)]})
        self.cfg["topclips"].update(rank_from=2, rank_to=10, picks=3, max_per_streamer=3)

    def tearDown(self):
        topclips.download = self.saved
        super().tearDown()

    def test_queues_picks_for_the_worker(self):
        st = topclips.run(self.conn, self.cfg, self.helix, "rev1", rng=random.Random(3))
        self.assertEqual(st["moments"], 61)  # GTA V clip and the Never streamer left out
        self.assertEqual(len(self.got), 3)
        rows = self.conn.execute("SELECT * FROM candidates ORDER BY id").fetchall()
        self.assertEqual(len(rows), 3)
        for r in rows:
            self.assertEqual((r["status"], r["source"], r["run_id"], r["preset"]), ("queued", topclips.SOURCE, None, "short"))
            self.assertAlmostEqual(r["snippet_end"] - r["snippet_t0"], 28.5)
            self.assertTrue((Path(r["dir"]) / "chat.json").exists())
            inf = topclips.info(r)
            self.assertTrue(2 <= inf["rank"] <= 10)
            self.assertEqual(inf["ranks"], [2, 10])
            self.assertEqual(r["game_id"], GTA)  # captions follow the clip's category
        self.assertFalse(topclips.due(self.conn, self.cfg))  # done today
        again = topclips.run(self.conn, self.cfg, self.helix, "rev1", dry_run=True, rng=random.Random(3))
        self.assertFalse({p["title"] for p in again["picked"]} & {topclips.info(r)["title"] for r in rows})

    def test_follows_each_streamers_categories(self):
        from streamclips import watch

        watch._set_categories(self.conn, self.cfg, "kai", [{"id": GTA, "name": "Grand Theft Auto VI"},
                                                           {"id": "32982", "name": "Grand Theft Auto V"}])
        st = topclips.run(self.conn, self.cfg, self.helix, "rev1", dry_run=True, rng=random.Random(3))
        self.assertEqual(st["moments"], 62)  # kai's GTA V clip counts now; xqc keeps the default

    def test_exact_time_from_the_vod(self):
        self.cfg["topclips"].update(rank_from=1, rank_to=100, picks=100, max_per_streamer=100)
        topclips.run(self.conn, self.cfg, self.helix, "rev1", rng=random.Random(1))
        r = self.conn.execute("SELECT * FROM candidates WHERE source_ref='x1'").fetchone()
        self.assertEqual(r["snippet_t0"], datetime(2026, 11, 20, 8, 2, tzinfo=timezone.utc).timestamp())
        self.assertTrue(topclips.info(r)["time_exact"])

    def test_kept_out_of_pilot_numbers_and_budgets(self):
        topclips.run(self.conn, self.cfg, self.helix, "rev1", rng=random.Random(3))
        cid = self.conn.execute("SELECT id FROM candidates LIMIT 1").fetchone()[0]
        self.conn.execute("INSERT INTO posts(candidate_id,login,status,status_at,status_by) VALUES(?,'kai','approved',?,'web')",
                          (cid, time.time()))
        self.assertEqual(taste.decisions(self.conn), {})
        self.assertIn(cid, taste.labeled(self.conn))  # still teaches the caption model
        st = report.candidate_stats(self.conn, 0, time.time() + 60)
        self.assertEqual((st["global"]["triggered"], st["per_channel"]), (0, {}))  # not the detector's
        c = self.conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
        self.assertEqual(posts.score_ratio(c, self.cfg), 4.0)


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class ScheduleTest(Case):
    def test_once_a_day_after_daily_at(self):
        tz = ZoneInfo(self.cfg["run"]["timezone"])
        early = datetime(2026, 11, 21, 7, 30, tzinfo=tz).timestamp()
        late = datetime(2026, 11, 21, 8, 30, tzinfo=tz).timestamp()
        self.assertFalse(topclips.due(self.conn, self.cfg, early))
        self.assertTrue(topclips.due(self.conn, self.cfg, late))
        db.meta_set(self.conn, "topclips_last", {"day": "2026-11-21"})
        self.assertFalse(topclips.due(self.conn, self.cfg, late))
        self.assertTrue(topclips.due(self.conn, self.cfg, late + 86400))
        self.cfg["topclips"]["enabled"] = False
        self.assertFalse(topclips.due(self.conn, self.cfg, late + 86400))


class PromptTest(unittest.TestCase):
    def test_prompt_names_the_twitch_clip(self):
        clip_ = {"display": "Kai", "login": "kai", "duration": 30, "peak_ratio": 0, "peak_unique": 0, "flags": [],
                 "caption_text": "", "transcript": "", "chat": [],
                 "twitch": {"title": "he fell", "views": 812, "rank": 61}}
        text = posts.build_user_prompt(clip_, config.DEFAULTS["posts"], [], [])
        self.assertIn('Twitch clip made by a viewer: "he fell", 812 views (rank 61', text)
        self.assertNotIn("Chat reaction", text)


if __name__ == "__main__":
    unittest.main()
