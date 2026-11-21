"""clips-monitor: Helix polling, GTA VI eligibility, recording-slot admission, token refresh."""

from __future__ import annotations

import logging
import time

from . import control, db, eligibility, resources, taste
from .config import Config
from .eligibility import Observation
from .twitch import AuthError, Helix, TokenProvider

log = logging.getLogger("clips.monitor")


def _iso(ts: str | None) -> float | None:
    if not ts:
        return None
    from datetime import datetime

    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def sync_channels(conn, cfg: Config) -> None:
    configured = cfg.get("channels", [])
    seen = set()
    for i, ch in enumerate(configured):
        login = ch["login"].lower()
        seen.add(login)
        conn.execute(
            "INSERT INTO channels(login, display, cfg_order, enabled, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(login) DO UPDATE SET display=excluded.display, cfg_order=excluded.cfg_order, "
            "enabled=excluded.enabled",
            (login, ch.get("display", ch["login"]), i, 1 if ch.get("enabled", True) else 0, time.time()),
        )
    for row in conn.execute("SELECT login FROM channels").fetchall():
        if row["login"] not in seen:
            conn.execute("UPDATE channels SET enabled=0, desired_capture=0 WHERE login=?", (row["login"],))


class Monitor:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        sync_channels(self.conn, cfg)
        self.tokens = TokenProvider(cfg["twitch"]["client_id"], cfg["paths"]["token_file"], owner=True)
        self.helix = Helix(self.tokens, cfg["twitch"]["helix_timeout_s"])
        self.last_ok_poll = 0.0
        self.last_resource = 0.0
        self.last_resolve = 0.0

    # --- resolution -------------------------------------------------------
    def resolve(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_resolve < 6 * 3600:
            return
        tw = self.cfg["twitch"]
        names = [tw["category_name"], *tw.get("excluded_category_names", [])]
        games = {g["name"]: g for g in self.helix.games_by_name(names)}
        target = games.get(tw["category_name"])
        if target and target["name"] == tw["category_name"]:
            prev = db.meta_get(self.conn, "category")
            db.meta_set(self.conn, "category", {"id": target["id"], "name": target["name"],
                                                "igdb_id": target.get("igdb_id"), "resolved_at": now})
            if not prev or prev.get("id") != target["id"]:
                db.event(self.conn, "category_resolved", detail={"id": target["id"], "name": target["name"]})
        else:
            db.event(self.conn, "category_unresolved", detail={"name": tw["category_name"]})
        db.meta_set(self.conn, "excluded_categories",
                    [{"id": g["id"], "name": g["name"]} for n, g in games.items() if n != tw["category_name"]])

        logins = [r["login"] for r in self.conn.execute("SELECT login FROM channels WHERE enabled=1")]
        found = {u["login"].lower(): u for u in self.helix.users(logins)}
        for login in logins:
            u = found.get(login)
            if u:
                self.conn.execute(
                    "UPDATE channels SET broadcaster_id=?, resolved_name=?, resolved_at=?, resolve_note=? WHERE login=?",
                    (u["id"], u["display_name"], now,
                     f"type={u.get('broadcaster_type') or 'none'}; created={u.get('created_at', '')[:10]}", login),
                )
            else:
                self.conn.execute(
                    "UPDATE channels SET broadcaster_id=NULL, state='unresolved', resolve_note=? WHERE login=?",
                    ("no Twitch user with this login", login),
                )
        self.last_resolve = now

    # --- polling ----------------------------------------------------------
    def poll(self) -> None:
        now = time.time()
        cat = db.meta_get(self.conn, "category") or {}
        cat_id = cat.get("id")
        rows = self.conn.execute("SELECT * FROM channels WHERE enabled=1 AND broadcaster_id IS NOT NULL").fetchall()
        ids = [r["broadcaster_id"] for r in rows]
        try:
            live = {s["user_id"]: s for s in self.helix.streams(ids)} if ids else {}
            ok = True
            err = None
        except Exception as exc:  # network, 5xx, auth
            live, ok, err = {}, False, f"{type(exc).__name__}: {exc}"[:300]
            log.warning("streams poll failed: %s", err)
            db.event(self.conn, "poll_failed", detail=err)
        with db.tx(self.conn):
            for r in rows:
                s = live.get(r["broadcaster_id"])
                obs = Observation(
                    t=now, ok=ok, live=bool(s), stream_id=s["id"] if s else None,
                    game_id=s.get("game_id") if s else None, game_name=s.get("game_name") if s else None,
                )
                prev_kind = None
                prev_obs_kind = None
                if r["meta_fresh_at"]:
                    prev_obs_kind = eligibility.classify(
                        Observation(t=0, ok=True, live=bool(r["live"]), game_id=r["game_id"]), cat_id)
                    if r["live"] and r["game_id"] != cat_id and r["stream_id"] == obs.stream_id:
                        prev_kind = "other_category"
                    elif not r["live"]:
                        prev_kind = "offline"
                self.conn.execute(
                    "INSERT INTO observations(login,t,ok,live,stream_id,game_id,game_name,title,viewers,err) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (r["login"], now, int(ok), int(obs.live), obs.stream_id, obs.game_id, obs.game_name,
                     s.get("title") if s else None, s.get("viewer_count") if s else None, err),
                )
                interval_id = eligibility.apply_observation(self.conn, r["login"], obs, cat_id, r["meta_fresh_at"], prev_kind)
                if ok:
                    kind = eligibility.classify(obs, cat_id)
                    if kind != prev_obs_kind:
                        db.event(self.conn, "state", r["login"], {"from": prev_obs_kind, "to": kind,
                                                                  "game": obs.game_name, "stream": obs.stream_id})
                    refined = ("recording", "starting", "waiting_capacity", "eligible")
                    new_state = r["state"] if (kind == "eligible" and r["state"] in refined) else kind
                    self.conn.execute(
                        "UPDATE channels SET live=?, stream_id=?, started_at=?, game_id=?, game_name=?, title=?, "
                        "viewers=?, meta_fresh_at=?, eligible_interval_id=?, state=?, updated_at=? WHERE login=?",
                        (int(obs.live), obs.stream_id, _iso(s.get("started_at")) if s else None, obs.game_id,
                         obs.game_name, s.get("title") if s else None, s.get("viewer_count") if s else None, now,
                         interval_id, new_state, now, r["login"]),
                    )
        if ok:
            self.last_ok_poll = now

    # --- admission --------------------------------------------------------
    def admit(self) -> None:
        now = time.time()
        tw = self.cfg["twitch"]
        rows = self.conn.execute("SELECT * FROM channels WHERE enabled=1 ORDER BY cfg_order").fetchall()
        fresh = {r["login"]: (r["meta_fresh_at"] or 0) >= now - tw["metadata_max_age_s"] for r in rows}
        # The owner's choices (Streamers page): never, skip this stream, record now, favorite.
        prefs = control.load(self.conn)
        control.expire(self.conn, rows, prefs)
        rank, blocked = control.ranks(rows, prefs)
        # (a stream the owner skipped was in GTA VI; it counts again as soon as the skip ends)
        eligible = [r["login"] for r in rows if r["state"] in ("eligible", "recording", "starting", "waiting_capacity",
                                                                 "off_by_owner", "skipped_by_owner")
                    and r["live"] and fresh[r["login"]] and r["login"] not in blocked]
        # Stale but recently eligible channels keep recording up to stale_stop_s (clamping
        # still stops at the last verified observation).
        stale_keep = [r["login"] for r in rows if r["desired_capture"] and not fresh[r["login"]]
                      and (r["meta_fresh_at"] or 0) >= now - tw["stale_stop_s"] and r["login"] not in blocked]
        recording = {r["login"] for r in rows if r["desired_capture"]}
        run = db.active_run(self.conn)
        since = run["started_at"] if run else now - 86400
        coverage = eligibility.coverage_since(self.conn, since, now)
        order = {r["login"]: r["cfg_order"] for r in rows}
        slots = int(self.cfg["capture"]["max_recordings"])
        factor = ({k: v["factor"] for k, v in taste.table(self.conn, self.cfg).items()}
                  if self.cfg["taste"].get("slots", True) else {})
        desired, waiting = eligibility.admit(eligible + [l for l in stale_keep if l not in eligible],
                                             recording, slots, coverage, order, rank, factor)
        with db.tx(self.conn):
            for r in rows:
                login = r["login"]
                want = login in desired
                if want != bool(r["desired_capture"]):
                    self.conn.execute("UPDATE channels SET desired_capture=?, desired_since=? WHERE login=?",
                                      (int(want), now if want else None, login))
                    db.event(self.conn, "capture_start" if want else "capture_stop", login,
                             {"coverage_s": round(coverage.get(login, 0))})
                if not fresh[login] and r["broadcaster_id"]:
                    state = "metadata_stale"
                elif login in blocked and r["live"] and r["state"] in ("eligible", "recording", "starting", "waiting_capacity",
                                                                         "off_by_owner", "skipped_by_owner"):
                    state = blocked[login]
                elif login in waiting:
                    state = "waiting_capacity"
                    if r["state"] != "waiting_capacity":
                        db.event(self.conn, "capacity_wait", login)
                elif want:
                    rec_ok = r["rec_state"] == "recording" and (r["rec_last_segment"] or 0) > now - 30
                    state = "recording" if rec_ok else "starting"
                else:
                    state = r["state"] if r["state"] not in ("recording", "starting", "waiting_capacity") else "eligible"
                if state != r["state"]:
                    self.conn.execute("UPDATE channels SET state=? WHERE login=?", (state, login))

    # --- loop -------------------------------------------------------------
    def tick(self) -> None:
        try:
            self.tokens.get()
            db.meta_set(self.conn, "auth_state", {"ok": True, "t": time.time()})
            self.resolve()
            self.poll()
        except AuthError as exc:
            log.error("auth: %s", exc)
            db.meta_set(self.conn, "auth_state", {"ok": False, "t": time.time(), "error": str(exc)})
            db.event(self.conn, "auth_error", detail=str(exc))
        except Exception as exc:
            log.exception("tick failed")
            db.event(self.conn, "monitor_error", detail=f"{type(exc).__name__}: {exc}"[:300])
        self.admit()
        now = time.time()
        if now - self.last_resource >= 30:
            try:
                resources.sample(self.conn, self.cfg["paths"]["media_root"])
            except Exception:
                log.exception("resource sample failed")
            self.last_resource = now
        db.meta_set(self.conn, "monitor_heartbeat", now)

    def run(self) -> None:
        interval = float(self.cfg["twitch"]["poll_interval_s"])
        db.event(self.conn, "service_start", detail="monitor")
        while True:
            t0 = time.time()
            self.tick()
            time.sleep(max(1.0, interval - (time.time() - t0)))
