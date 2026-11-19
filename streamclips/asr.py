"""Shared faster-whisper model (loaded once per worker, reused for every channel)."""

from __future__ import annotations

import logging
import os
import time
import wave

import numpy as np

log = logging.getLogger("clips.asr")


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
        segments, info = self.model.transcribe(
            audio, language=self.c.get("language") or None, beam_size=int(self.c["beam_size"]),
            word_timestamps=True, vad_filter=True, condition_on_previous_text=False,
        )
        segs = []
        for s in segments:
            segs.append({
                "start": round(s.start, 3), "end": round(s.end, 3), "text": s.text.strip(),
                "avg_logprob": round(s.avg_logprob, 3), "no_speech_prob": round(s.no_speech_prob, 3),
                "words": [{"start": round(w.start, 3), "end": round(w.end, 3), "word": w.word,
                           "prob": round(w.probability, 3)} for w in (s.words or [])],
            })
        self.last_used = time.time()
        return {"segments": segs, "language": info.language, "language_prob": round(info.language_probability, 3),
                "duration": info.duration, "device": self.device, "model": self.c["model"],
                "compute_type": self.c["compute_type"] if self.device != "cpu" else "int8",
                "asr_s": round(self.last_used - t0, 2), "load_s": round(load_s, 2)}
