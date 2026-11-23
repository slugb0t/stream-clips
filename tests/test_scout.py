"""Streamer suggestions: live samples, recorder use, the daily clips fetch and first sweep,
scoring (hours, clip moments per hour, free recorder time, viewers), early mode, hiding and pruning."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from streamclips import config, db, scout

GTA = "1867279146"
try:
    ZoneInfo("UTC")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False

T0 = datetime(2026, 11, 20, 12, tzinfo=timezone.utc).timestamp()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def stream(login, viewers, uid=None, game=GTA):
    return {"user_login": login, "user_id": uid or f"id-{login}", "user_name": login.title(), "game_id": game,
            "viewer_count": viewers, "title": f"{login} plays", "started_at": iso(T0 - 3600)}


class FakeHelix:
    def __init__(self):
        self.live: list[dict] = []
        self.clips: dict[str, list[dict]] = {}  # broadcaster id -> clips
        self.game_clips: list[dict] = []
        self.calls: list[tuple] = []
        self.fail = False

    def _get(self, endpoint, params):
        self.calls.append((endpoint, params))
        if self.fail:
            raise ConnectionError("twitch down")
        if endpoint == "streams":
            return {"data": list(self.live)}
        if endpoint == "clips":
            p = dict(params)
            if "game_id" in p:
                return {"data": list(self.game_clips)}
            return {"data": list(self.clips.get(p["broadcaster_id"], []))}
        if endpoint == "users":
            return {"data": [{"id": v, "login": v.removeprefix("id-"), "display_name": v.removeprefix("id-").title(),
                              "profile_image_url": "https://img/" + v, "broadcaster_type": "partner"}
                             for k, v in params if k == "id"]}
        raise AssertionError(endpoint)

    def users(self, logins):
        return [{"id": f"id-{x}", "login": x, "display_name": x.title(), "profile_image_url": f"https://img/{x}",
                 "broadcaster_type": "affiliate"} for x in logins]


def tclip(cid, login, views, at, dur=30.0, game=GTA, lang="en"):
    return {"id": cid, "broadcaster_id": f"id-{login}", "game_id": game, "view_count": views, "duration": dur,
            "created_at": iso(at), "language": lang, "title": f"clip {cid}", "video_id": "", "vod_offset": None}


@unittest.skipUnless(HAVE_TZ, "needs the time zone database")
class ScoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(Path(self.tmp.name) / "state.db"))
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        db.meta_set(self.conn, "category", {"id": GTA, "name": "Grand Theft Auto VI"})
        self.conn.execute("INSERT INTO categories(id, name, short) VALUES(?,?,?)", (GTA, "Grand Theft Auto VI", "GTA VI"))
        self.conn.execute("INSERT INTO channels(login, cfg_order, enabled, broadcaster_id, live, desired_capture) "
                          "VALUES('kai', 0, 1, 'id-kai', 0, 0)")
        self.h = FakeHelix()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def samples(self, n, every=600, start=T0, busy=0):
        for i in range(n):
            self.conn.execute("UPDATE channels SET desired_capture=? WHERE login='kai'", (1 if busy else 0,))
            self.cfg["capture"]["max_recordings"] = 1
            scout.sample(self.conn, self.cfg, self.h, start + i * every)

    def test_sample_writes_streams_recorders_and_watched(self):
        self.h.live = [stream("alpha", 900), stream("kai", 5000), stream("alpha", 900)]
        st = scout.sample(self.conn, self.cfg, self.h, T0)
        self.assertEqual(st["streams"], 2)
        rows = {r["login"]: r for r in self.conn.execute("SELECT * FROM scout_samples")}
        self.assertEqual((rows["alpha"]["viewers"], rows["alpha"]["watched"], rows["kai"]["watched"]), (900, 0, 1))
        p = dict((k, v) for k, v in self.h.calls[0][1])
        self.assertEqual((p["game_id"], p["language"]), (GTA, "en"))
        run = self.conn.execute("SELECT * FROM scout_runs").fetchone()
        self.assertEqual((run["ok"], run["n"], run["interval_s"]), (1, 2, 600.0))
        self.assertEqual({r[0] for r in self.conn.execute("SELECT login FROM scout_users")}, {"alpha", "kai"})

    def test_failed_sample_is_noted_and_scores_nothing(self):
        self.h.fail = True
        self.assertFalse(scout.sample(self.conn, self.cfg, self.h, T0)["ok"])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM scout_samples").fetchone()[0], 0)
        t = scout.table(self.conn, self.cfg, now=T0 + 60)
        self.assertEqual((t["suggestions"], t["error"]["error"][:15]), ([], "ConnectionError"))

    def test_a_missed_run_counts_at_most_two_intervals(self):
        self.h.live = [stream("alpha", 900)]
        scout.sample(self.conn, self.cfg, self.h, T0)
        scout.sample(self.conn, self.cfg, self.h, T0 + 5 * 3600)
        secs = [r[0] for r in self.conn.execute("SELECT interval_s FROM scout_runs ORDER BY t")]
        self.assertEqual(secs, [600.0, 1200.0])

    def test_watched_streamer_below_the_top_is_still_sampled(self):
        self.conn.execute("UPDATE channels SET live=1, game_id=?, viewers=40, meta_fresh_at=? WHERE login='kai'", (GTA, T0))
        self.h.live = [stream("alpha", 900)]
        scout.sample(self.conn, self.cfg, self.h, T0)
        self.assertEqual({r[0] for r in self.conn.execute("SELECT login FROM scout_samples")}, {"alpha", "kai"})

    def test_score_prefers_clippable_streamers_with_hours_and_free_recorders(self):
        self.h.live = [stream("alpha", 2000), stream("beta", 2000), stream("gamma", 2000)]
        self.samples(6 * 25)  # 25 hours: out of early mode
        # alpha gets clipped a lot, beta never; gamma only streamed while every recorder was busy
        self.conn.execute("DELETE FROM scout_samples WHERE login='gamma'")
        self.h.live = [stream("gamma", 2000)]
        self.samples(6 * 4, start=T0 + 26 * 3600, busy=1)
        now = T0 + 31 * 3600
        clips = [tclip(f"a{i}", "alpha", 500, T0 + i * 3600) for i in range(20)]
        clips += [tclip(f"g{i}", "gamma", 500, T0 + 26 * 3600 + i * 600) for i in range(5)]
        for c in clips:
            self.h.clips.setdefault(c["broadcaster_id"], []).append(c)
        db.meta_set(self.conn, "scout_clips_last", {"t": T0 - 3600, "day": "x"})
        self.conn.execute("INSERT INTO scout_clips(id, login, game_id, created_at, views) VALUES('old', 'zzz', ?, ?, 9)",
                          (GTA, T0 - 86400 * 30))  # not empty: no sweep
        st = scout.fetch_clips(self.conn, self.cfg, self.h, now)
        self.assertEqual(st["swept"], 0)
        t = scout.table(self.conn, self.cfg, days=7, now=now)
        self.assertFalse(t["early"])
        by = {s["login"]: s for s in t["suggestions"]}
        self.assertEqual(list(by), ["alpha", "beta", "gamma"])
        a = by["alpha"]
        self.assertEqual((a["hours"], a["moments"], a["free_share"]), (25.0, 20, 1.0))
        self.assertEqual(by["gamma"]["free_share"], 0.0)
        self.assertEqual(a["image"], "https://img/alpha")
        self.assertTrue(any("clip moments" in w for w in a["why"]))
        self.assertTrue(any("recorder was free 100%" in w for w in a["why"]))
        kai = t["watched"][0]
        self.assertEqual((kai["login"], kai["hours"], kai["beaten_by"]), ("kai", 0.0, 3))

    def test_one_moment_clipped_many_times_counts_once(self):
        self.h.live = [stream("alpha", 2000)]
        self.samples(3)
        for i in range(4):
            self.conn.execute("INSERT INTO scout_clips(id, login, game_id, created_at, views, duration) VALUES(?,?,?,?,?,?)",
                              (f"c{i}", "alpha", GTA, T0 + 100 + i, 100 + i, 30))
        t = scout.table(self.conn, self.cfg, now=T0 + 1800)
        a = t["suggestions"][0]
        self.assertEqual((a["moments"], a["top_clip"]["id"]), (1, "c3"))

    def test_early_mode_shows_swept_streamers_before_a_day_of_samples(self):
        self.h.game_clips = [tclip("x1", "sweepy", 5000, T0 - 86400), tclip("x2", "sweepy", 900, T0 - 3 * 86400),
                             tclip("de", "german", 9000, T0 - 86400, lang="de"),
                             tclip("other", "sweepy", 9000, T0 - 86400, game="509658")]
        self.h.live = [stream("alpha", 3000)]
        st = scout.run(self.conn, self.cfg, self.h, now=T0, clips=True)
        self.assertEqual(st["clips"]["swept"], 2)
        t = scout.table(self.conn, self.cfg, now=T0 + 60)
        self.assertTrue(t["early"])
        self.assertEqual({s["login"] for s in t["suggestions"]}, {"sweepy", "alpha"})
        self.assertEqual(self.conn.execute("SELECT name FROM scout_users WHERE login='sweepy'").fetchone()[0], "Sweepy")

    def test_hidden_and_watched_are_not_suggested(self):
        self.h.live = [stream("alpha", 900), stream("beta", 800), stream("kai", 5000)]
        self.samples(2)
        scout.hide(self.conn, "Beta", "dorian")
        t = scout.table(self.conn, self.cfg, now=T0 + 1300)
        self.assertEqual([s["login"] for s in t["suggestions"]], ["alpha"])
        self.assertEqual([h["login"] for h in t["hidden"]], ["beta"])
        self.assertEqual([w["login"] for w in t["watched"]], ["kai"])
        self.assertEqual(t["watched"][0]["live"]["viewers"], 5000)
        self.assertTrue(scout.unhide(self.conn, "beta")[0])
        self.assertEqual(len(scout.table(self.conn, self.cfg, now=T0 + 1300)["suggestions"]), 2)

    def test_due_and_pruning(self):
        self.cfg["run"]["timezone"] = "UTC"
        self.cfg["scout"]["daily_at"] = "07:30"
        morning = datetime(2026, 11, 20, 7, tzinfo=timezone.utc).timestamp()
        self.assertTrue(scout.sample_due(self.conn, self.cfg, morning))
        self.assertFalse(scout.clips_due(self.conn, self.cfg, morning))
        self.assertTrue(scout.clips_due(self.conn, self.cfg, morning + 3600))
        db.meta_set(self.conn, "scout_clips_last", {"t": morning + 3600, "day": "2026-11-20"})
        self.assertFalse(scout.clips_due(self.conn, self.cfg, morning + 7200))
        self.h.live = [stream("alpha", 900)]
        scout.sample(self.conn, self.cfg, self.h, morning)
        self.assertFalse(scout.sample_due(self.conn, self.cfg, morning + 300))
        scout.prune(self.conn, self.cfg, morning + 15 * 86400)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM scout_samples").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
