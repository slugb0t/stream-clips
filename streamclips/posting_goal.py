"""An optional daily planning goal, editable without restarting services."""

from . import db

KEY = "posting_goal"


def settings(conn, cfg) -> dict:
    pc = cfg["posts"]
    out = {"enabled": pc.get("goal_enabled", True), "min": int(pc["min_per_day"]),
           "max": int(pc["max_per_day"]), "autopick": pc["autopick"]}
    stored = db.meta_get(conn, KEY) or {}
    if isinstance(stored, dict):
        out.update({key: value for key, value in stored.items() if key in out})
    return out


def save(conn, cfg, body: dict, by: str) -> tuple[bool, str]:
    if type(body.get("enabled")) is not bool or type(body.get("autopick")) is not bool:
        return False, "Choose whether to use a goal and fill it automatically."
    low, high = body.get("min"), body.get("max")
    limit = max(1, len(set(cfg["posts"]["slots"])))
    if type(low) is not int or type(high) is not int or not 1 <= low <= high <= limit:
        return False, f"Choose whole numbers from 1 to {limit}, with the minimum no greater than the maximum."
    after = {"enabled": body["enabled"], "min": low, "max": high, "autopick": body["autopick"]}
    with db.tx(conn):
        before = settings(conn, cfg)
        db.meta_set(conn, KEY, after)
        if before != after:
            db.event(conn, "posting_goal", detail={"by": by, "before": before, "after": after})
    return True, "Daily goal saved. Existing planned posts keep their slots."
