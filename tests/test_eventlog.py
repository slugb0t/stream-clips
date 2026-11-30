"""Recent events in plain words (eventlog.py) and the streamer profiles (profiles.py): one row per
hour for chat spikes with what became of each clip, disk clean-ups folded into the retention run,
routine rows hidden, links to deleted clips dropped, and avatars, followers and the last week."""

import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from streamclips import config, db, eventlog, profiles


def ts(t, fmt="%Y-%m-%d %H:%M"):
    return datetime.fromtimestamp(t).strftime(fmt)


class EventlogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config.load("/nonexistent.toml")
        self.conn = db.connect(str(Path(self.tmp.name) / "state.db"))
        db.init(self.conn)
        # the top of an hour, so the rows below stay in one hour
        self.t0 = (time.time() // 3600) * 3600 - 7200

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def ev(self, dt, kind, login=None, detail=None):
        self.conn.execute("INSERT INTO events(t, login, kind, detail) VALUES(?,?,?,?)",
                          (self.t0 + dt, login, kind, detail if isinstance(detail, str) or detail is None else json.dumps(detail)))

    def cand(self, cid, login, status, reason=None, d="/x"):
        self.conn.execute("INSERT INTO candidates(id, login, status, status_reason, dir, created_at) VALUES(?,?,?,?,?,?)",
                          (cid, login, status, reason, d, self.t0))

    def test_describe_says_it_in_plain_words(self):
        e = eventlog.describe("record_stop", "kai", {"reason": "endlist", "bytes": 32.2e9})
        self.assertEqual((e["title"], e["text"]), ("Recording stopped", "Stream ended. 32.2 GB recorded."))
        e = eventlog.describe("candidate", "kai", {"id": "kai-1", "ratio": 3.926, "flags": ["raid"]})
        self.assertIn("3.9x faster than normal, during a raid", e["text"])
        e = eventlog.describe("cleanup", "", {"clips": 0, "source_only": 3})
        self.assertEqual(e["text"], "Deleted render files of 3 clips.")
        e = eventlog.describe("service_start", "", "worker")
        self.assertTrue(e["routine"])
        e = eventlog.describe("something_new", "kai", {"a": 1})
        self.assertTrue(e["title"])  # unknown kinds still get a row

    def test_spikes_are_one_row_per_hour_with_each_outcome(self):
        self.cand("kai-1", "kai", "ready")
        self.cand("kai-2", "kai", "deferred", "budget_channel_hour")
        self.cand("amy-1", "amy", "deferred", "flag_raid")
        self.cand("amy-2", "amy", "ready", d=None)  # not made into files: no link
        for i, (cid, login, r) in enumerate([("kai-1", "kai", 5.04), ("kai-2", "kai", 3.0), ("amy-1", "amy", 9.5),
                                             ("amy-2", "amy", 4.0), ("gone-1", "kai", 2.0)]):
            self.ev(60 + i, "candidate", login, {"id": cid, "ratio": r, "flags": []})
        self.ev(4000, "candidate", "kai", {"id": "kai-1", "ratio": 2.0, "flags": []})  # the next hour
        out = eventlog.recent(self.conn, self.cfg, ts)
        rows = [i for i in out["items"] if i["kind"] == "candidate"]
        self.assertEqual(len(rows), 2)
        first = rows[1]
        self.assertEqual(first["title"], "5 chat spikes found")
        self.assertEqual([c["outcome"] for c in first["children"]], ["gone", "made", "flagged", "budget", "made"])
        self.assertIn("Biggest: 9.5x", first["text"])
        self.assertEqual([c["link"] for c in first["children"]], ["", "/c/amy-2", "/c/amy-1", "/c/kai-2", "/p/kai-1"])
        self.assertEqual({l["login"]: l["n"] for l in first["logins"]}, {"kai": 3, "amy": 2})
        self.assertEqual(rows[0]["link"], "/p/kai-1")  # one spike: the row opens it
        self.assertEqual(out["groups"][0]["key"], "clips")
        self.assertEqual(out["groups"][0]["n_24h"], 2)
        self.assertIn("made", out["outcomes"])

    def test_clean_up_folds_into_retention_and_routine_hides(self):
        self.ev(10, "cleanup", None, {"clips": 1, "source_only": 2})
        self.ev(10.1, "retention", None, {"aged": 5, "quota": 0, "bytes": 2e9, "raw_gb": 100, "derived_gb": 80,
                                          "cleanup": {"clips": 1, "source_only": 2, "bytes": 1e9, "by_reason": {}}})
        self.ev(20, "service_start", None, "worker")
        self.ev(30, "deploy", None, "abc123")
        out = eventlog.recent(self.conn, self.cfg, ts)
        self.assertEqual([i["kind"] for i in out["items"]], ["deploy"])
        self.assertEqual(out["hidden_routine"], 2)
        out = eventlog.recent(self.conn, self.cfg, ts, routine=True)
        kinds = [i["kind"] for i in out["items"]]
        self.assertEqual(kinds, ["deploy", "service_start", "retention"])  # the cleanup row is inside retention
        ret = out["items"][2]
        self.assertEqual(ret["title"], "Freed 3.0 GB")
        self.assertIn("5 recording pieces older than", ret["text"])
        self.assertEqual(len(eventlog.recent(self.conn, self.cfg, ts, routine=True, group="system")["items"]), 2)

    def test_quota_deletes_are_worth_a_look(self):
        self.ev(10, "retention", None, {"aged": 0, "quota": 4, "bytes": 1e9, "raw_gb": 400, "derived_gb": 80})
        out = eventlog.recent(self.conn, self.cfg, ts)
        self.assertEqual((out["items"][0]["tone"], out["items"][0]["routine"]), ("warning", False))

    def test_links_to_removed_clips_are_dropped(self):
        self.ev(10, "clip_edited", "kai", {"id": "kai-9"})
        out = eventlog.recent(self.conn, self.cfg, ts)
        self.assertEqual(out["items"][0]["link"], "")

    def test_glossary_uses_the_server_settings(self):
        g = {x["term"]: x["text"] for x in eventlog.glossary(self.cfg)}
        self.assertIn(str(self.cfg["retention"]["raw_max_age_h"]), g["Retention"])
        self.assertIn(str(self.cfg["capture"]["max_recordings"]), g["Recording slot"])


class ProfilesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(str(Path(self.tmp.name) / "state.db"))
        db.init(self.conn)
        profiles._cache.clear()
        for i, login in enumerate(["kai", "amy", "old"]):
            self.conn.execute("INSERT INTO channels(login, cfg_order, enabled, broadcaster_id) VALUES(?,?,?,?)",
                              (login, i, 0 if login == "old" else 1, f"id-{login}"))

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    class Helix:
        def __init__(self):
            self.user_calls, self.follower_calls, self.fail = [], 0, False

        def users(self, logins):
            self.user_calls.append(list(logins))
            return [{"login": l, "id": f"id-{l}", "display_name": l.title(), "profile_image_url": f"https://img/{l}.png",
                     "broadcaster_type": "partner" if l == "kai" else ""} for l in logins]

        def _get(self, path, params):
            self.follower_calls += 1
            if self.fail:
                raise OSError("down")
            return {"total": 1000 if dict(params)["broadcaster_id"] == "id-kai" else 5}

    def test_refresh_fetches_only_what_is_stale(self):
        h = self.Helix()
        now = 1_800_000_000.0
        out = profiles.refresh(self.conn, h, now)
        self.assertEqual((out["users"], out["followers"], h.user_calls), (2, 2, [["kai", "amy"]]))  # not the disabled one
        out = profiles.refresh(self.conn, h, now + 600)
        self.assertEqual((out["users"], out["followers"], len(h.user_calls), h.follower_calls), (0, 0, 1, 2))
        h.fail = True
        out = profiles.refresh(self.conn, h, now + 7 * 3600)
        self.assertEqual(out["error"], "OSError")
        self.assertEqual(db.meta_get(self.conn, "followers")["kai"]["n"], 1000)  # the last count stays

    def test_view_has_the_avatar_followers_and_last_week(self):
        now = time.time()
        profiles.refresh(self.conn, self.Helix(), now)
        for t, v in ((now - 7200, 100), (now - 3600, 300)):
            self.conn.execute("INSERT INTO observations(login, t, ok, live, stream_id, viewers) VALUES('kai',?,1,1,'s1',?)", (t, v))
        self.conn.execute("UPDATE channels SET live=1, started_at=? WHERE login='amy'", (now - 600,))
        v = profiles.view(self.conn, now=now)
        self.assertEqual(set(v), {"kai", "amy"})
        k = v["kai"]
        self.assertEqual((k["avatar"], k["partner"], k["followers"], k["hours_7d"], k["streams_7d"], k["peak_viewers_7d"]),
                         ("https://img/kai.png", "partner", 1000, 1.0, 1, 300))
        self.assertEqual(k["last_live"], now - 3600)
        self.assertEqual((v["amy"]["live_since"], v["amy"]["last_live"]), (now - 600, now))


if __name__ == "__main__":
    unittest.main()
