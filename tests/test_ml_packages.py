"""Our real calls into MediaPipe and faster-whisper (CTranslate2), on tiny inputs.

The other tests use fakes for these libraries, so a package update that renames or removes
something we call would only show up on the service host. These tests run our own code
(layout's face check, speaker's lip tracking, the ASR model load and both transcribe passes)
against the installed packages. They download models, so they skip unless CLIPS_ML_TESTS=1;
CI's "ML packages" workflow sets it when requirements.txt or the code that uses them changes.

Locally: install the packages, download face_landmarker.task, then
  CLIPS_ML_TESTS=1 CLIPS_TEST_FACE_MODEL=/path/to/face_landmarker.task python -m unittest -v tests.test_ml_packages
"""

import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

ON = os.environ.get("CLIPS_ML_TESTS") == "1"
FACE_MODEL = os.environ.get("CLIPS_TEST_FACE_MODEL", "")
MODEL_DIR = os.environ.get("CLIPS_TEST_MODEL_DIR") or None  # faster-whisper's download folder
WHISPER_MODEL = os.environ.get("CLIPS_TEST_WHISPER_MODEL", "tiny")

try:
    import numpy as np
except ImportError:
    np = None


@unittest.skipUnless(ON and FACE_MODEL, "CLIPS_ML_TESTS=1 and CLIPS_TEST_FACE_MODEL not set")
class MediaPipeTest(unittest.TestCase):
    def test_face_check_in_image_mode(self):
        from streamclips import layout

        blank = np.zeros((270, 480, 3), np.uint8)  # no face: the call path is what counts
        self.assertEqual(layout._faces([blank, blank], FACE_MODEL), 0)

    def test_lip_tracking_in_video_mode(self):
        from streamclips import speaker

        facecam = [0.0, 0.0, 0.25, 0.25]  # x, y, w, h as parts of the frame
        h = int(480 * (facecam[3] * 1080) / (facecam[2] * 1920)) // 2 * 2
        frames = np.zeros((2 * speaker.LIP_FPS, h, 480, 3), np.uint8)  # 2 s, no face
        runs = [[{"start": 0.5, "end": 1.5}]]
        with mock.patch.object(speaker, "_frames", return_value=frames):  # no ffmpeg needed
            out = speaker.lip_motion(Path("clip.mp4"), runs, facecam, FACE_MODEL, 0.0, 2.0)
        self.assertEqual(out, [(None, 0.0)])  # one run, no motion measured, no face seen


@unittest.skipUnless(ON, "CLIPS_ML_TESTS=1 not set")
class WhisperTest(unittest.TestCase):
    def test_load_and_both_passes_on_cpu(self):
        from streamclips import asr, config

        c = dict(config.DEFAULTS["asr"], model=WHISPER_MODEL, device="cpu", compute_type="int8")
        a = asr.ASR(c, cache_dir=MODEL_DIR)
        a._load()
        self.assertEqual(a.device, "cpu")
        a.model.transcribe = mock.Mock(wraps=a.model.transcribe)
        # 3 s of a loud tone: the voice filter hears no speech, so the gap pass decodes it again
        # without the filter, which runs the model's encoder and decoder.
        t = np.arange(3 * asr.SR) / asr.SR
        pcm = (0.3 * np.sin(2 * np.pi * 440 * t) * 32767).astype(np.int16)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "tone.wav")
            with wave.open(path, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(asr.SR)
                wf.writeframes(pcm.tobytes())
            out = a.transcribe(path)
        # The filtered pass, then the gap pass without the filter
        modes = [c.kwargs.get("vad_filter") for c in a.model.transcribe.call_args_list]
        self.assertEqual(modes, [True, False])
        self.assertEqual(out["language"], "en")
        self.assertAlmostEqual(out["duration"], 3.0, places=1)
        self.assertIsInstance(out["segments"], list)


if __name__ == "__main__":
    unittest.main()
