"""Streamer suggestions: live samples, recorder use, the daily clips fetch and first sweep,
scoring (hours, clip moments per hour, free recorder time, viewers), early mode, hiding and pruning."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from streamclips import config, db, scout

GTA = "1867279146"
CHAT = "509658"
MC = "27471"
GAMES = {GTA: "Grand Theft Auto VI", CHAT: "Just Chatting", MC: "Minecraft", "1": "A", "2": "B", "3": "C",
         "4": "D", "5": "E", "6": "F"}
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
        self.live: list[dict] = []  # streams of every category asked (older tests)
        self.live_by: dict[str, list[dict]] = {}  # or per category id
        self.clips: dict[str, list[dict]] = {}  # broadcaster id -> clips
        self.game_clips: list[dict] = []
        self.calls: list[tuple] = []
        self.fail = False

    def _get(self, endpoint, params):
        self.calls.append((endpoint, params))
        if self.fail:
            raise ConnectionError("twitch down")
        if endpoint == "streams":
            games = [v for k, v in params if k == "game_id"]
            if self.live_by:
                return {"data": [s for g in games for s in self.live_by.get(g, [])]}
            return {"data": list(self.live)}
        if endpoint == "clips":
            p = dict(params)
            if "game_id" in p:
                return {"data": [c for c in self.game_clips if c["game_id"] == p["game_id"]]}
            return {"data": list(self.clips.get(p["broadcaster_id"], []))}
        if endpoint == "users":
            return {"data": [{"id": v, "login": v.removeprefix("id-"), "display_name": v.removeprefix("id-").title(),
                              "profile_image_url": "https://img/" + v, "broadcaster_type": "partner"}
                             for k, v in params if k == "id"]}
        raise AssertionError(endpoint)

    def users(self, logins):
        return [{"id": f"id-{x}", "login": x, "display_name": x.title(), "profile_image_url": f"https://img/{x}",
                 "broadcaster_type": "affiliate"} for x in logins]

    def games_by_id(self, ids):
        self.calls.append(("games_by_id", tuple(ids)))
        return [{"id": i, "name": GAMES[i]} for i in ids if i in GAMES]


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
        scout.hide(self.conn, "Beta", "owner")
        t = scout.table(self.conn, self.cfg, now=T0 + 1300)
        self.assertEqual([s["login"] for s in t["suggestions"]], ["alpha"])
        self.assertEqual([h["login"] for h in t["hidden"]], ["beta"])
        self.assertEqual([w["login"] for w in t["watched"]], ["kai"])
        self.assertEqual(t["watched"][0]["live"]["viewers"], 5000)
        self.assertTrue(scout.unhide(self.conn, "beta")[0])
        self.assertEqual(len(scout.table(self.conn, self.cfg, now=T0 + 1300)["suggestions"]), 2)

    # -- categories ------------------------------------------------------------------------
    def scout_chat(self, now):
        ok, msg = scout.set_scouted(self.conn, self.cfg, self.h, [{"id": GTA}, {"id": CHAT, "name": "made up"}], "owner", now)
        self.assertTrue(ok, msg)
        return msg

    def test_seed_keeps_the_default_category_as_it_was(self):
        self.conn.execute("INSERT INTO scout_runs(t, ok, n, recording, slots, interval_s) VALUES(?,1,0,0,1,600)", (T0 - 86400,))
        db.meta_set(self.conn, "scout_clips_last", {"t": T0 - 3600, "day": "x"})
        cats = scout.scouted(self.conn, self.cfg)
        self.assertEqual([(c["id"], c["label"], c["added_at"], c["swept_at"]) for c in cats], [(GTA, "GTA VI", None, T0 - 3600)])
        self.assertEqual(scout.unswept(self.conn, self.cfg), [])
        # seeded once: the config list is not read again
        self.cfg["scout"]["categories"] = [MC]
        self.assertEqual(scout.categories(self.conn, self.cfg), [GTA])

    def test_seed_from_config_and_fresh_install_sweeps_at_once(self):
        self.cfg["scout"]["categories"] = [GTA, CHAT]
        self.conn.execute("INSERT INTO categories(id, name, short) VALUES(?,?,?)", (CHAT, "Just Chatting", "Just Chatting"))
        self.assertEqual(scout.unswept(self.conn, self.cfg), [GTA, CHAT])
        self.h.game_clips = [tclip("g1", "alpha", 900, T0 - 86400), tclip("c1", "chatty", 900, T0 - 86400, game=CHAT)]
        self.cfg["run"]["timezone"] = "UTC"
        self.cfg["scout"]["daily_at"] = "23:59"  # the daily clips are not due: the sweep still runs
        out = scout.run(self.conn, self.cfg, self.h, now=T0, if_due=True)
        self.assertEqual(out["swept"], 2)
        self.assertEqual(scout.unswept(self.conn, self.cfg), [])
        n = len(self.h.calls)
        scout.run(self.conn, self.cfg, self.h, now=T0 + 700, if_due=True)
        self.assertFalse(any(e == "clips" for e, _ in self.h.calls[n:]))  # once

    def test_set_scouted_checks_twitch_and_keeps_what_stays(self):
        scout.scouted(self.conn, self.cfg)
        self.assertEqual(self.scout_chat(T0), "Scouting Just Chatting from the next sample (within 10 minutes)")
        cats = {c["id"]: c for c in scout.scouted(self.conn, self.cfg)}
        self.assertEqual((cats[CHAT]["name"], cats[CHAT]["label"], cats[CHAT]["added_at"]), ("Just Chatting", "Just Chatting", T0))
        self.assertEqual(scout.set_scouted(self.conn, self.cfg, self.h, [{"id": GTA}, {"id": CHAT}], "owner", T0 + 9),
                         (True, "nothing changed"))
        self.assertEqual(scout.scouted(self.conn, self.cfg)[1]["added_at"], T0)
        self.assertFalse(scout.set_scouted(self.conn, self.cfg, self.h, [{"id": "999"}], "owner")[0])
        self.assertFalse(scout.set_scouted(self.conn, self.cfg, self.h, [], "owner")[0])
        ok, msg = scout.set_scouted(self.conn, self.cfg, self.h, [GTA, CHAT, "1", "2", "3", "4", "5"], "owner")
        self.assertEqual((ok, msg), (False, f"at most {scout.MAX_SCOUTED} categories"))
        ok, msg = scout.set_scouted(self.conn, self.cfg, self.h, [CHAT], "owner")
        self.assertEqual((ok, msg), (True, "Stopped scouting Grand Theft Auto VI"))
        self.assertEqual(scout.categories(self.conn, self.cfg), [CHAT])
        ev = self.conn.execute("SELECT detail FROM events WHERE kind='scout_categories' ORDER BY id DESC").fetchone()
        self.assertIn("Grand Theft Auto VI", ev[0])

    def test_each_category_is_sampled_and_scored_on_its_own(self):
        self.h.live_by = {GTA: [stream("alpha", 900)], CHAT: [stream("chatty", 50000, game=CHAT), stream("talky", 300, game=CHAT)]}
        self.samples(6 * 25)  # a day of GTA VI first
        self.scout_chat(T0 + 25 * 3600)
        self.samples(12, start=T0 + 25 * 3600 + 60)  # then two hours of both
        games = [tuple(v for k, v in p if k == "game_id") for e, p in self.h.calls if e == "streams"][-2:]
        self.assertEqual(games, [(GTA,), (CHAT,)])  # one call each, so a big category can't crowd out
        now = T0 + 27 * 3600 + 120
        gta = scout.table(self.conn, self.cfg, now=now)
        chat = scout.table(self.conn, self.cfg, now=now, category=CHAT)
        self.assertEqual((gta["category"], gta["label"], gta["early"]), (GTA, "GTA VI", False))
        self.assertEqual([s["login"] for s in gta["suggestions"]], ["alpha"])
        self.assertEqual((chat["category"], chat["label"], chat["early"], chat["sampled_h"]), (CHAT, "Just Chatting", True, 2.0))
        self.assertEqual({s["login"] for s in chat["suggestions"]}, {"chatty", "talky"})
        self.assertGreaterEqual(chat["sampling_since"], T0 + 25 * 3600)
        self.assertTrue(chat["sweeping"])
        self.assertTrue(any("h of Just Chatting" in w for w in chat["suggestions"][0]["why"]))
        # an unknown tab falls back to the first one
        self.assertEqual(scout.table(self.conn, self.cfg, now=now, category="nope")["category"], GTA)

    def test_live_elsewhere_and_your_streamers_per_tab(self):
        self.conn.execute("INSERT INTO channels(login, cfg_order, enabled, broadcaster_id, live, desired_capture) "
                          "VALUES('quiet', 1, 1, 'id-quiet', 0, 0)")
        self.scout_chat(T0 - 60)
        self.h.live_by = {CHAT: [stream("alpha", 900, game=CHAT), stream("kai", 4000, game=CHAT)]}
        self.samples(3)
        self.h.live_by = {GTA: [stream("alpha", 900)]}
        self.samples(1, start=T0 + 1800)
        chat = scout.table(self.conn, self.cfg, now=T0 + 1900, category=CHAT)
        a = chat["suggestions"][0]
        self.assertEqual((a["login"], a["live"]["other"]), ("alpha", "GTA VI"))
        # kai is recorded in GTA VI only (the default) and was seen in Just Chatting; quiet was not seen there
        self.assertEqual([(w["login"], w["recorded_here"]) for w in chat["watched"]], [("kai", False)])
        gta = scout.table(self.conn, self.cfg, now=T0 + 1900)
        self.assertEqual({(w["login"], w["recorded_here"]) for w in gta["watched"]}, {("kai", True), ("quiet", True)})
        self.assertIsNone(gta["suggestions"][0]["live"]["other"])

    def test_daily_clips_take_the_top_streamers_of_each_category(self):
        self.cfg["scout"]["clip_candidates"] = 1
        self.scout_chat(T0 - 60)
        self.conn.execute("UPDATE scout_categories SET swept_at=?", (T0,))
        self.h.live_by = {GTA: [stream("alpha", 900), stream("beta", 800)], CHAT: [stream("chatty", 5000, game=CHAT)]}
        self.samples(2)
        self.h.live_by = {GTA: [stream("alpha", 900)], CHAT: [stream("chatty", 5000, game=CHAT)]}
        self.samples(2, start=T0 + 1200)
        self.h.clips = {"id-chatty": [tclip("c1", "chatty", 400, T0 + 100, game=CHAT), tclip("c2", "chatty", 400, T0 + 900, game=MC)]}
        st = scout.fetch_clips(self.conn, self.cfg, self.h, T0 + 3600)
        asked = [dict(p)["broadcaster_id"] for e, p in self.h.calls if e == "clips"]
        self.assertEqual(asked, ["id-alpha", "id-chatty", "id-kai"])  # beta is second in GTA VI: not asked
        self.assertEqual((st["swept"], st["clips"]), (0, 1))  # Minecraft is not scouted
        chat = scout.table(self.conn, self.cfg, now=T0 + 3600, category=CHAT)
        self.assertEqual(chat["suggestions"][0]["moments"], 1)
        self.assertEqual(scout.table(self.conn, self.cfg, now=T0 + 3600)["suggestions"][0]["moments"], 0)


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
