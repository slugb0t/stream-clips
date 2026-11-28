"""Conservative, reversible tighter-cut experiment on an already verified source span.

This only proposes timing. Chat reaction times and ASR segments cannot establish that
a visual joke has enough setup, so difficult cases keep the baseline cut.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

PROFILE = "tight-v1"


def validate(cfg: dict) -> None:
    if cfg.get("cut_mode", "off") not in ("off", "shadow", "on"):
        raise ValueError("clip.cut_mode must be off, shadow or on")
    values = {key: float(cfg.get(key, default)) for key, default in (
        ("tight_pre_roll_s", 10), ("tight_post_peak_s", 8),
        ("tight_min_len_s", 20), ("tight_max_len_s", 40), ("refine_max_shift_s", 5))}
    if any(not math.isfinite(v) or v < 0 for v in values.values()):
        raise ValueError("tighter-cut timing settings must be finite and nonnegative")
    if not 0 < values["tight_min_len_s"] <= values["tight_max_len_s"]:
        raise ValueError("tighter-cut lengths must satisfy 0 < minimum <= maximum")


@dataclass(frozen=True)
class Selection:
    mode: str
    reason: str
    baseline_start: float
    baseline_end: float
    proposed_start: float
    proposed_end: float
    applied: bool = False
    profile: str = PROFILE

    @property
    def start(self) -> float:
        return self.proposed_start if self.applied else self.baseline_start

    @property
    def end(self) -> float:
        return self.proposed_end if self.applied else self.baseline_end

    def evidence(self) -> dict:
        """Times are snippet-relative, like the ASR transcript, not clip-relative."""
        return {**asdict(self), "timebase": "snippet", "treatment": PROFILE if self.applied else "baseline"}


def select(start: float, end: float, onset: float | None, peak: float | None,
           segments: list[dict], cfg: dict, *, preset: str = "short", source: str | None = None) -> Selection:
    validate(cfg)
    mode = cfg.get("cut_mode", "off")

    def baseline(reason: str) -> Selection:
        return Selection(mode, reason, start, end, start, end)

    if mode == "off":
        return baseline("disabled")
    if preset != "short" or source is not None:
        return baseline("preserve_source_cut")
    if (onset is None or peak is None or
            not all(math.isfinite(v) for v in (start, end, onset, peak)) or
            not start <= onset <= peak <= end):
        return baseline("baseline_missing_reaction")

    speech = []
    for seg in segments:
        try:
            a, b = float(seg["start"]), float(seg["end"])
        except (KeyError, TypeError, ValueError):
            return baseline("invalid_speech_timing")
        if not math.isfinite(a) or not math.isfinite(b) or b <= a:
            return baseline("invalid_speech_timing")
        speech.append((a, b))

    minimum = float(cfg.get("tight_min_len_s", 20))
    maximum = float(cfg.get("tight_max_len_s", 40))
    shift = float(cfg.get("refine_max_shift_s", 5))
    a = max(start, onset - float(cfg.get("tight_pre_roll_s", 10)))
    b = min(end, peak + float(cfg.get("tight_post_peak_s", 8)))
    if b - a < minimum:
        b = min(end, a + minimum)
        a = max(start, min(a, b - minimum))

    initial_a, initial_b = a, b
    # Expanding one edge can intersect another segment. Repeat to a fixed point,
    # but never silently truncate a segment just to satisfy the movement limit.
    for _ in range(len(speech) + 1):
        previous = a, b
        for s, e in speech:
            if s < a < e:
                a = max(start, s - 0.15)
            if s < b < e:
                b = min(end, e + 0.3)
        if initial_a - a > shift or b - initial_b > shift:
            return baseline("speech_needs_more_context")
        if (a, b) == previous:
            break

    if b - a > maximum:
        return baseline("long_reaction_or_sentence")
    if b - a < minimum:
        return baseline("short_available_source")
    if any(s < a < e or s < b < e for s, e in speech):
        return baseline("speech_at_source_edge")
    if b - a >= end - start - 0.001:
        return baseline("already_short")
    return Selection(mode, "proposal", start, end, a, b, applied=mode == "on")
