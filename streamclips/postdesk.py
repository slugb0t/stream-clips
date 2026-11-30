"""Post desk pages and actions for the review site (/posts, /p/<id>, /queue, /api/posts).

Phone first: a list of clips that can be filtered by streamer and post status and sorted by
score, chat spike, chatters, model rating or time; a clip page with the player, why the clip
was made, the drafted caption options, editable caption and hashtags, approve, reject,
regenerate and feedback; and the posting queue with copy, share and "mark posted".
The JSON API (/api/posts) exposes the same data and actions to scripts and agents.
"""

from __future__ import annotations

import html
import json
import time
import urllib.parse
from datetime import datetime
from pathlib import Path

from . import analytics, automation, autopost, cleanup, db, facebook, instagram, posts, publish, taste, topclips

STATUS_TABS = [("review", "To review"), ("held", "Held back"), ("approved", "Approved"), ("auto_picked", "Auto-picked"), ("posted", "Posted"),
               ("rejected", "Rejected"), ("undrafted", "No draft yet"), ("all", "All")]
SORTS = [("score", "Best score"), ("new", "Newest"), ("chat", "Chat spike"), ("chatters", "Most chatters"),
         ("rating", "Model rating"), ("short", "Shortest")]
ORDER = {"score": "COALESCE(p.score,-1) DESC, c.media_onset DESC", "new": "c.media_onset DESC",
         "chat": "c.peak_ratio DESC", "chatters": "c.peak_unique DESC", "rating": "COALESCE(p.llm_score,-1) DESC, p.score DESC",
         "short": "COALESCE(c.edited_dur, c.refined_end - c.refined_start) ASC"}
STATUS_LABEL = {"draft": "draft", "drafting": "drafting", "regen": "redrafting", "approved": "approved",
                "auto_picked": "auto-picked", "posted": "posted", "rejected": "rejected", None: "no draft"}


def platforms(cfg) -> list[tuple[str, str]]:
    """Where clips get posted (posts.platforms): [(key, label)]."""
    return analytics.platforms(cfg)


CSS = """
.chips{display:flex;gap:6px;flex-wrap:wrap;margin:8px 0}.chips a,.chips span{padding:4px 10px;border-radius:14px;border:1px solid var(--line);
color:var(--fg);text-decoration:none;font-size:13px}.chips a.on{border-color:var(--acc);color:var(--acc)}
select,input[type=text],input[type=url],input[type=number]{font:inherit;font-size:16px;padding:8px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);max-width:100%}
.pgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:10px}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}.pcard a{color:inherit;text-decoration:none}
.pcard .th{position:relative}.pcard img{width:100%;aspect-ratio:9/16;object-fit:cover;display:block;background:#000}
.pcard .sc{position:absolute;top:6px;left:6px;background:rgba(0,0,0,.7);color:#fff;border-radius:8px;padding:1px 7px;font-size:12px;font-weight:600}
.pcard .st{position:absolute;top:6px;right:6px;background:rgba(0,0,0,.7);color:#fff;border-radius:8px;padding:1px 7px;font-size:11px}
.pcard .b{padding:7px 8px;font-size:12px}.pcard .cap{margin-top:3px;color:var(--fg);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.opt{display:block;padding:9px 10px;margin:6px 0;border:1px solid var(--line);border-radius:10px;background:var(--card)}
.opt input{margin-right:8px}.why td,.why th{font-size:13px}
.bar{position:sticky;bottom:0;background:var(--bg);padding:8px 0;border-top:1px solid var(--line);display:flex;flex-wrap:wrap;gap:4px}
.rbar{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0}.tags{display:flex;flex-wrap:wrap;gap:4px;margin:4px 0 8px}
.tag{padding:6px 10px;border:1px solid var(--line);border-radius:14px;font-size:13px;background:var(--card)}
.tag input{margin-right:6px}.tag:has(input:checked){border-color:var(--acc);color:var(--acc)}
.posttext{min-height:120px;font-size:14px}.qitem{display:flex;gap:12px;padding:10px 0;border-bottom:1px solid var(--line)}
.qitem img{width:96px;aspect-ratio:9/16;object-fit:cover;border-radius:8px;flex:none;background:#000}.qitem .col2{flex:1;min-width:0}
details summary{cursor:pointer;color:var(--acc);margin:8px 0}
"""

JS = """
function composeText(cap, tags, credit){return [cap.trim(), [credit, tags.trim()].filter(Boolean).join('\\n')].filter(Boolean).join('\\n\\n');}
function refresh(){const c=document.getElementById('caption'),t=document.getElementById('tags'),p=document.getElementById('preview');
 if(c&&t&&p){p.value=composeText(c.value,t.value,p.dataset.credit);document.getElementById('count').textContent=c.value.length;}}
// Not called pick(): inside a form, an inline onclick finds the form's field named pick first.
function useOption(el){document.getElementById('caption').value=el.value;document.getElementById('draft').value=el.value;refresh();}
async function copyText(id,btn){const el=document.getElementById(id);try{await navigator.clipboard.writeText(el.value);}catch(e){
 el.focus();el.select();el.setSelectionRange(0,99999);document.execCommand('copy');}btn.textContent='Copied';setTimeout(()=>btn.textContent='Copy text',1500);}
async function shareVideo(url,name,btn){btn.textContent='Preparing...';try{const r=await fetch(url);const b=await r.blob();
 const f=new File([b],name,{type:'video/mp4'});if(navigator.canShare&&navigator.canShare({files:[f]})){await navigator.share({files:[f]});}
 else{window.location=url+'?download=1';}}catch(e){}btn.textContent='Share video';}
document.addEventListener('DOMContentLoaded',()=>{refresh();if(!(navigator.canShare)){document.querySelectorAll('.share').forEach(b=>b.style.display='none');}});
"""


def _q(d: dict, key: str, default: str = "") -> str:
    v = d.get(key, default)
    if isinstance(v, list):
        v = v[0] if v else default
    return default if v is None else str(v)


def _flags(c) -> list[str]:
    try:
        return json.loads(c["flags"] or "[]")
    except (TypeError, json.JSONDecodeError):
        return []


def _jl(s, default):
    try:
        return json.loads(s) if s else default
    except (TypeError, json.JSONDecodeError):
        return default


def _dur(c) -> float:
    return analytics.clip_len(c)


def _files(app, c) -> dict:
    """Media links with the file's version, so a phone never shows an edited clip's old video."""
    d = Path(c["dir"])
    return {"video": app.media_url(d / "portrait.mp4", True), "clean": app.media_url(d / "portrait_clean.mp4", True),
            "thumb": app.media_url(d / "thumb.jpg", True), "name": f"{c['login']}-{c['id'].rsplit('-', 1)[-1]}.mp4"}


def _ago(t: float | None) -> str:
    if not t:
        return "-"
    s = time.time() - t
    if s < 3600:
        return f"{s / 60:.0f} min ago"
    if s < 86400:
        return f"{s / 3600:.0f} h ago"
    return f"{s / 86400:.0f} d ago"


def _signal(c) -> str:
    """What made the clip, for the list: the chat spike, or the Twitch clip's views."""
    tw = topclips.info(c)
    if tw:
        return f"Twitch top clip · {tw.get('views', 0)} views"
    return f"x{c['peak_ratio'] or 0:.1f} chat · {c['peak_unique'] or 0} chatters"


def why_lines(c, p) -> list[tuple[str, str]]:
    """Plain-language reasons a clip exists and how it ranks."""
    tw = topclips.info(c)
    if tw:
        rows = [("Twitch top clip", f"\"{tw.get('title', '')}\", {tw.get('views', 0)} views, clipped by "
                                    f"{tw.get('clipped_by') or 'a viewer'}"),
                ("Why this one", f"picked at random from ranks {tw.get('ranks', ['?', '?'])[0]} to "
                                 f"{tw.get('ranks', ['?', '?'])[1]} of the day's {tw.get('moments', 0)} top-clip moments "
                                 f"by views (this one: rank {tw.get('rank')})"),
                ("Original", tw.get("url", ""))]
    else:
        rows = [("Chat spike", f"{c['peak_ratio'] or 0:.1f}x the usual message rate"),
                ("Chatters at the peak", f"{c['peak_unique'] or 0} different people (usual {c['baseline_unique'] or 0:.0f})")]
    fl = _flags(c)
    if fl:
        names = {"raid": "a raid arrived", "giftbomb": "gifted subs", "short_setup": "little lead-in before the moment",
                 "clamped_media_gap": "cut short by a gap in the recording", "timeline_rebased": "stream timeline repaired",
                 "clamped_start_eligibility": "start trimmed to time in their category",
                 "clamped_end_eligibility": "end trimmed to time in their category"}
        rows.append(("Notes", ", ".join(names.get(f, f) for f in fl)))
    if p is not None and p["llm_score"]:
        rows.append(("Model rating", f"{p['llm_score']:.0f}/10: {p['llm_reason'] or ''}"))
        rows.append(("Score", f"{p['score']:.1f} (model rating 65%, chat spike 35%, review verdict bonus)"))
    return rows


# -- list ----------------------------------------------------------------------------------
FILTER_KEYS = ("status", "channel", "sort")
VERDICT_LABEL = {"accept": "Good clip", "reject": "Bad clip", "unsure": "Not sure"}
VERDICT_BADGE = {"accept": "rated good", "reject": "rated bad", "unsure": "not sure"}
LATEST_VERDICT = ("(SELECT r.verdict FROM reviews r WHERE r.target_id=c.id AND r.kind='candidate' "
                  "ORDER BY r.t DESC LIMIT 1)")
LIST_COLS = ("c.*, p.status AS p_status, p.caption AS p_caption, p.score AS p_score, p.llm_score AS p_rating, "
             f"p.plan_day AS p_day, p.slot AS p_slot, {LATEST_VERDICT} AS r_verdict")


# The day's shortlist (posts.refresh_shortlist): when it is on, only its drafts wait for review
# and the other drafts are held back.
SHORTLIST_ON = "EXISTS (SELECT 1 FROM meta m WHERE m.key='posts_shortlist' AND json_type(m.value, '$.ids')='array')"
SHORTLIST_IDS = "(SELECT j.value FROM meta m, json_each(m.value, '$.ids') j WHERE m.key='posts_shortlist')"


def _list_sql(q: dict, cols: str) -> tuple[str, list]:
    status = _q(q, "status", "review")
    login = _q(q, "channel")
    sort = _q(q, "sort", "score")
    sql = (f"SELECT {cols} FROM candidates c LEFT JOIN posts p ON p.candidate_id=c.id "
           "WHERE c.status='ready' AND c.preset='short'")
    args: list = []
    if status == "review":  # clips whose video is gone are not reviewable
        sql += (" AND p.status IN ('draft','drafting','regen') AND c.purged_at IS NULL"
                f" AND (NOT {SHORTLIST_ON} OR c.id IN {SHORTLIST_IDS})")
    elif status == "held":
        sql += (" AND p.status IN ('draft','drafting','regen') AND c.purged_at IS NULL"
                f" AND {SHORTLIST_ON} AND c.id NOT IN {SHORTLIST_IDS}")
    elif status == "undrafted":
        sql += " AND p.candidate_id IS NULL AND c.purged_at IS NULL"
    elif status in ("approved", "auto_picked"):
        sql += " AND p.status=? AND c.purged_at IS NULL"
        args.append(status)
    elif status != "all":
        sql += " AND p.status=?"
        args.append(status)
    if login:
        sql += " AND c.login=?"
        args.append(login)
    sql += f" ORDER BY {ORDER.get(sort, ORDER['score'])}, c.id"
    return sql, args


def tab_counts(conn, q: dict) -> dict[str, int]:
    """Clips per status tab, with the same rules (and streamer filter) as the list itself."""
    out = {}
    for key, _ in STATUS_TABS:
        sql, args = _list_sql({**q, "status": [key]}, "COUNT(*)")
        out[key] = conn.execute(sql.split(" ORDER BY ")[0], args).fetchone()[0]
    return out


def shortlist_info(conn) -> dict | None:
    """{"per_day": n} while the day's shortlist is on, else None."""
    v = db.meta_get(conn, "posts_shortlist")
    return {"per_day": v.get("per_day")} if isinstance(v, dict) and isinstance(v.get("ids"), list) else None


def held_back(conn, cid: str) -> bool:
    """True when the shortlist is on and this clip is not on it."""
    v = db.meta_get(conn, "posts_shortlist")
    return isinstance(v, dict) and isinstance(v.get("ids"), list) and cid not in v["ids"]


def list_rows(conn, q: dict, limit: int = 60, offset: int = 0):
    sql, args = _list_sql(q, LIST_COLS)
    return conn.execute(sql + " LIMIT ? OFFSET ?", (*args, limit, offset)).fetchall()


def list_ids(conn, q: dict, limit: int = 5000) -> list[str]:
    sql, args = _list_sql(q, "c.id")
    return [r[0] for r in conn.execute(sql + " LIMIT ?", (*args, limit))]


def neighbors(conn, q: dict, cid: str) -> tuple[str | None, str | None, int | None, int]:
    """(previous, next, 1-based position or None, total) of a clip in the filtered, sorted list."""
    ids = list_ids(conn, q)
    if cid in ids:
        i = ids.index(cid)
        return (ids[i - 1] if i > 0 else None), (ids[i + 1] if i + 1 < len(ids) else None), i + 1, len(ids)
    return None, next((x for x in ids if x != cid), None), None, len(ids)


def next_after(conn, q: dict, cid: str) -> str | None:
    """Where to go after deciding on `cid`: the next clip in the list, else the previous one."""
    prev, nxt, _, _ = neighbors(conn, q, cid)
    return nxt or prev


def filter_label(q: dict) -> str:
    status = dict(STATUS_TABS).get(_q(q, "status", "review"), _q(q, "status"))
    return f"{status}, {_q(q, 'channel') or 'all streamers'}, {dict(SORTS).get(_q(q, 'sort', 'score'), '')}".lower()


def list_page(app, q: dict) -> tuple[str, str]:
    conn = app.conn()
    status, login, sort = _q(q, "status", "review"), _q(q, "channel"), _q(q, "sort", "score")
    offset = int(_q(q, "offset", "0") or 0)
    rows = list_rows(conn, q, 60, offset)

    def link(**kw):
        base = {"status": status, "channel": login, "sort": sort}
        base.update(kw)
        return "/posts?" + urllib.parse.urlencode({k: v for k, v in base.items() if v})

    counts = tab_counts(conn, {"channel": [login]} if login else {})
    tabs = "".join(f"<a class='{'on' if k == status else ''}' href='{link(status=k, offset='')}'>{t}"
                   f"{(' ' + str(counts[k])) if counts.get(k) else ''}</a>" for k, t in STATUS_TABS)
    logins = [r[0] for r in conn.execute("SELECT DISTINCT login FROM candidates WHERE status='ready' ORDER BY login")]
    chan = "".join(f"<option value='{html.escape(x)}' {'selected' if x == login else ''}>{html.escape(x)}</option>" for x in logins)
    srt = "".join(f"<option value='{k}' {'selected' if k == sort else ''}>{t}</option>" for k, t in SORTS)
    custom = (status, login, sort) != ("review", "", "score")
    filt = (f"<form method=get action=/posts class=chips><input type=hidden name=status value='{html.escape(status)}'>"
            f"<select name=channel onchange='this.form.submit()'><option value=''>All streamers</option>{chan}</select>"
            f"<select name=sort onchange='this.form.submit()'>{srt}</select>"
            f"{'<a href=/posts?reset=1>Reset filters</a>' if custom else ''}</form>")
    cards = []
    for c in rows:
        f = _files(app, c)
        sc = f"{c['p_score']:.1f}" if c["p_score"] is not None else "-"
        st = STATUS_LABEL.get(c["p_status"], c["p_status"])
        if c["purged_at"]:
            st += ", video deleted"
        if c["r_verdict"] and c["p_status"] in (None, "draft", "drafting", "regen"):  # rated, not yet decided here
            st += ", " + VERDICT_BADGE.get(c["r_verdict"], c["r_verdict"])
        cap = html.escape(c["p_caption"] or "")
        cards.append(
            f"<div class=pcard><a href='/p/{urllib.parse.quote(c['id'])}'><div class=th><img loading=lazy src='{f['thumb']}'>"
            f"<span class=sc>{sc}</span><span class=st>{html.escape(st)}</span></div><div class=b><b>{html.escape(c['login'])}</b> "
            f"<span class=mut>{_ago(c['media_onset'])}</span><br>{_signal(c)} · "
            f"{_dur(c):.0f}s{' · ' + str(int(c['p_rating'])) + '/10' if c['p_rating'] else ''}"
            f"<div class=cap>{cap}</div></div></a></div>")
    more = f"<p><a href='{link(offset=str(offset + 60))}'>More</a></p>" if len(rows) == 60 else ""
    err = db.meta_get(conn, "posts_llm_error")
    warn = (f"<p class=warn>Caption model: {html.escape(err.get('error', ''))}</p>" if isinstance(err, dict) else "")
    ig_err = db.meta_get(conn, "instagram_error")
    if isinstance(ig_err, dict):
        warn += (f"<p class=warn>Instagram: {html.escape(ig_err.get('error', ''))} "
                 f"(<a href='/p/{urllib.parse.quote(ig_err.get('candidate', ''))}'>post</a>)</p>")
    plan = conn.execute("SELECT COUNT(*) FROM posts WHERE plan_day=? AND status IN ('approved','auto_picked','posted')",
                        (datetime.now(app.tz).strftime("%Y-%m-%d"),)).fetchone()[0]
    ret = db.meta_get(conn, "retention_last") or {}
    disk = ""
    if isinstance(ret, dict) and ret.get("derived_gb") is not None:
        cl = ret.get("cleanup") if isinstance(ret.get("cleanup"), dict) else {}
        disk = (f" · clip videos on disk: {ret['derived_gb']:.0f} GB"
                f"{(', last clean-up freed ' + format(cl['gb'], '.1f') + ' GB') if cl.get('gb') else ''}")
    about = ("<p class=mut>Posts is where clips get captions and get posted. <b>Approve</b> what you will post, "
             "<b>Reject</b> the rest; tick what is good or bad about a clip so the picker learns what you like. "
             "<a href=/review>Pilot review</a> is the pilot's measurement: rate each day's random sample there.</p>")
    body = (f"<style>{CSS}</style><h1>Posts</h1>{about}<p><a href='/queue'>Today's plan: {plan} of "
            f"{app.cfg['posts']['min_per_day']} to {app.cfg['posts']['max_per_day']} posts</a>"
            f"<span class=mut>{html.escape(disk)}</span></p>{warn}"
            f"<div class=chips>{tabs}</div>{filt}<div class=pgrid>{''.join(cards) or '<p class=mut>Nothing here.</p>'}</div>{more}")
    return "Posts", body


# -- clip page ----------------------------------------------------------------------------
PURGE_LABEL = {"done": "you marked it done", "posted": "it was posted", "rejected": "it was rejected",
               "unreviewed": "it was never approved", "held_back": "it was held back from the day's best"}
DID_LABEL = {"approve": "Approved", "reject": "Rejected", "done": "Done, video deleted"}
MOVE_ON = tuple(DID_LABEL)  # actions after which the clip page moves on to the next clip in the list


def feedback_block(conn, cid: str, saved_by: str) -> str:
    """What is good or bad about the clip: tags (ticked as last time) and a note. No buttons of its
    own; the decision buttons below it save them. Goes inside a form that posts to /p/<cid>."""
    last = taste.latest_review(conn, cid)
    ticked = set(_jl(last["reasons"], [])) if last else set()

    def chips(items) -> str:
        return "".join(f"<label class=tag><input type=checkbox name=tag value={k} {'checked' if k in ticked else ''}>"
                       f"{html.escape(t)}</label>" for k, t in items)

    now_txt = ""
    if last:
        why = taste.tag_text(_jl(last["reasons"], []), last["note"] or "")
        where = "Posts" if last.get("page") == "posts" else "Pilot review"
        now_txt = (f"<p class=mut>Last feedback: {VERDICT_BADGE.get(last['verdict'], last['verdict'])}"
                   f"{(', ' + html.escape(why)) if why else ''} ({_ago(last['t'])}, on {where})</p>")
    return (f"<h2>What is good or bad about it?</h2>{now_txt}<p class=mut>Optional. Saved when you press {saved_by}; "
            f"it teaches the picker what you like.</p>"
            f"<b>Good</b><div class=tags>{chips(taste.TAGS_GOOD)}</div>"
            f"<b>Bad</b><div class=tags>{chips(taste.TAGS_BAD)}</div>"
            f"<input type=text name=rate_note placeholder='Why, in your words (optional)' style='width:100%'>")


def post_page(app, cid: str, lq: dict | None = None, did: str = "", last: str = "") -> tuple[str, str]:
    """`lq`: the remembered list filters (Previous / Next follow them); `did`/`last`: the decision
    just made on another clip, shown as a banner with a link back to it."""
    conn = app.conn()
    lq = lq or {}
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None:
        return "Not found", "<p>No such clip.</p>"
    p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    pc = app.cfg["posts"]
    f = _files(app, c)
    d = Path(c["dir"])
    qid = urllib.parse.quote(cid)
    purged = bool(c["purged_at"])
    if purged:
        video = (f"<img src='{f['thumb']}' style='max-width:240px;border-radius:12px'>"
                 f"<p class=mut>Video files deleted {_ago(c['purged_at'])} because "
                 f"{html.escape(PURGE_LABEL.get(c['purge_note'] or '', c['purge_note'] or 'of clean-up'))}. "
                 f"Captions, transcript and thumbnail are kept.</p>")
    else:
        video = (f"<video controls playsinline preload=metadata poster='{f['thumb']}' src='{f['video']}'></video>"
                 f"<p><button type=button class=share onclick=\"shareVideo('{f['video']}','{f['name']}',this)\">Share video</button>"
                 f"<a href='{f['video']}?download=1'>Download</a> · <a href='{f['clean']}?download=1'>without captions</a> · "
                 f"<a href='/c/{qid}'>clip review</a></p>")
    why = "".join(f"<tr><th>{html.escape(k)}</th><td>{html.escape(v)}</td></tr>" for k, v in why_lines(c, p))
    when = datetime.fromtimestamp(c["media_onset"], app.tz).strftime("%a %m-%d %H:%M")
    head = (f"<h1>{html.escape(c['login'])} <span class=mut>{when}, {_dur(c):.0f}s</span></h1>")
    if p is None or p["status"] in ("drafting", "regen"):
        if p is not None:
            editor = "<p class=mut>The caption model is drafting this one. Reload in a minute.</p>"
        else:
            editor = (f"<p class=mut>No caption draft yet. Drafts are made automatically for clips from the last "
                      f"{pc['lookback_h']} hours, newest first.</p><form method=post action='/p/{qid}'>"
                      f"<button name=action value=draft_now>Draft now</button></form>")
            editor += (f"<form method=post action='/p/{qid}'>{feedback_block(conn, cid, 'Reject')}"
                       f"<div class=bar><button class=rej name=action value=reject>Reject</button></div></form>")
    else:
        options = _jl(p["options"], [])
        tags = " ".join(_jl(p["hashtags"], []))
        caption = p["caption"] or (options[0] if options else "")
        opts = "".join(f"<label class=opt><input type=radio name=pick value=\"{html.escape(o)}\" onclick='useOption(this)' "
                       f"{'checked' if o == caption else ''}>{html.escape(o)}</label>" for o in options)
        credit = pc["credit"].format(login=c["login"]) if pc.get("credit") else ""
        status = STATUS_LABEL.get(p["status"], p["status"])
        plan = (f" for {p['plan_day']} {p['slot'] or ''}" if p["plan_day"] and p["status"] in posts.PLANNED else "")
        err = f"<p class=bad>{html.escape(p['error'])}</p>" if p["error"] else ""
        posted = _jl(p["posted"], {})
        posted_html = ""
        if p["status"] in posts.PLANNED:
            items = []
            ig_ready = instagram.ready(app.cfg)
            for k, label in platforms(app.cfg):
                e = instagram.ig_entry(p["posted"]) if k == "instagram" else posted.get(k)
                state = (e or {}).get("state", "done") if e else None
                manual = (f"<form method=post action='/p/{qid}' style='display:flex;gap:6px;flex-wrap:wrap'>"
                          f"<input type=hidden name=platform value={k}><input type=url name=url placeholder='{label} link (optional)'>"
                          f"<button name=action value=posted>Posted on {label}</button></form>")
                if state == "done":
                    u = e.get("url") or ""
                    who = " automatically" if e.get("by") == "auto" else ""
                    items.append(f"<li>{label}: posted{who} {_ago(e.get('at'))} "
                                 f"{('<a href=' + html.escape(u, True) + '>link</a>') if u else ''}</li>")
                elif state in ("queued", "publishing"):
                    items.append(f"<li>{label}: {state}, reload in a minute</li>")
                else:
                    pub = ""
                    if k == "instagram" and ig_ready:
                        failed = (f"<p class=bad>Last try failed: {html.escape(e.get('error', ''))}</p>"
                                  if state == "failed" else "")
                        pub = (f"{failed}<form method=post action='/p/{qid}' "
                               f"onsubmit=\"return confirm('Publish this clip on Instagram now?')\">"
                               f"<button class=acc name=action value=ig_publish>"
                               f"{'Try again' if state == 'failed' else 'Publish to Instagram now'}</button> "
                               f"<span class=mut>uses the saved caption and hashtags</span></form>")
                    items.append(f"<li>{label}: {pub}{manual}</li>")
            done = ""
            if "done" not in posted:
                done = (f"<form method=post action='/p/{qid}' onsubmit=\"return confirm('Posted it everywhere you wanted? "
                        f"This deletes the video files.')\"><button class=acc name=action value=done>Done: posted, delete video"
                        f"</button></form>")
            else:
                done = f"<p>Done {_ago(posted['done'].get('at'))}.</p>"
            posted_html = f"<h2>Posting</h2>{done}<ul>{''.join(items)}</ul>"
        st = p["status"]
        approve = ("<button class=acc name=action value=approve>Approve</button>"
                   if st in ("draft", "auto_picked", "rejected") and not purged else "")
        reject = ("<button class=rej name=action value=reject>Reject</button>"
                  if st in ("draft", "approved", "auto_picked") else "")
        unplan = ("<button name=action value=unplan>Back to drafts</button>"
                  if st in ("approved", "auto_picked") and not purged else "")
        saved_by = "Approve or Reject" if st == "draft" else "Save"
        editor = (
            f"{err}<p>Status: <b>{html.escape(status)}</b>{html.escape(plan)} <span class=mut>({html.escape(p['status_by'] or '')}"
            f", {_ago(p['status_at'])})</span></p>"
            f"<form method=post action='/p/{qid}'><input type=hidden id=draft name=draft value=\"{html.escape(caption)}\">"
            f"<h2>Caption options</h2>{opts or '<p class=mut>none</p>'}"
            f"<label>Caption (<span id=count>0</span>/{pc['max_caption_chars']})<textarea id=caption name=caption oninput='refresh()'>"
            f"{html.escape(caption)}</textarea></label>"
            f"<label>Hashtags (at most {pc['max_tags']})<input type=text id=tags name=hashtags value=\"{html.escape(tags)}\" "
            f"oninput='refresh()' style='width:100%'></label>"
            f"<label>Post text<textarea id=preview class=posttext readonly data-credit=\"{html.escape(credit)}\"></textarea></label>"
            f"<button type=button onclick=\"copyText('preview',this)\">Copy text</button>"
            f"{feedback_block(conn, cid, saved_by)}"
            f"<div class=bar>{approve}<button name=action value=save>Save</button>{reject}{unplan}</div>"
            f"<details><summary>Feedback or new options</summary>"
            f"<textarea name=note placeholder='e.g. funnier, less cringe, mention the car, never use \"bro\"'></textarea>"
            f"<label><input type=checkbox name=style value=1> Apply to all future captions</label>"
            f"<button name=action value=regen>New options with this note</button><button name=action value=feedback>Just save the note</button>"
            f"</details></form>{posted_html}")
    chat = ""
    try:
        ex = json.loads((d / "chat.json").read_text()).get("excerpt", [])
        chat = "\n".join(f"{datetime.fromtimestamp(m['t'], app.tz):%H:%M:%S} {m['n']}: {m['m']}" for m in ex[-50:])
    except (OSError, json.JSONDecodeError, KeyError):
        pass
    ev = _jl((d / "evidence.json").read_text() if (d / "evidence.json").exists() else "", {})
    fb = conn.execute("SELECT * FROM post_feedback WHERE candidate_id=? ORDER BY t DESC LIMIT 10", (cid,)).fetchall()
    def fb_text(r) -> str:
        if r["kind"] == "edit":
            return f"{r['before']!r} -> {r['after']!r}"
        why = [taste.REASON_LABEL.get(x, x) for x in _jl(r["reasons"], [])]
        return ", ".join([*why, *([r["text"]] if r["text"] else [])])

    items = [(r["t"], f"{html.escape(r['source'] or '')} {html.escape(r['kind'])}: {html.escape(fb_text(r))}") for r in fb]
    for r in conn.execute("SELECT * FROM reviews WHERE kind='candidate' AND target_id=? ORDER BY t DESC LIMIT 10", (cid,)):
        why = taste.tag_text(_jl(r["reasons"], []), r["note"] or "")
        where = "Posts" if r["page"] == "posts" else "Pilot review"
        items.append((r["t"], f"{html.escape(VERDICT_BADGE.get(r['verdict'], r['verdict']))} on {where}"
                              f"{(': ' + html.escape(why)) if why else ''}"))
    fb_html = "".join(f"<li>{_ago(t)} {txt}</li>" for t, txt in sorted(items, key=lambda x: -x[0])[:12])
    prev, nxt, pos, total = neighbors(conn, lq, cid)
    where = f"{pos} of {total}" if pos else f"not in the list ({total} there)"
    nav = (f"<p class=chips><a href='/posts'>Back to list</a>"
           f"{('<a href=/p/' + urllib.parse.quote(prev) + '>Previous</a>') if prev else ''}"
           f"<span>{where}: {html.escape(filter_label(lq))}</span>"
           f"{('<a href=/p/' + urllib.parse.quote(nxt) + '>Next</a>') if nxt else ''}</p>")
    if did in DID_LABEL and last:
        lc = conn.execute("SELECT login FROM candidates WHERE id=?", (last,)).fetchone()
        if lc:
            nav = (f"<p class=pill>{DID_LABEL[did]}: <a href='/p/{urllib.parse.quote(last)}'>{html.escape(lc[0])} clip</a> "
                   f"(open it to change)</p>") + nav
    body = (f"<style>{CSS}</style><script>{JS}</script>{nav}{head}<div class=row><div class=col>{video}"
            f"<h2>Why this clip</h2><div class=wrap><table class=why>{why}</table></div></div><div class=col>{editor}</div></div>"
            f"<details><summary>Chat around the spike</summary><pre>{html.escape(chat) or 'none'}</pre></details>"
            f"<details><summary>Transcript</summary><p><b>Streamer (captions):</b> {html.escape(ev.get('caption_text', ''))}</p>"
            f"<p><b>Everything heard:</b> {html.escape(ev.get('transcript', ''))}</p></details>"
            f"{('<h2>Feedback on this clip</h2><ul>' + fb_html + '</ul>') if fb_html else ''}")
    return c["login"], body


# -- queue ---------------------------------------------------------------------------------
def queue_page(app) -> tuple[str, str]:
    conn = app.conn()
    pc = app.cfg["posts"]
    today = datetime.now(app.tz).strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT p.*, c.dir, c.login AS c_login, c.id AS cid, c.media_onset FROM posts p JOIN candidates c ON c.id=p.candidate_id "
        "WHERE p.status IN ('approved','auto_picked','posted') AND c.purged_at IS NULL ORDER BY p.plan_day, p.slot").fetchall()
    rows = [r for r in rows if "done" not in _jl(r["posted"], {})]  # Done clips leave the queue
    n_done = conn.execute("SELECT COUNT(*) FROM posts WHERE status='posted' AND status_at>?",
                          (time.time() - 7 * 86400,)).fetchone()[0]
    now_hm = datetime.now(app.tz).strftime("%H:%M")
    days: dict[str, list] = {}
    for r in rows:
        days.setdefault(r["plan_day"] or "unplanned", []).append(r)
    out = []
    for day in sorted(days):
        label = "Today" if day == today else day
        items = []
        for r in days[day]:
            f = _files(app, {"dir": r["dir"], "login": r["c_login"], "id": r["cid"]})
            tags = _jl(r["hashtags"], [])
            text = posts.compose(r["caption"] or "", tags, r["c_login"], pc)
            posted = _jl(r["posted"], {})
            states = []
            for k, lbl in platforms(app.cfg):
                e = instagram.ig_entry(r["posted"]) if k == "instagram" else posted.get(k)
                if e:
                    st = e.get("state", "done")
                    states.append(f"{lbl} {'posted' if st == 'done' else st}")
            state = ", ".join(states) or STATUS_LABEL.get(r["status"], r["status"])
            tid = "t" + r["cid"].rsplit("-", 1)[-1]
            qid = urllib.parse.quote(r["cid"])
            due = day < today or (day == today and (r["slot"] or "") <= now_hm)
            items.append(
                f"<div class=qitem><a href='/p/{qid}'><img loading=lazy src='{f['thumb']}'></a><div class=col2>"
                f"<label><input type=checkbox name=cid value='{html.escape(r['cid'])}' form=bulk> "
                f"<b>{html.escape(r['slot'] or '')}</b> {html.escape(r['c_login'])}</label> <span class=pill>{html.escape(state)}</span>"
                f"{' <span class=pill>slot passed</span>' if due else ''}"
                f"<textarea id={tid} class=posttext readonly>{html.escape(text)}</textarea>"
                f"<button type=button onclick=\"copyText('{tid}',this)\">Copy text</button>"
                f"<button type=button class=share onclick=\"shareVideo('{f['video']}','{f['name']}',this)\">Share video</button>"
                f"<a href='{f['video']}?download=1'>Download</a>"
                f"<form method=post action='/p/{qid}' style='display:inline' onsubmit=\"return confirm('Posted it? "
                f"This deletes the video files.')\"><input type=hidden name=back value=/queue>"
                f"<button class=acc name=action value=done>Done</button></form></div></div>")
        out.append(f"<h2>{html.escape(label)}</h2>{''.join(items)}")
    bulk = ("<form id=bulk method=post action=/queue/done onsubmit=\"return confirm('Mark the ticked clips done and "
            "delete their video files?')\" class=bar><button class=acc>Done for ticked clips</button></form>") if rows else ""
    body = (f"<style>{CSS}</style><script>{JS}</script><h1>Posting plan</h1>"
            f"<p class=mut>{pc['min_per_day']} to {pc['max_per_day']} posts a day at {', '.join(pc['slots'])}. If fewer than "
            f"{pc['min_per_day']} are approved by {pc['autopick_at']}, the best drafts are auto-picked. After posting, press "
            f"<b>Done</b>: the clip leaves this list and its video files are deleted (text and thumbnail are kept). "
            f"<a href='/posts?status=posted'>{n_done} done in the last 7 days</a>.</p>"
            f"{''.join(out) or '<p class=mut>Nothing planned yet. Approve clips on the Posts page.</p>'}{bulk}")
    return "Posting plan", body


# -- actions (forms and API) -----------------------------------------------------------------
def handle_action(app, cid: str, form: dict, source: str) -> tuple[bool, str]:
    """Apply one action; returns (ok, message). `form` values may be lists (forms) or scalars (JSON)."""
    conn = app.conn()
    cfg, pc = app.cfg, app.cfg["posts"]
    action = _q(form, "action")
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None:
        return False, "no such clip"
    p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    now = time.time()
    note = _q(form, "note").strip()[:2000]
    rate_note = (_q(form, "rate_note") or _q(form, "reject_note")).strip()[:2000]  # reject_note: older forms

    def as_list(v) -> list:
        return v if isinstance(v, list) else [v] if v else []

    tags = taste.clean_tags([*as_list(form.get("tag")), *as_list(form.get("reason"))])  # reason: older forms
    if action == "reject" and p is None:  # not worth a caption draft
        conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,status_at) "
                     "VALUES(?,?,?,?,?,?,?)", (cid, c["login"], now, now, "rejected", source, now))
        if tags or rate_note:
            taste.save_review(conn, cid, "reject", tags, rate_note, "posts")
        taste.rescore(conn, cfg, c["login"])
        return True, "rejected"
    if action == "draft_now":
        if p is None:
            conn.execute("INSERT INTO posts(candidate_id,login,created_at,updated_at,status,status_by,status_at) "
                         "VALUES(?,?,?,?,?,?,?)", (cid, c["login"], now, now, "regen", source, now))
        return True, "queued for drafting"
    if p is None:
        return False, "no draft for this clip yet"
    if action == "ig_publish":
        if not automation.allowed(conn, "publishing", cfg):
            return False, "Publishing is paused. Resume it on Today or in Settings."
        if not instagram.ready(cfg):
            return False, "Instagram is not connected or publishing is turned off (instagram.enabled)"
        return instagram.request_publish(conn, cid, source)
    if action == "fb_publish":
        if not automation.allowed(conn, "publishing", cfg):
            return False, "Publishing is paused. Resume it on Today or in Settings."
        if not facebook.ready(cfg):
            return False, "Facebook is not connected or publishing is turned off (facebook.enabled)"
        return publish.request_publish(conn, cid, source, "facebook")
    rcfg = cfg.render_for(c["login"])
    fields = {}
    if "caption" in form:  # owner edits may run longer than drafts; both platforms allow far more
        fields["caption"] = posts.sanitize_caption(_q(form, "caption"), rcfg, 500)
    if "hashtags" in form:
        raw = form["hashtags"]  # form: ["#a #b"]; JSON: "#a #b" or ["#a", "#b"]
        raw = " ".join(raw) if isinstance(raw, list) else str(raw)
        tags = raw.replace(",", " ").split()
        clean = []
        for t in tags:
            t = posts.normalize_tag(t)
            if t and t.lower() not in {x.lower() for x in clean}:
                clean.append(t)
        fields["hashtags"] = json.dumps(clean[: int(pc["max_tags"])])
    if action == "reject" and (rate_note or note or tags):
        conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,text,reasons) VALUES(?,?,?,?,?,?)",
                     (cid, now, source, "reject", rate_note or note, json.dumps(tags)))
    if action in ("approve", "reject") and (tags or rate_note):  # the ticked tags become this clip's rating
        taste.save_review(conn, cid, "accept" if action == "approve" else "reject", tags, rate_note, "posts")
    if action in ("save", "approve", "regen", "feedback", "unplan") and note:
        kind = "style" if _q(form, "style") in ("1", "true", "on") else "clip_note"
        conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,text) VALUES(?,?,?,?,?)",
                     (cid, now, source, kind, note))
        if kind == "style" and action == "regen":  # the clip's own redraft should also see it
            conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,text) VALUES(?,?,?,?,?)",
                         (cid, now, source, "clip_note", note))
    if action == "save":
        db.update(conn, "posts", "candidate_id", cid, updated_at=now, **fields)
        verdict = {"approved": "accept", "posted": "accept", "rejected": "reject"}.get(p["status"])
        if verdict and (tags or rate_note):  # feedback on an already decided clip
            taste.save_review(conn, cid, verdict, tags, rate_note, "posts")
            taste.rescore(conn, cfg, c["login"])
        return True, "saved"
    if action in ("approve", "unplan") and c["purged_at"]:
        return False, "this clip's video files were deleted, so it cannot be posted any more"
    if action == "approve":
        draft = _q(form, "draft").strip()
        if draft and fields.get("caption") and fields["caption"] != draft:
            conn.execute("INSERT INTO post_feedback(candidate_id,t,source,kind,before,after) VALUES(?,?,?,?,?,?)",
                         (cid, now, source, "edit", draft, fields["caption"]))
        posts.set_status(conn, cfg, cid, "approved", source, **fields)
        taste.rescore(conn, cfg, c["login"])
        return True, "approved"
    if action == "reject":
        posts.set_status(conn, cfg, cid, "rejected", source, **fields)
        taste.rescore(conn, cfg, c["login"])
        return True, "rejected"
    if action == "unplan":
        posts.set_status(conn, cfg, cid, "draft", source, **fields)
        taste.rescore(conn, cfg, c["login"])
        return True, "back to drafts"
    if action == "done":
        if p["status"] not in posts.PLANNED:
            return False, "approve it first"
        posted = _jl(p["posted"], {})
        posted["done"] = {"at": now, "by": source}
        db.update(conn, "posts", "candidate_id", cid, posted=json.dumps(posted), status="posted", status_by=source,
                  status_at=now, updated_at=now, planned_as=publish.planned_as(p), **fields)
        taste.rescore(conn, cfg, c["login"])
        # Instagram or Facebook still to post it by themselves: clean-up deletes the video after that
        waiting = publish.pending(cfg, conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone(), now,
                                  autopost.modes(conn, cfg, now))
        if waiting:
            return True, f"done; the video is deleted once {' and '.join(publish.LABELS[k] for k in waiting)} posted it"
        freed = cleanup.purge_now(conn, cfg, cid, "done")
        return True, f"done, {freed / 1e6:.0f} MB freed"
    if action == "regen":
        posts.set_status(conn, cfg, cid, "regen", source)
        return True, "new options requested"
    if action == "feedback":
        return bool(note), "note saved" if note else "empty note"
    if action == "posted":
        platform = _q(form, "platform")
        if platform not in dict(platforms(cfg)):
            return False, "unknown platform"
        posted = _jl(p["posted"], {})
        posted[platform] = {"at": now, "url": _q(form, "url").strip()[:500], "by": source}
        db.update(conn, "posts", "candidate_id", cid, posted=json.dumps(posted), status="posted", status_by=source,
                  status_at=now, updated_at=now, planned_as=publish.planned_as(p))
        return True, f"marked posted on {platform}"
    if action == "stats":  # older forms: one platform's numbers (the Results section saves through analytics)
        entry = {k: _q(form, k) for k in ("platform", *analytics.COUNTS)}
        ok, msg, _ids = analytics.save(conn, cfg, cid, [entry], source)
        return ok, msg
    return False, f"unknown action {action!r}"


def post_json(app, c, p) -> dict:
    f = _files(app, c)
    pc = app.cfg["posts"]
    out = {"id": c["id"], "login": c["login"], "media_onset": c["media_onset"], "duration_s": round(_dur(c), 1),
           "peak_ratio": c["peak_ratio"], "peak_unique": c["peak_unique"], "flags": _flags(c),
           "source": c["source"] or "recording", "twitch_clip": topclips.info(c) or None,
           "video_url": f["video"], "clean_url": f["clean"], "thumb_url": f["thumb"], "page": f"/p/{urllib.parse.quote(c['id'])}",
           "video_deleted": bool(c["purged_at"]), "deleted_because": c["purge_note"]}
    if p is not None:
        tags = _jl(p["hashtags"], [])
        out.update({"status": p["status"], "status_by": p["status_by"], "status_at": p["status_at"],
                    "options": _jl(p["options"], []), "caption": p["caption"], "hashtags": tags,
                    "post_text": posts.compose(p["caption"] or "", tags, c["login"], pc),
                    "rating": p["llm_score"], "rating_reason": p["llm_reason"], "score": p["score"],
                    "plan_day": p["plan_day"], "slot": p["slot"], "posted": _jl(p["posted"], {}),
                    "stats": _jl(p["stats"], {}), "model": p["model"], "error": p["error"]})
    else:
        out["status"] = None
    return out


def api_list(app, q: dict) -> dict:
    conn = app.conn()
    limit = min(200, int(_q(q, "limit", "60") or 60))
    rows = list_rows(conn, q, limit, int(_q(q, "offset", "0") or 0))
    items = []
    for r in rows:
        p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (r["id"],)).fetchone()
        items.append(post_json(app, r, p))
    return {"items": items, "count": len(items)}


def api_get(app, cid: str) -> dict | None:
    conn = app.conn()
    c = conn.execute("SELECT * FROM candidates WHERE id=?", (cid,)).fetchone()
    if c is None:
        return None
    p = conn.execute("SELECT * FROM posts WHERE candidate_id=?", (cid,)).fetchone()
    out = post_json(app, c, p)
    d = Path(c["dir"])
    ev = _jl((d / "evidence.json").read_text() if (d / "evidence.json").exists() else "", {})
    out["transcript"] = ev.get("transcript", "")
    out["caption_text"] = ev.get("caption_text", "")
    out["why"] = dict(why_lines(c, p))
    mult, notes = analytics.trait_effect(conn, app.cfg, analytics.traits(conn, app.cfg), c)
    if notes:
        out["why"]["How clips like it do"] = "; ".join(notes) + f": ranks {round(100 * (mult - 1)):+d}%"
    out["feedback"] = [dict(r) for r in conn.execute(
        "SELECT t, source, kind, text, before, after FROM post_feedback WHERE candidate_id=? ORDER BY t DESC", (cid,))]
    return out


def api_feedback(app, q: dict) -> dict:
    conn = app.conn()
    limit = min(500, int(_q(q, "limit", "100") or 100))
    return {"items": [dict(r) for r in conn.execute("SELECT * FROM post_feedback ORDER BY t DESC LIMIT ?", (limit,))]}
