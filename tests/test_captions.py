"""Animated captions and the streamer-speech filter (pure logic, no media)."""

import re
import tempfile
import unittest
from pathlib import Path

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False
try:
    from streamclips import speaker
except ImportError:  # numpy missing outside the service venv
    speaker = None

SCFG = {"mode": "on", "subtitle_match": 0.5, "lip_motion_min": 1.5, "face_min": 0.5}


def W(word, start, end):
    return {"word": word, "start": start, "end": end}


def WS(text, start=0.0, step=0.3):
    return [W(" " + w, start + i * step, start + i * step + 0.25) for i, w in enumerate(text.split())]


@unittest.skipIf(speaker is None, "numpy not installed")
class SpeakerDecisionTest(unittest.TestCase):
    def test_subtitle_match_drops_game_dialogue(self):
        keep, why, match, _ = speaker.decide(WS("Yeah, I pulled a couple options for you."),
                                             ["Yeah, I pulled a couple options for you.", "Choose a pair of masks"],
                                             (6.0, 1.0), SCFG)
        self.assertEqual((keep, why), (False, "game_subtitle"))
        self.assertEqual(match, 1.0)

    def test_misheard_game_lines_still_match(self):
        # Spelling variants, fillers and misheard words (real cases from a pilot clip).
        cases = [("All right, come on tap stay close to the river now Mm", ["Alright, good. Stay close to the river now."]),
                 ("can't see him. What are these boats saying? You're", ["I can't see", "'em. Where are these boats at?"]),
                 ("What are you going to do?", ["Holy shit, what you gonna do?"]),
                 ("You'll be okay, right?", ["You're gonna be okay, right?"])]
        for text, sub in cases:
            self.assertEqual(speaker.decide(WS(text), sub, (6.0, 1.0), SCFG)[:2], (False, "game_subtitle"), text)

    def test_streamer_words_beside_a_game_line_survive(self):
        sub = ["Take the left fork into the cement plant."]
        text = "take the left fork, nah that's crazy, no way chat"
        keep, why, _, drop = speaker.decide(WS(text), sub, (6.0, 1.0), SCFG)
        self.assertTrue(keep)
        kept = [w for i, w in enumerate(text.split()) if i not in drop]
        self.assertEqual(kept, "nah that's crazy, no way chat".split())
        # A quoted stretch in the middle stays: cutting it would leave a broken sentence.
        text = "bro he really said take the left fork, nah that's crazy, no way chat"
        self.assertEqual(speaker.decide(WS(text), sub, (6.0, 1.0), SCFG)[3], set())

    def test_still_lips_drop_unsubtitled_speech(self):
        self.assertEqual(speaker.decide(WS("Mahoney, pull it in."), [], (0.9, 1.0), SCFG)[:2], (False, "lips_still"))

    def test_moving_lips_keep_streamer(self):
        self.assertEqual(speaker.decide(WS("yo chat can we"), [], (2.4, 0.95), SCFG)[:2], (True, "streamer_lips"))

    def test_hidden_face_or_no_facecam_keeps(self):
        self.assertEqual(speaker.decide(WS("what is that"), [], (0.3, 0.2), SCFG)[:2], (True, "no_evidence"))
        self.assertEqual(speaker.decide(WS("what is that"), [], None, SCFG)[:2], (True, "no_evidence"))

    def test_single_matching_word_is_not_enough(self):
        self.assertTrue(speaker.decide(WS("okay"), ["Okay, we're over."], None, SCFG)[0])
        self.assertTrue(speaker.decide(WS("what are you"), ["Okay, what the hell are you doing?"], None, SCFG)[0])

    def test_no_speech_gives_the_same_fields(self):
        # a clip where no one talks: the worker reads lip_source from every answer
        got = speaker.filter_words(Path("/nonexistent.mp4"), [], {}, SCFG)
        self.assertEqual((got["kept"], got["runs"], got["lip_source"]), ([], [], "no speech"))

    def test_lip_threshold_learns_per_channel(self):
        cfg = dict(SCFG, lip_motion_max=2.2, lip_quantile=0.5, lip_min_samples=15)
        self.assertEqual(speaker.lip_threshold([5.0] * 5, cfg), 1.5)  # too few samples: default
        calm = [0.5 + i * 0.05 for i in range(20)]  # mouth still while game characters talk
        self.assertEqual(speaker.lip_threshold(calm, cfg), 1.5)
        restless = [1.0 + i * 0.1 for i in range(20)]  # talks over game lines now and then
        self.assertAlmostEqual(speaker.lip_threshold(restless, cfg), 1.95, places=3)
        self.assertEqual(speaker.lip_threshold([9.0] * 20, cfg), 2.2)  # capped

    def test_runs_split_on_pauses_and_length(self):
        ws = [W(" a", 0.0, 0.2), W(" b", 0.3, 0.5), W(" c", 1.2, 1.4)] + [W(" x", 2 + i * 0.4, 2.3 + i * 0.4) for i in range(10)]
        runs = speaker.speech_runs(ws)
        self.assertEqual([len(r) for r in runs][:2], [2, 1])
        self.assertTrue(all(r[-1]["end"] - r[0]["start"] <= 3.0 for r in runs))


class CaptionTextTest(unittest.TestCase):
    def clean(self, text, **rcfg):
        from streamclips import caption_text
        words = [{"word": " " + w, "start": 0.0, "end": 0.1} for w in text.split()]
        return " ".join(w["word"].strip() for w in caption_text.clean_words(words, rcfg))

    def test_profanity_keeps_first_letter_and_punctuation(self):
        self.assertEqual(self.clean("This shit, what the FUCK! fuckin' motherfucker"),
                         "This s***, what the F***! f*****' m***********")
        self.assertEqual(self.clean("shit's bullshit Mother-fucker"), "s***'s b******* Mother-f*****")

    def test_innocent_words_and_mild_words_untouched(self):
        self.assertEqual(self.clean("class pass assassin grass Shiitake damn hell"),
                         "class pass assassin grass Shiitake damn hell")

    def test_extra_words_and_switch_off(self):
        self.assertEqual(self.clean("damn Damns", censor_words=["damn"]), "d*** D****")
        self.assertEqual(self.clean("shit", censor=False), "shit")

    def test_gamer_lingo(self):
        self.assertEqual(self.clean("Gigi's in the chat, Gigi."), "GGs in the chat, GG.")
        self.assertEqual(self.clean("W chat", caption_fixes={"W": "W"}), "W chat")
        self.assertEqual(self.clean("Dub", caption_fixes={"dub": "W"}), "W")


@unittest.skipUnless(HAVE_PIL, "Pillow not installed")
class CaptionStyleTest(unittest.TestCase):
    def setUp(self):
        from streamclips import caption_style
        self.cs = caption_style
        self.words = [W(" Yo,", 10.0, 10.3), W(" chat", 10.3, 10.6), W(" what", 10.7, 10.9), W(" is", 10.9, 11.0),
                      W(" that?", 11.0, 11.4), W(" Bro.", 12.5, 12.8)]

    def test_font_metrics_from_files(self):
        for name in ("Montserrat-Bold.ttf", "Montserrat-ExtraBold.ttf", "Montserrat-Black.ttf"):
            f = self.cs.font(name, 90)
            self.assertTrue(f.name)
            self.assertLess(f.em, 90)  # an ASS size is ascent + descent, larger than the em
            self.assertGreater(f.width("WORD"), f.width("W"))

    def test_pages_have_one_active_word_at_a_time(self):
        pages = self.cs.build_pages(self.words, 9.0, 20.0, self.cs.STYLES["highlight"])
        self.assertGreaterEqual(len(pages), 2)
        prev_end = 0.0
        for p in pages:
            self.assertGreaterEqual(p["start"], prev_end - 1e-9)  # pages never overlap
            prev_end = p["end"]
            for a, b in zip(p["words"], p["words"][1:]):
                self.assertAlmostEqual(a["active_end"], b["start"])
        self.assertEqual(pages[0]["words"][0]["text"], "Yo")  # trailing comma removed, clip time
        self.assertAlmostEqual(pages[0]["start"], 1.0)

    def test_uppercase_style_and_question_mark_kept(self):
        pages = self.cs.build_pages(self.words, 9.0, 20.0, self.cs.STYLES["bounce"])
        texts = [w["text"] for p in pages for w in p["words"]]
        self.assertIn("THAT?", texts)
        self.assertTrue(all(t == t.upper() for t in texts))

    def test_ass_has_word_events_boxes_and_badge(self):
        for style in self.cs.STYLES:
            pages = self.cs.build_pages(self.words, 9.0, 20.0, self.cs.STYLES[style])
            with tempfile.TemporaryDirectory() as d:
                out = Path(d) / "c.ass"
                self.cs.write_ass(pages, out, 1080, 1920, style, 910, ("twitch.tv/", "somechannel"), 640, 11.0)
                text = out.read_text(encoding="utf-8")
            self.assertIn("PlayResX: 1080", text)
            self.assertEqual(len(re.findall(r"\\p1\}m ", text)) >= len(pages), True)
            self.assertIn("somechannel", text)
            words = sum(len(p["words"]) for p in pages)
            self.assertGreaterEqual(text.count(",Word,,"), words)

    def test_escape_strips_override_braces(self):
        self.assertNotIn("{", self.cs._esc("a {\\b1} b"))


if __name__ == "__main__":
    unittest.main()
