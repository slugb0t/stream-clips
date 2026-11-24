import copy
import json
import random
import sqlite3
import tempfile
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from streamclips import db, eligibility  # noqa: E402
from streamclips.captions import build_cues  # noqa: E402
from streamclips.config import DEFAULTS, behaviour_hash  # noqa: E402
from streamclips.detector import Detector, boundaries  # noqa: E402
from streamclips.eligibility import Observation  # noqa: E402
from streamclips.media import Seg, covering_run, runs  # noqa: E402


def feed(det, msgs, until):
    out = []
    for t, s in msgs:
        det.add(t, s)
        out += det.evaluate(t - 3)
    out += det.evaluate(until)
    return out


def background(t0, t1, rate, rng, senders=200):
    t, msgs = t0, []
    while t < t1:
        t += rng.expovariate(rate)
        msgs.append((t, f"u{rng.randrange(senders)}"))
    return msgs


class DetectorTest(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(DEFAULTS["detect"])
        self.rng = random.Random(1)

    def test_spike_detected_with_onset_peak_end(self):
        msgs = background(0, 600, 2.0, self.rng)
        burst = [(400 + i * 0.05, f"b{i}") for i in range(300)]  # 300 distinct chatters over 15 s
        msgs = sorted(msgs + burst)
        events = feed(Detector(self.cfg), msgs, 700)
        self.assertEqual(len(events), 1)
        e = events[0]
        self.assertTrue(395 <= e.onset <= 402, e.onset)
        self.assertTrue(400 <= e.peak <= 416, e.peak)
        self.assertGreater(e.end, e.peak - 5)
        self.assertGreater(e.peak_ratio, 3)

    def test_no_trigger_during_warmup(self):
        msgs = sorted(background(0, 300, 2.0, self.rng) + [(60 + i * 0.05, f"b{i}") for i in range(300)])
        self.assertEqual(feed(Detector(self.cfg), msgs, 400), [])

    def test_single_spammer_is_capped(self):
        msgs = sorted(background(0, 600, 2.0, self.rng) + [(400 + i * 0.02, "spammer") for i in range(500)])
        self.assertEqual(feed(Detector(self.cfg), msgs, 700), [])

    def test_close_spikes_merge(self):
        msgs = background(0, 700, 2.0, self.rng)
        b1 = [(400 + i * 0.05, f"a{i}") for i in range(200)]
        b2 = [(432 + i * 0.05, f"c{i}") for i in range(200)]
        events = feed(Detector(self.cfg), sorted(msgs + b1 + b2), 800)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].merged, 1)

    def test_far_spikes_are_separate(self):
        msgs = background(0, 900, 2.0, self.rng)
        b1 = [(400 + i * 0.05, f"a{i}") for i in range(200)]
        b2 = [(650 + i * 0.05, f"c{i}") for i in range(200)]
        self.assertEqual(len(feed(Detector(self.cfg), sorted(msgs + b1 + b2), 1000)), 2)

    def test_raid_flag(self):
        det = Detector(self.cfg)
        msgs = sorted(background(0, 600, 2.0, self.rng) + [(400 + i * 0.05, f"r{i}") for i in range(300)])
        out = []
        for t, s in msgs:
            if t >= 399 and not det.suppress:
                det.notice(399, "raid")
            det.add(t, s)
            out += det.evaluate(t - 3)
        out += det.evaluate(700)
        self.assertEqual(len(out), 1)
        self.assertIn("raid", out[0].flags)

    def test_channels_have_independent_baselines(self):
        big, small = Detector(self.cfg), Detector(self.cfg)
        big_msgs = sorted(background(0, 600, 40.0, self.rng, 5000) + [(400 + i * 0.01, f"x{i}") for i in range(2500)])
        small_msgs = sorted(background(0, 600, 0.5, self.rng, 50) + [(450 + i * 0.3, f"y{i}") for i in range(30)])
        self.assertEqual(len(feed(big, big_msgs, 700)), 1)
        self.assertEqual(len(feed(small, small_msgs, 700)), 1)

    def test_boundaries_include_setup_and_cap(self):
        s, e = boundaries(100, 108, 120, 25, 15, 20, 60)
        self.assertEqual(s, 75)
        self.assertEqual(e, 123)
        s, e = boundaries(100, 150, 160, 25, 15, 20, 60)
        self.assertLessEqual(e - s, 60)
        self.assertGreaterEqual(e, 155)
        self.assertLessEqual(s, 95)


class EligibilityTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        db.init(self.conn)

    def obs(self, t, game, live=True, sid="s1"):
        return Observation(t=t, ok=True, live=live, stream_id=sid if live else None, game_id=game)

    def test_enter_leave_return(self):
        c, L, cat = self.conn, "ch", "GTA6"
        prev_t, prev_kind = None, None
        seq = [(0, "OTHER"), (20, "GTA6"), (40, "GTA6"), (60, "OTHER"), (80, "GTA6"), (100, "GTA6"), (120, None)]
        for t, g in seq:
            o = self.obs(t, g, live=g is not None)
            eligibility.apply_observation(c, L, o, cat, prev_t, prev_kind)
            prev_t = t
            prev_kind = eligibility.classify(o, cat)
            prev_kind = "other_category" if prev_kind == "other_category" else ("offline" if prev_kind == "offline" else None)
        ivs = c.execute("SELECT * FROM eligible_intervals ORDER BY id").fetchall()
        self.assertEqual(len(ivs), 2)
        self.assertEqual((ivs[0]["first_obs"], ivs[0]["last_obs"], ivs[0]["close_reason"]), (20, 40, "category_change"))
        self.assertEqual(ivs[0]["prev_kind"], "category")
        self.assertEqual((ivs[1]["first_obs"], ivs[1]["last_obs"], ivs[1]["close_reason"]), (80, 100, "offline"))
        span0 = eligibility.verified_span(ivs[0], 10)
        self.assertEqual(span0, (30, 30))  # 20 s interval minus two category-change margins
        span1 = eligibility.verified_span(ivs[1], 10)
        self.assertEqual(span1, (90, 100))  # entry by category change, exit by going offline

    def test_gta5_never_eligible_and_unknown_does_not_extend(self):
        c = self.conn
        eligibility.apply_observation(c, "ch", self.obs(0, "GTA5"), "GTA6", None, None)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM eligible_intervals").fetchone()[0], 0)
        eligibility.apply_observation(c, "ch", self.obs(20, "GTA6"), "GTA6", 0, "other_category")
        eligibility.apply_observation(c, "ch", Observation(t=40, ok=False), "GTA6", 20, None)
        iv = c.execute("SELECT * FROM eligible_intervals").fetchone()
        self.assertEqual(iv["last_obs"], 20)
        self.assertEqual(iv["closed"], 0)

    def test_no_category_id_means_nothing_eligible(self):
        eligibility.apply_observation(self.conn, "ch", self.obs(0, "GTA6"), None, None, None)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM eligible_intervals").fetchone()[0], 0)

    def test_clamp(self):
        self.assertEqual(eligibility.clamp(10, 70, (30, 100)), (30, 70))
        self.assertIsNone(eligibility.clamp(10, 20, (30, 100)))

    def test_admit_fair_no_preemption(self):
        order = {"a": 0, "b": 1, "c": 2}
        desired, waiting = eligibility.admit(["a", "b", "c"], {"c"}, 2, {"a": 500, "b": 10, "c": 9000}, order)
        self.assertEqual(desired, {"c", "b"})
        self.assertEqual(waiting, ["a"])


class MediaTest(unittest.TestCase):
    def test_runs_split_on_gap(self):
        segs = [Seg("x.ts", 0, t, 2.0, 0, 1) for t in (0, 2, 4, 10, 12)]
        rs = runs(segs, 0.6)
        self.assertEqual([len(r) for r in rs], [3, 2])
        self.assertEqual(covering_run(segs, 11, 0.6)[0].pdt, 10)
        self.assertIsNone(covering_run(segs, 7.5, 0.6))


class CaptionTest(unittest.TestCase):
    def test_cues_chunk_and_relative(self):
        words = [{"start": 10 + i * 0.3, "end": 10.25 + i * 0.3, "word": f" w{i}"} for i in range(10)]
        cues = build_cues(words, 10.0, 20.0, max_words=4)
        self.assertEqual(cues[0][0], 0.0)
        self.assertTrue(all(len(c[2].split()) <= 4 for c in cues))
        self.assertEqual(sum(len(c[2].split()) for c in cues), 10)


class ConfigTest(unittest.TestCase):
    def test_hash_ignores_client_id(self):
        a = {"twitch": {"client_id": "x"}, "detect": {"window_s": 10}}
        b = {"twitch": {"client_id": "y"}, "detect": {"window_s": 10}}
        self.assertEqual(behaviour_hash(a), behaviour_hash(b))
        b["detect"]["window_s"] = 11
        self.assertNotEqual(behaviour_hash(a), behaviour_hash(b))


class ChatResumeTest(unittest.TestCase):
    """Short restarts must not cost the detector its baseline (no second 120 s warm-up)."""

    def setUp(self):
        try:
            from streamclips import chat
        except ImportError:
            self.skipTest("websockets not installed")
        self.chat = chat
        self.tmp = Path(tempfile.mkdtemp())

    def test_archive_tail_reads_back_across_blocks(self):
        p = self.tmp / "a.jsonl"
        ts = [1000.0 + i * 0.1 for i in range(30000)]  # about 3 MB, several 1 MB blocks
        with open(p, "w") as fh:
            for i, t in enumerate(ts):
                fh.write(json.dumps({"t": t, "u": str(i % 50), "n": "x", "m": "y" * 60}) + "\n")
        got = self.chat._archive_tail(p, 3500.0)
        want = [t for t in ts if t >= 3500.0]
        self.assertEqual(len(got), len(want))
        self.assertEqual(got[0]["t"], want[0])

    def test_restart_primes_from_archive(self):
        cfg = copy.deepcopy(DEFAULTS)
        cfg["paths"]["media_root"] = str(self.tmp)
        conn = db.connect(str(self.tmp / "s.db"))
        db.init(conn)

        class Coll:
            pass

        coll = Coll()
        coll.cfg, coll.conn, coll.ignore = cfg, conn, set()
        T = 10000.0
        path = self.tmp / "chat" / "ch" / "s.jsonl"
        path.parent.mkdir(parents=True)
        rnd = random.Random(1)
        with open(path, "w") as fh:  # 400 s of steady chat, then the old process died at T
            t = T - 400
            while t < T:
                t += rnd.expovariate(3)
                fh.write(json.dumps({"t": round(t, 3), "u": str(rnd.randrange(80)), "n": "v"}) + "\n")
        conn.execute("INSERT INTO chat_sessions(login,stream_id,started_at,path) VALUES('ch','s',?,?)", (T - 400, str(path)))
        cc = self.chat.ChannelChat(coll, {"login": "ch", "broadcaster_id": "1", "stream_id": "s"})
        self.assertEqual(cc.gap_reason, "chat_restart")
        cc.open_session(T + 5)
        spike = [(T + 5 + i * 0.05, f"s{i}") for i in range(300)]  # 20 msgs/s from 300 new chatters
        events = feed(cc.det, spike, T + 200)
        self.assertEqual(len(events), 1)
        self.assertLess(events[0].onset, T + 12)
        cold = Detector(cfg["detect"])
        cold.reset(T + 5)
        self.assertEqual(feed(cold, spike, T + 200), [])  # without priming it is still warming up
        reason, length = conn.execute("SELECT reason, t_end - t_start FROM gaps").fetchone()
        self.assertEqual(reason, "chat_restart")
        self.assertLess(length, 6.0)
        self.assertIsNotNone(conn.execute("SELECT ended_at FROM chat_sessions WHERE id=1").fetchone()[0])
        cc.close()

    def _restart_after_spike(self, existing_candidate: bool) -> list:
        import types
        tmp = Path(tempfile.mkdtemp())
        cfg = copy.deepcopy(DEFAULTS)
        cfg["paths"]["media_root"] = str(tmp)
        conn = db.connect(str(tmp / "s.db"))
        db.init(conn)

        class Coll:
            pass

        coll = Coll()
        coll.cfg, coll.conn, coll.ignore, coll.cfg_hash, coll.rev = cfg, conn, set(), "test", "test"
        coll.make_candidate = types.MethodType(self.chat.Collector.make_candidate, coll)
        T = 20000.0
        path = tmp / "chat" / "ch" / "s.jsonl"
        path.parent.mkdir(parents=True)
        rnd = random.Random(2)
        rows = []
        t = T - 400
        while t < T:  # steady chat, plus a burst from T-60 to T-45 that ended before the process died at T
            t += rnd.expovariate(3)
            rows.append({"t": round(t, 3), "u": str(rnd.randrange(80)), "n": "v"})
        rows += [{"t": T - 60 + i * 0.05, "u": f"s{i}", "n": "s"} for i in range(300)]
        rows.sort(key=lambda m: m["t"])
        with open(path, "w") as fh:
            for m in rows:
                fh.write(json.dumps(m) + chr(10))
        conn.execute("INSERT INTO chat_sessions(login,stream_id,started_at,path) VALUES('ch','s',?,?)", (T - 400, str(path)))
        if existing_candidate:
            conn.execute("INSERT INTO candidates(id,login,stream_id,chat_onset,chat_end,status) "
                         "VALUES('old','ch','s',?,?,'ready')", (T - 59.0, T - 40.0))
        cc = self.chat.ChannelChat(coll, {"login": "ch", "broadcaster_id": "1", "stream_id": "s"})
        cc.open_session(T + 3)
        cc.close()
        return [r[0] for r in conn.execute("SELECT id FROM candidates ORDER BY id")]

    def test_restart_recovers_event_the_old_process_never_emitted(self):
        ids = self._restart_after_spike(existing_candidate=False)
        self.assertEqual(len(ids), 1)
        self.assertTrue(ids[0].startswith("ch-s-"))

    def test_restart_does_not_duplicate_existing_candidate(self):
        self.assertEqual(self._restart_after_spike(existing_candidate=True), ["old"])


class FairQueueTest(unittest.TestCase):
    """A busy channel must not starve a quiet one: the worker alternates between channels."""

    def test_round_robin_between_channels(self):
        try:
            from streamclips.worker import Worker
        except ImportError:
            self.skipTest("worker dependencies not installed")

        tmp = Path(tempfile.mkdtemp())
        w = Worker.__new__(Worker)
        w.cfg = copy.deepcopy(DEFAULTS)
        w.conn = db.connect(str(tmp / "s.db"))
        db.init(w.conn)
        w.last_served = {}
        for i, (cid, login, q) in enumerate([("a1", "busy", 1.0), ("a2", "busy", 2.0), ("a3", "busy", 3.0), ("b1", "quiet", 4.0)]):
            w.conn.execute("INSERT INTO candidates(id,login,status,queued_at,created_at) VALUES(?,?,'queued',?,?)",
                           (cid, login, q, q))
        order = []
        clock = 100.0
        while True:
            c = w._pick()
            if c is None:
                break
            order.append(c["id"])
            clock += 1.0
            w.last_served[c["login"]] = clock
            w.conn.execute("UPDATE candidates SET status='ready' WHERE id=?", (c["id"],))
        self.assertEqual(order, ["a1", "b1", "a2", "a3"])


class RenderSizeTest(unittest.TestCase):
    def test_bitrate_ceiling_keeps_every_clip_under_the_limit(self):
        from streamclips import render

        self.assertEqual(render.peak_kbps(30, 95), render.PEAK_KBPS)  # short clips keep the full ceiling
        for dur in (45, 60, 65, 90, 120):
            k = render.peak_kbps(dur, 95)
            worst_mb = ((k + render.AUDIO_KBPS) * dur + k * 2) / 8000  # at the ceiling the whole time, plus the buffer
            self.assertLess(worst_mb, 95, dur)
        self.assertEqual(render.peak_kbps(60, 0), render.PEAK_KBPS)  # 0: no limit
        self.assertIn("11240k", render._venc("h264_nvenc", render.peak_kbps(60, 95)))
        self.assertIn("-maxrate", render._venc("libx264", 9000))


if __name__ == "__main__":
    unittest.main()
