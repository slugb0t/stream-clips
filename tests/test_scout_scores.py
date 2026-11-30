"""Score explanations match the actual Scout ranking, including early sampling and custom weights."""
import unittest


class ScoutScoreExplanationTest(unittest.TestCase):
    def setUp(self):
        from tests.test_scout import ScoutTest, stream
        self.fixture = ScoutTest('test_one_moment_clipped_many_times_counts_once')
        self.fixture.setUp()
        self.fixture.h.live = [stream('example_streamer', 2000), stream('sample_channel', 100)]

    def tearDown(self):
        self.fixture.tearDown()

    def table(self, hours):
        from streamclips import scout
        from tests.test_scout import T0
        self.fixture.samples(6 * hours)
        return scout.table(self.fixture.conn, self.fixture.cfg, now=T0 + hours * 3600)

    def test_early_explanation_uses_only_moments_and_viewers(self):
        table = self.table(2)
        self.assertTrue(table['early'])
        self.assertEqual([(p['key'], p['weight']) for p in table['score_model']], [('moments', .6), ('viewers', .4)])
        for card in table['suggestions']:
            self.assertEqual(card['score'], round(sum(p['points'] for p in card['score_parts'])))
            self.assertTrue(all(0 <= p['value'] <= 1 for p in card['score_parts']))

    def test_mature_explanation_uses_normalized_configured_weights(self):
        self.fixture.cfg['scout'].update(w_moments=7, w_hours=2, w_free=1, w_viewers=0)
        table = self.table(25)
        self.assertFalse(table['early'])
        self.assertEqual([p['weight'] for p in table['score_model']], [.7, .2, .1, 0])
        self.assertEqual(table['score_cohort'], 3)  # includes the watched streamer
        for card in table['suggestions']:
            parts = {p['key']: p for p in card['score_parts']}
            self.assertEqual(parts['free']['value'], 1)
            self.assertEqual(parts['viewers']['points'], 0)
            self.assertEqual(card['score'], round(sum(p['points'] for p in parts.values())))
