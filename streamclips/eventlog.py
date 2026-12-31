"""Recent events in plain words (Status page): each events row becomes a short sentence with an
icon, a colour, a group and a link, plus a glossary of the words the pipeline uses.

Routine rows (a clean-up that only removed old recording pieces, chat readers starting, a
service restart) are marked so the page can hide them by default. The clean-up row is folded
into the retention row it belongs to, since both come from the same 10 minute timer run.
"""

from __future__ import annotations

import json
import time

from . import safety

GROUPS = [
    {"key": "clips", "label": "Clips", "icon": "i-lucide-scissors"},
    {"key": "recording", "label": "Recording", "icon": "i-lucide-video"},
    {"key": "streamers", "label": "Streamers", "icon": "i-lucide-users"},
    {"key": "posting", "label": "Posting", "icon": "i-lucide-send"},
    {"key": "cleanup", "label": "Clean-up", "icon": "i-lucide-hard-drive"},
    {"key": "system", "label": "System", "icon": "i-lucide-server"},
]
TONES = [
    {"key": "success", "label": "Done"},
    {"key": "info", "label": "Found or started"},
    {"key": "warning", "label": "Worth a look"},
    {"key": "error", "label": "Failed"},
    {"key": "neutral", "label": "Housekeeping"},
]
FOLD_S = 120  # a cleanup row this close before a retention row is part of it

FLAG_TEXT = {"raid": "during a raid", "giftbomb": "during a gift bomb", "max_duration": "cut at the longest clip length"}
STOP_TEXT = {"endlist": "stream ended", "offline": "stream went offline", "not_desired": "slot given to someone else or turned off",
             "stream_changed": "a new stream started", "playlist_errors": "Twitch kept failing to send video",
             "unknown": "stopped"}
STATE_TO = {"offline": ("Went offline", "i-lucide-moon", "neutral"),
            "eligible": ("Went live in their category", "i-lucide-radio", "success"),
            "other_category": ("Live in another game", "i-lucide-gamepad-2", "info"),
            "unresolved": ("Login not found on Twitch", "i-lucide-circle-alert", "error")}
REASON_TEXT = {"done": "marked Done", "posted": "posted", "rejected": "rejected", "held_back": "held back from the shortlist",
               "unreviewed": "never approved"}
SERVICE_TEXT = {"recorder": "Recorder", "monitor": "Monitor", "chat": "Chat reader", "worker": "Clip worker", "web": "Website",
                "posts": "Posting"}


def _parse(detail):
    if not detail:
        return None
    if isinstance(detail, (dict, list)):
        return detail
    s = str(detail)
    if s[:1] in "{[":
        try:
            return json.loads(s)
        except ValueError:
            return s
    return s


def _n(x, one: str, many: str | None = None) -> str:
    x = int(x or 0)
    return f"{x} {one if x == 1 else (many or one + 's')}"


def _gb(b) -> str:
    gb = (b or 0) / 1e9
    return f"{gb:.1f} GB" if gb >= 0.1 else f"{(b or 0) / 1e6:.0f} MB"


def _dur(s) -> str:
    s = int(s or 0)
    h, m = divmod(s // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def _list(xs) -> str:
    xs = [str(x) for x in xs if x]
    if len(xs) < 2:
        return "".join(xs)
    return ", ".join(xs[:-1]) + " and " + xs[-1]


def _short_err(s: str, n: int = 160) -> str:
    s = str(s or "")
    if "HTTPSConnectionPool" in s or "Max retries" in s:
        return "Twitch did not answer (connection problem)"
    if "Connection reset" in s or "Connection aborted" in s:
        return "the connection was cut"
    return s if len(s) <= n else s[: n - 1] + "..."


def describe(kind: str, login: str, detail, cfg=None, name=None) -> dict:
    """One event as {group, icon, tone, title, text, link, routine}. `name` maps a login to the
    name shown; unknown kinds get a generic row with the raw detail as text."""
    d = _parse(detail)
    dd = d if isinstance(d, dict) else {}
    who = (name or (lambda x: x))(login) if login else ""
    g, icon, tone, title, text, link, routine = "system", "i-lucide-dot", "neutral", kind.replace("_", " ").capitalize(), "", "", False
    cid = dd.get("id") if isinstance(dd.get("id"), str) else ""

    # clips
    if kind == "automation_settings":
        g, icon, tone = "system", "i-lucide-sliders-horizontal", "info"
        after = dd.get("after") or {}
        title = "Automation updated" if after.get("enabled") else "Automation paused"
        text = "Stage choices are kept. Active jobs may finish; storage retention continues."
        link = "/settings#automation"
    elif kind == "posting_goal":
        g, icon, tone = "posting", "i-lucide-calendar-check", "info"
        after = dd.get("after") or {}
        title = "Daily posting goal updated" if after.get("enabled") else "Daily posting goal turned off"
        text = (f"Aim for {after.get('min')} to {after.get('max')} posts a day." if after.get("enabled")
                else "No daily target or regular automatic picks. Existing planned posts keep their slots.")
        link = "/settings#daily-goal"
    elif kind == "candidate":
        g, icon, tone = "clips", "i-lucide-sparkles", "info"
        title = "Chat spike found"
        flags = [FLAG_TEXT.get(f, f) for f in dd.get("flags") or []]
        text = f"Chat ran {round(float(dd.get('ratio') or 0), 1)}x faster than normal" + (f", {_list(flags)}" if flags else "") + "."
        link = f"/p/{cid}" if cid else ""
    elif kind == "candidate_error":
        g, icon = "clips", "i-lucide-circle-alert"
        attempt = int(dd.get("attempt") or 0)
        gave_up = attempt >= 3
        tone = "error" if gave_up else "warning"
        title = "Clip could not be made" if gave_up else "Clip failed, trying again"
        text = f"Attempt {attempt} of 3: {_short_err(dd.get('err', ''))}." + (" Gave up on this one." if gave_up else "")
        link = f"/p/{cid}" if cid else ""
    elif kind == "rerender":
        g, icon = "clips", "i-lucide-refresh-cw"
        why = str(dd.get("why") or "")
        title = "Clip rendered again"
        text = "With the new webcam position" if why.startswith("layout measurement") else (why or "Rendered again")
        routine = why.startswith("layout measurement")  # the layout_rerender row says it once for all of them
        link = f"/p/{cid}" if cid else ""
    elif kind == "layout_rerender":
        g, icon, tone = "clips", "i-lucide-scan-face", "info"
        title = "Webcam moved"
        text = f"{_n(dd.get('clips'), 'recent clip')} rendered again so the webcam crop fits."
    elif kind == "layout_measured":
        g, icon = "clips", "i-lucide-scan-face"
        title = "Webcam measured"
        found = dd.get("kind") == "webcam"
        text = ("Webcam found" if found else "No webcam in the picture") + (f" ({dd['reason']})" if dd.get("reason") else "")
        routine = dd.get("reason") == "regular check"
    elif kind == "layout_failed":
        g, icon, tone = "clips", "i-lucide-scan-face", "warning"
        title = "Webcam measurement failed"
        text = f"{_short_err(dd.get('error', ''))}. The last good measurement is used."
    elif kind == "clip_edited":
        g, icon, tone = "clips", "i-lucide-scissors", "success"
        title = "Clip edited"
        parts = int(dd.get("parts") or 1)
        text = (f"Cut from {round(dd.get('from_s') or 0)} s to {round(dd.get('to_s') or 0)} s"
                + (f" in {parts} parts" if parts > 1 else "") + f", rendered in {round(dd.get('render_s') or 0)} s.")
        link = f"/p/{cid}" if cid else ""
    elif kind == "clip_edit_undone":
        g, icon, title, text = "clips", "i-lucide-undo-2", "Clip edit undone", "Back to the original cut."
        link = f"/p/{cid}" if cid else ""
    elif kind == "story_requested":
        g, icon, title, text = "clips", "i-lucide-film", "Story version asked for", "A full screen version is being rendered."
        if dd.get("parent"):
            link = f"/p/{dd['parent']}"
    elif kind == "top_clip":
        g, icon, tone = "clips", "i-lucide-trophy", "info"
        title = "Popular Twitch clip picked up"
        text = f"A Twitch clip with {dd.get('views', '?')} views became a draft."
        link = f"/p/{cid}" if cid else ""
    elif kind == "top_clips":
        g, icon = "clips", "i-lucide-trophy"
        made = dd.get("made") or []
        title = "Checked popular Twitch clips"
        text = f"{_n(len(made), 'new draft')} from {dd.get('eligible', 0)} usable of {dd.get('pool', 0)} popular clips."
        tone = "info" if made else "neutral"
        routine = not made
    elif kind == "eval_window":
        g, icon, title = "clips", "i-lucide-flask-conical", "Miss check sample saved"
        text = "A random stretch of the stream, to check later what the spike finder missed."
        link = f"/e/{cid}" if cid else ""
        routine = True
    elif kind == "eval_window_failed":
        g, icon, tone, title, text = "clips", "i-lucide-flask-conical", "warning", "Miss check sample failed", _short_err(d)

    # recording
    elif kind == "record_start":
        g, icon, tone = "recording", "i-lucide-circle-dot", "success"
        title = "Recording started"
        text = f"At {dd['quality']}." if dd.get("quality") else ""
    elif kind == "record_stop":
        g, icon = "recording", "i-lucide-square"
        title = "Recording stopped"
        why = STOP_TEXT.get(dd.get("reason"), dd.get("reason") or "stopped")
        text = f"{why[:1].upper()}{why[1:]}. {_gb(dd.get('bytes'))} recorded"
        if dd.get("ad"):
            text += f", {_n(dd['ad'], 'ad piece')} left out"
        if dd.get("failed"):
            text += f", {_n(dd['failed'], 'piece')} Twitch never sent"
            tone = "warning"
        text += "."
    elif kind == "record_error":
        g, icon, tone, title, text = "recording", "i-lucide-circle-alert", "error", "Recorder error", _short_err(d)
    elif kind == "failed_start":
        g, icon, title = "recording", "i-lucide-circle-dot", "Could not start recording"
        text = _short_err(d)
        offline = "offline" in str(d)
        tone = "neutral" if offline else "warning"
        routine = offline  # the stream just ended; the monitor sees it on its next poll
    elif kind == "capture_start":
        g, icon, title = "recording", "i-lucide-play", "Given a recording slot"
        text = f"Recorded {_dur(dd.get('coverage_s'))} so far this run."
        routine = True  # record_start follows
    elif kind == "capture_stop":
        g, icon, title = "recording", "i-lucide-square", "Recording slot freed"
        text = f"Recorded {_dur(dd.get('coverage_s'))} so far this run."
        routine = True  # record_stop says why
    elif kind == "capacity_wait":
        g, icon, tone = "recording", "i-lucide-hourglass", "warning"
        title = "Waiting for a recording slot"
        slots = (cfg or {}).get("capture", {}).get("max_recordings")
        text = f"Live in their category, but all {slots} slots are taken." if slots else "Live in their category, but all slots are taken."
    elif kind == "sequence_reset":
        g, icon, title = "recording", "i-lucide-list-ordered", "Stream pieces renumbered"
        text = "Twitch restarted its numbering; recording goes on."
    elif kind == "playlist_reresolve":
        g, icon, title = "recording", "i-lucide-link", "Stream address refreshed"
        text = f"Twitch answered {dd.get('status', '?')}, so a new address was fetched (try {dd.get('n', 1)})."
        routine = True
    elif kind == "chat_start":
        g, icon, title, text, routine = "recording", "i-lucide-message-square", "Chat reading started", "", True
    elif kind == "chat_stop":
        g, icon, title, text, routine = "recording", "i-lucide-message-square-off", "Chat reading stopped", "", True
    elif kind == "chat_primed":
        g, icon, title = "recording", "i-lucide-message-square", "Chat baseline ready"
        text = f"{_n(dd.get('msgs'), 'message')} in the first {_dur(dd.get('span_s'))} set this stream's normal chat speed."
        routine = True
    elif kind == "chat_ws_error":
        g, icon, tone, title = "recording", "i-lucide-wifi-off", "warning", "Chat connection dropped"
        text = "Twitch closed the chat connection; it reconnects by itself." if "4007" in str(d) else _short_err(d)
    elif kind == "chat_ws_reconnect":
        g, icon, title, text, routine = "recording", "i-lucide-plug-zap", "Chat connection moved", "Twitch asked to reconnect.", True
    elif kind == "chat_subscribe_failed":
        g, icon, tone, title = "recording", "i-lucide-message-square-off", "error", "Could not read chat"
        text = f"Twitch refused the chat subscription (HTTP {dd.get('status', '?')})."
    elif kind == "chat_revoked":
        g, icon, tone, title = "recording", "i-lucide-message-square-off", "error", "Twitch ended chat reading"
        text = f"Subscription {dd.get('status', 'revoked')}; it is renewed on the next start."

    # streamers
    elif kind == "state":
        g = "streamers"
        to = dd.get("to")
        title, icon, tone = STATE_TO.get(to, (f"Now {to}", "i-lucide-radio", "neutral"))
        if to == "eligible" and dd.get("game"):
            title = f"Went live in {dd['game']}"
        elif to == "other_category" and dd.get("game"):
            title = f"Live in {dd['game']}"
            text = "Not one of their categories, so not recorded."
        elif to == "offline":
            text = ""
    elif kind == "owner_choice":
        g, icon, tone = "streamers", "i-lucide-hand", "info"
        title = "Your choice"
        if "mode" in dd:
            text = {"auto": "Set to Auto.", "favorite": "Set to Priority: gets a slot first.", "never": "Set to Off: never recorded."}.get(
                dd["mode"], f"Set to {dd['mode']}.")
        elif dd.get("instead_of"):
            text = f"Record this stream instead of {(name or (lambda x: x))(dd['instead_of'])}."
        elif "swap_in" in dd:
            text = "Record this stream now."
        elif "skip" in dd:
            text = "Stop recording this stream."
        elif dd.get("clear"):
            text = "Back to normal for this stream."
    elif kind == "streamer_added":
        g, icon, tone, title = "streamers", "i-lucide-user-plus", "success", "Added to the watch list"
        cats = dd.get("categories") or []
        text = f"Recorded in {_list(cats)}." if cats else ""
    elif kind == "streamer_removing":
        g, icon, tone, title, text = "streamers", "i-lucide-user-minus", "warning", "Being removed", "Recording stops; files go next."
    elif kind == "streamer_removed":
        g, icon, title = "streamers", "i-lucide-user-minus", "Removed from the watch list"
        text = f"Deleted {_n(dd.get('clips'), 'clip')}, {_n(dd.get('posts'), 'open post')} and {dd.get('gb', 0)} GB."
    elif kind == "streamer_categories":
        g, icon, title = "streamers", "i-lucide-tags", "Categories changed"
        text = f"Now recorded in {_list(dd.get('categories') or [])}."
    elif kind == "category_edited":
        g, icon, title = "streamers", "i-lucide-tags", "Category caption name changed"
        text = _list([f"name {dd['short']}" if dd.get("short") else "", f"hashtag {dd['tag']}" if dd.get("tag") else ""])
    elif kind == "category_resolved":
        g, icon, title, text = "streamers", "i-lucide-gamepad-2", "Category found on Twitch", str(dd.get("name") or "")
    elif kind == "category_unresolved":
        g, icon, tone, title = "streamers", "i-lucide-gamepad-2", "warning", "Category not found on Twitch"
        text = str(dd.get("name") or "")
    elif kind == "watchlist_seeded":
        g, icon, title, text = "streamers", "i-lucide-users", "Watch list created", f"{_n(dd.get('n'), 'streamer')} from clips.toml."
    elif kind == "scout_categories":
        g, icon, title = "streamers", "i-lucide-telescope", "Find streamers categories changed"
        text = f"Added {_list(dd.get('added') or [])}." if dd.get("added") else ""

    # posting
    elif kind in ("instagram_published", "facebook_published"):
        g, tone = "posting", "success"
        icon = "i-lucide-instagram" if kind.startswith("instagram") else "i-lucide-facebook"
        title = f"Posted on {'Instagram' if kind.startswith('instagram') else 'Facebook'}"
        text = "By itself, at its planned time." if dd.get("by") == "auto" else ""
        link = f"/p/{dd['candidate']}" if dd.get("candidate") else ""
    elif kind == "posts_autopick":
        g, icon, tone = "posting", "i-lucide-wand-sparkles", "success"
        picked = dd.get("picked") or []
        title = "Clips picked to post"
        text = f"{_n(len(picked), 'clip')} picked for {dd.get('day', 'today')}."
    elif kind == "safety_held":
        g, icon, tone = "posting", "i-lucide-shield-alert", "warning"
        title = "Clip held back by the nudity check"
        text = f"{safety.LABEL.get(dd.get('verdict'), 'Not clear')}. {dd.get('what') or ''}".strip()
        link = f"/p/{dd['candidate']}" if dd.get("candidate") else ""
    elif kind == "autopost_settings":
        g, icon, title = "posting", "i-lucide-plane", "Posting while away changed"
        after = dd.get("after") or {}
        text = {"off": "Turned off.", "away": "On when you are away.", "always": "On every day."}.get(after.get("mode"), "")

    # clean-up
    elif kind == "cleanup":
        g, icon = "cleanup", "i-lucide-trash-2"
        title = f"Clip clean-up freed {dd.get('gb', 0)} GB"
        why = _list([REASON_TEXT.get(k, k) for k in dd.get("by_reason") or {}])
        bits = [f"videos of {_n(dd['clips'], 'clip')}" + (f" ({why})" if why else "") if dd.get("clips") else "",
                f"render files of {_n(dd['source_only'], 'clip')}" if dd.get("source_only") else ""]
        text = "Deleted " + _list(bits) + "." if any(bits) else ""
        routine = not dd.get("clips")
    elif kind == "derived_quota_exceeded":
        g, icon, tone, title = "cleanup", "i-lucide-hard-drive", "error", "Clip storage over its limit"
        r = (cfg or {}).get("retention", {})
        text = f"Clip files use {dd.get('derived_gb', '?')} GB, more than the {r.get('derived_quota_gb', '?')} GB limit."

    # system
    elif kind == "deploy":
        g, icon, tone, title, text = "system", "i-lucide-rocket", "success", "New version deployed", f"Version {d}."
    elif kind == "service_start":
        g, icon, title, routine = "system", "i-lucide-power", f"{SERVICE_TEXT.get(str(d), str(d).capitalize())} started", True
    elif kind == "worker_recovered":
        g, icon, title = "system", "i-lucide-refresh-cw", "Clip worker restarted"
        text = f"{_n(dd.get('requeued'), 'clip')} put back in the queue."
    elif kind == "server_config":
        g, icon, tone, title = "system", "i-lucide-settings", "info", "Server settings updated"
        changes = dd.get("changes") or []
        text = f"{len(changes)} setting{'s' if len(changes) != 1 else ''} changed. New work uses the saved values."
        link = "/settings#server"
    elif kind in ("model_choice", "model_added", "model_removed", "model_switch", "model_switch_done"):
        g, icon, tone, link = "system", "i-lucide-brain", "info", "/settings#model"
        title = {"model_choice": "Model choice changed", "model_added": "Model added", "model_removed": "Model removed",
                 "model_switch": "Model switch started"}.get(kind, "Model switched")
        text = str(dd.get("choice") or dd.get("id") or dd.get("to") or "").replace("auto", "First available") + "."
        if dd.get("state") == "failed":
            tone, title, text = "error", "Model switch failed", _short_err(dd.get("error") or "")
    elif kind == "monitor_error":
        g, icon, tone, title, text = "system", "i-lucide-circle-alert", "error", "Monitor error", _short_err(d)
    elif kind == "poll_failed":
        g, icon, tone, title, text = "system", "i-lucide-wifi-off", "warning", "Could not reach Twitch", _short_err(d).capitalize() + "."
    elif kind == "auth_error":
        g, icon, tone, title = "system", "i-lucide-key-round", "error", "Twitch login missing"
        text = ("Log in with Twitch from Get started on Today, or run clips auth login on the server."
                if "auth login" in str(d) else _short_err(d))
    elif kind == "auth_login":
        g, icon, tone, title = "system", "i-lucide-key-round", "success", "Logged in to Twitch"
        text = f"As {dd.get('user') or 'your account'}, from the review site."
    elif kind == "run_start":
        g, icon, tone, title = "system", "i-lucide-flag", "info", "Pilot run started"
        text = f"{dd.get('run', '')}, {dd.get('days', '?')} days."
    elif kind == "run_stop":
        g, icon, title, text = "system", "i-lucide-flag", "Pilot run stopped", _short_err(d) if d else ""
    elif kind == "run_window_complete":
        g, icon, tone, title, text = "system", "i-lucide-flag", "success", "Pilot run finished its days", "Reports are final."
    elif kind == "run_note":
        g, icon, title, text = "system", "i-lucide-notebook-pen", "Note", _short_err(d, 300)
    else:
        text = _short_err(d if isinstance(d, str) else json.dumps(d) if d else "", 200)

    text = text[:1].upper() + text[1:]  # error texts from other tools often start lowercase
    return {"group": g, "icon": icon, "tone": tone, "title": title, "text": text, "link": link, "routine": routine, "who": who}


def _outcome(c) -> str:
    """What became of a chat spike's clip (candidates.status)."""
    if c is None or c["status"] == "removed":
        return "gone"
    if c["status"] in ("ready", "posted"):
        return "made"
    if c["status"] == "excluded":
        return "skipped"
    if c["status"] == "deferred":
        return "flagged" if (c["status_reason"] or "").startswith("flag_") else "budget"
    if c["status"] == "failed":
        return "failed"
    return "making"


OUTCOME = {"made": ("Clip made", "success"), "making": ("Being made", "info"),
           "budget": ("On hold: their clips for that hour were used up", "neutral"),
           "flagged": ("Held back: raid or gift bomb", "warning"), "failed": ("Could not be made", "error"),
           "skipped": ("Skipped: not in a recorded category at that moment", "neutral"), "gone": ("Deleted", "neutral")}


def _spikes(children: list[dict]) -> tuple[str, str, str]:
    n = len(children)
    k = {o: sum(1 for c in children if c["outcome"] == o) for o in OUTCOME}
    title = "Chat spike found" if n == 1 else f"{n} chat spikes found"
    bits = [f"{_n(k['made'], 'clip')} made" if k["made"] else "",
            f"{k['making']} being made" if k["making"] else "",
            f"{k['budget']} on hold (hourly clip limit)" if k["budget"] else "",
            f"{k['flagged']} held back (raid or gift bomb)" if k["flagged"] else "",
            f"{k['failed']} failed" if k["failed"] else "",
            f"{k['skipped']} skipped (other category)" if k["skipped"] else "",
            f"{k['gone']} deleted" if k["gone"] else ""]
    if n == 1:
        c = children[0]
        text = f"Chat ran {c['ratio']}x faster than normal. {OUTCOME[c['outcome']][0]}."
    else:
        top = max(c["ratio"] or 0 for c in children)
        text = f"{_list([b for b in bits if b]).capitalize()}. Biggest: {top}x faster than normal."
    tone = "warning" if k["failed"] else "success" if k["made"] else "info" if k["making"] else "neutral"
    return title, text, tone


def _freed(children: list[dict], cfg) -> tuple[str, str, str, bool]:
    r = (cfg or {}).get("retention", {})
    tot = {"bytes": 0, "aged": 0, "quota": 0, "clips": 0, "source_only": 0}
    reasons: dict[str, int] = {}
    err = False
    for c in children:
        d = c["data"] if isinstance(c["data"], dict) else {}
        cu = d.get("cleanup") if isinstance(d.get("cleanup"), dict) else {}
        tot["bytes"] += (d.get("bytes") or 0) + (cu.get("bytes") or 0)
        for k in ("aged", "quota"):
            tot[k] += d.get(k) or 0
        for k in ("clips", "source_only"):
            tot[k] += cu.get(k) or 0
        for k, v in (cu.get("by_reason") or {}).items():
            reasons[k] = reasons.get(k, 0) + v
        err = err or bool(cu.get("error"))
    bits = []
    if tot["aged"]:
        bits.append(f"{_n(tot['aged'], 'recording piece')} older than {r.get('raw_max_age_h', 12)} h")
    if tot["quota"]:
        bits.append(f"{_n(tot['quota'], 'recording piece')} early to stay under {r.get('raw_quota_gb', '?')} GB")
    if tot["clips"]:
        why = _list([f"{v} {REASON_TEXT.get(k, k)}" for k, v in reasons.items()])
        bits.append(f"videos of {_n(tot['clips'], 'clip')}" + (f" ({why})" if why else ""))
    if tot["source_only"]:
        bits.append(f"render files of {_n(tot['source_only'], 'clip')}")
    if err:
        bits.append("clip clean-up failed")
    newest = children[0]["data"] if isinstance(children[0]["data"], dict) else {}
    runs = len(children)
    text = (f"{runs} runs: deleted " if runs > 1 else "Deleted ") + _list(bits) + "." if bits else "Nothing to delete."
    text += f" Now: recordings {newest.get('raw_gb', 0)} GB, clips {newest.get('derived_gb', 0)} GB."
    title = f"Freed {_gb(tot['bytes'])}" if tot["bytes"] else "Disk check"
    tone = "error" if err else "warning" if tot["quota"] else "neutral"
    return title, text, tone, not (tot["quota"] or err)


BUCKET = ("candidate", "retention")  # one row per hour for these, with the events inside


def recent(conn, cfg, ts, name=None, limit: int = 150, routine: bool = False, group: str = "",
           scan: int = 1500, now: float | None = None, tone: str = "", login: str = "",
           since: float | None = None, search: str = "") -> dict:
    """The newest events, described: {items, groups (rows in the last 24 h), tones,
    hidden_routine, glossary}. Chat spikes and disk clean-ups are one row per hour, with each
    event in `children`. Hides routine rows unless `routine`; `group` keeps one group."""
    now = now or time.time()
    nm = name or (lambda x: x)
    where, args = [], []
    if login:
        where.append("login=?")
        args.append(login)
    if since is not None:
        where.append("t>=?")
        args.append(since)
    sql = "SELECT id, t, login, kind, detail FROM events"
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*args, scan)).fetchall()
    retention_t = [r["t"] for r in rows if r["kind"] == "retention"]
    cand_ids = [d["id"] for d in (_parse(r["detail"]) for r in rows if r["kind"] == "candidate")
                if isinstance(d, dict) and isinstance(d.get("id"), str)]
    cands = {}
    for i in range(0, len(cand_ids), 500):
        part = cand_ids[i:i + 500]
        for c in conn.execute(f"SELECT id, status, status_reason, dir FROM candidates WHERE id IN ({','.join('?' * len(part))})", part):
            cands[c["id"]] = c
    all_items: list[dict] = []
    buckets: dict[tuple, dict] = {}
    for r in rows:
        if r["kind"] == "cleanup" and any(0 <= t - r["t"] <= FOLD_S for t in retention_t):
            continue
        data = _parse(r["detail"])
        base = {"id": r["id"], "t": r["t"], "time": ts(r["t"], "%H:%M"), "day": ts(r["t"], "%Y-%m-%d"),
                "login": r["login"] or "", "kind": r["kind"], "data": data}
        if r["kind"] in BUCKET:
            key = (r["kind"], ts(r["t"], "%Y-%m-%d %H"))
            b = buckets.get(key)
            if b is None:
                g = "clips" if r["kind"] == "candidate" else "cleanup"
                icon = "i-lucide-sparkles" if r["kind"] == "candidate" else "i-lucide-hard-drive"
                b = buckets[key] = {**base, "data": None, "group": g, "icon": icon, "tone": "neutral", "title": "", "text": "",
                                    "link": "", "routine": False, "who": "", "children": [], "since": ts(r["t"], "%H:00")}
                all_items.append(b)
            if r["kind"] == "candidate":
                d = data if isinstance(data, dict) else {}
                c = cands.get(d.get("id"))
                out = _outcome(c)
                flags = [FLAG_TEXT.get(f, f) for f in d.get("flags") or []]
                b["children"].append({"id": r["id"], "t": r["t"], "time": base["time"], "login": base["login"],
                                      "who": nm(r["login"] or ""), "ratio": round(float(d.get("ratio") or 0), 1),
                                      "flags": flags, "outcome": out,
                                      # made: its clip page; not made: the review page, which says why
                                      "link": "" if out == "gone" else f"/p/{d['id']}" if out == "made" and c["dir"] else f"/c/{d['id']}"})
            else:
                b["children"].append(base)
            continue
        e = describe(r["kind"], r["login"] or "", data, cfg, name)
        all_items.append({**base, **e})
    for b in buckets.values():
        ch = b["children"]
        if b["kind"] == "candidate":
            b["title"], b["text"], b["tone"] = _spikes(ch)
            logins = {}
            for c in ch:
                logins[c["login"]] = logins.get(c["login"], 0) + 1
            b["logins"] = [{"login": l, "who": nm(l), "n": n} for l, n in sorted(logins.items(), key=lambda x: -x[1])]
            if len(ch) == 1:
                b["login"], b["who"], b["link"] = ch[0]["login"], ch[0]["who"], ch[0]["link"]
        else:
            b["title"], b["text"], b["tone"], b["routine"] = _freed(ch, cfg)
            if len(ch) == 1:
                b["data"] = ch[0]["data"]
        b["first"] = ts(ch[-1]["t"], "%H:%M")
    counts = {g["key"]: 0 for g in GROUPS}
    items, hidden = [], 0
    for it in all_items:
        if it["t"] >= now - 86400 and not it["routine"]:
            counts[it["group"]] = counts.get(it["group"], 0) + 1
        if group and it["group"] != group:
            continue
        if tone and it["tone"] != tone:
            continue
        if search and search.casefold() not in " ".join(str(it.get(k) or "") for k in ("title", "text", "login", "kind", "data")).casefold():
            continue
        if it["routine"] and not routine:
            hidden += 1
            continue
        if len(items) < limit:
            items.append(it)
    # links to clips that are gone (streamer removed) or not made yet would open an empty page
    ids = {i["link"][3:] for i in items if i["link"].startswith("/p/") and i["kind"] != "candidate"}
    if ids:
        marks = ",".join("?" * len(ids))
        have = {r[0] for r in conn.execute(f"SELECT id FROM candidates WHERE id IN ({marks}) AND dir IS NOT NULL", list(ids))}
        for i in items:
            if i["kind"] != "candidate" and i["link"].startswith("/p/") and i["link"][3:] not in have:
                i["link"] = ""
    groups = [{**g, "n_24h": counts.get(g["key"], 0)} for g in GROUPS]
    return {"items": items, "groups": groups, "tones": TONES, "hidden_routine": hidden, "routine": routine, "group": group,
            "scan_limited": len(rows) >= scan, "outcomes": {k: {"label": v[0], "tone": v[1]} for k, v in OUTCOME.items()}, "glossary": glossary(cfg)}


def glossary(cfg) -> list[dict]:
    """The words the events use, with the numbers this server is set to."""
    c = cfg or {}
    cap, ret, cu = c.get("capture", {}), c.get("retention", {}), c.get("cleanup", {})
    return [
        {"term": "Chat spike", "icon": "i-lucide-sparkles",
         "text": "Chat suddenly much faster than this streamer's normal pace, usually because something happened on stream. "
                 "\"6.5x faster than normal\" compares messages per second with the usual speed. Each spike becomes a clip "
                 "(a candidate) that waits for you on Posts."},
        {"term": "Chat baseline", "icon": "i-lucide-message-square",
         "text": "The first minutes after chat reading starts, used to learn the stream's normal chat speed. Spikes are measured against it."},
        {"term": "Raid and gift bomb", "icon": "i-lucide-gift",
         "text": "Another streamer sends their viewers over, or someone gifts many subs at once. Chat jumps for that, not for the "
                 "content, so those clips are held back."},
        {"term": "Recording slot", "icon": "i-lucide-circle-dot",
         "text": f"At most {cap.get('max_recordings', '?')} streams record at once. Priority streamers and Record take a slot first; "
                 "otherwise the streamer recorded least this run gets the next free one."},
        {"term": "Retention", "icon": "i-lucide-hard-drive",
         "text": f"Every 10 minutes, raw recording pieces older than {ret.get('raw_max_age_h', '?')} h are deleted (clips are cut "
                 f"from them well before that). If raw recordings pass {ret.get('raw_quota_gb', '?')} GB, the oldest go early."},
        {"term": "Clean-up", "icon": "i-lucide-trash-2",
         "text": f"Deletes the large video files of clips nobody needs: Done right away, posted after {cu.get('posted_after_h', '?')} h, "
                 f"rejected after {cu.get('rejected_after_h', '?')} h, never approved after {cu.get('unreviewed_after_h', '?')} h. "
                 "The thumbnail, captions and text stay, so pages and history keep working."},
        {"term": "Protected", "icon": "i-lucide-shield-check",
         "text": "Clips clean-up leaves alone: approved or auto picked ones until Done, and the pilot's review set."},
        {"term": "Render files", "icon": "i-lucide-film",
         "text": "The source snippet and backup copy a clip needs only to be rendered again. They go first, the finished video stays."},
        {"term": "Webcam measurement", "icon": "i-lucide-scan-face",
         "text": "A model looks at a frame to find the webcam box for the vertical layout. When the webcam moves, recent clips are "
                 "rendered again with the new crop."},
        {"term": "Miss check sample", "icon": "i-lucide-flask-conical",
         "text": "A random stretch of a recorded stream, saved so the pilot can check what the spike finder missed."},
    ]
