"""The owner's taste: what gets rated, approved and rejected shapes what gets clipped and how drafts rank.

Every clip the owner judged counts once (labeled()), as its latest judgment: approve, Done or
posted (good) and reject (bad) on Posts, Good clip or Bad clip on Pilot review. Tags ticked on
either page say why. "Not sure" only adds tags; auto-picks are not judgments.

    weight = (approved + prior) / (approved + rejected + 2 * prior)    0.5 with no decisions
    factor = clamp(weight / 0.5, min_factor, max_factor)

Once taste.audience_min_clips posted clips have numbers (analytics.py), how a streamer's posted
clips did with viewers is mixed into their weight: (1 - s) * weight + s * audience weight.

Used in three places:
  - worker: a streamer's clips per hour budget is budget.per_channel_per_hour * factor, and clips
    over budget are rendered later (when the GPU is idle) only for factor >= backfill_min_factor
  - monitor: when streamers wait for a recording slot, recorded time is divided by the factor,
    so streamers that get approved more get more of the slots
  - post desk: score + score_bonus * (weight - 0.5), and the caption model sees recent good and
    bad clips (with the tags and notes) plus the most used tags when it rates new ones
"""

from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from . import posts

# Feedback tags, shared by the post desk and the pilot review page (stored in reviews.reasons).
# The labels go to the caption model and the Taste page.
TAGS_GOOD = [
    ("funny", "Funny"),
    ("wild", "Wild or chaotic"),
    ("reaction", "Great reaction"),
    ("good_setup_payoff", "Setup and payoff both there"),
    ("quotable", "Quotable line"),
    ("no_context_needed", "Works without context"),
    ("good_cut", "Cut at the right moments"),
    ("good_captions", "Captions on point"),
]
TAGS_BAD = [
    ("boring", "Boring, nothing happens"),
    ("needs_context", "Needs context to get it"),
    ("chat_only", "Only chat reacted"),
    ("no_setup", "Starts too late, setup missing"),
    ("slow_start", "Starts too early, slow start"),
    ("no_payoff", "Ends too early, payoff missing"),
    ("drags", "Ends too late, drags on"),
    ("caption_errors", "Captions wrong or wrong language"),
    ("audio_issue", "Audio problem"),
    ("bad_crop", "Layout or crop wrong"),
    ("off_topic", "Wrong game or off topic"),
    ("duplicate", "Duplicate"),
    ("inappropriate", "Inappropriate (nudity, slurs)"),
    ("streamer", "Not this streamer's best"),
]
LEGACY_TAGS = {"timing_early": "Starts or ends too early", "timing_late": "Starts or ends too late",
               "bad_cut": "Starts or ends badly", "bad_captions": "Captions wrong or wrong language"}
TAG_LABEL = {**dict(TAGS_GOOD), **dict(TAGS_BAD), **LEGACY_TAGS}
SAME_TAG = {"bad_captions": "caption_errors"}  # the post desk's first reject reasons (2026-11-20)
GOOD_KEYS = set(dict(TAGS_GOOD))
REASON_LABEL = TAG_LABEL  # older name
VERDICTS = (("accept", "Good clip"), ("unsure", "Not sure"), ("reject", "Bad clip"))

OWNER_APPROVED = ("approved", "posted")


def latest_review(conn, cid: str) -> dict | None:
    r = conn.execute("SELECT * FROM reviews WHERE kind='candidate' AND target_id=? ORDER BY t DESC LIMIT 1", (cid,)).fetchone()
    return dict(r) if r else None


def clean_tags(raw) -> list[str]:
    raw = raw if isinstance(raw, list) else [raw] if raw else []
    return [t for t in dict.fromkeys(SAME_TAG.get(x, x) for x in raw) if t in TAG_LABEL]


def save_review(conn, cid: str, verdict: str, tags: list[str], note: str, page: str,
                seconds: float | None = None) -> bool:
    """Store one rating with tags (the latest per clip counts). Returns False if it only repeats
    the latest one."""
    if verdict not in dict(VERDICTS):
        return False
    tags = clean_tags(tags)
    note = (note or "").strip()[:2000]
    prev = latest_review(conn, cid)
    if prev and prev["verdict"] == verdict and set(json.loads(prev["reasons"] or "[]")) == set(tags) and not note:
        return False
    conn.execute("INSERT INTO reviews(target_id,kind,t,verdict,reasons,note,seconds,page) VALUES(?,?,?,?,?,?,?,?)",
                 (cid, "candidate", time.time(), verdict, json.dumps(tags), note, seconds, page))
    return True


def tag_text(tags: list[str], note: str = "") -> str:
    return ", ".join([*(TAG_LABEL.get(t, t) for t in tags), *([note] if note else [])])


def decisions(conn) -> dict[str, dict]:
    """login -> {"approved": n, "rejected": n}: clips judged good and bad (see labeled())."""
    out: dict[str, dict] = {}
    # Twitch top clips were picked by viewers, not our detector: they teach the caption model
    # (summary, examples) but do not move a streamer's clip budget.
    top = {r[0] for r in conn.execute("SELECT id FROM candidates WHERE source IS NOT NULL")}
    for cid, d in labeled(conn).items():
        if cid in top:
            continue
        x = out.setdefault(d["login"], {"approved": 0, "rejected": 0})
        x["approved" if d["good"] else "rejected"] += 1
    return out


def weight(approved: int, rejected: int, tcfg: dict) -> float:
    k = float(tcfg["prior"])
    return (approved + k) / (approved + rejected + 2 * k)


def factor_of(w: float, tcfg: dict) -> float:
    return max(float(tcfg["min_factor"]), min(float(tcfg["max_factor"]), w / 0.5))


def bonus_of(w: float, tcfg: dict) -> float:
    return float(tcfg["score_bonus"]) * (w - 0.5)


def table(conn, cfg) -> dict[str, dict]:
    """login -> {"approved", "rejected", "owner_weight", "audience_n", "audience_weight",
    "audience_share", "weight", "factor", "bonus"}; empty when taste is off. The weight is the
    owner's decisions with how the streamer's posted clips did mixed in (analytics.mix), once
    enough posted clips have numbers."""
    from . import analytics

    tcfg = cfg["taste"]
    if not tcfg.get("enabled", True):
        return {}
    try:
        aud = analytics.audience(conn, cfg)
    except Exception:  # noqa: BLE001  (results never block budgets)
        aud = {"active": False}
    dec = decisions(conn)
    logins = set(dec) | (set(aud.get("by_login", {})) if aud.get("active") else set())
    out = {}
    for login in logins:
        d = dec.get(login, {"approved": 0, "rejected": 0})
        ow = weight(d["approved"], d["rejected"], tcfg)
        w, share = analytics.mix(ow, login, aud, tcfg)
        a = aud.get("by_login", {}).get(login) or {}
        out[login] = {**d, "owner_weight": round(ow, 3), "audience_n": a.get("n", 0), "audience_weight": a.get("weight"),
                      "audience_share": round(share, 3), "weight": round(w, 3), "factor": round(factor_of(w, tcfg), 3),
                      "bonus": round(bonus_of(w, tcfg), 2)}
    return out


def factor_for(conn, cfg, login: str) -> float:
    return table(conn, cfg).get(login, {}).get("factor", 1.0)


def channel_budget(base: int, factor: float) -> int:
    """Clips per hour for one streamer: at least 1."""
    return max(1, int(round(base * factor)))


def rescore(conn, cfg, login: str | None = None) -> int:
    """Recompute stored scores (model rating, chat spike, review verdict, taste) for a streamer's
    open posts after a decision changed the taste. Returns rows updated."""
    from . import analytics

    tab = table(conn, cfg)
    traits = analytics.traits(conn, cfg)
    verdicts = posts.latest_verdicts(conn)
    sql = ("SELECT p.candidate_id, p.login, p.llm_score, c.peak_ratio, c.source, c.game_id, c.refined_start, "
           "c.refined_end, c.clamp_start, c.clamp_end, c.edited_dur FROM posts p "
           "JOIN candidates c ON c.id=p.candidate_id "
           "WHERE p.llm_score IS NOT NULL AND p.status IN ('draft','approved','auto_picked')")
    args: tuple = ()
    if login:
        sql += " AND p.login=?"
        args = (login,)
    n = 0
    for r in conn.execute(sql, args).fetchall():
        s = posts.score(r["llm_score"], posts.score_ratio(r, cfg), verdicts.get(r["candidate_id"]),
                        tab.get(r["login"], {}).get("bonus", 0.0), analytics.trait_effect(conn, cfg, traits, r)[0])
        conn.execute("UPDATE posts SET score=? WHERE candidate_id=?", (s, r["candidate_id"]))
        n += 1
    posts.refresh_shortlist(conn, cfg)  # new scores can change which clips make the day's best
    return n


def labeled(conn) -> dict[str, dict]:
    """Every clip the owner judged: cid -> {"good": bool, "t", "login", "tags", "note"}. The latest
    of the posting decision and the latest rating wins; a rating's tags also apply to an equal or
    later decision, and "Not sure" only adds tags."""
    out: dict[str, dict] = {}
    removed = {r[0] for r in conn.execute("SELECT id FROM candidates WHERE status='removed'")}  # streamer removed
    for r in conn.execute("SELECT candidate_id, login, status, status_at FROM posts WHERE status IN ('approved','posted','rejected') "
                          "AND COALESCE(status_by,'') NOT IN ('model','auto')"):
        if r["candidate_id"] in removed:
            continue
        out[r["candidate_id"]] = {"good": r["status"] != "rejected", "t": r["status_at"] or 0, "login": r["login"],
                                  "tags": [], "note": ""}
    for r in conn.execute("SELECT candidate_id, t, reasons, text FROM post_feedback WHERE kind='reject' ORDER BY t"):
        if r["candidate_id"] in out:  # reject reasons from before ratings existed
            out[r["candidate_id"]].update(tags=clean_tags(json.loads(r["reasons"] or "[]")), note=(r["text"] or "").strip())
    latest: dict = {}
    for r in conn.execute("SELECT r.*, c.login FROM reviews r JOIN candidates c ON c.id=r.target_id "
                          "WHERE r.kind='candidate' AND c.status<>'removed' ORDER BY r.t"):
        latest[r["target_id"]] = r
    for cid, r in latest.items():
        tags = clean_tags(json.loads(r["reasons"] or "[]"))
        note = (r["note"] or "").strip()
        dec = out.get(cid)
        if r["verdict"] in ("accept", "reject"):
            good = r["verdict"] == "accept"
            if dec is None or r["t"] >= dec["t"]:
                out[cid] = {"good": good, "t": r["t"], "login": r["login"], "tags": tags, "note": note}
            elif dec["good"] == good and (tags or note):
                dec.update(tags=tags, note=note)
        elif dec is not None and (tags or note):
            dec.update(tags=tags, note=note)
    return out


def summary(conn) -> dict:
    lab = labeled(conn)
    good = Counter(t for d in lab.values() if d["good"] for t in d["tags"])
    bad = Counter(t for d in lab.values() if not d["good"] for t in d["tags"])
    return {"n_good": sum(1 for d in lab.values() if d["good"]), "n_bad": sum(1 for d in lab.values() if not d["good"]),
            "good": good, "bad": bad}


def _what(conn, cid: str) -> str:
    r = conn.execute("SELECT p.llm_reason, p.caption, c.dir FROM candidates c LEFT JOIN posts p ON p.candidate_id=c.id "
                     "WHERE c.id=?", (cid,)).fetchone()
    if r is None:
        return ""
    what = r["llm_reason"] or r["caption"] or ""
    if not what and r["dir"]:
        try:
            what = "said: " + json.loads((Path(r["dir"]) / "evidence.json").read_text()).get("caption_text", "")
        except (OSError, json.JSONDecodeError):
            pass
    return what.strip()[:160]


def examples(conn, n: int) -> dict:
    """Recent judged clips as short lines for the caption model (what happened, and why it was
    liked or not), plus a one-line summary of the owner's most used tags."""
    out: dict = {"approved": [], "rejected": [], "summary": ""}
    if n <= 0:
        return out
    lab = sorted(labeled(conn).items(), key=lambda kv: -kv[1]["t"])
    for kind, good in (("approved", True), ("rejected", False)):
        for cid, d in [kv for kv in lab if kv[1]["good"] == good][:n]:
            why = tag_text(d["tags"], d["note"][:120])
            out[kind].append(f"{d['login']}: {_what(conn, cid)}" + (f" (why: {why})" if why else ""))
    s = summary(conn)
    parts = []
    for key, label in (("good", "liked"), ("bad", "disliked")):
        top = ", ".join(f"{TAG_LABEL.get(t, t)} ({c})" for t, c in s[key].most_common(5))
        if top:
            parts.append(f"In the {s['n_' + key]} clips the owner {label}, most noted: {top}.")
    out["summary"] = " ".join(parts)
    return out
