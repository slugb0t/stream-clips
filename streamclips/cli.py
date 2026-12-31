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


def _notify(cfg, args) -> int:
    """`clips notify set|test|status|off`: Discord messages. The webhook is read without echo and never printed."""
    import getpass

    from . import notify

    ncfg = cfg["notify"]
    if args.notify_cmd == "set":
        print("In Discord: channel settings > Integrations > Webhooks > New Webhook > Copy Webhook URL.")
        try:
            notify.save_webhook(ncfg, getpass.getpass("Webhook URL (input is hidden): "))
        except ValueError as exc:
            print(exc, file=sys.stderr)
            return 1
        print("Saved. Send a test with: clips notify test")
        return 0
    if args.notify_cmd == "off":
        notify.remove_webhook(ncfg)
        print("Discord webhook removed; no more messages.")
        return 0
    if args.notify_cmd == "test":
        if not notify.load_webhook(ncfg):
            print("No webhook stored: run `clips notify set` first.", file=sys.stderr)
            return 1
        ok = notify.send(cfg, "Test from the clips container: Discord messages work. "
                              f"You will hear about: {', '.join(ncfg['events']) or 'nothing (notify.events is empty)'}.",
                         force=True)
        print("Sent." if ok else "Discord did not take the message (see the log line above).")
        return 0 if ok else 1
    print(f"Discord webhook: {'stored' if notify.load_webhook(ncfg) else 'not stored'}; "
          f"messages {'on' if ncfg['enabled'] else 'off (notify.enabled = false)'}; "
          f"events: {', '.join(ncfg['events']) or 'none'}; links: {ncfg['site_url'] or 'none (notify.site_url)'}.")
    return 0


def _ig(cfg, args) -> int:
    """`clips ig login|status|publish|logout`. Secrets are read without echo and never printed."""
    import getpass

    from . import instagram

    icfg = cfg["instagram"]
    try:
        if args.ig_cmd == "login":
            print("Paste the values from the Meta App Dashboard and the Graph API Explorer (input is hidden).")
            app_id = input("App ID: ").strip()
            secret = getpass.getpass("App secret: ").strip()
            token = getpass.getpass("User access token: ").strip()
            info = instagram.login(icfg, app_id, secret, token, args.username)
            print(f"Connected @{info['username']} through the Facebook Page '{info['page_name']}'. "
                  f"Instagram publishing is {'on' if icfg['enabled'] else 'still off (instagram.enabled = false)'}, "
                  f"Facebook Reels {'on' if cfg['facebook']['enabled'] else 'still off (facebook.enabled = false)'}.")
            if info.get("missing"):
                print("Missing permissions (generate the token again with these ticked): " + ", ".join(info["missing"]))
            elif info.get("missing") is None:
                print("Could not check the token's permissions.")
            return 0
        if args.ig_cmd == "logout":
            Path(icfg["token_path"]).unlink(missing_ok=True)
            print("Instagram token removed.")
            return 0
        client = instagram.Client(icfg)
        if args.ig_cmd == "status":
            acc = client.account()
            used, total = client.quota()
            print(f"@{acc.get('username')}: {acc.get('followers_count', '?')} followers, {acc.get('media_count', '?')} posts. "
                  f"Published in the last 24 h: {used} of {total}. Publishing enabled: {icfg['enabled']}, "
                  f"automatic: {_auto_mode(cfg, 'instagram')}.")
            return 0
        if args.ig_cmd == "publish":
            if not args.candidate:
                print("usage: clips ig publish <candidate> [--dry-run]", file=sys.stderr)
                return 2
            conn = db.connect(cfg["paths"]["state_db"])
            row = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (args.candidate,)).fetchone()
            cand = conn.execute("SELECT * FROM candidates WHERE id=?", (args.candidate,)).fetchone()
            if row is None or cand is None:
                print("no such post", file=sys.stderr)
                return 1
            if args.dry_run:
                src = Path(cand["dir"]) / "portrait.mp4"
                tmp = Path(icfg["tmp_dir"]) / f"ig-dryrun-{args.candidate}.mp4"
                try:
                    instagram.prepare(src, tmp, int(icfg["audio_kbps"]))
                    instagram.fit(tmp, float(icfg.get("max_upload_mb") or 0), int(icfg["audio_kbps"]),
                                  int(icfg.get("max_video_kbps") or 10000))
                    size = tmp.stat().st_size
                finally:
                    tmp.unlink(missing_ok=True)
                used, total = client.quota()
                print(json.dumps({"caption": instagram.post_text(row, cand["login"], cfg["posts"]),
                                  "cover_at_s": instagram.cover_offset_ms(Path(cand["dir"])) / 1000,
                                  "upload_mb": round(size / 2**20, 1), "quota": f"{used} of {total}",
                                  "would_publish": True}, indent=1, ensure_ascii=False))
                return 0
            print(instagram.publish_post(conn, cfg, args.candidate, "cli") or "published (permalink not available)")
            return 0
    except instagram.InstagramError as exc:
        print(f"Instagram: {exc}", file=sys.stderr)
        return 1
    return 2


def _auto_mode(cfg, key: str) -> str:
    """<platform>.auto_publish as it applies now (posting while away can make it "all")."""
    from . import autopost

    mode = autopost.modes(db.connect(cfg["paths"]["state_db"]), cfg)[key]
    return mode if mode == cfg[key]["auto_publish"] else f"{mode} (posting while away; config: {cfg[key]['auto_publish']})"


def _fb(cfg, args) -> int:
    """`clips fb status|publish`: Facebook Reels through the Page of `clips ig login`."""
    from . import facebook, instagram

    try:
        client = facebook.Client(cfg)
        if args.fb_cmd == "status":
            page = client.page_info()
            print(f"Page '{page.get('name')}'. Publishing enabled: {cfg['facebook']['enabled']}, "
                  f"automatic: {_auto_mode(cfg, 'facebook')}.")
            return 0
        if args.fb_cmd == "publish":
            if not args.candidate:
                print("usage: clips fb publish <candidate> [--dry-run]", file=sys.stderr)
                return 2
            conn = db.connect(cfg["paths"]["state_db"])
            row = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (args.candidate,)).fetchone()
            cand = conn.execute("SELECT * FROM candidates WHERE id=?", (args.candidate,)).fetchone()
            if row is None or cand is None:
                print("no such post", file=sys.stderr)
                return 1
            if args.dry_run:
                icfg = cfg["instagram"]
                tmp = Path(icfg["tmp_dir"]) / f"fb-dryrun-{args.candidate}.mp4"
                try:
                    instagram.prepare(Path(cand["dir"]) / "portrait.mp4", tmp, int(icfg["audio_kbps"]))
                    size = tmp.stat().st_size
                finally:
                    tmp.unlink(missing_ok=True)
                print(json.dumps({"page": client.page_info().get("name"),
                                  "description": instagram.post_text(row, cand["login"], cfg["posts"]),
                                  "upload_mb": round(size / 2**20, 1), "would_publish": True}, indent=1, ensure_ascii=False))
                return 0
            print(facebook.publish_post(conn, cfg, args.candidate, "cli") or "published (link not available)")
            return 0
    except (facebook.FacebookError, instagram.InstagramError) as exc:
        print(f"Facebook: {exc}", file=sys.stderr)
        return 1
    return 2


def cmd_model(cfg, args) -> int:
    """`clips model`: the same list and actions as the Settings page."""
    import getpass

    from . import models

    conn = db.connect(cfg["paths"]["state_db"])
    db.init(conn)
    try:
        if args.model_cmd == "use":
            print(models.choose(conn, cfg, args.id or models.AUTO, "cli"))
            try:
                if models.is_off(conn, cfg, args.id):
                    print(f"It is off, so clips waits. Start it with: clips model switch {args.id}")
            except models.ModelError as exc:  # the choice is saved, only the hint is missing
                print(f"Could not check whether it is on: {exc}")
        elif args.model_cmd == "add":
            key = (getpass.getpass("API key: ") if sys.stdin.isatty() else sys.stdin.readline()) if args.key else ""
            print(models.add(conn, cfg, {"url": args.url, "name": args.name, "model": args.model, "vision": args.vision,
                                         "key": key, "json_mode": "object" if args.json_object else "schema"}, "cli"))
        elif args.model_cmd == "remove":
            print(models.remove(conn, cfg, args.id, "cli"))
        elif args.model_cmd == "switch":
            st = models.run_switch(conn, cfg, models.begin_switch(conn, cfg, args.id, "cli"))
            print(f"{st['name']} is ready after {st['took_s']} s" if st["state"] == "done" else f"Failed: {st['error']}")
            return 0 if st["state"] == "done" else 1
        else:
            v = models.view(conn, cfg)
            print("Choice:", v["choice"])
            for s in v["servers"]:
                print(f"{'*' if s['id'] == v['using'] else ' '} {s['id']:20} {s['state']:8} "
                      f"{'images' if s['vision'] else 'text':7} {s['model']}  {s['problem']}".rstrip())
    except models.ModelError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="clips")
    p.add_argument("--config")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("monitor", "chat", "worker", "web", "posts", "init-db", "report", "retention", "backup-state",
                 "cleanup", "taste"):
        sp = sub.add_parser(name)
        if name in ("retention", "cleanup"):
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
    sp = sub.add_parser("remove-streamer", help="delete everything of a streamer taken off the watch list (clips, "
                                                "recordings, chat); keeps database rows for history")
    sp.add_argument("login")
    sp.add_argument("--dry-run", action="store_true")
    sp = sub.add_parser("topclips", help="make a few of the day's Twitch top clips into clips (topclips.py)")
    sp.add_argument("--if-due", action="store_true", help="only once a day, after topclips.daily_at (the timer)")
    sp.add_argument("--dry-run", action="store_true", help="show the picks; download and queue nothing")
    sp = sub.add_parser("scout", help="streamer suggestions: sample who is live, fetch clips, show the list (scout.py)")
    sp.add_argument("--if-due", action="store_true", help="only what is due (the timer, every 10 minutes)")
    sp.add_argument("--clips", action="store_true", help="also fetch the Twitch clips now")
    sp.add_argument("--show", action="store_true", help="only print the current suggestions; fetch nothing")
    sp.add_argument("--days", type=float, default=7)
    sp.add_argument("--category", help="Twitch category id of the list to show (default: the first scouted)")
    sp = sub.add_parser("layout", help="each streamer's measured webcam; --measure asks for a new measurement")
    sp.add_argument("--measure", metavar="LOGIN")
    sp = sub.add_parser("candidates")
    sp.add_argument("--status")
    sp.add_argument("--limit", type=int, default=30)
    sp = sub.add_parser("post-draft", help="draft (or redraft) the post caption for one clip now and print it")
    sp.add_argument("candidate")
    sp.add_argument("--note", default="", help="one-off instruction for this draft")
    sp = sub.add_parser("frame")
    sp.add_argument("candidate")
    sp.add_argument("--at", type=float, default=30)
    sp.add_argument("--out", default="/tmp/frame.jpg")
    sp = sub.add_parser("ig", help="Instagram publishing: login, status, publish, logout")
    sp.add_argument("ig_cmd", choices=("login", "status", "publish", "logout"))
    sp.add_argument("candidate", nargs="?")
    sp.add_argument("--dry-run", action="store_true", help="publish: prepare and check everything, post nothing")
    sp.add_argument("--username", default="", help="login: pick the Page linked to this Instagram account")
    sp = sub.add_parser("notify", help="Discord messages when a post fails: set, test, status, off")
    sp.add_argument("notify_cmd", choices=("set", "test", "status", "off"))
    sp = sub.add_parser("model", help="model servers: list, use, add, remove, switch")
    sp.add_argument("model_cmd", choices=("list", "use", "add", "remove", "switch"))
    sp.add_argument("id", nargs="?", default="", help='use: "auto" or an id from the list')
    sp.add_argument("--url", default="", help="add: the server's address on your network")
    sp.add_argument("--name", default="", help="add: what to call it (default: the model's name)")
    sp.add_argument("--model", default="", help="add: which of the server's models (default: its first)")
    sp.add_argument("--vision", action="store_true", help="add: the model can see images")
    sp.add_argument("--json-object", action="store_true", help="add: the server refuses JSON schemas")
    sp.add_argument("--key", action="store_true", help="add: ask for the server's API key")
    sp = sub.add_parser("fb", help="Facebook Reels publishing (same login as ig): status, publish")
    sp.add_argument("fb_cmd", choices=("status", "publish"))
    sp.add_argument("candidate", nargs="?")
    sp.add_argument("--dry-run", action="store_true", help="publish: prepare and check everything, post nothing")
    args = p.parse_args(argv)
    _setup_logging(args.verbose)
    from . import server_config
    cfg = server_config.from_disk(config_mod.load(args.config))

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
    elif args.cmd == "posts":
        from .posts import PostService
        PostService(cfg).run()
    elif args.cmd == "post-draft":
        from . import posts
        svc = posts.PostService(cfg)
        cand = svc.conn.execute("SELECT * FROM candidates WHERE id=?", (args.candidate,)).fetchone()
        clip = posts.clip_material(svc.conn, cand) if cand else None
        if clip is None:
            print("no such clip, or not rendered with the current captions yet", file=sys.stderr)
            return 1
        existing = svc.conn.execute("SELECT * FROM posts WHERE candidate_id=?", (args.candidate,)).fetchone()
        try:
            svc.draft(cand, clip, existing, args.note)
        finally:
            svc.llm.stop()
        row = svc.conn.execute("SELECT * FROM posts WHERE candidate_id=?", (args.candidate,)).fetchone()
        print(json.dumps({k: row[k] for k in ("status", "options", "hashtags", "llm_score", "llm_reason", "score",
                                              "gen_s", "error")}, indent=1, ensure_ascii=False))
    elif args.cmd == "ig":
        return _ig(cfg, args)
    elif args.cmd == "model":
        return cmd_model(cfg, args)
    elif args.cmd == "fb":
        return _fb(cfg, args)
    elif args.cmd == "notify":
        return _notify(cfg, args)
    elif args.cmd == "init-db":
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        from . import watch
        watch.seed(conn, cfg)  # [[channels]] seeds the watch list once; later changes come from the site
        watch.seed_categories(conn, cfg)
        print("ok")
    elif args.cmd == "auth":
        from . import twitch
        tw = cfg["twitch"]
        if args.action == "login":
            client_id = twitch.login_client_id(cfg)
            if not client_id:
                print(f"no Twitch app yet: set twitch.client_id in {cfg.path or '/etc/clips/clips.toml'}, "
                      "or log in from the review site's Today page, which asks for it", file=sys.stderr)
                return 1
            try:
                twitch.device_login(client_id, tw["scopes"], cfg["paths"]["token_file"])
            except twitch.AuthError as exc:
                print(exc, file=sys.stderr)
                return 1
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
    elif args.cmd == "cleanup":
        from . import cleanup
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        print(json.dumps(cleanup.run(conn, cfg, dry_run=args.dry_run)))
    elif args.cmd == "remove-streamer":
        from .cleanup import remove_streamer
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        try:
            st = remove_streamer(conn, cfg, args.login, dry_run=args.dry_run)
        except ValueError as exc:
            print(exc)
            return 1
        print(("would remove: " if args.dry_run else "removed: ") + json.dumps(st))
        if st["in_progress"]:
            print(f"{st['in_progress']} clip(s) still rendering: run this again when they finish")
    elif args.cmd == "topclips":
        from . import topclips
        from .chat import revision
        from .twitch import Helix, TokenProvider
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        if args.if_due and not topclips.due(conn, cfg):
            return 0
        helix = Helix(TokenProvider(cfg["twitch"]["client_id"], cfg["paths"]["token_file"], owner=False))
        st = topclips.run(conn, cfg, helix, revision(), dry_run=args.dry_run)
        print(f"{st['moments']} moments in the window; ranks {cfg['topclips']['rank_from']} to "
              f"{cfg['topclips']['rank_to']}: {st['pool']}, usable {st['eligible']} (skipped {st['skipped']})")
        for p in st["picked"]:
            print(f"  #{p['rank']:<4} {p['login']:15} {p['views']:>6} views {p['seconds']:>3}s  {p.get('id') or p.get('error') or '(dry run)'}"
                  f"  {p['title']}")
    elif args.cmd == "scout":
        from . import scout
        from .twitch import Helix, TokenProvider
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        if not args.show:
            helix = Helix(TokenProvider(cfg["twitch"]["client_id"], cfg["paths"]["token_file"], owner=False))
            st = scout.run(conn, cfg, helix, if_due=args.if_due, clips=True if args.clips else None)
            if st and not args.if_due:
                print(json.dumps(st))
        if args.show or not args.if_due:
            t = scout.table(conn, cfg, days=args.days, category=args.category)
            print("scouted: " + ", ".join(f"{c['label']} ({c['id']})" for c in scout.scouted(conn, cfg)))
            print(f"{t['label']}: sampled {t['sampled_h']} h{' (early: scored on clip moments and viewers)' if t['early'] else ''}; "
                  f"{t['considered']} streamers considered")
            for s in t["suggestions"][:15]:
                print(f"  {s['score']:>3}  {s['login']:20} {'; '.join(s['why'])}")
            print("watched:")
            for s in t["watched"]:
                print(f"  {s['score']:>3}  {s['login']:20} {'; '.join(s['why']) or 'not seen live this window'}")
    elif args.cmd == "layout":
        from . import layout
        conn = db.connect(cfg["paths"]["state_db"])
        db.init(conn)
        if args.measure:
            layout.request(conn, args.measure.lower(), "asked from the command line", min_gap_s=0)
            print(f"asked clips-posts to measure {args.measure.lower()} (it does so while they are recording)")
            return 0
        for login, r in sorted(layout.latest(conn).items()):
            box = layout.box_of(r)
            at = datetime.fromtimestamp(r["measured_at"]).strftime("%m-%d %H:%M")
            print(f"{login:16} {r['kind']:18} {layout.where(box) if box else '':14} {json.dumps(box) if box else '':32} "
                  f"faces {r['face_share'] if r['face_share'] is not None else '-':>4}  {at}  {r['reason']}")
    elif args.cmd == "taste":
        from . import taste
        conn = db.connect(cfg["paths"]["state_db"])
        base = int(cfg["budget"]["per_channel_per_hour"])
        for login, t in sorted(taste.table(conn, cfg).items(), key=lambda x: -x[1]["factor"]):
            print(f"{login:16} good {t['approved']:3} bad {t['rejected']:3}  weight {t['weight']:.2f}  "
                  f"factor {t['factor']:.2f}  clips/h {taste.channel_budget(base, t['factor'])}  rank bonus {t['bonus']:+.2f}")
        s = taste.summary(conn)
        for key in ("good", "bad"):
            top = ", ".join(f"{taste.TAG_LABEL.get(k, k)} {n}" for k, n in s[key].most_common(8))
            print(f"{key} ({s['n_' + key]}): {top or 'no tags yet'}")
        ex = taste.examples(conn, int(cfg["taste"]["examples"]))
        print("caption model sees:", ex["summary"] or "(no tags yet)")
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
        from .layout import queue_rerender
        queue_rerender(conn, r, "manual", keep_previous=True)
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
