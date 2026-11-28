"""Replay tighter-cut timing against saved transcripts without changing live state."""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
from collections import Counter
from pathlib import Path

from . import cuts
from .config import load


def replay(conn, run_id: str, clip_cfg: dict) -> dict:
    run = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    if run is None:
        raise ValueError(f"unknown run {run_id!r}")
    rows = conn.execute("""SELECT * FROM candidates WHERE created_at>=? AND created_at<?
        AND preset='short' AND source IS NULL AND status='ready' ORDER BY created_at""",
        (run["started_at"], run["planned_end"])).fetchall()
    results = []
    unavailable = 0
    for row in rows:
        folder = Path(row["dir"])
        try:
            transcript = json.loads((folder / "transcript.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unavailable += 1
            continue
        origin = row["snippet_t0"]
        if origin is None or row["refined_start"] is None or row["refined_end"] is None:
            unavailable += 1
            continue
        start, end = row["refined_start"] - origin, row["refined_end"] - origin
        selection = cuts.select(start, end,
                                row["media_onset"] - origin if row["media_onset"] is not None else None,
                                row["media_peak"] - origin if row["media_peak"] is not None else None,
                                transcript.get("segments", []), clip_cfg)
        results.append({"candidate_id": row["id"], "login": row["login"],
                        "baseline_s": end - start, "proposed_s": selection.proposed_end - selection.proposed_start,
                        "source_available": (folder / "snippet.mp4").is_file(), "cut": selection.evidence()})
    proposals = [r for r in results if r["cut"]["reason"] == "proposal"]
    return {"run_id": run_id, "profile": cuts.PROFILE, "mode": clip_cfg.get("cut_mode", "off"),
            "summary": {"ready_candidates": len(rows), "replayed": len(results), "unavailable": unavailable,
                        "shorter_proposals": len(proposals),
                        "reasons": dict(Counter(r["cut"]["reason"] for r in results)),
                        "same_cases_baseline_median_s": statistics.median(r["baseline_s"] for r in proposals) if proposals else None,
                        "same_cases_proposed_median_s": statistics.median(r["proposed_s"] for r in proposals) if proposals else None,
                        "proposals_with_source": sum(r["source_available"] for r in proposals)},
            "limitation": "Timing only; semantic completeness, visual continuity and retention are unverified.",
            "clips": results}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", help="TOML config; only clip timing settings are used")
    parser.add_argument("--state-db", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--output", type=Path, required=True, help="New JSON report; existing files are refused")
    args = parser.parse_args()
    cfg = dict(load(args.config)["clip"], cut_mode="shadow")
    cuts.validate(cfg)
    db_path = Path(args.state_db).resolve()
    conn = sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        result = replay(conn, args.run, cfg)
    finally:
        conn.close()
    with args.output.open("x", encoding="utf-8") as fh:
        json.dump(result, fh, indent=1)
    print(json.dumps(result["summary"], indent=1))


if __name__ == "__main__":
    main()
