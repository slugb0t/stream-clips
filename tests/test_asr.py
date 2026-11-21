"""Second speech pass: only the gaps the voice filter left, only lines that look like the
streamer raising their voice."""

import unittest

try:
    import numpy as np

    from streamclips import asr, config
    HAVE_NP = True
except ImportError:  # runtime packages not installed
    HAVE_NP = False


def seg(start, end, text, nsp=0.0, lp=-0.3, cr=1.2, word_s=None):
    words = text.split()
    step = word_s or (end - start) / len(words)
    return {"start": start, "end": end, "text": text, "no_speech_prob": nsp, "avg_logprob": lp, "compression_ratio": cr,
            "gap_fill": True, "words": [{"start": start + i * step, "end": start + (i + 1) * step, "word": " " + w,
                                         "prob": 0.9} for i, w in enumerate(words)]}


@unittest.skipUnless(HAVE_NP, "numpy not installed")
class GapFillTest(unittest.TestCase):
    def setUp(self):
        self.c = config.DEFAULTS["asr"]
        self.audio = np.full(40 * asr.SR, 0.001, dtype=np.float32)  # quiet (-60 dBFS)
        self.audio[5 * asr.SR:15 * asr.SR] = 0.05  # normal talking from 5 to 15 s (-26 dBFS)
        self.audio[20 * asr.SR:32 * asr.SR] = 0.1  # louder from 20 to 32 s (-20 dBFS): the screaming

    def test_gaps_between_heard_speech(self):
        heard = [{"start": 0.1, "end": 18.8}, {"start": 35.8, "end": 45.7}, {"start": 46.2, "end": 50.0}]
        self.assertEqual(asr.gaps(heard, 60.0, self.c), [(19.05, 35.55), (50.25, 60.0)])  # 45.7 to 46.2 is too short
        self.assertEqual(asr.gaps([], 12.0, self.c), [(0.0, 12.0)])

    def test_context_and_inside(self):
        self.assertEqual(asr.context(19.0, 35.0, 70.0), (12.0, 42.0))  # about 30 s around the gap
        self.assertEqual(asr.context(2.0, 40.0, 41.0), (0.0, 41.0))  # at least 4 s each side, within the clip
        part = asr.inside(seg(17.0, 23.0, "pretty birds oh oh shit no"), 19.0, 35.0)
        self.assertEqual((part["text"], part["start"]), ("oh oh shit no", 19.0))
        self.assertIsNone(asr.inside(seg(10.0, 12.0, "before the gap"), 19.0, 35.0))

    def test_normal_talking_level(self):
        talk = asr.talk_db(self.audio, asr.SR, [{"start": 5.0, "end": 15.0}])
        self.assertAlmostEqual(talk, -26.0, delta=0.1)

    def test_accepts_only_the_streamer_raising_their_voice(self):
        talk = -26.0
        ok = lambda s, heard=(): asr.accept(s, self.audio, asr.SR, self.c, talk, heard)  # noqa: E731
        self.assertTrue(ok(seg(24.8, 27.0, "oh oh shit")))
        self.assertTrue(ok(seg(30.2, 30.7, "No!")))  # a lone exclamation
        self.assertTrue(ok(seg(30.2, 30.7, "oh")))
        self.assertFalse(ok(seg(29.0, 29.4, "the")))  # a lone scrap
        self.assertFalse(ok(seg(30.0, 31.0, "thanks for watching")))  # stock phrase
        self.assertFalse(ok(seg(31.0, 31.5, "no no", nsp=0.9)))  # probably not speech
        self.assertFalse(ok(seg(24.0, 25.0, "what was that", lp=-1.2)))  # not confident
        self.assertFalse(ok(seg(35.0, 37.0, "something quiet")))  # too quiet: likely invented
        self.assertFalse(ok(seg(20.0, 31.0, "here was", word_s=5.5)))  # a word stretched over seconds
        self.assertFalse(asr.accept(seg(24.8, 27.0, "oh oh shit"), self.audio, asr.SR, self.c, -18.0))  # quieter than their talking
        heard = [{"start": 33.0, "end": 36.0, "text": "who's somebody swimming over here with me"}]
        self.assertFalse(ok(seg(25.0, 28.0, "who's, who, somebody's swimming over here"), heard))  # heard close by already
        self.assertTrue(ok(seg(25.0, 28.0, "that's a big one"), heard))


if __name__ == "__main__":
    unittest.main()
