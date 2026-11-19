"""`clips` command: services and management."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config as config_mod
from . import db


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    for noisy in ("urllib3", "streamlink", "websockets", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def cmd_status(cfg, args) -> int:
    from .web import App, status_json

    st = status_json(App(cfg))
    if args.json:
        print(json.dumps(st, indent=1, default=str))
        return 0
    tz = ZoneInfo(cfg["run"]["timezone"])
    run = st["run"]
    print(f"Run: {run['run_id']} day {run['day']} (ends {datetime.fromtimestamp(run['planned_end'], tz):%Y-%m-%d %H:%M})"
          if run else "Run: none started (acceptance phase)")
    print("Heartbeats:", ", ".join(f"{k} {'-' if v is None else f'{v:.0f}s'}" for k, v in st["heartbeats_age_s"].items()),
          "| auth", "ok" if st["auth"].get("ok") else f"NOT OK {st['auth'].get('error', '')}")
    cat = st["category"] or {}
    print(f"Category: {cat.get('name')} id={cat.get('id')}")
    print(f"{'channel':16} {'state':17} {'category':28} {'viewers':>8} {'video':>10} {'chat':>8} {'lat':>5}")
    for c in st["channels"]:
        seg = "-" if c["last_segment_age_s"] is None else f"{c['last_segment_age_s']:.0f}s"
        chat = "-" if c["last_chat_age_s"] is None else f"{c['last_chat_age_s']:.0f}s"
        lat = "-" if c["latency_s"] is None else f"{c['latency_s']:.1f}"
        print(f"{c['login']:16} {c['state'] or '-':17} {(c['game'] or '-')[:28]:28} {c['viewers'] or '-':>8} "
              f"{(c['quality'] or '-') + ' ' + seg:>10} {chat:>8} {lat:>5}")
    print("Candidates 24h:", st["candidates_24h"], "| oldest queued:", st["oldest_queued_age_s"])
    print(f"Disk: raw {st['disk']['raw_gb']:.1f}/{st['disk']['raw_quota_gb']} GB, media used {st['disk']['media_used_gb']:.1f} GB")
    return 0


def cmd_run(cfg, args) -> int:
    conn = db.connect(cfg["paths"]["state_db"])
    db.init(conn)
    tz = ZoneInfo(cfg["run"]["timezone"])
    if args.action == "start":
        if db.active_run(conn):
            print("A run is already active:", dict(db.active_run(conn)))
            return 1
        now = time.time()
        rid = args.id or f"pilot-{datetime.fromtimestamp(now, tz):%Y%m%d-%H%M}"
        rev = (Path(__file__).resolve().parent.parent / "REVISION")
        rev = rev.read_text().strip() if rev.exists() else "dev"
        conn.execute("INSERT INTO runs(run_id,started_at,planned_end,config_hash,revision,note) VALUES(?,?,?,?,?,?)",
                     (rid, now, now + float(args.days) * 86400, config_mod.behaviour_hash(cfg), rev, args.note))
        db.event(conn, "run_start", detail={"run": rid, "days": args.days})
        print(f"Started {rid}: {datetime.fromtimestamp(now, tz):%Y-%m-%d %H:%M:%S} to "
              f"{datetime.fromtimestamp(now + float(args.days) * 86400, tz):%Y-%m-%d %H:%M:%S} ({tz.key})")
    elif args.action == "status":
        for r in conn.execute("SELECT * FROM runs ORDER BY started_at"):
            print(dict(r))
    elif args.action == "stop":
        conn.execute("UPDATE runs SET ended_at=? WHERE ended_at IS NULL", (time.time(),))
        db.event(conn, "run_stop", detail=args.note)
        print("Stopped active run (the original record is kept).")
    return 0


def cmd_replay(cfg, args) -> int:
    """Re-run the detector over an archived chat file (evaluation harness, no writes)."""
    from .detector import Detector

    cfg = config_mod.override(cfg, args.set or [])
    det = Detector(cfg["detect"])
    ignore = {u.lower() for u in cfg["chat"]["ignore_users"]}
    events = []
    last = None
    with open(args.chat) as fh:
        for line in fh:
            m = json.loads(line)
            if "notice" in m:
                if m["notice"] == "raid":
                    det.notice(m["t"], "raid")
                continue
            if m.get("x") or (m.get("n") or "") in ignore:
                continue
            det.add(m["t"], m.get("u") or m.get("n"))
            events += det.evaluate(m["t"] - cfg["detect"]["eval_delay_s"])
            last = m["t"]
    if last:
        events += det.evaluate(last + 600)
    tz = ZoneInfo(cfg["run"]["timezone"])
    for e in events:
        print(json.dumps({"onset": e.onset, "onset_local": datetime.fromtimestamp(e.onset, tz).strftime("%H:%M:%S"),
                          "peak": e.peak, "end": e.end, "ratio": e.peak_ratio, "unique": e.peak_unique,
                          "flags": e.flags, "merged": e.merged}))
    print(f"# {len(events)} events with {args.set or 'current config'}", file=sys.stderr)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="clips")
    p.add_argument("--config")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("monitor", "chat", "worker", "web", "init-db", "report", "retention", "backup-state"):
        sp = sub.add_parser(name)
        if name == "retention":
            sp.add_argument("--dry-run", action="store_true")
        if name == "report":
            sp.add_argument("--last-hours", type=float,
                            help="print a report for the last N hours (any time, no files written)")
    sp = sub.add_parser("record")
    sp.add_argument("login")
    sp = sub.add_parser("auth")
    sp.add_argument("action", choices=["login", "status", "refresh"])
    sp = sub.add_parser("status")
    sp.add_argument("--json", action="store_true")
    sp = sub.add_parser("run")
    sp.add_argument("action", choices=["start", "status", "stop"])
    sp.add_argument("--days", type=float, default=7)
    sp.add_argument("--id")
    sp.add_argument("--note", default="")
    sp = sub.add_parser("replay-detect")
    sp.add_argument("chat")
    sp.add_argument("--set", action="append", help="override, e.g. detect.trigger_ratio=2.5")
    sp = sub.add_parser("story")
    sp.add_argument("candidate")
    sp = sub.add_parser("rerender", help="render a candidate again with the current settings")
    sp.add_argument("candidate")
    sp = sub.add_parser("candidates")
    sp.add_argument("--status")
    sp.add_argument("--limit", type=int, default=30)
    sp = sub.add_parser("frame")
    sp.add_argument("candidate")
    sp.add_argument("--at", type=float, default=30)
    sp.add_argument("--out", default="/tmp/frame.jpg")
    args = p.parse_args(argv)
    _setup_logging(args.verbose)
    cfg = config_mod.load(args.config)

    if args.cmd == "monitor":
        from .monitor import Monitor
        Monitor(cfg).run()
    elif args.cmd == "record":
        from .recorder import Recorder
        Recorder(cfg, args.login).run()
    elif args.cmd == "chat":
        from .chat import Collector
        asyncio.run(Collector(cfg).run())
    elif args.cmd == "worker":
        from .worker import Worker
        Worker(cfg).run()
    elif args.cmd == "web":
        from .web import serve
        serve(cfg)
    elif args.cmd == "init-db":
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        from .monitor import sync_channels
        sync_channels(conn, cfg)
        print("ok")
    elif args.cmd == "auth":
        from . import twitch
        tw = cfg["twitch"]
        if args.action == "login":
            twitch.device_login(tw["client_id"], tw["scopes"], cfg["paths"]["token_file"])
        elif args.action == "refresh":
            tok = twitch.refresh(tw["client_id"], cfg["paths"]["token_file"])
            print("refreshed; expires in", round(tok["expires_at"] - time.time()), "s")
        else:
            tok = twitch.read_token(cfg["paths"]["token_file"])
            if not tok:
                print("no token")
                return 1
            v = twitch.validate(tok["access_token"])
            print(json.dumps({"user": tok.get("user_login"), "scopes": tok.get("scopes"),
                              "expires_in_s": round(tok["expires_at"] - time.time()),
                              "refresh_token_age_days": round((time.time() - tok.get("obtained_at", time.time())) / 86400, 1),
                              "validate_ok": bool(v)}))
    elif args.cmd == "status":
        return cmd_status(cfg, args)
    elif args.cmd == "run":
        return cmd_run(cfg, args)
    elif args.cmd == "report":
        if args.last_hours:
            from .report import build, to_markdown
            conn = db.connect(cfg["paths"]["state_db"])
            now = time.time()
            rep = build(conn, cfg, now - args.last_hours * 3600, now, f"Last {args.last_hours:g} hours")
            print(to_markdown(rep, ZoneInfo(cfg["run"]["timezone"])))
            return 0
        from .report import run_reports
        written = run_reports(cfg)
        for w in written:
            print("wrote", w)
        if not written:
            print("no pilot run yet: use --last-hours N for a report on recent data", file=sys.stderr)
    elif args.cmd == "retention":
        from .retention import enforce
        print(json.dumps(enforce(cfg, args.dry_run)))
    elif args.cmd == "backup-state":
        from .retention import backup_state
        print(backup_state(cfg))
    elif args.cmd == "replay-detect":
        return cmd_replay(cfg, args)
    elif args.cmd == "story":
        from .worker import Worker
        w = Worker.__new__(Worker)
        w.cfg = cfg
        w.conn = db.connect(cfg["paths"]["state_db"])
        print(w.enqueue_story(args.candidate))
    elif args.cmd == "rerender":
        conn = db.connect(cfg["paths"]["state_db"])
        r = conn.execute("SELECT * FROM candidates WHERE id=?", (args.candidate,)).fetchone()
        if r is None or r["snippet_t0"] is None:
            print("no such candidate with an extracted snippet", file=sys.stderr)
            return 1
        d = Path(r["dir"])
        if (d / "portrait.mp4").exists():
            import shutil
            shutil.copy(d / "portrait.mp4", d / "portrait.prev.mp4")
        db.update(conn, "candidates", "id", r["id"], status="queued", status_reason="rerender", queued_at=time.time(),
                  attempts=0, error=None)
        db.event(conn, "rerender", r["login"], {"id": r["id"], "previous_status": r["status"]})
        print(f"queued {r['id']} (previous render kept as portrait.prev.mp4)")
    elif args.cmd == "candidates":
        conn = db.connect(cfg["paths"]["state_db"])
        tz = ZoneInfo(cfg["run"]["timezone"])
        sql, a = "SELECT * FROM candidates", []
        if args.status:
            sql += " WHERE status=?"
            a.append(args.status)
        for r in conn.execute(sql + " ORDER BY created_at DESC LIMIT ?", (*a, args.limit)):
            print(f"{datetime.fromtimestamp(r['created_at'], tz):%m-%d %H:%M:%S} {r['status']:11} {r['id']:48} "
                  f"x{r['peak_ratio'] or 0:<5.1f} {r['status_reason'] or ''} {r['flags']}")
    elif args.cmd == "frame":
        from . import render
        conn = db.connect(cfg["paths"]["state_db"])
        r = conn.execute("SELECT dir FROM candidates WHERE id=?", (args.candidate,)).fetchone()
        render.frame(Path(r["dir"]) / "snippet.mp4", args.at, Path(args.out), 1280)
        print(args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        # output piped into head/grep -q: exit quietly instead of printing a traceback
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(0)
