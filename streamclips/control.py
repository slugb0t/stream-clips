"""The owner's recording choices per streamer (the review site's Streamers page).

  mode "auto"      shown as Auto: slots go fairly, weighted by taste (taste.py)
  mode "favorite"  shown as Priority: gets a slot first whenever live in the category, taking one from an auto streamer
  mode "never"     shown as Off: never recorded
  swap_in          "record this stream now": top priority until that stream ends
  skip             "skip this stream": not recorded until that stream ends

The monitor reads these every poll; recorders stop and start within one poll interval.
"""

from __future__ import annotations

import time

from . import db

# The stored keys stay; the labels and hints are what the Streamers page shows.
MODES = (("auto", "Auto"), ("favorite", "Priority"), ("never", "Off"))
MODE_HINTS = {
    "auto": "Recorded when live in one of their categories and a slot is free. Slots are shared fairly, "
            "with more time for streamers whose clips you like.",
    "favorite": "Gets a slot first when live in one of their categories. If every slot is busy, "
                "an Auto streamer stops to make room.",
    "never": "Never recorded, even when live in one of their categories.",
}
RANK_SWAP, RANK_FAVORITE, RANK_AUTO = 0, 1, 2


def load(conn) -> dict[str, dict]:
    return {r["login"]: dict(r) for r in conn.execute("SELECT * FROM channel_prefs")}


def _upsert(conn, login: str, by: str, **fields) -> None:
    conn.execute("INSERT INTO channel_prefs(login, updated_at, updated_by) VALUES(?,?,?) ON CONFLICT(login) DO NOTHING",
                 (login, time.time(), by))
    db.update(conn, "channel_prefs", "login", login, updated_at=time.time(), updated_by=by, **fields)


def _channel(conn, login: str):
    return conn.execute("SELECT * FROM channels WHERE login=? AND enabled=1", (login,)).fetchone()


def set_mode(conn, login: str, mode: str, by: str) -> tuple[bool, str]:
    if mode not in dict(MODES):
        return False, "unknown mode"
    if _channel(conn, login) is None:
        return False, "unknown streamer"
    _upsert(conn, login, by, mode=mode)
    db.event(conn, "owner_choice", login, {"mode": mode, "by": by})
    return True, f"{login}: {dict(MODES)[mode]}"


def swap(conn, login_in: str, login_out: str, by: str) -> tuple[bool, str]:
    """Record `login_in`'s current stream instead of `login_out`'s."""
    a, b = _channel(conn, login_in), _channel(conn, login_out)
    if a is None or b is None:
        return False, "unknown streamer"
    if not (a["live"] and a["stream_id"]):
        return False, f"{login_in} is not live"
    if not b["desired_capture"]:
        return False, f"{login_out} is not being recorded"
    _upsert(conn, login_in, by, swap_in=a["stream_id"], skip=None)
    if b["stream_id"]:
        _upsert(conn, login_out, by, skip=b["stream_id"], swap_in=None)
    db.event(conn, "owner_choice", login_in, {"swap_in": a["stream_id"], "instead_of": login_out, "by": by})
    return True, f"recording {login_in} instead of {login_out} for this stream"


def skip(conn, login: str, by: str) -> tuple[bool, str]:
    ch = _channel(conn, login)
    if ch is None or not ch["stream_id"]:
        return False, f"{login} is not live"
    _upsert(conn, login, by, skip=ch["stream_id"], swap_in=None)
    db.event(conn, "owner_choice", login, {"skip": ch["stream_id"], "by": by})
    return True, f"skipping {login} for this stream"


def record_now(conn, login: str, by: str) -> tuple[bool, str]:
    """Top priority for this stream without naming who makes room (the lowest-ranked recording)."""
    ch = _channel(conn, login)
    if ch is None or not (ch["live"] and ch["stream_id"]):
        return False, f"{login} is not live"
    _upsert(conn, login, by, swap_in=ch["stream_id"], skip=None)
    db.event(conn, "owner_choice", login, {"swap_in": ch["stream_id"], "by": by})
    return True, f"recording {login} for this stream"


def clear(conn, login: str, by: str) -> tuple[bool, str]:
    _upsert(conn, login, by, swap_in=None, skip=None)
    db.event(conn, "owner_choice", login, {"clear": True, "by": by})
    return True, f"{login}: back to normal for this stream"


def expire(conn, channels: list, prefs: dict[str, dict]) -> None:
    """Swaps and skips end with the stream they were made for."""
    cur = {r["login"]: (r["stream_id"] if r["live"] else None) for r in channels}
    for login, p in prefs.items():
        for col in ("swap_in", "skip"):
            if p.get(col) and p[col] != cur.get(login):
                db.update(conn, "channel_prefs", "login", login, **{col: None})
                p[col] = None


def ranks(channels: list, prefs: dict[str, dict]) -> tuple[dict[str, int], dict[str, str]]:
    """(rank per login for admission, blocked login -> state label)."""
    rank: dict[str, int] = {}
    blocked: dict[str, str] = {}
    for r in channels:
        p = prefs.get(r["login"], {})
        if p.get("mode") == "never":
            blocked[r["login"]] = "off_by_owner"
        elif p.get("skip") and p["skip"] == r["stream_id"]:
            blocked[r["login"]] = "skipped_by_owner"
        elif p.get("swap_in") and p["swap_in"] == r["stream_id"]:
            rank[r["login"]] = RANK_SWAP
        elif p.get("mode") == "favorite":
            rank[r["login"]] = RANK_FAVORITE
    return rank, blocked
