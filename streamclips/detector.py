"""Per-channel chat activity spike detector (pure logic, no I/O).

Feed messages with server timestamps (`add`), notices (`notice`), and call
`evaluate(t)` regularly; it processes every hop up to `t` and returns finished events.
Each channel owns one Detector, so baselines never mix between channels.
"""

from __future__ import annotations

import statistics
from collections import Counter, deque
from dataclasses import dataclass, field


@dataclass
class DetectEvent:
    onset: float
    peak: float
    end: float
    peak_ratio: float
    peak_capped: int
    peak_unique: int
    baseline_capped: float
    baseline_unique: float
    n_msgs: int
    flags: list[str] = field(default_factory=list)
    merged: int = 0


@dataclass
class Sample:
    t: float  # window end
    capped: int
    unique: int
    raw: int
    ratio: float


class Detector:
    def __init__(self, cfg: dict):
        self.c = cfg
        self.msgs: deque[tuple[float, str]] = deque()
        self.samples: deque[Sample] = deque()
        self.session_start: float | None = None
        self.next_hop: float | None = None
        self.active: dict | None = None
        self.pending: dict | None = None
        self.suppress: list[tuple[float, str]] = []  # (until, reason)
        self.below_since: float | None = None
        self.rearm_wait = False

    # -- input -------------------------------------------------------------
    def reset(self, t: float) -> None:
        """New session or after a chat gap: forget baseline, warm up again."""
        self.msgs.clear()
        self.samples.clear()
        self.session_start = t
        self.next_hop = None
        self.active = None
        self.pending = None
        self.below_since = None
        self.rearm_wait = False

    def add(self, t: float, sender: str) -> None:
        if self.session_start is None:
            self.session_start = t
        self.msgs.append((t, sender))

    def notice(self, t: float, kind: str) -> None:
        dur = self.c["raid_suppress_s"] if kind == "raid" else self.c["giftbomb_suppress_s"]
        self.suppress.append((t + dur, kind))

    # -- evaluation ----------------------------------------------------------
    def _window(self, t_end: float) -> tuple[int, int, int, int]:
        w = self.c["window_s"]
        hop = self.c["hop_s"]
        while self.msgs and self.msgs[0][0] <= t_end - w - 1:
            self.msgs.popleft()
        senders: Counter = Counter()
        hop_raw = 0
        for (t, s) in self.msgs:
            if t_end - w < t <= t_end:
                senders[s] += 1
                if t > t_end - hop:
                    hop_raw += 1
        cap = self.c["sender_cap"]
        capped = sum(min(n, cap) for n in senders.values())
        return capped, len(senders), sum(senders.values()), hop_raw

    def _baseline(self, t_end: float) -> tuple[float, float, int]:
        lo = t_end - self.c["baseline_s"]
        hi = t_end - self.c["window_s"]
        while self.samples and self.samples[0].t < lo:
            self.samples.popleft()
        vals = [s for s in self.samples if s.t <= hi]
        if not vals:
            return 0.0, 0.0, 0
        return (statistics.median(s.capped for s in vals), statistics.median(s.unique for s in vals), len(vals))

    def _flags_at(self, t: float) -> list[str]:
        self.suppress = [(u, k) for (u, k) in self.suppress if u >= t - 600]
        return sorted({k for (u, k) in self.suppress if t <= u})

    def evaluate(self, t_now: float) -> list[DetectEvent]:
        if self.session_start is None:
            return []
        hop = self.c["hop_s"]
        if self.next_hop is None:
            self.next_hop = self.session_start + hop
        out: list[DetectEvent] = []
        while self.next_hop <= t_now:
            out += self._step(self.next_hop)
            self.next_hop += hop
        return out

    def _step(self, t: float) -> list[DetectEvent]:
        c = self.c
        out: list[DetectEvent] = []
        capped, unique, raw, hop_raw = self._window(t)
        b_capped, b_unique, n_base = self._baseline(t)
        denom = max(b_capped, c["min_baseline_msgs"])
        ratio = capped / denom
        self.samples.append(Sample(t, capped, unique, raw, ratio))
        if self.rearm_wait and ratio < c["end_ratio"]:
            self.rearm_wait = False
        warm = (t - self.session_start) >= c["warmup_s"] and n_base >= 30
        unique_gate = unique >= max(c["min_unique_abs"], c["min_unique_ratio"] * b_unique)
        triggered = warm and not self.rearm_wait and ratio >= c["trigger_ratio"] and unique_gate

        # Emit a pending event once its merge window has passed.
        if self.pending and self.active is None and t - self.pending["end"] > c["merge_gap_s"]:
            out.append(self._finish(self.pending))
            self.pending = None

        if self.active is None:
            if triggered:
                if self.pending and t - self.pending["end"] <= c["merge_gap_s"]:
                    self.active = self.pending
                    self.active["merged"] += 1
                    self.pending = None
                else:
                    self.active = self._open(t, b_capped, b_unique)
                self.below_since = None
        if self.active is not None:
            a = self.active
            a["n_msgs"] += hop_raw
            if ratio > a["peak_ratio"]:
                a.update(peak_ratio=ratio, peak_t=t - c["window_s"] / 2, peak_capped=capped, peak_unique=unique)
            for f in self._flags_at(t):
                if f not in a["flags"]:
                    a["flags"].append(f)
            if ratio < c["end_ratio"]:
                if self.below_since is None:
                    self.below_since = t
                if t - self.below_since >= c["settle_s"]:
                    a["end"] = self.below_since
                    self.pending, self.active = a, None
            else:
                self.below_since = None
            if self.active is not None and t - a["onset"] >= c["max_event_s"]:
                a["end"] = t
                a["flags"].append("max_duration")
                out.append(self._finish(a))
                self.active = None
                self.rearm_wait = True
        return out

    def _open(self, t: float, b_capped: float, b_unique: float) -> dict:
        c = self.c
        # Walk back to where activity first rose above end_ratio (bounded lookback).
        onset_t = t
        for s in reversed(self.samples):
            if t - s.t > c["onset_lookback_s"] or s.ratio < c["end_ratio"]:
                break
            onset_t = s.t
        onset = onset_t - c["hop_s"]
        return dict(onset=onset, peak_t=t, end=t, peak_ratio=0.0, peak_capped=0, peak_unique=0,
                    baseline_capped=b_capped, baseline_unique=b_unique, n_msgs=0,
                    flags=self._flags_at(t), merged=0)

    @staticmethod
    def _finish(a: dict) -> DetectEvent:
        return DetectEvent(
            onset=a["onset"], peak=a["peak_t"], end=a["end"], peak_ratio=round(a["peak_ratio"], 3),
            peak_capped=a["peak_capped"], peak_unique=a["peak_unique"], baseline_capped=a["baseline_capped"],
            baseline_unique=a["baseline_unique"], n_msgs=a["n_msgs"], flags=list(a["flags"]), merged=a["merged"],
        )

    def last_sample(self) -> Sample | None:
        return self.samples[-1] if self.samples else None


def boundaries(media_onset: float, media_peak: float, media_end: float, pre: float, post: float,
               min_len: float, max_len: float) -> tuple[float, float]:
    """Candidate source interval: setup before the reaction, aftermath after the peak."""
    start = media_onset - pre
    end = max(media_peak + post, media_end + 3.0)
    if end - start > max_len:
        end = start + max_len
        if end < media_peak + 5.0:
            start = min(media_onset - 5.0, media_peak + 5.0 - max_len)
            end = start + max_len
    if end - start < min_len:
        end = start + min_len
    return start, end
