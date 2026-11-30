"""The watch list (watch.py): logins from what was typed, the one-time seed from [[channels]],
adding with a Twitch check, categories per streamer, removing with the purge once nothing records
or renders, eligibility in each streamer's categories, and the game a clip's captions follow."""

import tempfile
import time
import unittest
from pathlib import Path

from streamclips import config, db, eligibility, layout, posts, watch
from streamclips.eligibility import Observation

GTA, MC, CHAT = "100", "200", "509658"


class FakeHelix:
    def __init__(self):
        self.users_ = {"newbie": {"id": "900", "login": "Newbie", "display_name": "NewBie", "broadcaster_type": "affiliate",
                                  "created_at": "2020-01-02T03:04:05Z", "description": "hello"},
                       "other": {"id": "901", "login": "other", "display_name": "Other"}}
        self.games = {GTA: "Grand Theft Auto VI", MC: "Minecraft", CHAT: "Just Chatting"}
        self.calls = []

    def users(self, logins):
        self.calls.append(("users", tuple(logins)))
        return [self.users_[l] for l in logins if l in self.users_]

    def channels(self, ids):
        return [{"broadcaster_id": i, "game_id": MC, "game_name": "Minecraft"} for i in ids]

    def streams(self, ids):
        return [{"user_id": "900", "game_id": MC, "game_name": "Minecraft", "viewer_count": 12, "title": "hi"}] if "900" in ids else []

    def games_by_id(self, ids):
        self.calls.append(("games_by_id", tuple(ids)))
        return [{"id": i, "name": self.games[i]} for i in ids if i in self.games]


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = config.load("/nonexistent.toml")
        self.cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root))
        self.cfg["channels"] = [{"login": "Kai", "display": "KaiCenat"}, {"login": "speed"}]
        self.conn = db.connect(self.cfg["paths"]["state_db"])
        db.init(self.conn)
        self.helix = FakeHelix()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def seeded(self):
        watch.seed(self.conn, self.cfg)
        db.meta_set(self.conn, "category", {"id": GTA, "name": "Grand Theft Auto VI"})
        watch.seed_categories(self.conn, self.cfg)


class PureTest(unittest.TestCase):
    def test_logins(self):
        for raw, want in (("kaicenat", "kaicenat"), ("  @KaiCenat ", "kaicenat"), ("twitch.tv/caseoh_", "caseoh_"),
                          ("https://www.twitch.tv/xQc/videos?filter=all", "xqc"), ("m.twitch.tv/abc", "abc"),
                          ("", None), ("bad name", None), ("a" * 26, None), ("x;rm -rf", None), ("../etc", None)):
            self.assertEqual(watch.normalize_login(raw), want, raw)

    def test_tags_and_wording(self):
        self.assertEqual(watch.default_tag("Grand Theft Auto VI"), "#GTA6")
        self.assertEqual(watch.default_tag("Counter-Strike 2"), "#CounterStrike2")
        self.assertEqual(watch.clean_tag(" ##Mine craft! "), "#Minecraft")
        self.assertEqual(watch.clean_tag("!!"), "")
        self.assertEqual(watch.activity("Grand Theft Auto VI", "GTA VI"), "playing GTA VI")
        self.assertEqual(watch.activity("Just Chatting", "Just Chatting"), "streaming in Just Chatting")


class SeedTest(Case):
    def test_seeds_once_then_the_database_rules(self):
        self.assertTrue(watch.seed(self.conn, self.cfg))
        rows = self.conn.execute("SELECT login, display, cfg_order, enabled, added_by FROM channels ORDER BY cfg_order").fetchall()
        self.assertEqual([tuple(r) for r in rows], [("kai", "KaiCenat", 0, 1, "config"), ("speed", "speed", 1, 1, "config")])
        self.conn.execute("UPDATE channels SET enabled=0 WHERE login='speed'")  # removed on the site
        self.cfg["channels"].append({"login": "late"})
        self.assertFalse(watch.seed(self.conn, self.cfg))  # later starts leave the list alone
        self.assertEqual(self.conn.execute("SELECT enabled FROM channels WHERE login='speed'").fetchone()[0], 0)
        self.assertIsNone(self.conn.execute("SELECT 1 FROM channels WHERE login='late'").fetchone())

    def test_everyone_gets_the_default_category(self):
        watch.seed(self.conn, self.cfg)
        self.assertEqual(watch.seed_categories(self.conn, self.cfg), 0)  # not resolved yet
        db.meta_set(self.conn, "category", {"id": GTA, "name": "Grand Theft Auto VI"})
        self.assertEqual(watch.seed_categories(self.conn, self.cfg), 2)
        self.assertEqual(watch.seed_categories(self.conn, self.cfg), 0)
        cats = watch.categories_by_login(self.conn)
        self.assertEqual(cats["kai"], [{"id": GTA, "name": "Grand Theft Auto VI", "short": "GTA VI", "tag": "#GTA6"}])
        self.assertEqual(watch.ids_by_login(self.conn), {"kai": {GTA}, "speed": {GTA}})

    def test_default_game_is_what_captions_used_before(self):
        # a setup that names its category and fixed tag reads the same as before the defaults went neutral
        self.cfg["twitch"]["category_name"] = "Grand Theft Auto VI"
        self.cfg["posts"]["fixed_tags"] = ["#GTA6"]
        self.seeded()
        g = watch.game_for(self.conn, self.cfg, None)
        pc = self.cfg["posts"]
        old = posts.default_game(pc, self.cfg["twitch"]["category_name"])
        self.assertEqual((g["activity"], g["short"], g["tags"], g["pool"]), (old["activity"], old["short"], old["tags"], old["pool"]))
        self.assertEqual(g, watch.game_for(self.conn, self.cfg, GTA))
        self.assertEqual(watch.game_for(self.conn, self.cfg, None)["tags"], ["#GTA6"])
        clip = {"display": "Kai", "login": "kai", "duration": 20, "peak_ratio": 3, "peak_unique": 9, "caption_text": "",
                "transcript": "", "chat": []}
        self.assertEqual(posts.build_user_prompt(clip, pc, [], [], game=g), posts.build_user_prompt(clip, pc, [], [], game=old))
        self.assertEqual(layout.what_of(g), "the game GTA VI")
        # (fresh database, nothing resolved: the configured category)
        empty = db.connect(str(self.root / "empty.db"))
        db.init(empty)
        self.assertEqual(watch.game_for(empty, self.cfg, None)["activity"], "playing GTA VI")
        # nothing set: neutral, with the category's own hashtag
        plain = config.load("/nonexistent.toml")
        self.assertEqual(watch.game_for(empty, plain, None)["activity"], "streaming in Just Chatting")
        self.assertEqual(watch.game_for(empty, plain, None)["tags"], ["#JustChatting"])
        self.assertEqual(layout.what_of(None), "a game")
        empty.close()


class AddTest(Case):
    def setUp(self):
        super().setUp()
        self.seeded()

    def test_unknown_account(self):
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "nobody_here", None, "owner")
        self.assertFalse(ok)
        self.assertIn("No Twitch account named nobody_here", msg)
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "not a login", None, "owner")
        self.assertFalse(ok)
        self.assertEqual(self.helix.calls, [("users", ("nobody_here",))])  # junk never reaches Twitch

    def test_add_checks_twitch_and_goes_last(self):
        info = watch.lookup(self.conn, self.helix, "twitch.tv/NewBie")
        self.assertEqual((info["ok"], info["login"], info["name"], info["type"], info["created"]),
                         (True, "newbie", "NewBie", "affiliate", "2020-01-02"))
        self.assertEqual(info["live"]["game"], "Minecraft")
        self.assertEqual(info["last_category"], {"id": MC, "name": "Minecraft"})
        self.assertFalse(info["watched"] or info["removed_before"])
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "@newbie", None, "owner")
        self.assertTrue(ok, msg)
        r = self.conn.execute("SELECT * FROM channels WHERE login='newbie'").fetchone()
        self.assertEqual((r["enabled"], r["broadcaster_id"], r["resolved_name"], r["cfg_order"], r["added_by"], r["state"]),
                         (1, "900", "NewBie", 2, "owner", "offline"))
        self.assertEqual(watch.ids_by_login(self.conn)["newbie"], {GTA})  # GTA VI unless picked otherwise
        self.assertTrue(watch.stamp_path(self.cfg).exists())  # tells clips-recorders.path
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "newbie", None, "owner")
        self.assertFalse(ok)
        self.assertIn("already", msg)
        self.assertTrue(watch.lookup(self.conn, self.helix, "newbie")["watched"])

    def test_categories_are_checked_on_twitch(self):
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "newbie", [{"id": "999", "name": "Fake"}], "owner")
        self.assertFalse(ok)
        self.assertIn("unknown Twitch category", msg)
        ok, _ = watch.add(self.conn, self.cfg, self.helix, "newbie", [{"id": MC, "name": "anything"}, GTA], "owner")
        self.assertTrue(ok)
        cats = watch.categories_by_login(self.conn)["newbie"]
        self.assertEqual([(c["id"], c["name"], c["tag"]) for c in cats], [(MC, "Minecraft", "#Minecraft"),
                                                                         (GTA, "Grand Theft Auto VI", "#GTA6")])
        ok, msg = watch.set_categories(self.conn, self.cfg, self.helix, "newbie", [], "owner")
        self.assertFalse(ok)
        self.assertIn("at least one", msg)
        ok, _ = watch.set_categories(self.conn, self.cfg, self.helix, "newbie", [CHAT], "owner")
        self.assertTrue(ok)
        self.assertEqual(watch.ids_by_login(self.conn)["newbie"], {CHAT})
        ok, _ = watch.set_categories(self.conn, self.cfg, self.helix, "nobody", [GTA], "owner")
        self.assertFalse(ok)

    def test_full_list(self):
        saved = watch.MAX_STREAMERS
        watch.MAX_STREAMERS = 2
        try:
            ok, msg = watch.add(self.conn, self.cfg, self.helix, "newbie", None, "owner")
        finally:
            watch.MAX_STREAMERS = saved
        self.assertFalse(ok)
        self.assertIn("full", msg)

    def test_other_games_get_their_own_hashtags(self):
        watch.add(self.conn, self.cfg, self.helix, "newbie", [MC, CHAT], "owner")
        g = watch.game_for(self.conn, self.cfg, MC)
        self.assertEqual((g["short"], g["tags"], g["activity"], g["game"]), ("Minecraft", ["#Minecraft"], "playing Minecraft", True))
        self.assertEqual(g["pool"], self.cfg["posts"]["other_hashtag_pool"])
        self.assertFalse([t for t in g["pool"] if "gta" in t.lower()])
        c = watch.game_for(self.conn, self.cfg, CHAT)
        self.assertEqual((c["activity"], c["game"]), ("streaming in Just Chatting", False))
        self.assertEqual(layout.what_of(c), "the category Just Chatting")
        clip = {"display": "N", "login": "newbie", "duration": 20, "peak_ratio": 3, "peak_unique": 9, "caption_text": "",
                "transcript": "", "chat": []}
        text = posts.build_user_prompt(clip, self.cfg["posts"], [], [], game=c)
        self.assertIn("Twitch category: Just Chatting", text)
        self.assertNotIn("GTA", text)
        self.assertEqual(posts.tags_for("newbie", ["#clips"], self.cfg["posts"], g["tags"]), ["#Minecraft", "#newbie", "#clips"])
        ok, _ = watch.edit_category(self.conn, MC, "MC", "#MinecraftClips", "owner")
        self.assertTrue(ok)
        self.assertEqual(watch.game_for(self.conn, self.cfg, MC)["tags"], ["#MinecraftClips"])
        self.assertEqual(watch.game_for(self.conn, self.cfg, MC)["activity"], "playing MC")
        self.assertFalse(watch.edit_category(self.conn, MC, None, "!!!", "owner")[0])


class RemoveTest(Case):
    def setUp(self):
        super().setUp()
        self.seeded()
        now = time.time()
        for cid, st in (("k1", "ready"), ("k2", "queued"), ("k3", "processing")):
            d = self.root / "candidates" / "2026-11-21" / cid
            d.mkdir(parents=True)
            (d / "portrait.mp4").write_bytes(b"x" * 100)
            self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,created_at) VALUES(?,'kai',?,'short',?,?)",
                              (cid, st, str(d), now))
        self.conn.execute("INSERT INTO posts(candidate_id,login,status) VALUES('k1','kai','approved')")
        (self.root / "raw" / "kai").mkdir(parents=True)
        (self.root / "raw" / "kai" / "seg").write_bytes(b"y" * 10)
        self.conn.execute("INSERT INTO recordings(login,stream_id,started_at) VALUES('kai','s1',?)", (now - 60,))
        self.conn.execute("INSERT INTO channel_prefs(login,mode) VALUES('kai','favorite')")
        self.conn.execute("INSERT INTO eligible_intervals(login,stream_id,game_id,first_obs,last_obs,closed) "
                          "VALUES('kai','s1',?,?,?,0)", (GTA, now - 60, now))
        self.conn.execute("UPDATE channels SET desired_capture=1, live=1 WHERE login='kai'")

    def status(self):
        return dict(self.conn.execute("SELECT id, status FROM candidates").fetchall())

    def test_preview_then_purge_when_nothing_records_or_renders(self):
        prev = watch.removal_preview(self.conn, self.cfg, "kai")
        self.assertEqual((prev["clips"], prev["posts"], prev["in_progress"]), (2, 1, 1))
        self.assertTrue((self.root / "raw" / "kai").exists())  # the preview deletes nothing
        ok, _ = watch.remove(self.conn, self.cfg, "Kai", "owner")
        self.assertTrue(ok)
        r = self.conn.execute("SELECT * FROM channels WHERE login='kai'").fetchone()
        self.assertEqual((r["enabled"], r["desired_capture"]), (0, 0))
        self.assertEqual(self.status(), {"k1": "removed", "k2": "removed", "k3": "processing"})  # off the lists at once
        self.assertEqual(self.conn.execute("SELECT status FROM posts WHERE candidate_id='k1'").fetchone()[0], "removed")
        self.assertTrue((self.root / "candidates" / "2026-11-21" / "k1").exists())  # files go with the purge
        self.assertEqual(self.conn.execute("SELECT closed, close_reason FROM eligible_intervals").fetchone()[:],
                         (1, "removed"))
        self.assertEqual(watch.finish_removals(self.conn, self.cfg), [])  # still recording
        self.conn.execute("UPDATE recordings SET ended_at=? WHERE login='kai'", (time.time(),))
        self.assertEqual(watch.finish_removals(self.conn, self.cfg), [])  # still rendering k3
        self.assertTrue((self.root / "raw" / "kai").exists())
        self.conn.execute("UPDATE candidates SET status='ready' WHERE id='k3'")
        done = watch.finish_removals(self.conn, self.cfg)
        self.assertEqual([d["login"] for d in done], ["kai"])
        self.assertEqual(set(self.status().values()), {"removed"})
        self.assertFalse((self.root / "raw" / "kai").exists())
        for cid in ("k1", "k2", "k3"):
            self.assertFalse((self.root / "candidates" / "2026-11-21" / cid).exists())
        self.assertEqual(self.conn.execute("SELECT status FROM posts WHERE candidate_id='k1'").fetchone()[0], "removed")
        self.assertIsNone(self.conn.execute("SELECT 1 FROM channel_prefs WHERE login='kai'").fetchone())
        self.assertIsNotNone(self.conn.execute("SELECT purged_at FROM channels WHERE login='kai'").fetchone()[0])
        self.assertEqual(watch.pending_removals(self.conn), [])
        self.assertEqual(watch.finish_removals(self.conn, self.cfg), [])

    def test_left_over_recording_row_does_not_block_forever(self):
        watch.remove(self.conn, self.cfg, "kai", "owner")
        self.conn.execute("UPDATE candidates SET status='ready' WHERE id='k3'")
        later = time.time() + watch.REMOVE_WAIT_S + 1
        self.assertEqual([d["login"] for d in watch.finish_removals(self.conn, self.cfg, now=later)], ["kai"])

    def test_add_again_starts_fresh(self):
        watch.remove(self.conn, self.cfg, "kai", "owner")
        self.helix.users_["kai"] = {"id": "77", "login": "kai", "display_name": "Kai"}
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "kai", None, "owner")
        self.assertFalse(ok)  # its purge has not finished
        self.assertIn("still being removed", msg)
        self.conn.execute("UPDATE recordings SET ended_at=? WHERE login='kai'", (time.time(),))
        self.conn.execute("UPDATE candidates SET status='ready' WHERE id='k3'")
        watch.finish_removals(self.conn, self.cfg)
        self.assertTrue(watch.lookup(self.conn, self.helix, "kai")["removed_before"])
        ok, msg = watch.add(self.conn, self.cfg, self.helix, "kai", None, "owner")
        self.assertTrue(ok, msg)
        r = self.conn.execute("SELECT * FROM channels WHERE login='kai'").fetchone()
        self.assertEqual((r["enabled"], r["removed_at"], r["purged_at"], r["desired_capture"], r["live"]), (1, None, None, 0, 0))
        self.assertEqual(set(self.status().values()), {"removed"})  # old clips stay removed

    def test_unknown_streamer(self):
        self.assertFalse(watch.remove(self.conn, self.cfg, "nobody", "owner")[0])
        self.assertIsNone(watch.removal_preview(self.conn, self.cfg, "nobody"))


class EligibilityTest(Case):
    def obs(self, t, game, stream="s1"):
        return Observation(t=t, ok=True, live=True, stream_id=stream, game_id=game)

    def test_several_categories_and_switching_between_them(self):
        ids = {GTA, MC}
        self.assertEqual(eligibility.classify(self.obs(0, MC), ids), "eligible")
        self.assertEqual(eligibility.classify(self.obs(0, CHAT), ids), "other_category")
        self.assertEqual(eligibility.classify(self.obs(0, GTA), GTA), "eligible")  # one id still works
        a = eligibility.apply_observation(self.conn, "kai", self.obs(0, GTA), ids, None, None)
        self.assertEqual(eligibility.apply_observation(self.conn, "kai", self.obs(20, GTA), ids, 0, None), a)
        b = eligibility.apply_observation(self.conn, "kai", self.obs(40, MC), ids, 20, None)
        self.assertNotEqual(a, b)
        rows = self.conn.execute("SELECT * FROM eligible_intervals ORDER BY id").fetchall()
        self.assertEqual((rows[0]["closed"], rows[0]["close_reason"], rows[0]["game_id"]), (1, "category_change", GTA))
        self.assertEqual((rows[1]["closed"], rows[1]["prev_kind"], rows[1]["game_id"]), (0, "category", MC))
        # the switch trims both edges by the margin, as any game change does
        self.assertEqual(eligibility.verified_span(rows[0], 5.0), (0.0, 15.0))
        self.assertEqual(eligibility.verified_span(rows[1], 5.0)[0], 45.0)
        self.assertIsNone(eligibility.apply_observation(self.conn, "kai", self.obs(60, CHAT), ids, 40, None))


if __name__ == "__main__":
    unittest.main()
