"""The watch list: which streamers are recorded, and in which Twitch categories.

The list lives in the database: channels.enabled=1 means watched, and every service already reads
that (monitor, chat, recorders, status). [[channels]] in the config only seeds it once (seed());
after that the review site's Streamers page adds and removes streamers.

  add       checks the account on Twitch (it must exist), saves its Twitch id right away and the
            categories it is recorded in (at least one; the default category, twitch.category_name, if none)
  remove    stops watching at once (chat, recorder and slots follow within one poll); the monitor
            then deletes their content (finish_removals) once nothing of theirs records or renders.
            Database rows stay with status 'removed' for pilot history, as with `clips remove-streamer`.
  categories  each streamer's own list; a clip remembers its category (candidates.game_id), which
            picks the caption wording and hashtags (game_for)

Recorder units (clips-record@<login>) need root: changes write the stamp file next to the state
database, and clips-recorders.path (root) starts or stops the units (deploy/recorders.sh).
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from . import db

LOGIN_RE = re.compile(r"[a-z0-9_]{1,25}")
MAX_STREAMERS = 50
MAX_CATEGORIES = 10
REMOVE_WAIT_S = 600  # a recording still open after this long is a leftover; purge anyway
STAMP = "watchlist.stamp"
OPEN_POSTS = ("draft", "drafting", "regen", "approved", "auto_picked")

# Short names used in captions and prompts, and fixed hashtags, for categories Twitch names long.
KNOWN = {"Grand Theft Auto VI": ("GTA VI", "#GTA6"), "Grand Theft Auto V": ("GTA V", "#GTA5")}
# Twitch categories that are not games: "streaming in Just Chatting" instead of "playing ...".
NON_GAMES = {
    "Just Chatting", "IRL", "Music", "Art", "Talk Shows & Podcasts", "Special Events", "Sports",
    "Travel & Outdoors", "Pools, Hot Tubs, and Beaches", "ASMR", "Food & Drink", "Science & Technology",
    "Makers & Crafting", "Software and Game Development", "Politics", "Fitness & Health",
    "Beauty & Body Art", "Animals, Aquariums, and Zoos", "Always On", "Co-working & Studying",
    "Writing & Reading", "Crypto", "Event Spaces",
}


# -- pure helpers (tested) --------------------------------------------------------------------
def normalize_login(raw) -> str | None:
    """A Twitch login from what was typed or pasted: example_streamer, @Example_Streamer,
    twitch.tv/example_streamer, https://www.twitch.tv/example_streamer/videos. None if it can't be one."""
    s = str(raw or "").strip().lower()
    s = re.sub(r"^(https?://)?((www|m)\.)?twitch\.tv/", "", s)
    s = s.lstrip("@").split("/")[0].split("?")[0].strip()
    return s if LOGIN_RE.fullmatch(s) else None


def default_tag(name: str) -> str:
    known = KNOWN.get(name)
    if known:
        return known[1]
    letters = re.sub(r"[^0-9A-Za-z]", "", name)
    return f"#{letters}" if letters else ""


def clean_tag(tag: str) -> str:
    letters = re.sub(r"[^0-9A-Za-z_]", "", str(tag or "").lstrip("#"))[:40]
    return f"#{letters}" if letters else ""


def activity(name: str, short: str) -> str:
    """How the caption prompt describes the stream: "playing Minecraft", "streaming in Just Chatting"."""
    return f"streaming in {short}" if name in NON_GAMES else f"playing {short}"


def stamp_path(cfg) -> Path:
    return Path(cfg["paths"]["state_db"]).parent / STAMP


def stamp(cfg) -> None:
    """Tell clips-recorders.path that the watch list changed (it starts or stops recorder units)."""
    try:
        stamp_path(cfg).write_text(f"{time.time():.3f}\n")
    except OSError:
        pass  # the 5-minute timer catches up


# -- categories -------------------------------------------------------------------------------
def default_category(conn) -> dict | None:
    """The config's twitch.category_name as resolved by the monitor: {"id", "name"}."""
    cat = db.meta_get(conn, "category") or {}
    return {"id": cat["id"], "name": cat["name"]} if cat.get("id") else None


def ensure_category(conn, cfg, cid: str, name: str) -> None:
    if conn.execute("SELECT 1 FROM categories WHERE id=?", (cid,)).fetchone():
        return
    short, tag = KNOWN.get(name, (name, default_tag(name)))
    d = default_category(conn)
    if d and d["id"] == cid and cfg["posts"].get("fixed_tags"):
        tag = cfg["posts"]["fixed_tags"][0]
    conn.execute("INSERT OR IGNORE INTO categories(id,name,short,tag,added_at) VALUES(?,?,?,?,?)",
                 (cid, name, short, tag, time.time()))


def categories_by_login(conn) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT cc.login, c.id, c.name, c.short, c.tag FROM channel_categories cc "
                          "JOIN categories c ON c.id=cc.category_id ORDER BY cc.added_at, c.name"):
        out.setdefault(r["login"], []).append({"id": r["id"], "name": r["name"], "short": r["short"] or r["name"],
                                               "tag": r["tag"] or ""})
    return out


def ids_by_login(conn) -> dict[str, set[str]]:
    """login -> the category ids they are recorded in. A streamer without any (should not happen)
    gets the default category, so nothing stops recording by accident."""
    d = default_category(conn)
    out = {login: {c["id"] for c in cats} for login, cats in categories_by_login(conn).items()}
    for r in conn.execute("SELECT login FROM channels WHERE enabled=1"):
        if not out.get(r["login"]) and d:
            out[r["login"]] = {d["id"]}
    return out


def all_categories(conn) -> list[dict]:
    """Every category in use, with the streamers using it (Streamers page)."""
    users: dict[str, list[str]] = {}
    for r in conn.execute("SELECT cc.category_id, cc.login FROM channel_categories cc JOIN channels ch "
                          "ON ch.login=cc.login WHERE ch.enabled=1 ORDER BY ch.cfg_order"):
        users.setdefault(r["category_id"], []).append(r["login"])
    d = default_category(conn) or {}
    return [{"id": r["id"], "name": r["name"], "short": r["short"] or r["name"], "tag": r["tag"] or "",
             "default": r["id"] == d.get("id"), "streamers": users.get(r["id"], [])}
            for r in conn.execute("SELECT * FROM categories ORDER BY name") if r["id"] in users or r["id"] == d.get("id")]


def game_for(conn, cfg, game_id: str | None) -> dict:
    """What captions and hashtags use for a clip of this category. None (clips from before
    categories were stored) is the default category; for it everything is as before."""
    d = default_category(conn) or {}
    gid = game_id or d.get("id")
    row = conn.execute("SELECT * FROM categories WHERE id=?", (gid,)).fetchone() if gid else None
    is_default = gid is None or gid == d.get("id")
    name = (row["name"] if row else None) or (d.get("name") if is_default else None) or cfg["twitch"]["category_name"]
    short = (row["short"] if row else None) or KNOWN.get(name, (name,))[0]
    pc = cfg["posts"]
    if row and row["tag"]:
        tags = [row["tag"]]
    elif is_default and pc.get("fixed_tags"):
        tags = list(pc["fixed_tags"])
    else:
        tags = [t for t in [default_tag(name)] if t]
    pool = pc["hashtag_pool"] if is_default else pc.get("other_hashtag_pool", pc["hashtag_pool"])
    return {"id": gid, "name": name, "short": short, "tags": tags, "pool": list(pool),
            "activity": activity(name, short), "game": name not in NON_GAMES, "default": is_default}


def edit_category(conn, cid: str, short: str | None, tag: str | None, by: str) -> tuple[bool, str]:
    row = conn.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
    if row is None:
        return False, "unknown category"
    fields = {}
    if short is not None:
        short = " ".join(str(short).split())[:40]
        if not short:
            return False, "the short name can't be empty"
        fields["short"] = short
    if tag is not None:
        t = clean_tag(tag)
        if not t:
            return False, "the hashtag needs letters or digits"
        fields["tag"] = t
    if not fields:
        return False, "nothing to change"
    db.update(conn, "categories", "id", cid, **fields)
    db.event(conn, "category_edited", detail={"id": cid, **fields, "by": by})
    return True, f"{row['name']}: saved"


def verify_categories(conn, helix, picked, known: dict | None = None) -> tuple[list[dict] | None, str]:
    """[{"id", "name"}] checked against Twitch; names come from Twitch, not from the page. known:
    id -> name already checked (the categories table counts too), so only new ids ask Twitch."""
    ids = []
    for c in picked if isinstance(picked, list) else []:
        cid = str((c.get("id") if isinstance(c, dict) else c) or "").strip()
        if cid.isdigit() and cid not in ids:
            ids.append(cid)
    if not ids:
        return None, "pick at least one category"
    if len(ids) > MAX_CATEGORIES:
        return None, f"at most {MAX_CATEGORIES} categories"
    known = {k: v for k, v in (known or {}).items() if k in ids} | {r["id"]: r["name"] for r in conn.execute(
        f"SELECT id, name FROM categories WHERE id IN ({','.join('?' * len(ids))})", ids)}
    missing = [i for i in ids if i not in known]
    if missing:
        known.update({g["id"]: g["name"] for g in helix.games_by_id(missing)})
    bad = [i for i in ids if i not in known]
    if bad:
        return None, "unknown Twitch category"
    return [{"id": i, "name": known[i]} for i in ids], ""


def _set_categories(conn, cfg, login: str, cats: list[dict]) -> None:
    now = time.time()
    conn.execute("DELETE FROM channel_categories WHERE login=?", (login,))
    for i, c in enumerate(cats):
        ensure_category(conn, cfg, c["id"], c["name"])
        conn.execute("INSERT OR IGNORE INTO channel_categories(login,category_id,added_at) VALUES(?,?,?)",
                     (login, c["id"], now + i * 1e-3))


def set_categories(conn, cfg, helix, login: str, picked, by: str) -> tuple[bool, str]:
    login = normalize_login(login) or ""
    if not conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        return False, "unknown streamer"
    cats, err = verify_categories(conn, helix, picked)
    if cats is None:
        return False, err
    return True, _save_current(conn, cfg, login, cats, by)


def _current(conn, login: str) -> list[dict]:
    """A streamer's categories as [{"id", "name"}] (the default one when none are saved)."""
    mine = categories_by_login(conn).get(login)
    if mine:
        return [{"id": c["id"], "name": c["name"]} for c in mine]
    d = default_category(conn)
    return [d] if d else []


def _save_current(conn, cfg, login: str, cats: list[dict], by: str) -> str:
    with db.tx(conn):
        _set_categories(conn, cfg, login, cats)
        db.event(conn, "streamer_categories", login, {"categories": [c["name"] for c in cats], "by": by})
    return f"{login}: recorded in {', '.join(c['name'] for c in cats)}"


def join_category(conn, cfg, login: str, cid, name: str | None, by: str) -> tuple[bool, str]:
    """Add one category to a streamer's list (the Categories section of the Streamers page, Record
    on the Status page). name is needed only for a category not stored yet; it comes from Twitch
    (the stream the monitor saw), not from the page."""
    login = normalize_login(login) or ""
    cid = str(cid or "").strip()
    if not conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        return False, "unknown streamer"
    row = conn.execute("SELECT name FROM categories WHERE id=?", (cid,)).fetchone()
    name = row["name"] if row else (name or "").strip()
    if not cid.isdigit() or not name:
        return False, "unknown category"
    cats = _current(conn, login)
    if any(c["id"] == cid for c in cats):
        return True, f"{login} is already recorded in {name}"
    if len(cats) >= MAX_CATEGORIES:
        return False, f"{login} already has {MAX_CATEGORIES} categories"
    return True, _save_current(conn, cfg, login, cats + [{"id": cid, "name": name}], by)


def leave_category(conn, cfg, login: str, cid, by: str) -> tuple[bool, str]:
    """Take one category off a streamer's list. Their last one stays: with none they would fall
    back to the default category without anyone choosing it."""
    login = normalize_login(login) or ""
    cid = str(cid or "").strip()
    if not conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        return False, "unknown streamer"
    cats = _current(conn, login)
    keep = [c for c in cats if c["id"] != cid]
    if len(keep) == len(cats):
        return True, f"{login} is not recorded in that category"
    if not keep:
        return False, f"{login} needs at least one category: add another one first"
    return True, _save_current(conn, cfg, login, keep, by)


# -- seed ---------------------------------------------------------------------------------------
def seed(conn, cfg) -> bool:
    """Import [[channels]] once, the first time this code starts (it is what the monitor did on
    every start before). Returns True if it ran."""
    if db.meta_get(conn, "watchlist_seeded"):
        return False
    now = time.time()
    seen = set()
    with db.tx(conn):
        for i, ch in enumerate(cfg.get("channels", [])):
            login = ch["login"].lower()
            seen.add(login)
            conn.execute(
                "INSERT INTO channels(login, display, cfg_order, enabled, updated_at, added_at, added_by) "
                "VALUES(?,?,?,?,?,?,?) ON CONFLICT(login) DO UPDATE SET display=excluded.display, "
                "cfg_order=excluded.cfg_order, enabled=excluded.enabled, added_at=COALESCE(added_at, excluded.added_at), "
                "added_by=COALESCE(added_by, excluded.added_by)",
                (login, ch.get("display", ch["login"]), i, 1 if ch.get("enabled", True) else 0, now, now, "config"))
        for row in conn.execute("SELECT login FROM channels").fetchall():
            if row["login"] not in seen:
                conn.execute("UPDATE channels SET enabled=0, desired_capture=0 WHERE login=?", (row["login"],))
        db.meta_set(conn, "watchlist_seeded", {"t": now, "from": "config", "n": len(seen)})
        db.event(conn, "watchlist_seeded", detail={"n": len(seen)})
    return True


def seed_categories(conn, cfg) -> int:
    """Give every watched streamer without categories the default one (twitch.category_name). Runs once the
    monitor has resolved it; returns how many streamers got it."""
    d = default_category(conn)
    if not d:
        return 0
    rows = conn.execute("SELECT login FROM channels WHERE enabled=1 AND login NOT IN "
                        "(SELECT login FROM channel_categories)").fetchall()
    if not rows and conn.execute("SELECT 1 FROM categories WHERE id=?", (d["id"],)).fetchone():
        return 0
    with db.tx(conn):
        ensure_category(conn, cfg, d["id"], d["name"])
        for r in rows:
            _set_categories(conn, cfg, r["login"], [d])
    return len(rows)


# -- adding -------------------------------------------------------------------------------------
def lookup(conn, helix, raw) -> dict:
    """Check a Twitch account for the add form: does it exist, is it live, what did it stream last."""
    login = normalize_login(raw)
    if not login:
        return {"ok": False, "error": "That is not a Twitch login (letters, digits and _ only)"}
    users = helix.users([login])
    if not users:
        return {"ok": False, "login": login, "error": f"No Twitch account named {login}"}
    u = users[0]
    uid = u["id"]
    chan = (helix.channels([uid]) or [{}])[0]
    live = (helix.streams([uid]) or [None])[0]
    row = conn.execute("SELECT enabled, removed_at, purged_at FROM channels WHERE login=?", (u["login"].lower(),)).fetchone()
    return {
        "ok": True, "login": u["login"].lower(), "name": u.get("display_name") or u["login"], "id": uid,
        "type": u.get("broadcaster_type") or "", "created": (u.get("created_at") or "")[:10],
        "description": (u.get("description") or "")[:200],
        "live": ({"game_id": live.get("game_id"), "game": live.get("game_name"), "viewers": live.get("viewer_count", 0),
                  "title": (live.get("title") or "")[:140]} if live else None),
        "last_category": ({"id": chan["game_id"], "name": chan.get("game_name") or ""} if chan.get("game_id") else None),
        "watched": bool(row and row["enabled"]),
        "removing": bool(row and not row["enabled"] and row["removed_at"] and not row["purged_at"]),
        "removed_before": bool(row and not row["enabled"]),
    }


def add(conn, cfg, helix, raw, picked, by: str) -> tuple[bool, str]:
    info = lookup(conn, helix, raw)
    if not info["ok"]:
        return False, info["error"]
    login = info["login"]
    if info["watched"]:
        return False, f"{login} is already on the watch list"
    if info["removing"]:
        return False, f"{login} is still being removed; try again in a minute"
    if conn.execute("SELECT COUNT(*) FROM channels WHERE enabled=1").fetchone()[0] >= MAX_STREAMERS:
        return False, f"the watch list is full ({MAX_STREAMERS} streamers)"
    d = default_category(conn)
    cats, err = verify_categories(conn, helix, picked if picked else ([d] if d else []))
    if cats is None:
        return False, err
    now = time.time()
    with db.tx(conn):
        order = conn.execute("SELECT COALESCE(MAX(cfg_order), -1) + 1 FROM channels WHERE enabled=1").fetchone()[0]
        note = f"type={info['type'] or 'none'}; created={info['created']}"
        conn.execute(
            "INSERT INTO channels(login, display, cfg_order, enabled, broadcaster_id, resolved_name, resolved_at, "
            "resolve_note, state, live, desired_capture, added_at, added_by, updated_at) "
            "VALUES(?,?,?,1,?,?,?,?,'offline',0,0,?,?,?) ON CONFLICT(login) DO UPDATE SET display=excluded.display, "
            "cfg_order=excluded.cfg_order, enabled=1, broadcaster_id=excluded.broadcaster_id, "
            "resolved_name=excluded.resolved_name, resolved_at=excluded.resolved_at, resolve_note=excluded.resolve_note, "
            "state='offline', live=0, stream_id=NULL, desired_capture=0, desired_since=NULL, meta_fresh_at=NULL, "
            "eligible_interval_id=NULL, added_at=excluded.added_at, added_by=excluded.added_by, removed_at=NULL, "
            "purged_at=NULL, updated_at=excluded.updated_at",
            (login, info["name"], order, info["id"], info["name"], now, note, now, by, now))
        conn.execute("DELETE FROM channel_prefs WHERE login=?", (login,))
        _set_categories(conn, cfg, login, cats)
        db.event(conn, "streamer_added", login, {"by": by, "categories": [c["name"] for c in cats],
                                                 "again": info["removed_before"]})
    stamp(cfg)
    return True, f"{info['name']} added: recorded when live in {', '.join(c['name'] for c in cats)}"


# -- removing -----------------------------------------------------------------------------------
def remove(conn, cfg, login: str, by: str) -> tuple[bool, str]:
    login = normalize_login(login) or ""
    if not conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        return False, "unknown streamer"
    now = time.time()
    with db.tx(conn):
        conn.execute("UPDATE channels SET enabled=0, desired_capture=0, removed_at=?, purged_at=NULL, updated_at=? "
                     "WHERE login=?", (now, now, login))
        # Their verified intervals end here (a later re-add starts new ones).
        conn.execute("UPDATE eligible_intervals SET closed=1, next_obs=?, close_reason='removed' WHERE login=? AND closed=0",
                     (now, login))
        # Their clips (but one still rendering) and open posts leave every list now; the files go
        # with the purge (cleanup.remove_streamer picks up 'removed' rows without purged_at).
        conn.execute("UPDATE candidates SET status='removed', status_reason='streamer removed' WHERE login=? AND "
                     "status NOT IN ('removed', 'processing')", (login,))
        conn.execute(f"UPDATE posts SET status='removed', status_by='owner', status_at=? WHERE login=? AND "
                     f"status IN ({','.join('?' * len(OPEN_POSTS))})", (now, login, *OPEN_POSTS))
        db.event(conn, "streamer_removing", login, {"by": by})
    stamp(cfg)
    return True, f"{login}: no longer watched; their clips and files are deleted within a minute"


def pending_removals(conn) -> list:
    return conn.execute("SELECT * FROM channels WHERE enabled=0 AND removed_at IS NOT NULL AND purged_at IS NULL "
                        "ORDER BY removed_at").fetchall()


def finish_removals(conn, cfg, now: float | None = None) -> list[dict]:
    """Delete the content of removed streamers once nothing of theirs records or renders (the
    monitor runs this every poll). Returns the purge stats of the ones finished."""
    from .cleanup import remove_streamer

    now = now or time.time()
    done = []
    for r in pending_removals(conn):
        login = r["login"]
        open_rec = conn.execute("SELECT COUNT(*) FROM recordings WHERE login=? AND ended_at IS NULL", (login,)).fetchone()[0]
        if open_rec and now - r["removed_at"] < REMOVE_WAIT_S:
            continue  # the recorder stops within a few seconds
        if conn.execute("SELECT 1 FROM candidates WHERE login=? AND status='processing'", (login,)).fetchone():
            continue  # the worker finishes that clip first
        st = remove_streamer(conn, cfg, login)  # deletes files: not inside a transaction
        if st["in_progress"]:
            continue
        with db.tx(conn):
            conn.execute("DELETE FROM channel_prefs WHERE login=?", (login,))
            conn.execute("DELETE FROM channel_categories WHERE login=?", (login,))
            conn.execute("DELETE FROM layouts WHERE login=?", (login,))
            conn.execute("UPDATE channels SET purged_at=? WHERE login=?", (now, login))
        done.append(st)
    return done


def removal_preview(conn, cfg, login: str) -> dict | None:
    """What removing a streamer deletes (the confirm dialog)."""
    from .cleanup import remove_streamer

    login = normalize_login(login) or ""
    if not conn.execute("SELECT 1 FROM channels WHERE login=? AND enabled=1", (login,)).fetchone():
        return None
    st = remove_streamer(conn, cfg, login, dry_run=True, check_watched=False)
    st["posted"] = conn.execute("SELECT COUNT(*) FROM posts WHERE login=? AND status='posted'", (login,)).fetchone()[0]
    return st
