"""Daily and final pilot reports (machine-readable JSON + Markdown), daily review sample."""

from __future__ import annotations

import json
import os
import random
import statistics
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, eligibility
from .config import Config

DEFINITIONS = {
    "trigger_to_ready_s": "ready_at - created_at (candidate row written when the chat event closed)",
    "source_end_to_ready_s": "ready_at - (refined clip end in Twitch PDT + measured playlist delivery latency): "
                             "time from the last clip second reaching the recorder to the finished clip",
    "eligible_s": "verified spans in the streamer's categories (first..last observation in one category, edge "
                  "margins applied) inside the period",
    "live_gta6_category_s": "live time in one of the streamer's categories (GTA VI for everyone until categories "
                            "per streamer, 2026-11-21; the key keeps its name so reports compare)",
    "observed_live_s": "time between consecutive successful polls (<= 2.5x poll interval apart) where the channel was live",
    "recorded_media_s": "duration of recorded HLS segments (PDT based) inside the period",
    "accepted": "reviews with verdict accept (latest review per candidate, given on the Review page or, from "
                "2026-11-20, as a rating on the Posts page); unrated candidates are not accepted",
}


def _pct(vals: list[float], p: float) -> float | None:
    if not vals:
        return None
    vals = sorted(vals)
    k = (len(vals) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 2)


def _overlap(a0, a1, b0, b1) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def availability(conn, cfg: Config, t0: float, t1: float, cat_id: str | None) -> dict:
    from . import watch

    cats = watch.ids_by_login(conn)
    poll = float(cfg["twitch"]["poll_interval_s"])
    margin = float(cfg["twitch"]["boundary_margin_s"])
    out: dict[str, dict] = {}
    logins = [r["login"] for r in conn.execute("SELECT login FROM channels WHERE enabled=1 ORDER BY cfg_order")]
    for login in logins:
        d = {"observed_live_s": 0.0, "live_gta6_category_s": 0.0, "live_other_category_s": 0.0, "poll_failures": 0,
             "eligible_s": 0.0, "recording_s": 0.0, "recorded_media_s": 0.0, "recorded_eligible_media_s": 0.0,
             "media_gaps": {}, "chat_gaps_s": 0.0, "chat_gaps": 0, "failed_starts": 0, "record_errors": 0,
             "playlist_reresolves": 0, "capacity_waits": 0, "streams": set()}
        prev = None
        for o in conn.execute("SELECT * FROM observations WHERE login=? AND t>=? AND t<? ORDER BY t", (login, t0 - 3 * poll, t1)):
            if not o["ok"]:
                d["poll_failures"] += 1 if o["t"] >= t0 else 0
                continue
            if prev is not None and prev["live"] and o["t"] - prev["t"] <= 2.5 * poll:
                dt = _overlap(prev["t"], o["t"], t0, t1)
                d["observed_live_s"] += dt
                if prev["game_id"] and prev["game_id"] in (cats.get(login) or {cat_id}):
                    d["live_gta6_category_s"] += dt
                else:
                    d["live_other_category_s"] += dt
                if prev["stream_id"]:
                    d["streams"].add(prev["stream_id"])
            prev = o
        spans = []
        for iv in conn.execute("SELECT * FROM eligible_intervals WHERE login=? AND last_obs>? AND first_obs<?", (login, t0, t1)):
            s, e = eligibility.verified_span(iv, margin)
            if e > s:
                spans.append((iv["stream_id"], s, e))
                d["eligible_s"] += _overlap(s, e, t0, t1)
        for r in conn.execute("SELECT started_at, COALESCE(ended_at, ?) e FROM recordings WHERE login=? AND COALESCE(ended_at, ?)>? "
                              "AND started_at<?", (time.time(), login, time.time(), t0, t1)):
            d["recording_s"] += _overlap(r["started_at"], r["e"], t0, t1)
        for ch in conn.execute("SELECT stream_id, pdt_start, pdt_end FROM chunks WHERE login=? AND pdt_end>? AND pdt_start<?",
                               (login, t0, t1)):
            if ch["pdt_start"] is None:
                continue
            d["recorded_media_s"] += _overlap(ch["pdt_start"], ch["pdt_end"], t0, t1)
            for sid, s, e in spans:
                if sid == ch["stream_id"]:
                    a, b = max(s, t0), min(e, t1)
                    d["recorded_eligible_media_s"] += _overlap(ch["pdt_start"], ch["pdt_end"], a, b)
        for g in conn.execute("SELECT * FROM gaps WHERE login=? AND t_end>? AND t_start<?", (login, t0, t1)):
            dur = _overlap(g["t_start"], g["t_end"], t0, t1)
            if g["kind"] == "chat":
                d["chat_gaps"] += 1
                d["chat_gaps_s"] += dur
            else:
                key = g["reason"].split(":")[0]
                gg = d["media_gaps"].setdefault(key, {"count": 0, "seconds": 0.0})
                gg["count"] += 1
                gg["seconds"] = round(gg["seconds"] + dur, 1)
        for kind, key in (("failed_start", "failed_starts"), ("record_error", "record_errors"),
                          ("playlist_reresolve", "playlist_reresolves"), ("capacity_wait", "capacity_waits")):
            d[key] = conn.execute("SELECT COUNT(*) FROM events WHERE login=? AND kind=? AND t>=? AND t<?",
                                  (login, kind, t0, t1)).fetchone()[0]
        d["eligible_not_recorded_s"] = max(0.0, d["eligible_s"] - d["recorded_eligible_media_s"])
        d["streams"] = sorted(d["streams"])
        for k, v in list(d.items()):
            if isinstance(v, float):
                d[k] = round(v, 1)
        out[login] = d
    return out


def candidate_stats(conn, t0: float, t1: float) -> dict:
    rows = conn.execute("SELECT * FROM candidates WHERE created_at>=? AND created_at<? AND preset='short' "
                        "AND source IS NULL", (t0, t1)).fetchall()  # Twitch top clips are not the detector's
    latest = {}
    for r in conn.execute("SELECT * FROM reviews WHERE kind='candidate' ORDER BY t"):
        latest[r["target_id"]] = r
    per: dict[str, dict] = {}

    def blank():
        return {"triggered": 0, "merged_events": 0, "by_status": {}, "status_reasons": {}, "flags": {},
                "ready": 0, "accepted": 0, "rejected": 0, "unsure": 0, "unrated_ready": 0, "reject_reasons": {},
                "review_seconds": [], "trigger_to_ready_s": [], "source_end_to_ready_s": [], "asr_s": [], "render_s": [],
                "queue_wait_s": [], "peak_ratio": []}

    glob = blank()
    for r in rows:
        for d in (per.setdefault(r["login"], blank()), glob):
            d["triggered"] += 1
            d["by_status"][r["status"]] = d["by_status"].get(r["status"], 0) + 1
            if r["status_reason"]:
                d["status_reasons"][r["status_reason"]] = d["status_reasons"].get(r["status_reason"], 0) + 1
            for f in json.loads(r["flags"] or "[]"):
                d["flags"][f] = d["flags"].get(f, 0) + 1
            d["peak_ratio"].append(r["peak_ratio"] or 0)
            if r["status"] == "ready":
                d["ready"] += 1
                d["trigger_to_ready_s"].append(r["ready_at"] - r["created_at"])
                if r["refined_end"]:
                    delivery = (r["latency_offset"] or 0)
                    d["source_end_to_ready_s"].append(r["ready_at"] - (r["refined_end"] + delivery))
                if r["asr_s"] is not None:
                    d["asr_s"].append(r["asr_s"])
                if r["render_s"] is not None:
                    d["render_s"].append(r["render_s"])
                if r["queued_at"] and r["started_proc_at"]:
                    d["queue_wait_s"].append(r["started_proc_at"] - r["queued_at"])
                rv = latest.get(r["id"])
                if rv is None:
                    d["unrated_ready"] += 1
                else:
                    key = {"accept": "accepted", "reject": "rejected"}.get(rv["verdict"], "unsure")
                    d[key] += 1
                    if rv["seconds"]:
                        d["review_seconds"].append(rv["seconds"])
                    if rv["verdict"] == "reject":
                        for reason in json.loads(rv["reasons"] or "[]"):
                            d["reject_reasons"][reason] = d["reject_reasons"].get(reason, 0) + 1

    def finish(d):
        for k in ("trigger_to_ready_s", "source_end_to_ready_s", "asr_s", "render_s", "queue_wait_s", "review_seconds",
                  "peak_ratio"):
            vals = d.pop(k)
            d[k] = {"n": len(vals), "p50": _pct(vals, 0.5), "p95": _pct(vals, 0.95)}
        rated = d["accepted"] + d["rejected"] + d["unsure"]
        d["rated"] = rated
        rs = d["review_seconds"]
        d["review_minutes_per_accepted"] = (round(rs["p50"] * rated / 60 / d["accepted"], 2)
                                            if d["accepted"] and rs["p50"] else None)
        return d

    return {"global": finish(glob), "per_channel": {k: finish(v) for k, v in per.items()}}


def eval_stats(conn, t0: float, t1: float) -> dict:
    rows = conn.execute("SELECT * FROM eval_windows WHERE created_at>=? AND created_at<?", (t0, t1)).fetchall()
    latest = {r["target_id"]: r["verdict"] for r in conn.execute("SELECT * FROM reviews WHERE kind='eval' ORDER BY t")}
    out = {"windows": len(rows), "missed": 0, "nothing": 0, "unsure": 0, "unrated": 0, "per_channel": {}}
    for r in rows:
        v = latest.get(r["id"])
        key = {"missed": "missed", "nothing": "nothing", "unsure": "unsure"}.get(v, "unrated")
        out[key] += 1
        pc = out["per_channel"].setdefault(r["login"], {"windows": 0, "missed": 0})
        pc["windows"] += 1
        pc["missed"] += 1 if v == "missed" else 0
    return out


def resource_stats(conn, t0: float, t1: float) -> dict:
    rows = conn.execute("SELECT * FROM resource_samples WHERE t>=? AND t<? ORDER BY t", (t0, t1)).fetchall()
    if len(rows) < 2:
        return {"samples": len(rows)}
    ncpu = os.cpu_count() or 1
    cpu = []
    for a, b in zip(rows, rows[1:]):
        # A counter that went down was reset (container reboot): skip that interval.
        if a["cpu_usec"] is not None and b["cpu_usec"] is not None and b["t"] > a["t"] and b["cpu_usec"] >= a["cpu_usec"]:
            cpu.append(100.0 * (b["cpu_usec"] - a["cpu_usec"]) / 1e6 / (b["t"] - a["t"]) / ncpu)
    first, last = rows[0], rows[-1]
    # Sum per-interval increases; after a reset (counter went down) count the new value from zero.
    rx_vals = [r["net_rx"] for r in rows if r["net_rx"] is not None]
    rx = sum((b - a) if b >= a else b for a, b in zip(rx_vals, rx_vals[1:])) if len(rx_vals) > 1 else None
    span = last["t"] - first["t"]
    gpu = [r["gpu_util"] for r in rows if r["gpu_util"] is not None]
    vram = [r["vram_used"] for r in rows if r["vram_used"] is not None]
    mem = [r["mem_bytes"] for r in rows if r["mem_bytes"] is not None]
    return {
        "samples": len(rows), "cpu_pct_of_container_cores": {"avg": round(statistics.mean(cpu), 1) if cpu else None,
                                                              "p95": _pct(cpu, 0.95)},
        "mem_gb": {"avg": round(statistics.mean(mem) / 1e9, 2) if mem else None, "max": round(max(mem) / 1e9, 2) if mem else None},
        "gpu_util_pct": {"avg": round(statistics.mean(gpu), 1) if gpu else None, "max": max(gpu) if gpu else None,
                         "active_share": round(sum(1 for g in gpu if g > 5) / len(gpu), 3) if gpu else None},
        "vram_gb_whole_gpu": {"max": round(max(vram) / 1e9, 2) if vram else None},
        "net_rx_gb": round(rx / 1e9, 2) if rx is not None else None,
        "net_rx_avg_mbit_s": round(rx * 8 / 1e6 / span, 2) if rx is not None and span > 0 else None,
        "media_used_gb": {"start": round((first["media_used"] or 0) / 1e9, 1), "end": round((last["media_used"] or 0) / 1e9, 1)},
        "raw_gb_end": round((last["raw_bytes"] or 0) / 1e9, 1),
        "max_concurrent_recordings": max((r["recordings"] or 0) for r in rows),
        "max_queue_len": max((r["queue_len"] or 0) for r in rows),
        "note": "GPU numbers are for the whole GPU: NVML inside a container cannot attribute host PIDs, "
                "so per-container GPU use needs host-side monitoring.",
    }


def health(conn, cfg: Config) -> dict:
    now = time.time()
    hb = {k: db.meta_get(conn, f"{k}_heartbeat") for k in ("monitor", "chat", "worker")}
    problems = []
    for k, v in hb.items():
        if not v or now - v > 300:
            problems.append(f"{k} heartbeat stale ({'never' if not v else f'{(now - v) / 60:.0f} min'})")
    auth = db.meta_get(conn, "auth_state") or {}
    if not auth.get("ok"):
        problems.append(f"twitch auth not ok: {auth.get('error', 'unknown')}")
    for c in conn.execute("SELECT * FROM channels WHERE desired_capture=1"):
        if not c["rec_last_segment"] or now - c["rec_last_segment"] > 120:
            problems.append(f"{c['login']}: desired but no video segment for "
                            f"{'ever' if not c['rec_last_segment'] else f'{now - c['rec_last_segment']:.0f}s'}")
        if not c["chat_last_msg"] or now - c["chat_last_msg"] > 600:
            problems.append(f"{c['login']}: no chat message for "
                            f"{'ever' if not c['chat_last_msg'] else f'{now - c['chat_last_msg']:.0f}s'}")
    oldest = conn.execute("SELECT MIN(queued_at) FROM candidates WHERE status='queued'").fetchone()[0]
    if oldest and now - oldest > 3600:
        problems.append(f"oldest queued job waiting {(now - oldest) / 60:.0f} min")
    raw = conn.execute("SELECT COALESCE(SUM(bytes),0) FROM chunks WHERE deleted=0").fetchone()[0] / 1e9
    if raw > 0.95 * cfg["retention"]["raw_quota_gb"]:
        problems.append(f"raw video {raw:.0f} GB near quota")
    try:
        st = os.statvfs(cfg["paths"]["media_root"])
        free_gb = st.f_bavail * st.f_frsize / 1e9
        if free_gb < 50:
            problems.append(f"media volume only {free_gb:.0f} GB free")
    except OSError:
        free_gb = None
    return {"ok": not problems, "problems": problems, "media_free_gb": round(free_gb, 1) if free_gb else None,
            "heartbeat_age_s": {k: round(now - v) if v else None for k, v in hb.items()}}


def build(conn, cfg: Config, t0: float, t1: float, title: str) -> dict:
    cat = db.meta_get(conn, "category") or {}
    return {
        "title": title, "generated_at": time.time(), "period": {"start": t0, "end": t1},
        "category": cat, "config_hash_now": __import__("streamclips.config", fromlist=["behaviour_hash"]).behaviour_hash(cfg),
        "availability": availability(conn, cfg, t0, t1, cat.get("id")),
        "candidates": candidate_stats(conn, t0, t1),
        "missed_moments": eval_stats(conn, t0, t1),
        "resources": resource_stats(conn, t0, t1),
        "health_at_generation": health(conn, cfg),
        "spending": {"external_charges_usd": 0, "paid_services_used": [],
                     "note": "No paid API, SaaS uploader or subscription is configured. Local electricity, bandwidth "
                             "and storage use are in resources."},
        "config_changes": [dict(r) for r in conn.execute(
            "SELECT t, detail FROM events WHERE kind IN ('config_change','deploy') AND t>=? AND t<? ORDER BY t", (t0, t1))],
        "definitions": DEFINITIONS,
    }


def to_markdown(rep: dict, tz: ZoneInfo) -> str:
    f = lambda t: datetime.fromtimestamp(t, tz).strftime("%Y-%m-%d %H:%M") if t else "-"
    h = lambda s: f"{s / 3600:.2f} h"
    L = [f"# {rep['title']}", "", f"Period: {f(rep['period']['start'])} to {f(rep['period']['end'])} ({tz.key}). "
         f"Generated {f(rep['generated_at'])}.", ""]
    hl = rep["health_at_generation"]
    L += ["## Health", "OK" if hl["ok"] else "Problems:", *[f"- {p}" for p in hl["problems"]], ""]
    L += ["## Availability per channel", "",
          "| Channel | Live (obs) | In their category | Eligible | Recorded eligible | Not recorded | Media gaps | Chat gaps | Failed starts | Errors |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for login, d in rep["availability"].items():
        gaps = ", ".join(f"{k} {v['count']}x/{v['seconds']:.0f}s" for k, v in d["media_gaps"].items()) or "-"
        L.append(f"| {login} | {h(d['observed_live_s'])} | {h(d['live_gta6_category_s'])} | {h(d['eligible_s'])} | "
                 f"{h(d['recorded_eligible_media_s'])} | {h(d['eligible_not_recorded_s'])} | {gaps} | "
                 f"{d['chat_gaps']}x/{d['chat_gaps_s']:.0f}s | {d['failed_starts']} | {d['record_errors']} |")
    g = rep["candidates"]["global"]
    L += ["", "## Candidates", "",
          f"- Triggered {g['triggered']}, ready {g['ready']}, statuses {g['by_status']}",
          f"- Deferred/excluded/failed reasons: {g['status_reasons'] or '-'}",
          f"- Flags: {g['flags'] or '-'}",
          f"- Rated {g['rated']}: accepted {g['accepted']}, rejected {g['rejected']}, unsure {g['unsure']}; "
          f"unrated ready {g['unrated_ready']} (unrated is not accepted)",
          f"- Reject reasons: {g['reject_reasons'] or '-'}",
          f"- Review: p50 {g['review_seconds']['p50']} s per clip; {g['review_minutes_per_accepted']} min per accepted clip",
          "", "| Channel | Triggered | Ready | Accepted | Rejected | Unrated | Trigger to ready p50/p95 | Source end to ready p50/p95 |",
          "|---|---|---|---|---|---|---|---|"]
    for login, d in rep["candidates"]["per_channel"].items():
        L.append(f"| {login} | {d['triggered']} | {d['ready']} | {d['accepted']} | {d['rejected']} | {d['unrated_ready']} | "
                 f"{d['trigger_to_ready_s']['p50']} / {d['trigger_to_ready_s']['p95']} s | "
                 f"{d['source_end_to_ready_s']['p50']} / {d['source_end_to_ready_s']['p95']} s |")
    L += ["", f"Speed (all): trigger to ready p50 {g['trigger_to_ready_s']['p50']} s, p95 {g['trigger_to_ready_s']['p95']} s; "
              f"source end to ready p50 {g['source_end_to_ready_s']['p50']} s, p95 {g['source_end_to_ready_s']['p95']} s; "
              f"ASR p50 {g['asr_s']['p50']} s; render p50 {g['render_s']['p50']} s; queue wait p95 {g['queue_wait_s']['p95']} s.", ""]
    m = rep["missed_moments"]
    L += ["## Missed moments (non-spike sample)", "",
          f"{m['windows']} windows: missed {m['missed']}, nothing {m['nothing']}, unsure {m['unsure']}, unrated {m['unrated']}.", ""]
    r = rep["resources"]
    L += ["## Resources", "", "```", json.dumps(r, indent=1), "```", "",
          "## Spending", "", f"External charges: ${rep['spending']['external_charges_usd']}. {rep['spending']['note']}", "",
          f"Config hash at generation: {rep['config_hash_now']}. Definitions are in the JSON file."]
    return "\n".join(L) + "\n"


def assign_daily_sample(conn, cfg: Config, run, day: int) -> int:
    target = int(cfg["review"]["daily_target"])
    t0 = run["started_at"] + (day - 1) * 86400
    t1 = t0 + 86400
    have = conn.execute("SELECT login FROM candidates WHERE run_id=? AND daily_sample=?", (run["run_id"], day)).fetchall()
    if len(have) >= target:
        return 0
    pool = conn.execute("SELECT id, login FROM candidates WHERE run_id=? AND status='ready' AND preset='short' "
                        "AND daily_sample IS NULL AND created_at>=? AND created_at<?", (run["run_id"], t0, t1)).fetchall()
    rng = random.Random(f"{cfg['review']['eval_seed']}-{run['run_id']}-{day}-{len(have)}")
    by: dict[str, list] = {}
    for p in pool:
        by.setdefault(p["login"], []).append(p["id"])
    for v in by.values():
        rng.shuffle(v)
    counts: dict[str, int] = {}
    for h_ in have:
        counts[h_["login"]] = counts.get(h_["login"], 0) + 1
    added = 0
    while len(have) + added < target and any(by.values()):
        login = min((l for l in by if by[l]), key=lambda l: (counts.get(l, 0), l))
        cid = by[login].pop()
        conn.execute("UPDATE candidates SET daily_sample=? WHERE id=?", (day, cid))
        counts[login] = counts.get(login, 0) + 1
        added += 1
    return added


def run_reports(cfg: Config, now: float | None = None) -> list[str]:
    now = now or time.time()
    conn = db.connect(cfg["paths"]["state_db"])
    db.init(conn)
    tz = ZoneInfo(cfg["run"]["timezone"])
    written = []
    run = conn.execute("SELECT * FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
    if not run:
        return written
    out = Path(cfg["paths"]["reports_root"]) / run["run_id"]
    out.mkdir(parents=True, exist_ok=True)
    days = int(round((run["planned_end"] - run["started_at"]) / 86400))
    cur_day = int((min(now, run["planned_end"] - 1) - run["started_at"]) // 86400) + 1
    if run["ended_at"] is None:
        assign_daily_sample(conn, cfg, run, cur_day)
    for day in range(1, days + 1):
        t0 = run["started_at"] + (day - 1) * 86400
        t1 = t0 + 86400
        path = out / f"day-{day}.json"
        if t1 > now or path.exists():
            continue
        assign_daily_sample(conn, cfg, run, day)
        rep = build(conn, cfg, t0, t1, f"Clip pilot {run['run_id']}, day {day} of {days}")
        path.write_text(json.dumps(rep, indent=1, default=str))
        (out / f"day-{day}.md").write_text(to_markdown(rep, tz))
        written.append(str(path))
    partial = build(conn, cfg, run["started_at"], min(now, run["planned_end"]), f"Clip pilot {run['run_id']}, to date")
    (out / "to-date.json").write_text(json.dumps(partial, indent=1, default=str))
    (out / "to-date.md").write_text(to_markdown(partial, tz))
    written.append(str(out / "to-date.json"))
    if now >= run["planned_end"] and not (out / "final.json").exists():
        final = build(conn, cfg, run["started_at"], run["planned_end"], f"Clip pilot {run['run_id']}, full seven days")
        (out / "final.json").write_text(json.dumps(final, indent=1, default=str))
        (out / "final.md").write_text(to_markdown(final, tz))
        conn.execute("UPDATE runs SET ended_at=? WHERE run_id=? AND ended_at IS NULL", (run["planned_end"], run["run_id"]))
        (out / "DAY7-DUE.txt").write_text(
            f"The seven-day window of run {run['run_id']} ended {datetime.fromtimestamp(run['planned_end'], tz):%Y-%m-%d %H:%M} "
            f"({tz.key}). Services keep running. Review final.md and final.json, then make one measured change "
            "before starting the next run.\n")
        db.event(conn, "run_window_complete", detail={"run": run["run_id"]})
        written.append(str(out / "final.json"))
    db.meta_set(conn, "report_heartbeat", now)
    return written
