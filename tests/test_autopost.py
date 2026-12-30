"""Posting while away: settings, when the owner counts as away, the auto-pick and publishing."""

import json
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock
from pathlib import Path

from streamclips import autopost, config, db, posts, publish

try:
    from zoneinfo import ZoneInfo

    TZ = ZoneInfo("America/Los_Angeles")
    HAVE_TZ = True
except Exception:  # no time zone database (Windows without tzdata)
    HAVE_TZ = False


SLOTS = ["12:00", "16:00", "19:00", "21:30"]  # posts.slots defaults


def at(day: str, hm: str) -> float:
    return datetime.strptime(f"{day} {hm}", "%Y-%m-%d %H:%M").replace(tzinfo=TZ).timestamp()


class FakeDT(datetime):
    """posts.set_status plans slots from datetime.now(): the test's clock instead."""
    t = 0.0

    @classmethod
    def now(cls, tz=None):
        return datetime.fromtimestamp(cls.t, tz)


@unittest.skipUnless(HAVE_TZ, "no time zone database")
class AutopostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        cfg = config.load("/nonexistent.toml")
        cfg["paths"].update(state_db=str(self.root / "state.db"), media_root=str(self.root),
                            log_dir=str(self.root / "nolog"))
        cfg["run"]["timezone"] = "America/Los_Angeles"
        cfg["safety"]["enabled"] = False  # needs the model; tests/test_safety.py covers it
        self.cfg = cfg
        self.svc = posts.PostService(cfg)
        self.conn = self.svc.conn

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def draft(self, cid, login, score, created, transcript="what a play", flags=None, video=True, purged=False):
        d = self.root / cid
        d.mkdir()
        (d / "evidence.json").write_text(json.dumps({"transcript": transcript}))
        if video:
            (d / "portrait.mp4").write_bytes(b"x")
        self.conn.execute("INSERT INTO candidates(id,login,status,preset,dir,flags,created_at,purged_at) "
                          "VALUES(?,?,'ready','short',?,?,?,?)",
                          (cid, login, str(d), json.dumps(flags or []), created, created if purged else None))
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,status_at,score) "
                          "VALUES(?,?,?,?,'draft','model',?,?)", (cid, login, created, created, created, score))

    def pick(self, t):
        FakeDT.t = t
        with mock.patch.object(posts, "datetime", FakeDT):
            return self.svc.autopick_if_due(t)

    def decide(self, t, cid="decided", status="rejected", by="owner"):
        self.conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,status_at) "
                          "VALUES(?,?,?,?,?,?,?)", (cid, "someone", t, t, status, by, t))

    # -- settings ------------------------------------------------------------------------
    def test_defaults_are_off_and_bad_input_is_refused(self):
        self.assertEqual(autopost.settings(self.conn)["mode"], "off")
        ok, msg = autopost.save(self.conn, {"mode": "away", "per_day": 9, "platforms": ["instagram"]}, SLOTS, "owner")
        self.assertFalse(ok)
        self.assertIn("1 to 8", msg)
        ok, _ = autopost.save(self.conn, {"mode": "away", "per_day": 3, "platforms": []}, SLOTS, "owner")
        self.assertFalse(ok)
        ok, _ = autopost.save(self.conn, {"mode": "always", "per_day": 3, "pick_at": "25:00",
                                          "platforms": ["instagram"]}, SLOTS, "owner")
        self.assertFalse(ok)
        ok, _ = autopost.save(self.conn, {"mode": "away", "per_day": 3, "pick_at": "09:30", "away_after_h": 12,
                                          "platforms": ["facebook", "instagram"]}, SLOTS, "owner")
        self.assertTrue(ok)
        s = autopost.settings(self.conn)
        self.assertEqual((s["per_day"], s["pick_at"], s["away_after_h"], s["platforms"], s["times"]),
                         (3, "09:30", 12, ["instagram", "facebook"], ["12:00", "16:00", "19:00"]))

    def test_own_time_for_each_clip(self):
        base = {"mode": "always", "per_day": 3, "pick_at": "08:00", "platforms": ["instagram"]}
        ok, msg = autopost.save(self.conn, dict(base, times=["18:00", "09:00", "13:30"]), SLOTS, "owner", 120)
        self.assertTrue(ok, msg)
        self.assertEqual(autopost.settings(self.conn)["times"], ["09:00", "13:30", "18:00"])  # sorted
        for times, why in ((["09:00", "13:30"], "each of the 3"), (["09:00", "09:00", "13:00"], "its own"),
                           (["09:00", "10:00", "18:00"], "120 minutes"), (["9:00", "13:30", "18:00"], "HH:MM"),
                           (["07:30", "13:30", "18:00"], "before the first")):
            ok, msg = autopost.save(self.conn, dict(base, times=times), SLOTS, "owner", 120)
            self.assertFalse(ok, times)
            self.assertIn(why, msg)
        ok, _ = autopost.save(self.conn, dict(base, per_day=5, times=["09:00", "12:00", "15:00", "18:00", "21:00"]),
                              SLOTS, "owner", 120)
        self.assertTrue(ok)  # more clips than usual slots
        # saved before there were times: the first per_day usual slots
        db.meta_set(self.conn, "autopost", {"mode": "away", "per_day": 2})
        self.assertEqual(autopost.times(autopost.settings(self.conn), SLOTS), ["12:00", "16:00"])

    def test_plans_take_the_own_times_while_on(self):
        now = at("2026-12-02", "08:00")
        autopost.save(self.conn, {"mode": "away", "per_day": 2, "pick_at": "07:00", "away_after_h": 12,
                                  "times": ["09:15", "14:45"], "platforms": ["instagram"]}, SLOTS, "owner")
        self.decide(now - 3600)  # here
        self.assertEqual(autopost.plan_slots(self.conn, SLOTS, "auto", now), SLOTS)
        self.decide(now - 13 * 3600, "old")
        self.conn.execute("DELETE FROM posts WHERE candidate_id='decided'")
        self.assertEqual(autopost.plan_slots(self.conn, SLOTS, "auto", now), ["09:15", "14:45"])  # away
        self.assertEqual(autopost.plan_slots(self.conn, SLOTS, "owner", now), SLOTS)  # back: as usual

    # -- away ------------------------------------------------------------------------------
    def test_only_owner_decisions_count(self):
        now = at("2026-12-02", "12:00")
        autopost.save(self.conn, {"mode": "away", "away_after_h": 24, "platforms": ["instagram"]}, SLOTS, "owner")
        self.decide(now - 30 * 3600)
        self.decide(now - 3600, "m1", "draft", "model")  # the caption model
        self.decide(now - 1800, "a1", "auto_picked", "auto")  # the auto-pick
        self.decide(now - 900, "p1", "posted", "meta")  # Meta's numbers
        st = autopost.state(self.conn, now)
        self.assertTrue(st["away"])
        self.assertTrue(st["on"])
        self.assertEqual(autopost.auto_mode(st, self.cfg, "instagram"), "all")
        self.assertEqual(autopost.auto_mode(st, self.cfg, "facebook"), "off")  # not chosen: the config's
        self.decide(now - 600, "d2", "approved", "owner")
        st = autopost.state(self.conn, now)
        self.assertFalse(st["away"])
        self.assertFalse(st["on"])
        self.assertEqual(autopost.modes(self.conn, self.cfg, now), {"instagram": "off", "facebook": "off"})

    def test_always_is_on_while_the_owner_is_here(self):
        now = time.time()
        self.decide(now - 60)
        autopost.save(self.conn, {"mode": "always", "platforms": ["instagram", "facebook"]}, SLOTS, "owner")
        self.assertEqual(autopost.modes(self.conn, self.cfg, now), {"instagram": "all", "facebook": "all"})

    # -- auto-pick -------------------------------------------------------------------------
    def test_away_pick_runs_early_tops_up_to_per_day_and_skips_unsafe_clips(self):
        day = "2026-12-02"
        t0 = at(day, "03:00")
        self.draft("best", "kaicenat", 9.0, t0)
        self.draft("slur", "jynxzi", 8.9, t0, transcript="bro you're a retard")
        self.draft("raid", "ludwig", 8.8, t0, flags=["raid"])
        self.draft("gone", "ohnepixel", 8.7, t0, video=False)
        self.draft("purged", "zackrawrr", 8.6, t0, purged=True)
        self.draft("ok1", "ishowspeed", 7.0, t0)
        self.draft("ok2", "kaicenat", 6.5, t0)
        self.draft("ok3", "caseoh_", 5.0, t0)
        autopost.save(self.conn, {"mode": "always", "per_day": 3, "pick_at": "10:00",
                                  "platforms": ["instagram", "facebook"]}, SLOTS, "owner")
        self.assertEqual(self.pick(at(day, "09:59")), [])
        picked = self.pick(at(day, "10:01"))
        self.assertEqual(picked, ["best", "ok1", "ok3"])  # different streamers first
        rows = {r["candidate_id"]: dict(r) for r in self.conn.execute(
            "SELECT candidate_id, status, status_by, plan_day, slot FROM posts WHERE status='auto_picked'")}
        self.assertEqual(sorted(rows), ["best", "ok1", "ok3"])
        self.assertTrue(all(r["status_by"] == "auto" for r in rows.values()))
        self.assertEqual(sorted(r["slot"] for r in rows.values()), ["12:00", "16:00", "19:00"])

    def test_away_pick_plans_each_clip_at_its_own_time(self):
        day = "2026-12-02"
        t0 = at(day, "03:00")
        for i, login in enumerate(["a", "b", "c"]):
            self.draft(f"c{i}", login, 9.0 - i, t0)
        autopost.save(self.conn, {"mode": "always", "per_day": 3, "pick_at": "08:30",
                                  "times": ["09:00", "13:00", "20:15"], "platforms": ["instagram"]}, SLOTS, "owner")
        self.assertEqual(len(self.pick(at(day, "08:31"))), 3)
        got = sorted((r["plan_day"], r["slot"]) for r in self.conn.execute(
            "SELECT plan_day, slot FROM posts WHERE status='auto_picked'"))
        self.assertEqual(got, [(day, "09:00"), (day, "13:00"), (day, "20:15")])
        self.assertEqual(self.pick(at(day, "12:00")), [])  # once a day

    def test_regular_pick_then_away_tops_up_the_same_day(self):
        day = "2026-12-02"
        t0 = at(day, "03:00")
        for i, login in enumerate(["a", "b", "c", "d"]):
            self.draft(f"c{i}", login, 9.0 - i, t0)
        # here: the regular 18:00 pick to posts.min_per_day (2)
        self.decide(at(day, "08:00"))
        autopost.save(self.conn, {"mode": "away", "per_day": 3, "away_after_h": 12,
                                  "platforms": ["instagram"]}, SLOTS, "owner")
        self.assertEqual(self.pick(at(day, "17:00")), [])
        self.assertEqual(len(self.pick(at(day, "18:01"))), 2)
        self.assertEqual(self.pick(at(day, "19:00")), [])
        # 12 h after the last decision the target is 3: one more today
        self.assertEqual(self.pick(at(day, "20:05")), ["c2"])

    def test_off_keeps_the_old_pick(self):
        day = "2026-12-02"
        t0 = at(day, "03:00")
        self.draft("slur", "jynxzi", 9.0, t0, transcript="retarded")
        self.draft("ok", "kaicenat", 5.0, t0)
        self.draft("ok2", "ludwig", 4.0, t0)
        self.assertEqual(self.pick(at(day, "12:00")), [])
        self.assertEqual(sorted(self.pick(at(day, "18:00"))), ["ok", "slur"])
        self.assertEqual(db.meta_get(self.conn, "posts_autopick_day"), {"day": day, "target": 2})

    def test_old_day_marker_still_counts(self):
        day = "2026-12-02"
        self.draft("ok", "kaicenat", 5.0, at(day, "03:00"))
        db.meta_set(self.conn, "posts_autopick_day", day)
        self.assertEqual(self.pick(at(day, "18:30")), [])

    # -- publishing ------------------------------------------------------------------------
    def test_due_and_pending_follow_the_mode(self):
        now = datetime.fromtimestamp(at("2026-12-02", "12:05"), TZ)
        row = {"candidate_id": "x", "status": "auto_picked", "planned_as": None, "plan_day": "2026-12-02",
               "slot": "12:00", "posted": "{}"}
        pcfg = dict(self.cfg["instagram"])
        self.assertEqual(publish.due([row], now, pcfg, 0, "instagram"), (None, ""))
        self.assertEqual(publish.due([row], now, dict(pcfg, auto_publish="all"), 0, "instagram")[1], "auto")
        self.cfg["instagram"]["enabled"] = True
        self.cfg["instagram"]["token_path"] = str(self.root / "ig.json")
        (self.root / "ig.json").write_text("{}")
        self.assertEqual(publish.pending(self.cfg, row, now.timestamp()), [])
        self.assertEqual(publish.pending(self.cfg, row, now.timestamp(), {"instagram": "all", "facebook": "off"}),
                         ["instagram"])


if __name__ == "__main__":
    unittest.main()
