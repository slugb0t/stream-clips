"""Persistent master and stage switches. Services stay up so the review app remains usable."""

from . import db
from .config import DEFAULTS

KEY = "automation"
STAGES = ("recording", "processing", "drafting", "publishing", "discovery")


def settings(conn, cfg=None) -> dict:
    defaults = {**DEFAULTS["automation"], **((cfg or {}).get("automation") or {})}
    stored = db.meta_get(conn, KEY) or {}
    if not isinstance(stored, dict):
        stored = {}
    return {key: stored.get(key, defaults[key]) is True for key in ("enabled", *STAGES)}


def allowed(conn, stage: str | None = None, cfg=None) -> bool:
    state = settings(conn, cfg)
    return state["enabled"] and (stage is None or state.get(stage, False))


def save(conn, cfg, body: dict, by: str) -> tuple[bool, str]:
    changes = {key: value for key, value in body.items() if key in ("enabled", *STAGES)}
    if not changes or any(type(value) is not bool for value in changes.values()):
        return False, "Choose on or off for each automation control."
    with db.tx(conn):
        before = settings(conn, cfg)
        after = {**before, **changes}
        db.meta_set(conn, KEY, after)
        if not allowed(conn, "recording", cfg):
            # Clear intent immediately; the recorder also checks this switch between segments.
            conn.execute("UPDATE channels SET desired_capture=0, desired_since=NULL WHERE desired_capture=1")
        if before != after:
            db.event(conn, "automation_settings", detail={"by": by, "before": before, "after": after})
    return True, "Automation settings saved. Active jobs may finish; recording stops at its next check."
