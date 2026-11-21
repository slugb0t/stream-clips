"""Shared faster-whisper model (loaded once per worker, reused for every channel).

Two passes per clip. The first uses Whisper's voice filter (Silero VAD), which keeps music and
quiet game audio from turning into invented text, but also throws away screaming and shouting
over loud gameplay. The second pass fills only the gaps the first left empty (gaps()): each gap
is transcribed again without the filter, with about 30 s of audio around it so Whisper has
context (context()), and only the words inside the gap are kept (inside()). A gap line is kept
only if it looks like the streamer raising their voice (accept()): likely speech, confident, not
repetitive, sane word timings, not one of Whisper's stock phrases, not a repeat of what the first
pass heard close by, more than a lone filler word, and at least as loud as their normal talking
in the clip (game characters and background talk are quieter).
"""

from __future__ import annotations

import logging
import os
import time
import wave

import numpy as np

log = logging.getLogger("clips.asr")

SR = 16000

# What Whisper tends to write over music or silence; never captions.
STOCK_PHRASES = ("thank you for watching", "thanks for watching", "subscribe", "like and subscribe", "subtitles by",
                 "transcribed by", "amara.org", "see you in the next", "please like", "we'll be right back")

# A gap line of one word is kept only if it is an exclamation ("No!", "oh"); a lone "the" or
# "it's" is a scrap of speech the first pass already captioned.
INTERJECTIONS = {"oh", "no", "yes", "what", "wow", "whoa", "bro", "yo", "nah", "hey", "dude", "huh", "ow", "ah", "aah",
                 "ahh", "damn", "shit", "fuck", "stop", "go", "run", "help", "why", "omg"}


def _seg(s, gap_fill: bool = False) -> dict:
    out = {"start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(),
           "avg_logprob": round(s.avg_logprob, 3), "no_speech_prob": round(s.no_speech_prob, 3),
           "words": [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word,
                      "prob": round(w.probability, 3)} for w in (s.words or [])]}
    if gap_fill:
        out["compression_ratio"] = round(getattr(s, "compression_ratio", 0.0) or 0.0, 3)
        out["gap_fill"] = True
    return out


def _db(audio: np.ndarray, sr: int, a: float, b: float) -> float:
    """Loudness (dBFS) between a and b seconds."""
    x = audio[max(0, int(a * sr)):max(int(a * sr) + 1, int(b * sr))]
    return float(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)) if len(x) else -120.0


def _peak_db(audio: np.ndarray, sr: int, a: float, b: float, win: float = 0.5) -> float:
    """Loudness of the loudest half second between a and b."""
    if b - a <= win:
        return _db(audio, sr, a, b)
    return max(_db(audio, sr, t, t + win) for t in np.arange(a, b - win + 1e-6, win / 2))


def _words(text: str) -> list[str]:
    return "".join(ch if ch.isalnum() or ch.isspace() else "" for ch in text.lower()).split()


def talk_db(audio: np.ndarray, sr: int, heard: list[dict]) -> float:
    """The streamer's normal talking level in this clip: the median loudness of what the first
    pass heard (the whole clip's level if it heard nothing)."""
    if not heard:
        return _db(audio, sr, 0.0, len(audio) / sr)
    return float(np.median([_db(audio, sr, s["start"], s["end"]) for s in heard]))


def gaps(heard: list[dict], duration: float, c: dict) -> list[tuple[float, float]]:
    """Stretches where the first pass heard nothing, a little clear of what it did hear."""
    pad, need = float(c["gap_fill_pad_s"]), float(c["gap_fill_min_gap_s"])
    edges = [0.0 - pad] + [x for s in sorted(heard, key=lambda s: s["start"]) for x in (s["start"], s["end"])] + [duration + pad]
    out = []
    for i in range(0, len(edges), 2):
        g0, g1 = edges[i] + pad, edges[i + 1] - pad
        if g1 - g0 >= need:
            out.append((round(max(g0, 0.0), 3), round(min(g1, duration), 3)))
    return out


def context(g0: float, g1: float, duration: float, span: float = 30.0) -> tuple[float, float]:
    """About 30 s of audio around a gap (one Whisper window): on a short snippet of screaming
    Whisper hears little more than "Ahh"."""
    c = max(4.0, (span - (g1 - g0)) / 2)
    return round(max(0.0, g0 - c), 3), round(min(duration, g1 + c), 3)


def inside(s: dict, g0: float, g1: float) -> dict | None:
    """The part of a segment whose words fall inside the gap (None if none do)."""
    ws = [w for w in s["words"] if g0 <= (w["start"] + w["end"]) / 2 <= g1]
    if not ws:
        return None
    return {**s, "start": ws[0]["start"], "end": ws[-1]["end"], "text": "".join(w["word"] for w in ws).strip(), "words": ws}


def repeats(s: dict, heard: list[dict], near: float = 10.0) -> bool:
    """Is a gap line of 3+ words mostly words the first pass heard close by? Then it is that
    speech again with shifted timings, not something new."""
    mine = _words(s["text"])
    if len(mine) < 3:
        return False
    close = {w for h in heard if h["start"] - near <= s["end"] and s["start"] <= h["end"] + near for w in _words(h["text"])}
    return sum(w in close for w in mine) / len(mine) >= 0.6


def accept(s: dict, audio: np.ndarray, sr: int, c: dict, talk: float, heard: list[dict] = ()) -> bool:
    """Does a gap line look like the streamer raising their voice? `talk` is their normal
    talking level in the clip (talk_db)."""
    words = s["words"]
    if (not words or s["no_speech_prob"] > float(c["gap_fill_max_no_speech"])
            or s["avg_logprob"] < float(c["gap_fill_min_logprob"]) or s.get("compression_ratio", 0) > 2.4
            or any(p in s["text"].lower() for p in STOCK_PHRASES)
            or any(w["end"] - w["start"] > 2.0 for w in words)  # a word stretched over seconds: timing is off
            or _db(audio, sr, s["start"], s["end"]) < float(c["gap_fill_min_db"])
            or _peak_db(audio, sr, s["start"], s["end"]) < talk + float(c["gap_fill_min_rel_db"])
            or repeats(s, list(heard))):
        return False
    if len(words) == 1:
        w = words[0]["word"].strip()
        return w.endswith(("!", "?")) or w.strip(".,!?").lower() in INTERJECTIONS
    return True


class ASR:
    def __init__(self, acfg: dict, cache_dir: str | None = None):
        self.c = acfg
        self.model = None
        self.device = None
        self.loaded_at = 0.0
        self.last_used = 0.0
        self.cold_starts = 0
        self.cache_dir = cache_dir

    def _load(self) -> float:
        from faster_whisper import WhisperModel

        t0 = time.time()
        try:
            self.model = WhisperModel(self.c["model"], device=self.c["device"], compute_type=self.c["compute_type"],
                                      download_root=self.cache_dir)
            self.device = self.c["device"]
        except Exception as exc:  # GPU unavailable: keep working on CPU, slower
            log.warning("GPU model load failed (%s); falling back to CPU int8", exc)
            self.model = WhisperModel(self.c["model"], device="cpu", compute_type="int8",
                                      cpu_threads=max(1, (os.cpu_count() or 2) - 1), download_root=self.cache_dir)
            self.device = "cpu"
        self.loaded_at = time.time()
        self.cold_starts += 1
        return self.loaded_at - t0

    def maybe_unload(self) -> None:
        if self.model is not None and time.time() - self.last_used > float(self.c["unload_after_idle_s"]):
            log.info("unloading ASR model after idle")
            self.model = None

    def _fill(self, audio: np.ndarray, segs: list[dict], opts: dict) -> int:
        """Add the gap lines to segs (kept sorted); returns the number of words added."""
        dur, heard = len(audio) / SR, list(segs)
        talk, added = talk_db(audio, SR, heard), 0
        for g0, g1 in gaps(heard, dur, self.c):
            if _db(audio, SR, g0, g1) < float(self.c["gap_fill_min_db"]):
                continue  # quiet: nothing worth captioning, and where Whisper invents text
            w0, w1 = context(g0, g1, dur)
            raw, _ = self.model.transcribe(audio[int(w0 * SR):int(w1 * SR)], vad_filter=False, temperature=0.0, **opts)
            for s in raw:
                d = _seg(s, gap_fill=True)
                d["start"], d["end"] = round(d["start"] + w0, 3), round(d["end"] + w0, 3)
                for w in d["words"]:
                    w["start"], w["end"] = round(w["start"] + w0, 3), round(w["end"] + w0, 3)
                d = inside(d, g0, g1)
                if d and accept(d, audio, SR, self.c, talk, heard):
                    segs.append(d)
                    added += len(d["words"])
        segs.sort(key=lambda s: s["start"])
        return added

    def transcribe(self, wav_path: str) -> dict:
        load_s = 0.0
        if self.model is None:
            load_s = self._load()
        t0 = time.time()
        # Decode the 16 kHz mono PCM WAV ourselves: faster-whisper's own decoder depends on
        # PyAV keyword arguments that newer PyAV releases removed.
        with wave.open(wav_path, "rb") as wf:
            if wf.getsampwidth() != 2 or wf.getnchannels() != 1 or wf.getframerate() != 16000:
                raise ValueError(f"expected 16 kHz mono s16 WAV, got {wf.getparams()}")
            audio = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        opts = dict(language=self.c.get("language") or None, beam_size=int(self.c["beam_size"]), word_timestamps=True,
                    condition_on_previous_text=False)
        segments, info = self.model.transcribe(audio, vad_filter=True, **opts)
        segs = [_seg(s) for s in segments]
        added = 0
        if self.c.get("gap_fill", True):  # screaming and shouting the voice filter dropped
            added = self._fill(audio, segs, opts)
        self.last_used = time.time()
        return {"segments": segs, "gap_fill_words": added,
                "language": info.language, "language_prob": round(info.language_probability, 3),
                "duration": info.duration, "device": self.device, "model": self.c["model"],
                "compute_type": self.c["compute_type"] if self.device != "cpu" else "int8",
                "asr_s": round(self.last_used - t0, 2), "load_s": round(load_s, 2)}
