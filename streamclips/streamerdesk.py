"""Streamers page (/streamers): who is recorded, who waits for a slot, and the owner's controls.

Per streamer: Auto / Priority / Off (control.MODES), "Record instead of X" while waiting for a slot, "Stop for
this stream" while recording, what the owner's approvals and rejections do to that streamer's
clip budget and slot share (taste.py), and where their webcam was last measured (layout.py).
The monitor applies changes on its next poll.
"""

from __future__ import annotations

import html
import time
import urllib.parse

from pathlib import Path

from . import control, db, eligibility, layout, taste, watch

STATE_LABEL = {
    "recording": "Recording", "starting": "Starting to record", "waiting_capacity": "Waiting for a slot",
    "eligible": "Live in their category", "other_category": "Live, other game", "offline": "Offline",
    "metadata_stale": "No fresh Twitch data", "unresolved": "Unknown login",
    "off_by_owner": "Off (your choice)", "skipped_by_owner": "Skipped this stream (your choice)",
}

def state_label(state: str, game: str | None = None) -> str:
    """"Live in Minecraft" when the game is known (in their category or another one), else the plain label."""
    if state in ("eligible", "other_category") and game:
        return f"Live in {game}"
    return STATE_LABEL.get(state, state)


# Live states where Record (Status page) gives the streamer a slot for this stream. A stream in
# another category first gets that category added to their list (record()).
RECORDABLE = ("eligible", "waiting_capacity", "skipped_by_owner", "other_category")


def slots(app, conn) -> dict:
    """Recording slots for Record on the Status page: {max, used, recording, stops}. `stops` is
    who gives up their slot when Record takes one and you leave the choice to the app: the same
    rule as eligibility.admit (lowest rank, then most recorded time for their taste). Empty when
    a slot is free, or when everyone recording was picked by you (then the new stream waits)."""
    cfg = app.cfg
    rows = conn.execute("SELECT * FROM channels WHERE enabled=1 ORDER BY cfg_order").fetchall()
    recording = [r["login"] for r in rows if r["desired_capture"]]
    n = int(cfg["capture"]["max_recordings"])
    stops = ""
    if recording and len(recording) >= n:
        rank, _ = control.ranks(rows, control.load(conn))
        run = db.active_run(conn)
        now = time.time()
        coverage = eligibility.coverage_since(conn, run["started_at"] if run else now - 86400, now)
        factor = ({k: v["factor"] for k, v in taste.table(conn, cfg).items()}
                  if cfg["taste"].get("slots", True) else {})
        worst = max(recording, key=lambda l: (rank.get(l, control.RANK_AUTO),
                                              coverage.get(l, 0.0) / max(factor.get(l, 1.0), 0.05)))
        stops = worst if rank.get(worst, control.RANK_AUTO) > control.RANK_SWAP else ""
    return {"max": n, "used": len(recording), "recording": recording, "stops": stops}


def record(app, login: str, by: str, out: str = "") -> tuple[bool, str]:
    """Record this stream now: top priority until it ends (control.record_now, which also undoes
    Stop for this stream). Live in a category they are not recorded in: add it to their list first,
    since the monitor only records a streamer in their own categories. With `out`, that recording
    gives up its slot until its stream ends (control.swap); without, the app picks (slots())."""
    conn = app.conn()
    ch = conn.execute("SELECT * FROM channels WHERE login=? AND enabled=1", (login,)).fetchone()
    if ch is None:
        return False, "unknown streamer"
    if not (ch["live"] and ch["stream_id"]):
        return False, f"{login} is not live"
    if (control.load(conn).get(login) or {}).get("mode") == "never":
        return False, f"{login} is set to Off: switch them to Auto on the Streamers page first"
    if out:
        o = conn.execute("SELECT desired_capture FROM channels WHERE login=? AND enabled=1", (out,)).fetchone()
        if out == login or o is None or not o["desired_capture"]:
            return False, f"{out} is not being recorded; pick again"
    added = ""
    if ch["game_id"] and ch["game_id"] not in watch.ids_by_login(conn).get(login, set()):
        ok, msg = watch.join_category(conn, app.cfg, login, ch["game_id"], ch["game_name"], by)
        if not ok:
            return False, msg
        added = f", {ch['game_name']} added to their categories"
    elif not ch["game_id"] and ch["state"] == "other_category":
        return False, f"{login} is live without a category on Twitch"
    if out:
        ok, msg = control.swap(conn, login, out, by)
        return ok, (f"{login}: recording this stream within a minute instead of {out}{added}" if ok else msg)
    ok, msg = control.record_now(conn, login, by)
    return ok, (f"{login}: recording this stream within a minute{added}" if ok else msg)


CSS = """
.srow{padding:12px 0;border-bottom:1px solid var(--line)}.srow .top{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.srow form{display:inline-flex;gap:6px;flex-wrap:wrap;margin:6px 6px 0 0}.srow .t{color:var(--mut);font-size:13px}
.srow select{font:inherit;font-size:16px;padding:6px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg)}
.on{color:var(--ok);font-weight:600}.wait{color:var(--warn);font-weight:600}
"""


def _ago(t: float | None, now: float) -> str:
    if not t:
        return "never"
    m = int((now - t) // 60)
    return f"{m} min ago" if m < 90 else f"{m // 60} h ago"


def cam_text(cfg, login: str, m: dict | None, now: float) -> str:
    """Where the streamer's webcam is and what clips do with it, in words."""
    lc = cfg["layout"]
    if not lc.get("enabled", True):
        return "Webcam: automatic measuring is off (layout.enabled)"
    if m is None:
        base = cfg.render_for(login)
        if base.get("layout") == "gameplay_facecam" and base.get("facecam"):
            return "Webcam: not measured yet; clips use the box from the settings"
        return "Webcam: not measured yet (measured when they record); clips show the whole stream"
    when = f"measured {_ago(m['measured_at'], now)} ({m['reason']})"
    box = layout.box_of(m)
    if m["kind"] == "webcam":
        return f"Webcam {layout.where(box)}, {when}: clips show it on top"
    if m["kind"] == "avatar":
        shown = "on top" if lc["avatar_layout"] == "gameplay_facecam" else "the whole stream"
        return f"Avatar {layout.where(box)}, no camera, {when}: clips show {shown}"
    if m["kind"] == "fullscreen_camera":
        return f"Camera only, no gameplay, {when}: clips show the middle of the picture"
    return f"No webcam seen, {when}: clips show the whole stream"


def _hm(s: float) -> str:
    s = int(s)
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


def page(app, msg: str = "") -> tuple[str, str]:
    conn = app.conn()
    cfg = app.cfg
    now = time.time()
    rows = conn.execute("SELECT * FROM channels WHERE enabled=1 ORDER BY cfg_order").fetchall()
    prefs = control.load(conn)
    tab = taste.table(conn, cfg)
    run = db.active_run(conn)
    since = run["started_at"] if run else now - 86400
    cov = eligibility.coverage_since(conn, since, now)
    clips = {r[0]: r[1] for r in conn.execute(
        "SELECT login, COUNT(*) FROM candidates WHERE status='ready' AND preset='short' AND created_at>? GROUP BY login",
        (now - 86400,))}
    recording = [r["login"] for r in rows if r["desired_capture"]]
    meas = layout.latest(conn)
    asked = {r["login"]: r["reason"] for r in conn.execute("SELECT login, reason FROM layout_requests")}
    slots = int(cfg["capture"]["max_recordings"])
    base = int(cfg["budget"]["per_channel_per_hour"])
    floor = float(cfg["taste"]["backfill_min_factor"])
    out = []
    for r in rows:
        login = r["login"]
        p = prefs.get(login, {})
        t = tab.get(login, {"approved": 0, "rejected": 0, "factor": 1.0})
        state = r["state"] or ""
        label = state_label(state, r["game_name"])
        cls = "on" if state in ("recording", "starting") else "wait" if state == "waiting_capacity" else ""
        extra = []
        if p.get("swap_in") and p["swap_in"] == r["stream_id"]:
            extra.append("you picked this stream")
        if p.get("mode") == "favorite":
            extra.append("priority")
        live = (f" · {r['viewers'] or 0:,} viewers" if r["live"] else "")
        title = html.escape((r["title"] or "")[:90]) if r["live"] else ""
        budget = taste.channel_budget(base, t["factor"])
        taste_txt = (f"You judged {t['approved']} good, {t['rejected']} bad: up to {budget} clips an hour"
                     f"{'' if t['factor'] >= floor else ', no extra clips when the GPU is idle'}"
                     f"{', more recording time' if t['factor'] > 1 else ', less recording time' if t['factor'] < 1 else ''}")
        lid = html.escape(login, True)
        mode = p.get("mode") or "auto"
        opts = "".join(f"<option value={k} {'selected' if k == mode else ''}>{v}</option>" for k, v in control.MODES)
        forms = [f"<form method=post action=/streamers><input type=hidden name=login value='{lid}'>"
                 f"<input type=hidden name=action value=mode><select name=mode onchange='this.form.submit()'>{opts}</select></form>"]
        if state == "waiting_capacity":
            for other in recording:
                forms.append(f"<form method=post action=/streamers><input type=hidden name=login value='{lid}'>"
                             f"<input type=hidden name=out value='{html.escape(other, True)}'>"
                             f"<button name=action value=swap>Record instead of {html.escape(other)}</button></form>")
        if state in ("recording", "starting"):
            forms.append(f"<form method=post action=/streamers onsubmit=\"return confirm('Stop recording {lid} until this "
                         f"stream ends?')\"><input type=hidden name=login value='{lid}'>"
                         f"<button class=rej name=action value=skip>Stop for this stream</button></form>")
        if (p.get("swap_in") and p["swap_in"] == r["stream_id"]) or (p.get("skip") and p["skip"] == r["stream_id"]):
            forms.append(f"<form method=post action=/streamers><input type=hidden name=login value='{lid}'>"
                         f"<button name=action value=clear>Back to normal</button></form>")
        m = meas.get(login)
        cam = html.escape(cam_text(cfg, login, m, now))
        if m and m.get("frame") and Path(m["frame"]).exists():
            cam += f" · <a href='{app.media_url(Path(m['frame']))}'>see frame</a>"
        if login in asked:
            cam += f" · new measurement asked ({html.escape(asked[login])})"
        if state in ("recording", "starting"):
            forms.append(f"<form method=post action=/streamers><input type=hidden name=login value='{lid}'>"
                         f"<button name=action value=measure>Measure webcam now</button></form>")
        out.append(
            f"<div class=srow><div class=top><b>{html.escape(r['resolved_name'] or r['display'] or login)}</b>"
            f"<span class='{cls}'>{html.escape(label)}</span><span class=mut>{html.escape(', '.join(extra))}{live}</span></div>"
            f"{('<div class=t>' + title + '</div>') if title else ''}"
            f"<div class=t>Recorded {_hm(cov.get(login, 0))} this run · {clips.get(login, 0)} clips in 24 h · "
            f"<a href='/posts?{urllib.parse.urlencode({'status': 'review', 'channel': login})}'>drafts</a></div>"
            f"<div class=t>{html.escape(taste_txt)}</div><div class=t>{cam}</div>{''.join(forms)}</div>")
    poll = int(cfg["twitch"]["poll_interval_s"])
    note = f"<p class=pill>{html.escape(msg)}</p>" if msg else ""
    s = taste.summary(conn)

    def top(counter) -> str:
        return ", ".join(f"{html.escape(taste.TAG_LABEL.get(k, k))} ({n})" for k, n in counter.most_common(6)) or "no tags yet"

    learned = (f"<h2>What your feedback says</h2><p class=mut>{s['n_good']} clips judged good and {s['n_bad']} bad: approve, "
               f"Done or reject on Posts, Good clip or Bad clip on Pilot review; the latest one counts per clip.</p>"
               f"<p><b>Liked for:</b> {top(s['good'])}</p><p><b>Disliked for:</b> {top(s['bad'])}</p>"
               f"<p class=mut>Used for each streamer's clips per hour and recording time (above), the order of drafts on "
               f"Posts, and the caption model's rating of new clips, which sees your latest judged clips with their tags. "
               f"Timing tags (setup missing, slow start, payoff missing, drags on) are counted for a later change to where "
               f"clips start and end; they do not move the cuts yet.</p>")
    body = (f"<style>{CSS}</style><h1>Streamers</h1>{note}"
            f"<p class=mut>{len(recording)} of {slots} recording slots in use. <b>Priority</b> streamers get a slot first "
            f"whenever they are live in one of their categories; <b>Off</b> is never recorded. \"Record instead\" and \"Stop for this stream\" last "
            f"until that stream ends. Changes apply within about {poll} seconds. Your approvals, rejections and ratings set each "
            f"streamer's clip budget and share of recording time.</p><p class=mut>Add or remove streamers and choose their "
            f"categories on the app's Streamers page.</p>{''.join(out)}{learned}")
    return "Streamers", body


def handle(app, form: dict, source: str) -> tuple[bool, str]:
    conn = app.conn()

    def q(k: str) -> str:
        v = form.get(k, "")
        if isinstance(v, list):
            v = v[0] if v else ""
        return str(v).strip()

    action, login = q("action"), q("login").lower()
    if action in ("add", "categories"):
        try:
            if action == "add":
                return watch.add(conn, app.cfg, app.helix(), q("login"), form.get("categories"), source)
            return watch.set_categories(conn, app.cfg, app.helix(), login, form.get("categories"), source)
        except Exception as exc:  # Twitch unreachable, token missing
            return False, f"Twitch check failed ({type(exc).__name__}); try again in a minute"
    if action == "remove":
        return watch.remove(conn, app.cfg, login, source)
    if action == "mode":
        return control.set_mode(conn, login, q("mode"), source)
    if action == "swap":
        return control.swap(conn, login, q("out").lower(), source)
    if action == "skip":
        return control.skip(conn, login, source)
    if action == "record_now":
        return control.record_now(conn, login, source)
    if action == "record":
        return record(app, login, source, q("out").lower())
    if action == "clear":
        return control.clear(conn, login, source)
    if action == "measure":
        layout.request(conn, login, "asked on the Streamers page", min_gap_s=0)
        return True, f"{login}: measuring the webcam within a minute while they record"
    return False, f"unknown action {action!r}"
