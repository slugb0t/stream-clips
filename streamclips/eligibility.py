"""GTA VI category gating: verified intervals, clamping and slot admission.

Rules:
- Eligible only when the live stream's category ID equals the verified GTA VI ID.
- An interval is verified from the first to the last observation that saw GTA VI.
  Edges produced by a category change are trimmed by a margin, because the content
  switch and the metadata switch do not happen at the same instant.
- Unknown/stale metadata never extends an interval.
"""

from __future__ import annotations

import sqlite3
import time
from dataclasses import dataclass


@dataclass
class Observation:
    t: float
    ok: bool
    live: bool = False
    stream_id: str | None = None
    game_id: str | None = None
    game_name: str | None = None


def classify(obs: Observation, category_id: str | None) -> str:
    if not obs.ok:
        return "unknown"
    if not obs.live:
        return "offline"
    if category_id and obs.game_id == category_id:
        return "eligible"
    return "other_category"


def apply_observation(conn: sqlite3.Connection, login: str, obs: Observation, category_id: str | None,
                      prev_obs_t: float | None, prev_kind: str | None) -> int | None:
    """Open/extend/close the channel's eligible interval. Returns open interval id or None.

    prev_obs_t/prev_kind describe the channel's previous successful observation
    ("other_category" on the same stream, "offline", or None).
    """
    kind = classify(obs, category_id)
    if kind == "unknown":
        row = conn.execute("SELECT id FROM eligible_intervals WHERE login=? AND closed=0", (login,)).fetchone()
        return row["id"] if row else None
    open_row = conn.execute(
        "SELECT * FROM eligible_intervals WHERE login=? AND closed=0 ORDER BY id DESC LIMIT 1", (login,)
    ).fetchone()
    if kind == "eligible":
        if open_row and open_row["stream_id"] == obs.stream_id:
            conn.execute("UPDATE eligible_intervals SET last_obs=? WHERE id=?", (obs.t, open_row["id"]))
            return open_row["id"]
        if open_row:
            conn.execute(
                "UPDATE eligible_intervals SET closed=1, next_obs=?, close_reason='stream_change' WHERE id=?",
                (obs.t, open_row["id"]),
            )
        entry_kind = "category" if prev_kind == "other_category" else "stream_start"
        cur = conn.execute(
            "INSERT INTO eligible_intervals(login,stream_id,game_id,prev_obs,prev_kind,first_obs,last_obs) "
            "VALUES(?,?,?,?,?,?,?)",
            (login, obs.stream_id, obs.game_id, prev_obs_t, entry_kind, obs.t, obs.t),
        )
        return cur.lastrowid
    if open_row:
        reason = "offline" if kind == "offline" else "category_change"
        conn.execute(
            "UPDATE eligible_intervals SET closed=1, next_obs=?, close_reason=? WHERE id=?",
            (obs.t, reason, open_row["id"]),
        )
    return None


def verified_span(interval, margin_s: float) -> tuple[float, float]:
    """Return the [start, end] wall-time span that is safely inside GTA VI content."""
    start = interval["first_obs"] + (margin_s if interval["prev_kind"] == "category" else 0.0)
    end = interval["last_obs"]
    if interval["closed"] and interval["close_reason"] in ("category_change", "stream_change"):
        end -= margin_s
    return start, end


def find_interval(conn, login: str, stream_id: str, t: float, margin_s: float):
    rows = conn.execute(
        "SELECT * FROM eligible_intervals WHERE login=? AND stream_id=? ORDER BY first_obs", (login, stream_id)
    ).fetchall()
    for r in rows:
        s, e = verified_span(r, margin_s)
        if s <= t <= e:
            return r
    return None


def clamp(start: float, end: float, span: tuple[float, float]) -> tuple[float, float] | None:
    s = max(start, span[0])
    e = min(end, span[1])
    return (s, e) if e > s else None


def admit(eligible: list[str], recording: set[str], max_slots: int, coverage: dict[str, float],
          order: dict[str, int]) -> tuple[set[str], list[str]]:
    """Keep running recorders that are still eligible, fill free slots fairly.

    Returns (desired set, waiting list). Fairness: least recorded time first, then
    configuration order. No preemption of a running recording.
    """
    keep = [l for l in eligible if l in recording][:max_slots]
    waiting = [l for l in eligible if l not in keep]
    waiting.sort(key=lambda l: (coverage.get(l, 0.0), order.get(l, 999)))
    free = max(0, max_slots - len(keep))
    chosen = waiting[:free]
    return set(keep) | set(chosen), waiting[free:]


def coverage_since(conn, since: float, now: float | None = None) -> dict[str, float]:
    now = now or time.time()
    out: dict[str, float] = {}
    for r in conn.execute(
        "SELECT login, started_at, COALESCE(ended_at, ?) AS e FROM recordings WHERE COALESCE(ended_at, ?) > ?",
        (now, now, since),
    ):
        out[r["login"]] = out.get(r["login"], 0.0) + max(0.0, r["e"] - max(r["started_at"], since))
    return out
