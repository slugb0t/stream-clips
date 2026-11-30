"""clips-record@<login>: per-channel HLS recorder with a per-segment wall-clock manifest.

Streamlink resolves the stream (access token, variant playlist) and parses media
playlists with its Twitch parser (ad and prefetch detection). This module fetches the
segments itself so every written segment keeps its EXT-X-PROGRAM-DATE-TIME (PDT).
Chat and video are then aligned on Twitch's own clock instead of download arrival,
and every missing span is written down as a gap.
"""

from __future__ import annotations

import json
import logging
import os
import statistics
import time
from collections import deque
from pathlib import Path

from . import automation, db
from .config import Config

log = logging.getLogger("clips.record")


def _reason(cur: str | None, new: str) -> str:
    """Combine gap causes seen since the last written segment (one gap row, one reason)."""
    if not cur:
        return new
    kind = new.split(":", 1)[0]
    return cur if any(p.split(":", 1)[0] == kind for p in cur.split("+")) else f"{cur}+{new}"


class StopRecording(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Chunk:
    def __init__(self, conn, base: Path, login, stream_id, rec_id, index, ext, init_bytes: bytes | None):
        self.conn = conn
        self.path = base / f"{rec_id:06d}-{index:05d}.{ext}"
        self.manifest = self.path.with_suffix(self.path.suffix + ".jsonl")
        self.fh = open(self.path, "wb")
        self.mfh = open(self.manifest, "w")
        self.init_len = 0
        if init_bytes:
            self.fh.write(init_bytes)
            self.init_len = len(init_bytes)
        self.offset = self.init_len
        self.pdt_start = None
        self.pdt_end = None
        self.n = 0
        cur = conn.execute(
            "INSERT INTO chunks(login,stream_id,recording_id,path,manifest,init_len,created_at) VALUES(?,?,?,?,?,?,?)",
            (login, stream_id, rec_id, str(self.path), str(self.manifest), self.init_len, time.time()),
        )
        self.id = cur.lastrowid

    def write(self, num: int, pdt: float, dur: float, data: bytes, recv: float, est: bool) -> None:
        self.fh.write(data)
        self.fh.flush()
        line = {"n": num, "pdt": round(pdt, 3), "dur": round(dur, 3), "off": self.offset, "len": len(data),
                "recv": round(recv, 3)}
        if est:
            line["est"] = 1
        self.mfh.write(json.dumps(line) + "\n")
        self.mfh.flush()
        self.offset += len(data)
        if self.pdt_start is None:
            self.pdt_start = pdt
        self.pdt_end = pdt + dur
        self.n += 1
        self.conn.execute(
            "UPDATE chunks SET pdt_start=?, pdt_end=?, bytes=?, n_segments=? WHERE id=?",
            (self.pdt_start, self.pdt_end, self.offset, self.n, self.id),
        )

    def close(self) -> None:
        for fh in (self.fh, self.mfh):
            try:
                os.fsync(fh.fileno())
                fh.close()
            except (OSError, ValueError):
                pass
        if self.n == 0:
            self.conn.execute("DELETE FROM chunks WHERE id=?", (self.id,))
            for p in (self.path, self.manifest):
                try:
                    p.unlink()
                except FileNotFoundError:
                    pass
        else:
            self.conn.execute("UPDATE chunks SET closed=1 WHERE id=?", (self.id,))


class Recorder:
    def __init__(self, cfg: Config, login: str):
        self.cfg = cfg
        self.login = login.lower()
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        self.cap = cfg["capture"]

    # -- helpers -----------------------------------------------------------
    def channel(self):
        return self.conn.execute("SELECT * FROM channels WHERE login=?", (self.login,)).fetchone()

    def beat(self, state: str, **extra) -> None:
        db.update(self.conn, "channels", "login", self.login, rec_state=state, rec_heartbeat=time.time(), **extra)

    def gap(self, stream_id, t0, t1, reason) -> None:
        if t1 is None or t0 is None or t1 - t0 <= float(self.cfg["clip"]["gap_tolerance_s"]):
            return
        self.conn.execute("INSERT INTO gaps(login,stream_id,kind,t_start,t_end,reason) VALUES(?,?,?,?,?,?)",
                          (self.login, stream_id, "media", t0, t1, reason))

    def _resolve(self):
        from streamlink import Streamlink

        session = Streamlink()
        session.set_option("http-timeout", float(self.cap["segment_timeout_s"]))
        streams = session.streams(f"https://www.twitch.tv/{self.login}")
        if not streams:
            return session, None, None
        for q in self.cap["quality"]:
            if q in streams:
                return session, streams[q], q
        return session, None, None

    # -- main loop ---------------------------------------------------------
    def run(self) -> None:
        db.event(self.conn, "service_start", self.login, "recorder")
        backoff = 5.0
        while True:
            ch = self.channel()
            if ch is None or not ch["enabled"]:
                self.beat("disabled")
                time.sleep(30)
                continue
            if automation.allowed(self.conn, "recording", self.cfg) and ch["desired_capture"] and ch["live"] and ch["stream_id"]:
                try:
                    reason = self.record(ch["stream_id"])
                    backoff = 5.0
                    log.info("recording ended: %s", reason)
                except Exception as exc:
                    log.exception("recording failed")
                    db.event(self.conn, "record_error", self.login, f"{type(exc).__name__}: {exc}"[:300])
                    self.beat("error")
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 120)
                    continue
            self.beat("idle")
            time.sleep(float(self.cap["desired_poll_s"]))

    def record(self, stream_id: str) -> str:
        from streamlink.plugins.twitch import TwitchM3U8Parser
        from streamlink.stream.hls import parse_m3u8

        self.beat("resolving")
        session, stream, quality = self._resolve()
        if stream is None:
            db.event(self.conn, "failed_start", self.login, "no playable stream (offline or unavailable)")
            time.sleep(15)
            return "no_stream"
        base = Path(self.cfg["paths"]["media_root"]) / "raw" / self.login / stream_id
        base.mkdir(parents=True, exist_ok=True)
        now = time.time()
        cur = self.conn.execute(
            "INSERT INTO recordings(login,stream_id,quality,started_at) VALUES(?,?,?,?)",
            (self.login, stream_id, quality, now),
        )
        rec_id = cur.lastrowid
        prev = self.conn.execute(
            "SELECT last_pdt FROM recordings WHERE login=? AND stream_id=? AND id<? AND last_pdt IS NOT NULL "
            "ORDER BY id DESC LIMIT 1", (self.login, stream_id, rec_id)).fetchone()
        prev_last_pdt = prev["last_pdt"] if prev else None
        db.event(self.conn, "record_start", self.login, {"rec": rec_id, "quality": quality, "stream": stream_id})

        url = stream.url
        http = session.http
        chunk: Chunk | None = None
        chunk_idx = 0
        last_num: int | None = None
        last_end: float | None = None
        first_pdt: float | None = None
        ages: deque[float] = deque(maxlen=90)
        map_uri = None
        init_bytes: bytes | None = None
        container = None
        stats = {"bytes": 0, "segments": 0, "ad": 0, "failed": 0}
        seen_until: float | None = None   # end PDT of the last segment handled (live, ad or failed)
        pending: str | None = None        # why the next written segment does not follow the last one
        playlist_errors = 0
        reresolves = 0
        last_check = 0.0
        reason = "unknown"

        def close_chunk():
            nonlocal chunk
            if chunk is not None:
                chunk.close()
                chunk = None

        try:
            while True:
                now = time.time()
                if now - last_check >= float(self.cap["desired_poll_s"]):
                    last_check = now
                    ch = self.channel()
                    if not automation.allowed(self.conn, "recording", self.cfg) or not ch["desired_capture"]:
                        raise StopRecording("not_desired")
                    if ch["stream_id"] and ch["stream_id"] != stream_id:
                        raise StopRecording("stream_changed")
                    lat = statistics.median(ages) if ages else None
                    self.beat("recording", rec_quality=quality, latency_s=lat)
                try:
                    res = http.get(url, timeout=float(self.cap["segment_timeout_s"]), retries=0)
                    playlist = parse_m3u8(res.text, base_uri=res.url, parser=TwitchM3U8Parser)
                    playlist_errors = 0
                except Exception as exc:
                    playlist_errors += 1
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    log.warning("playlist error %s (%s)", exc, status)
                    if playlist_errors >= 3:
                        close_chunk()
                        reresolves += 1
                        if reresolves > 5:
                            raise StopRecording("playlist_errors")
                        session, stream, q2 = self._resolve()
                        if stream is None:
                            raise StopRecording("offline")
                        url = stream.url
                        http = session.http
                        playlist_errors = 0
                        db.event(self.conn, "playlist_reresolve", self.login, {"status": status, "n": reresolves})
                    time.sleep(2)
                    continue
                reresolves = 0
                for seg in playlist.segments:
                    if getattr(seg, "prefetch", False):
                        continue
                    pdt_tag = seg.date.timestamp() if seg.date else None
                    if last_num is not None:
                        if pdt_tag is not None and seen_until is not None:
                            # Twitch's clock decides what is new: a segment starting before the end of
                            # the last handled one is already done, whatever its sequence number.
                            if pdt_tag < seen_until - 0.5:
                                continue
                            if seg.num <= last_num:
                                db.event(self.conn, "sequence_reset", self.login, {"from": last_num, "to": seg.num})
                                last_num = seg.num - 1
                        elif seg.num <= last_num:
                            continue
                    recv = time.time()
                    est = pdt_tag is None
                    if est:
                        pdt = seen_until if seen_until is not None else recv - float(self.cfg["clip"]["default_latency_s"])
                    else:
                        pdt = pdt_tag
                    if last_num is not None and seg.num > last_num + 1:
                        pending = _reason(pending, f"missed_segments:{seg.num - last_num - 1}")
                        close_chunk()
                    last_num = seg.num
                    seen_until = pdt + seg.duration
                    if seg.ad:
                        stats["ad"] += 1
                        pending = _reason(pending, "ad")
                        close_chunk()
                        continue
                    if seg.discontinuity:
                        close_chunk()
                    if seg.map is not None and seg.map.uri != map_uri:
                        init_bytes = http.get(seg.map.uri, timeout=float(self.cap["segment_timeout_s"])).content
                        map_uri = seg.map.uri
                        close_chunk()
                    try:
                        data = http.get(seg.uri, timeout=float(self.cap["segment_timeout_s"]), retries=2).content
                    except Exception as exc:
                        stats["failed"] += 1
                        log.warning("segment %s failed: %s", seg.num, exc)
                        pending = _reason(pending, "segment_failed")
                        close_chunk()
                        continue
                    if container is None:
                        container = "fmp4" if init_bytes else "ts"
                    if first_pdt is None:
                        first_pdt = pdt
                        if prev_last_pdt is not None:
                            self.gap(stream_id, prev_last_pdt, pdt, "recorder_restart")
                    elif last_end is not None and pdt - last_end > float(self.cfg["clip"]["gap_tolerance_s"]):
                        self.gap(stream_id, last_end, pdt, pending or "pdt_jump")
                        close_chunk()
                    pending = None
                    if chunk is not None and chunk.pdt_start is not None and pdt - chunk.pdt_start >= float(self.cap["chunk_seconds"]):
                        close_chunk()
                    if chunk is None:
                        chunk_idx += 1
                        chunk = Chunk(self.conn, base, self.login, stream_id, rec_id, chunk_idx,
                                      "m4s" if init_bytes else "ts", init_bytes)
                    chunk.write(seg.num, pdt, seg.duration, data, recv, est)
                    last_end = pdt + seg.duration
                    ages.append(recv - last_end)
                    stats["bytes"] += len(data)
                    stats["segments"] += 1
                    db.update(self.conn, "channels", "login", self.login, rec_last_segment=recv)
                    db.update(self.conn, "recordings", "id", rec_id, bytes=stats["bytes"], segments=stats["segments"],
                              ad_segments=stats["ad"], failed_segments=stats["failed"], first_pdt=first_pdt,
                              last_pdt=last_end, container=container)
                if playlist.is_endlist:
                    raise StopRecording("endlist")
                time.sleep(float(self.cap["playlist_poll_s"]))
        except StopRecording as stop:
            reason = stop.reason
        except BaseException as exc:
            reason = f"error:{type(exc).__name__}"
            raise
        finally:
            close_chunk()
            db.update(self.conn, "recordings", "id", rec_id, ended_at=time.time(), end_reason=reason,
                      latency_median=statistics.median(ages) if ages else None)
            db.event(self.conn, "record_stop", self.login, {"rec": rec_id, "reason": reason, **stats})
        return reason
