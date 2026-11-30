"""clips-chat: Twitch EventSub WebSocket chat collector + per-channel spike detectors.

One WebSocket session carries channel.chat.message and channel.chat.notification
subscriptions for every channel that is currently being recorded (Twitch allows at
most 3 WebSocket connections per user token). Each channel keeps its own archive file,
detector, chat-session row and gap records, so channels never share baselines.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from websockets.asyncio.client import connect

from . import server_config, automation, db
from .config import Config, behaviour_hash
from .detector import DetectEvent, Detector, boundaries
from .twitch import Helix, TokenProvider

log = logging.getLogger("clips.chat")
WS_URL = "wss://eventsub.wss.twitch.tv/ws"


def parse_ts(s: str) -> float:
    """Twitch timestamps carry up to nanoseconds; Python parses microseconds."""
    s = s.rstrip("Z")
    if "." in s:
        head, frac = s.split(".", 1)
        s = f"{head}.{frac[:6]}"
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc).timestamp()


def _archive_tail(path: Path, since: float, max_bytes: int = 64 << 20) -> list[dict]:
    """Archive records with t >= since, read backwards in 1 MB blocks (busy chats make big files)."""
    try:
        fh = open(path, "rb")
    except OSError:
        return []
    with fh:
        fh.seek(0, 2)
        size = pos = fh.tell()
        data = b""
        while pos > 0 and size - pos < max_bytes:
            pos = max(0, pos - (1 << 20))
            fh.seek(pos)
            data = fh.read(size - pos)
            lines = data.splitlines()[1 if pos > 0 else 0:]  # first line may be cut mid-record
            first_t = None
            for raw in lines:
                try:
                    first_t = float(json.loads(raw)["t"])
                    break
                except (ValueError, KeyError, TypeError):
                    continue
            if first_t is not None and first_t < since:
                break
    out = []
    for raw in data.splitlines()[1 if pos > 0 else 0:]:
        try:
            m = json.loads(raw)
            if float(m["t"]) >= since:
                out.append(m)
        except (ValueError, KeyError, TypeError):
            continue
    return out


def _last_t(path: Path) -> float | None:
    """Timestamp of the last complete line of a chat archive (reads only the tail)."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 65536))
            lines = fh.read().splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            return float(json.loads(raw)["t"])
        except (ValueError, KeyError, TypeError):
            continue
    return None


def revision() -> str:
    try:
        return (Path(__file__).resolve().parent.parent / "REVISION").read_text().strip()
    except OSError:
        return "dev"


class ChannelChat:
    def __init__(self, coll: "Collector", row):
        self.coll = coll
        self.login = row["login"]
        self.bid = row["broadcaster_id"]
        self.stream_id = row["stream_id"]
        self.sub_ids: list[str] = []
        self.det = Detector(coll.cfg["detect"])
        base = Path(coll.cfg["paths"]["media_root"]) / "chat" / self.login
        base.mkdir(parents=True, exist_ok=True)
        self.path = base / f"{self.stream_id}.jsonl"
        self.stats_path = base / f"{self.stream_id}.stats.csv"
        self.fh = open(self.path, "a")
        new_stats = not self.stats_path.exists()
        self.sfh = open(self.stats_path, "a")
        if new_stats:
            self.sfh.write("t,capped,unique,raw,ratio\n")
        self.session_id: int | None = None
        self.messages = 0
        self.counted = 0
        self.last_msg: float | None = None
        self.gap_start: float | None = None
        self.gap_reason = "chat_disconnected"
        self.recent: list[dict] = []
        self.last_written_sample = 0.0
        self._resume_after_previous_process()

    def _resume_after_previous_process(self) -> None:
        """A restart (deploy, crash, reboot) loses in-memory state: rebuild the outage from the DB.

        The previous session of this stream either ended cleanly (ended_at set) or was cut off
        when its process died; then it is closed at its last archived message. Either way the time
        until the new session opens is a chat gap, unless the channel had stopped on purpose.
        """
        conn = self.coll.conn
        # Older sessions orphaned by earlier restarts end where their successor started.
        orphans = conn.execute(
            "SELECT id FROM chat_sessions WHERE login=? AND ended_at IS NULL AND id < "
            "(SELECT MAX(id) FROM chat_sessions WHERE login=?)", (self.login, self.login)).fetchall()
        for o in orphans:
            conn.execute(
                "UPDATE chat_sessions SET end_reason='process_exit', ended_at=(SELECT MIN(started_at) FROM chat_sessions "
                "WHERE login=? AND id > ?) WHERE id=?", (self.login, o["id"], o["id"]))
        prev = conn.execute(
            "SELECT id, started_at, ended_at, end_reason FROM chat_sessions WHERE login=? AND stream_id=? "
            "ORDER BY id DESC LIMIT 1", (self.login, self.stream_id)).fetchone()
        if prev is None:
            return
        end = prev["ended_at"]
        if end is None:
            end = _last_t(self.path) or prev["started_at"]
            self.coll.conn.execute("UPDATE chat_sessions SET ended_at=?, end_reason='process_exit' WHERE id=?",
                                   (end, prev["id"]))
        elif prev["end_reason"] in ("not_desired", "stream_changed"):
            return
        self.gap_start, self.gap_reason = end, "chat_restart"

    def open_session(self, t: float) -> None:
        cur = self.coll.conn.execute(
            "INSERT INTO chat_sessions(login,stream_id,started_at,path) VALUES(?,?,?,?)",
            (self.login, self.stream_id, t, str(self.path)),
        )
        self.session_id = cur.lastrowid
        gap = t - self.gap_start if self.gap_start is not None else None
        short = gap is not None and gap <= float(self.coll.cfg["detect"]["resume_max_gap_s"])
        if short and self.det.session_start is not None:
            pass  # reconnect inside this process: keep baseline and warm-up, the dip barely moves a median
        elif short and self.gap_reason == "chat_restart":
            self._prime(self.gap_start, t)
        else:
            self.det.reset(t)
        if self.gap_start is not None:
            self.coll.conn.execute(
                "INSERT INTO gaps(login,stream_id,kind,t_start,t_end,reason) VALUES(?,?,?,?,?,?)",
                (self.login, self.stream_id, "chat", self.gap_start, t, self.gap_reason),
            )
            self.gap_start = None
            self.gap_reason = "chat_disconnected"

    def _prime(self, until: float, t: float) -> None:
        """After a short restart, rebuild the detector from the archive instead of warming up again.

        Events found while replaying are dropped: the previous process already handled those.
        """
        d = self.coll.cfg["detect"]
        recs = [m for m in _archive_tail(self.path, until - float(d["baseline_s"]) - float(d["window_s"]) - 5)
                if m["t"] <= until]
        msgs = [m for m in recs if "notice" not in m and not m.get("x")]
        if not msgs:
            self.det.reset(t)
            return
        self.det.reset(msgs[0]["t"])
        for m in recs:
            if "notice" in m:
                if m["notice"] == "raid":
                    self.det.notice(m["t"], "raid")
                continue
            if m.get("x"):
                continue
            self.det.add(m["t"], m.get("u") or m.get("n"))
            self.recent.append({"t": m["t"], "n": m.get("n"), "m": (m.get("m") or "")[:200]})
        replayed = self.det.evaluate(until)
        self.last_written_sample = until  # the previous process already wrote these stats rows
        # Replayed events normally duplicate candidates the previous process made. One that finished
        # in its last seconds may never have been emitted: keep it unless a candidate overlaps it.
        gap = float(d["merge_gap_s"])
        dup, kept = [], []
        for ev in replayed:
            hit = self.coll.conn.execute(
                "SELECT 1 FROM candidates WHERE login=? AND stream_id=? AND chat_onset <= ? AND chat_end >= ? LIMIT 1",
                (self.login, self.stream_id, ev.end + gap, ev.onset - gap)).fetchone()
            (dup if hit else kept).append(ev)
        for ev in kept:
            try:
                self.coll.make_candidate(self, ev)
            except Exception:
                log.exception("candidate creation failed for %s", self.login)
        db.event(self.coll.conn, "chat_primed", self.login,
                 {"msgs": len(msgs), "span_s": round(until - msgs[0]["t"], 1),
                  "duplicates": [round(e.onset, 1) for e in dup], "recovered": [round(e.onset, 1) for e in kept]})

    def close_session(self, t: float, reason: str) -> None:
        if self.session_id is not None:
            self.coll.conn.execute(
                "UPDATE chat_sessions SET ended_at=?, end_reason=?, messages=?, counted=? WHERE id=?",
                (t, reason, self.messages, self.counted, self.session_id),
            )
            self.session_id = None

    def on_message(self, t: float, ev: dict) -> None:
        cfg = self.coll.cfg["chat"]
        login = (ev.get("chatter_user_login") or "").lower()
        text = (ev.get("message") or {}).get("text") or ""
        src = ev.get("source_broadcaster_user_id")
        excl = None
        if login in self.coll.ignore:
            excl = "bot"
        elif cfg["ignore_commands"] and text.startswith("!"):
            excl = "command"
        elif ev.get("chatter_user_id") == self.bid:
            excl = "broadcaster"
        elif src and src != self.bid:
            excl = "shared_chat"
        rec = {"t": round(t, 3), "r": round(time.time(), 3), "u": ev.get("chatter_user_id"), "n": login,
               "m": text, "id": ev.get("message_id"), "k": ev.get("message_type")}
        if src:
            rec["src"] = src
        if excl:
            rec["x"] = excl
        self.fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.messages += 1
        self.last_msg = t
        if not excl:
            self.counted += 1
            self.det.add(t, ev.get("chatter_user_id") or login)
            self.recent.append({"t": rec["t"], "n": login, "m": text[:200]})
            if len(self.recent) > 3000:
                self.recent = self.recent[-2000:]

    def on_notice(self, t: float, ev: dict) -> None:
        kind = ev.get("notice_type")
        self.fh.write(json.dumps({"t": round(t, 3), "notice": kind, "n": ev.get("chatter_user_login")}) + "\n")
        dcfg = self.coll.cfg["detect"]
        if kind == "raid":
            self.det.notice(t, "raid")
        elif kind == "community_sub_gift":
            total = (ev.get("community_sub_gift") or {}).get("total") or 0
            if total >= dcfg["giftbomb_min"]:
                self.det.notice(t, "giftbomb")

    def tick(self, now: float) -> None:
        delay = self.coll.cfg["detect"]["eval_delay_s"]
        for event in self.det.evaluate(now - delay):
            try:
                self.coll.make_candidate(self, event)
            except Exception:
                log.exception("candidate creation failed for %s", self.login)
        s = self.det.last_sample()
        if s and s.t > self.last_written_sample:
            self.sfh.write(f"{s.t:.0f},{s.capped},{s.unique},{s.raw},{s.ratio:.3f}\n")
            self.last_written_sample = s.t

    def flush(self) -> None:
        self.fh.flush()
        self.sfh.flush()

    def close(self) -> None:
        self.flush()
        self.fh.close()
        self.sfh.close()


class Collector:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        self.tokens = TokenProvider(cfg["twitch"]["client_id"], cfg["paths"]["token_file"], owner=False)
        self.helix = Helix(self.tokens, cfg["twitch"]["helix_timeout_s"])
        self.ignore = {u.lower() for u in cfg["chat"]["ignore_users"]}
        self.active: dict[str, ChannelChat] = {}
        self.session_id: str | None = None
        self.last_rx = time.time()
        self.cfg_hash = behaviour_hash(cfg)
        self.rev = revision()

    # -- subscriptions -----------------------------------------------------
    def _subscribe(self, cc: ChannelChat) -> bool:
        reader = self.tokens.get(min_valid_s=60).get("user_id")
        ids = []
        for typ in ("channel.chat.message", "channel.chat.notification"):
            r = self.helix.post("eventsub/subscriptions", {
                "type": typ, "version": "1",
                "condition": {"broadcaster_user_id": cc.bid, "user_id": reader},
                "transport": {"method": "websocket", "session_id": self.session_id},
            })
            if r.status_code not in (200, 202):
                log.warning("subscribe %s %s failed: %s %s", typ, cc.login, r.status_code, r.text[:200])
                db.event(self.conn, "chat_subscribe_failed", cc.login, {"type": typ, "status": r.status_code,
                                                                        "body": r.text[:200]})
                if typ == "channel.chat.message":
                    return False
                continue
            ids.append(r.json()["data"][0]["id"])
        cc.sub_ids = ids
        return True

    def _unsubscribe(self, cc: ChannelChat) -> None:
        for sid in cc.sub_ids:
            try:
                self.helix.delete("eventsub/subscriptions", {"id": sid})
            except Exception:
                pass
        cc.sub_ids = []

    WANTED_SQL = "SELECT * FROM channels WHERE enabled=1 AND desired_capture=1 AND live=1 AND broadcaster_id IS NOT NULL"

    def _wanted(self) -> int:
        return len(self.conn.execute(self.WANTED_SQL).fetchall())

    async def sync(self) -> None:
        """Match subscriptions to channels that are being recorded."""
        rows = {r["login"]: r for r in self.conn.execute(self.WANTED_SQL)}
        if not automation.allowed(self.conn, "recording", self.cfg):
            rows = {}
        now = time.time()
        for login in list(self.active):
            cc = self.active[login]
            row = rows.get(login)
            if row is None or row["stream_id"] != cc.stream_id:
                await asyncio.to_thread(self._unsubscribe, cc)
                cc.close_session(now, "not_desired" if row is None else "stream_changed")
                cc.close()
                del self.active[login]
                db.event(self.conn, "chat_stop", login)
        if self.session_id is None:
            return
        for login, row in rows.items():
            cc = self.active.get(login)
            if cc is None:
                cc = ChannelChat(self, row)
                self.active[login] = cc
            if not cc.sub_ids:
                ok = await asyncio.to_thread(self._subscribe, cc)
                if ok:
                    cc.open_session(time.time())
                    db.event(self.conn, "chat_start", login, {"stream": cc.stream_id})

    # -- candidates --------------------------------------------------------
    def make_candidate(self, cc: ChannelChat, ev: DetectEvent) -> None:
        self.cfg = server_config.effective(self.conn, self.cfg)
        self.cfg_hash = behaviour_hash(self.cfg)
        if not automation.allowed(self.conn, "recording", self.cfg):
            return
        c = self.cfg["clip"]
        row = self.conn.execute("SELECT latency_s FROM channels WHERE login=?", (cc.login,)).fetchone()
        lat = row["latency_s"] if row and row["latency_s"] is not None else c["default_latency_s"]
        offset = float(lat) + float(c["latency_extra_s"])
        m_onset, m_peak, m_end = ev.onset - offset, ev.peak - offset, ev.end - offset
        start, end = boundaries(m_onset, m_peak, m_end, c["pre_roll_s"], c["post_roll_s"], c["min_len_s"], c["max_len_s"])
        cid = f"{cc.login}-{cc.stream_id}-{int(ev.onset * 1000)}"
        run = db.active_run(self.conn)
        excerpt = [m for m in cc.recent if ev.onset - 15 <= m["t"] <= ev.end + 5][-int(self.cfg["chat"]["excerpt_max"]):]
        day = datetime.fromtimestamp(ev.onset).strftime("%Y-%m-%d")
        cdir = Path(self.cfg["paths"]["media_root"]) / "candidates" / day / cid
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / "chat.json").write_text(json.dumps({"event": ev.__dict__, "excerpt": excerpt}, ensure_ascii=False))
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO candidates(id,login,stream_id,run_id,created_at,config_hash,revision,preset,"
            "chat_onset,chat_peak,chat_end,peak_ratio,peak_capped,peak_unique,baseline_capped,baseline_unique,n_msgs,"
            "latency_offset,media_onset,media_peak,src_start,src_end,flags,status,dir) "
            "VALUES(?,?,?,?,?,?,?,'short',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'detected',?)",
            (cid, cc.login, cc.stream_id, run["run_id"] if run else "acceptance", time.time(), self.cfg_hash, self.rev,
             ev.onset, ev.peak, ev.end, ev.peak_ratio, ev.peak_capped, ev.peak_unique, ev.baseline_capped,
             ev.baseline_unique, ev.n_msgs, offset, m_onset, m_peak, start, end, json.dumps(ev.flags), str(cdir)),
        )
        if cur.rowcount:
            db.event(self.conn, "candidate", cc.login, {"id": cid, "ratio": ev.peak_ratio, "flags": ev.flags})
            log.info("candidate %s ratio=%.1f unique=%d flags=%s", cid, ev.peak_ratio, ev.peak_unique, ev.flags)

    # -- websocket ---------------------------------------------------------
    def _mark_disconnected(self) -> None:
        now = time.time()
        for cc in self.active.values():
            if cc.sub_ids:
                cc.sub_ids = []
                cc.gap_start = cc.last_msg or now
                cc.close_session(now, "ws_disconnected")
        self.session_id = None

    async def _handle(self, msg: dict) -> str | None:
        meta = msg.get("metadata", {})
        mtype = meta.get("message_type")
        self.last_rx = time.time()
        if mtype == "notification":
            sub = msg["payload"]["subscription"]
            ev = msg["payload"]["event"]
            t = parse_ts(meta["message_timestamp"])
            bid = ev.get("broadcaster_user_id")
            cc = next((c for c in self.active.values() if c.bid == bid), None)
            if cc is None:
                return None
            if sub["type"] == "channel.chat.message":
                cc.on_message(t, ev)
            elif sub["type"] == "channel.chat.notification":
                cc.on_notice(t, ev)
        elif mtype == "session_reconnect":
            return msg["payload"]["session"]["reconnect_url"]
        elif mtype == "revocation":
            sub = msg["payload"]["subscription"]
            db.event(self.conn, "chat_revoked", detail={"type": sub.get("type"), "status": sub.get("status"),
                                                        "bid": sub.get("condition", {}).get("broadcaster_user_id")})
            for cc in self.active.values():
                if sub.get("id") in cc.sub_ids:
                    cc.sub_ids = []
                    cc.gap_start, cc.gap_reason = cc.last_msg or time.time(), "chat_revoked"
                    cc.close_session(time.time(), "revoked")
        return None

    async def _housekeeping(self, ws) -> None:
        keepalive = float(self.cfg["chat"]["keepalive_timeout_s"])
        last_sync = 0.0
        last_flush = 0.0
        idle_since: float | None = None
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            for cc in list(self.active.values()):
                cc.tick(now)
            if self.active:
                idle_since = None
            elif idle_since is None:
                idle_since = now
            elif now - idle_since > float(self.cfg["chat"]["idle_close_s"]):
                # Nothing to watch: close instead of holding an empty session (Twitch drops unused
                # sessions anyway, code 4003). run() reconnects when a channel is wanted again.
                log.info("no channels to watch for %.0fs, closing websocket", now - idle_since)
                await ws.close()
                return
            if now - last_flush >= float(self.cfg["chat"]["flush_interval_s"]):
                for cc in self.active.values():
                    cc.flush()
                    db.update(self.conn, "channels", "login", cc.login, chat_state="subscribed" if cc.sub_ids else "pending",
                              chat_heartbeat=now, chat_last_msg=cc.last_msg)
                db.meta_set(self.conn, "chat_heartbeat", now)
                last_flush = now
            if now - last_sync >= 3.0:
                await self.sync()
                last_sync = now
            if now - self.last_rx > keepalive + 10:
                log.warning("no keepalive for %.0fs, reconnecting", now - self.last_rx)
                await ws.close()
                return

    async def _session(self, url: str) -> str | None:
        async with connect(url, max_size=2**22, ping_interval=None, close_timeout=5) as ws:
            welcome = json.loads(await asyncio.wait_for(ws.recv(), 15))
            if welcome.get("metadata", {}).get("message_type") != "session_welcome":
                raise RuntimeError(f"unexpected first message: {welcome}")
            self.session_id = welcome["payload"]["session"]["id"]
            self.last_rx = time.time()
            log.info("eventsub session %s", self.session_id)
            await self.sync()
            hk = asyncio.create_task(self._housekeeping(ws))
            try:
                async for raw in ws:
                    reconnect = await self._handle(json.loads(raw))
                    if reconnect:
                        return reconnect
            finally:
                hk.cancel()
        return None

    async def run(self) -> None:
        db.event(self.conn, "service_start", detail="chat")
        url = f"{WS_URL}?keepalive_timeout_seconds={int(self.cfg['chat']['keepalive_timeout_s'])}"
        backoff = 2.0
        while True:
            if not self._wanted():
                # Connect only when a channel is recorded: a session without a subscription in its
                # first 10 s is closed by Twitch. Keep the heartbeat and stop finished channels meanwhile.
                await self.sync()
                db.meta_set(self.conn, "chat_heartbeat", time.time())
                await asyncio.sleep(2.0)
                continue
            try:
                nxt = await self._session(url)
                if nxt:
                    # Twitch-initiated reconnect: subscriptions carry over to the new session.
                    db.event(self.conn, "chat_ws_reconnect", detail="session_reconnect")
                    url = nxt
                    continue
                backoff = 2.0
            except Exception as exc:
                log.warning("websocket session ended: %s", exc)
                db.event(self.conn, "chat_ws_error", detail=f"{type(exc).__name__}: {exc}"[:300])
            self._mark_disconnected()
            url = f"{WS_URL}?keepalive_timeout_seconds={int(self.cfg['chat']['keepalive_timeout_s'])}"
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)
