import copy
import json
import random
import sqlite3
import tempfile
import unittest
from pathlib import Path

from streamclips import cuts
from streamclips.config import DEFAULTS, behaviour_hash
from streamclips.replay_cuts import replay


class CutsTest(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(DEFAULTS["clip"], cut_mode="on")

    def select(self, segments=(), **kwargs):
        return cuts.select(0, 60, 25, 30, list(segments), self.cfg, **kwargs)

    def test_shortens_silent_visual_moment_without_requiring_speech(self):
        result = self.select()
        self.assertEqual((result.start, result.end), (15, 38))
        self.assertTrue(result.applied)
        self.assertEqual(result.evidence()["treatment"], "tight-v1")

    def test_shadow_records_same_proposal_without_changing_render(self):
        self.cfg["cut_mode"] = "shadow"
        result = self.select()
        self.assertEqual((result.start, result.end), (0, 60))
        self.assertEqual((result.proposed_start, result.proposed_end), (15, 38))
        self.assertFalse(result.applied)
        self.assertEqual(result.evidence()["treatment"], "baseline")

    def test_default_is_identical_to_baseline(self):
        result = cuts.select(0, 60, 25, 30, [], DEFAULTS["clip"])
        self.assertEqual((result.start, result.end, result.reason), (0, 60, "disabled"))

    def test_completes_intersected_speech_on_both_edges(self):
        result = self.select([{"start": 13, "end": 17}, {"start": 36, "end": 40}])
        self.assertAlmostEqual(result.start, 12.85)
        self.assertAlmostEqual(result.end, 40.3)

    def test_chained_speech_uses_baseline_instead_of_truncating_words(self):
        result = self.select([{"start": 12, "end": 16}, {"start": 7, "end": 13}])
        self.assertEqual((result.start, result.end), (0, 60))
        self.assertEqual(result.reason, "speech_needs_more_context")

    def test_keeps_long_reaction_and_existing_incomplete_reaction(self):
        result = cuts.select(0, 60, 10, 55, [], self.cfg)
        self.assertEqual((result.start, result.end), (0, 60))
        self.assertEqual(result.reason, "long_reaction_or_sentence")
        self.assertEqual(cuts.select(0, 60, 10, 65, [], self.cfg).reason, "baseline_missing_reaction")

    def test_never_extends_available_source_to_meet_minimum(self):
        result = cuts.select(10, 25, 15, 20, [], self.cfg)
        self.assertEqual((result.start, result.end), (10, 25))
        self.assertEqual(result.reason, "short_available_source")

    def test_existing_short_source_is_not_relabelled_as_treatment(self):
        result = cuts.select(0, 20, 8, 12, [], self.cfg)
        self.assertFalse(result.applied)
        self.assertEqual(result.reason, "already_short")

    def test_speech_extending_outside_source_keeps_baseline(self):
        result = cuts.select(0, 40, 10, 32, [{"start": 35, "end": 43}], self.cfg)
        self.assertEqual(result.reason, "speech_at_source_edge")

    def test_preserves_story_and_viewer_trims(self):
        self.assertEqual(self.select(preset="story").reason, "preserve_source_cut")
        self.assertEqual(self.select(source="twitch_top").reason, "preserve_source_cut")

    def test_bad_timing_falls_back_and_bad_settings_fail_early(self):
        for segment in ({"start": 1}, {"start": 4, "end": 2}, {"start": 1, "end": float("nan")}):
            self.assertEqual(self.select([segment]).reason, "invalid_speech_timing")
        self.assertEqual(cuts.select(0, 60, None, 30, [], self.cfg).reason, "baseline_missing_reaction")
        for key, value in (("cut_mode", "bad"), ("tight_pre_roll_s", -1),
                           ("tight_max_len_s", 10), ("tight_post_peak_s", float("inf"))):
            with self.subTest(key=key):
                with self.assertRaises(ValueError):
                    cuts.validate(dict(self.cfg, **{key: value}))

    def test_settings_change_behavior_hash(self):
        cfg = copy.deepcopy(DEFAULTS)
        before = behaviour_hash(cfg)
        cfg["clip"]["cut_mode"] = "on"
        self.assertNotEqual(behaviour_hash(cfg), before)

    def test_random_sources_preserve_containment_reaction_and_speech(self):
        rng = random.Random(26)
        for _ in range(500):
            end = rng.uniform(10, 90)
            onset = rng.uniform(0, end)
            peak = rng.uniform(onset, end)
            segments = [{"start": a, "end": a + rng.uniform(.2, 8)}
                        for a in (rng.uniform(0, end) for _ in range(10))]
            result = cuts.select(0, end, onset, peak, segments, self.cfg)
            if result.applied:
                self.assertTrue(0 <= result.start <= onset <= peak <= result.end <= end)
                self.assertTrue(20 <= result.end - result.start <= 40)
                self.assertFalse(any(s["start"] < result.start < s["end"] or
                                     s["start"] < result.end < s["end"] for s in segments))

    def test_replay_reports_missing_transcript_and_does_not_change_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "transcript.json").write_text(json.dumps({"segments": []}), encoding="utf-8")
            conn = sqlite3.connect(":memory:")
            conn.row_factory = sqlite3.Row
            conn.executescript('''CREATE TABLE runs(run_id,started_at,planned_end);
                INSERT INTO runs VALUES('pilot',0,100);
                CREATE TABLE candidates(id,login,created_at,preset,source,status,dir,
                    snippet_t0,refined_start,refined_end,media_onset,media_peak);''')
            conn.executemany("INSERT INTO candidates VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", [
                ("one", "a", 10, "short", None, "ready", str(folder), 100, 100, 160, 125, 130),
                ("missing", "a", 20, "short", None, "ready", str(folder/'missing'), 100, 100, 160, 125, 130)])
            conn.commit()
            before = list(conn.iterdump())
            result = replay(conn, "pilot", dict(self.cfg, cut_mode="shadow"))
            self.assertEqual(result["summary"]["shorter_proposals"], 1)
            self.assertEqual(result["summary"]["unavailable"], 1)
            self.assertEqual(list(conn.iterdump()), before)
            conn.close()


if __name__ == "__main__":
    unittest.main()
