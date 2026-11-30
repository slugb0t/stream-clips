"""clips-worker: candidate lifecycle with fair shared processing.

States: detected -> media_ready -> (extracted) -> queued | deferred -> processing -> ready
        excluded (category/eligibility), failed (missing media, errors).
Light work (snippet extraction) always runs before heavy work (ASR + render) so source
material is preserved before raw retention removes it. Heavy jobs run one at a time,
round-robin across channels.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import shutil
import time
from datetime import datetime
from pathlib import Path

from . import server_config, automation, caption_text, cuts, db, editor, eligibility, layout, media, render, speaker, taste, topclips, watch
from .asr import ASR
from .captions import write_files
from .config import Config, behaviour_hash

log = logging.getLogger("clips.worker")


def _flags(row) -> list[str]:
    try:
        return json.loads(row["flags"] or "[]")
    except json.JSONDecodeError:
        return []


class Worker:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        cuts.validate(cfg["clip"])
        self.conn = db.connect(cfg["paths"]["state_db"])
        db.init(self.conn)
        self.asr = ASR(cfg["asr"])
        self.last_served: dict[str, float] = {}
        self.work_root = Path(cfg["paths"]["work_root"])
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.last_eval_check = 0.0
        self.margin = float(cfg["twitch"]["boundary_margin_s"])

    # -- lifecycle -----------------------------------------------------------
    def recover(self) -> None:
        n = self.conn.execute(
            "UPDATE candidates SET status='queued', attempts=attempts+1, error='worker restarted during processing' "
            "WHERE status='processing'").rowcount
        if n:
            db.event(self.conn, "worker_recovered", detail={"requeued": n})
        editor.recover(self.conn)

    def run(self) -> None:
        db.event(self.conn, "service_start", detail="worker")
        self.recover()
        while True:
            self.cfg = server_config.effective(self.conn, self.cfg)
            busy = False
            if not automation.allowed(self.conn, "processing", self.cfg):
                db.meta_set(self.conn, "worker_heartbeat", time.time())
                self.asr.maybe_unload()
                time.sleep(2)
                continue
            try:
                self.promote()
                busy = self.extract_one() or busy
                if not busy and automation.allowed(self.conn, "processing", self.cfg):  # owner edits before new clips
                    busy = editor.step(self.conn, self.cfg) or self.process_one()
                if automation.allowed(self.conn, "processing", self.cfg) and time.time() - self.last_eval_check > 300:
                    self.last_eval_check = time.time()
                    self.sample_eval()
            except Exception:
                log.exception("worker step failed")
                time.sleep(5)
            db.meta_set(self.conn, "worker_heartbeat", time.time())
            if not busy:
                self.asr.maybe_unload()
                time.sleep(2)

    # -- stage 1: eligibility + media availability ---------------------------
    def promote(self) -> None:
        now = time.time()
        c = self.cfg["clip"]
        for cand in self.conn.execute("SELECT * FROM candidates WHERE status='detected' ORDER BY created_at").fetchall():
            age = now - cand["created_at"]
            interval = eligibility.find_interval(self.conn, cand["login"], cand["stream_id"], cand["media_onset"], self.margin)
            if interval is None:
                open_iv = self.conn.execute(
                    "SELECT * FROM eligible_intervals WHERE login=? AND stream_id=? AND closed=0",
                    (cand["login"], cand["stream_id"])).fetchone()
                if open_iv and age < 180 and cand["media_onset"] >= open_iv["first_obs"]:
                    continue  # metadata has not caught up with this moment yet
                self._set(cand["id"], status="excluded", status_reason="onset_outside_verified_category_interval")
                continue
            span = eligibility.verified_span(interval, self.margin)
            need_end = min(cand["src_end"] + c["snippet_pad_after_s"], span[1])
            rec_open = self.conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE login=? AND stream_id=? AND ended_at IS NULL",
                (cand["login"], cand["stream_id"])).fetchone()[0]
            m_end = media.media_end(self.conn, cand["login"], cand["stream_id"]) or 0
            meta_ok = interval["closed"] or interval["last_obs"] >= cand["src_end"]
            media_ok = m_end >= need_end or not rec_open
            if not (meta_ok and media_ok):
                if age > c["media_wait_max_s"]:
                    pass  # stop waiting; use what exists
                else:
                    continue
            clamped = eligibility.clamp(cand["src_start"], cand["src_end"], span)
            if clamped is None:
                self._set(cand["id"], status="excluded", status_reason="empty_after_eligibility_clamp")
                continue
            flags = _flags(cand)
            if clamped[0] > cand["src_start"] + 0.01:
                flags.append("clamped_start_eligibility")
            if clamped[1] < cand["src_end"] - 0.01:
                flags.append("clamped_end_eligibility")
            self._set(cand["id"], status="media_ready", clamp_start=clamped[0], clamp_end=clamped[1],
                      eligible_interval_id=interval["id"], flags=json.dumps(sorted(set(flags))),
                      game_id=interval["game_id"])  # the clip's category: caption wording and hashtags

    # -- stage 2: snippet extraction (light lane) ----------------------------
    def extract_one(self) -> bool:
        cand = self.conn.execute("SELECT * FROM candidates WHERE status='media_ready' ORDER BY created_at LIMIT 1").fetchone()
        if cand is None:
            return False
        c = self.cfg["clip"]
        t0 = time.time()
        interval = self.conn.execute("SELECT * FROM eligible_intervals WHERE id=?", (cand["eligible_interval_id"],)).fetchone()
        span = eligibility.verified_span(interval, self.margin)
        snip_start = max(span[0], cand["clamp_start"] - c["snippet_pad_before_s"])
        snip_end = min(span[1], cand["clamp_end"] + c["snippet_pad_after_s"])
        segs = media.load_segments(self.conn, cand["login"], cand["stream_id"], snip_start, snip_end)
        tol = float(c["gap_tolerance_s"])
        run = media.covering_run(segs, cand["media_onset"], tol)
        if run is None:
            self._set(cand["id"], status="failed", status_reason="missing_media_at_onset",
                      error=f"{len(segs)} segments in range, none cover the reaction onset")
            return True
        cs = max(cand["clamp_start"], run[0].pdt)
        ce = min(cand["clamp_end"], run[-1].end)
        flags = _flags(cand)
        if cs > cand["clamp_start"] + 0.5 or ce < cand["clamp_end"] - 0.5:
            flags.append("clamped_media_gap")
        if cand["media_onset"] - cs < float(c["pre_roll_s"]) * 0.5:
            flags.append("short_setup")  # less than half the planned lead-in before the reaction
        if ce - cs < c["min_len_s"] * 0.5:
            self._set(cand["id"], status="failed", status_reason="insufficient_contiguous_media",
                      error=f"only {ce - cs:.1f}s contiguous media around onset")
            return True
        cdir = Path(cand["dir"])
        cdir.mkdir(parents=True, exist_ok=True)
        try:
            pdt0, pdt_end, method = media.extract_snippet(run, snip_start, snip_end, cdir / "snippet.mp4",
                                                          self.work_root / cand["id"])
        except Exception as exc:
            self._fail_or_retry(cand, f"extract: {exc}", stage="media_ready")
            return True
        if method != "bytes":
            flags.append("timeline_rebased")
        status, reason, pclass = self._admit(cand, flags)
        self._set(cand["id"], status=status, status_reason=reason, priority_class=pclass, clamp_start=cs, clamp_end=ce,
                  snippet_t0=pdt0, snippet_end=pdt_end, extract_s=round(time.time() - t0, 2),
                  queued_at=time.time() if status == "queued" else None, flags=json.dumps(sorted(set(flags))))
        return True

    def _admit(self, cand, flags) -> tuple[str, str | None, str]:
        b = self.cfg["budget"]
        hour_ago = time.time() - 3600
        for f in ("raid", "giftbomb"):
            if f in flags:
                return "deferred", f"flag_{f}", "deferred"
        ch = self.conn.execute("SELECT COUNT(*) FROM candidates WHERE login=? AND queued_at>? AND preset='short' "
                               "AND source IS NULL", (cand["login"], hour_ago)).fetchone()[0]
        # The owner's taste scales each streamer's budget (taste.py): rejected often -> fewer clips.
        if ch >= taste.channel_budget(int(b["per_channel_per_hour"]), taste.factor_for(self.conn, self.cfg, cand["login"])):
            return "deferred", "budget_channel_hour", "deferred"
        gl = self.conn.execute("SELECT COUNT(*) FROM candidates WHERE queued_at>? AND preset='short' AND source IS NULL",
                               (hour_ago,)).fetchone()[0]
        if gl >= int(b["global_per_hour"]):
            return "deferred", "budget_global_hour", "deferred"
        return "queued", None, "normal"

    # -- stage 3: heavy processing --------------------------------------------
    def _pick(self):
        rows = self.conn.execute("SELECT * FROM candidates WHERE status='queued' ORDER BY queued_at, created_at").fetchall()
        if rows:
            first = {}
            for r in rows:
                first.setdefault(r["login"], r)
            return min(first.values(), key=lambda r: (self.last_served.get(r["login"], 0.0), r["queued_at"] or 0))
        cutoff = time.time() - float(self.cfg["budget"]["deferred_max_age_h"]) * 3600
        rows = self.conn.execute(
            "SELECT * FROM candidates WHERE status='deferred' AND created_at>? AND status_reason LIKE 'budget_%' "
            "ORDER BY peak_ratio DESC", (cutoff,)).fetchall()
        tab = taste.table(self.conn, self.cfg)
        floor = float(self.cfg["taste"]["backfill_min_factor"])
        rows = [r for r in rows if tab.get(r["login"], {}).get("factor", 1.0) >= floor]
        if rows:
            first = {}
            for r in rows:
                first.setdefault(r["login"], r)
            r = min(first.values(), key=lambda r: self.last_served.get(r["login"], 0.0))
            self._set(r["id"], priority_class="deferred_idle")
            return self.conn.execute("SELECT * FROM candidates WHERE id=?", (r["id"],)).fetchone()
        return None

    def process_one(self) -> bool:
        cand = self._pick()
        if cand is None:
            return False
        self.last_served[cand["login"]] = time.time()
        self._set(cand["id"], status="processing", started_proc_at=time.time())
        try:
            self.pipeline(cand)
        except Exception as exc:
            log.exception("processing %s failed", cand["id"])
            self._fail_or_retry(cand, f"process: {exc}", stage="queued")
        return True

    def _snippet_for(self, cand) -> Path:
        if cand["parent_id"]:
            parent = self.conn.execute("SELECT dir FROM candidates WHERE id=?", (cand["parent_id"],)).fetchone()
            return Path(parent["dir"]) / "snippet.mp4"
        return Path(cand["dir"]) / "snippet.mp4"

    def _streamer_words(self, cand, snippet: Path, words: list[dict], r_s: float, r_e: float, rcfg: dict, cdir: Path,
                        prefix: str) -> tuple[list[dict], dict]:
        """Words for the captions: the streamer's speech only (speaker.py). A failure keeps
        every word, so captions never block a clip."""
        scfg = dict(self.cfg["speaker"])
        if scfg["mode"] == "off":
            return words, {"mode": "off"}
        # Per-channel lip threshold: how much this streamer's mouth moves while game characters
        # talk (runs confirmed by the game's subtitles), learned from earlier clips.
        key = f"speaker_lip_game:{cand['login']}"
        history = db.meta_get(self.conn, key, []) or []
        scfg["lip_motion_min"] = speaker.lip_threshold(history, scfg)
        t0 = time.time()
        try:
            gate = speaker.filter_words(snippet, [w for w in words if w["end"] > r_s and w["start"] < r_e], rcfg, scfg)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: speaker filter failed, captioning every word: %s", cand["id"], exc)
            return words, {"mode": scfg["mode"], "error": str(exc)[:300]}
        (cdir / f"{prefix}speaker.json").write_text(json.dumps(gate["runs"], ensure_ascii=False))
        learned = [r["lip_motion"] for r in gate["runs"] if r["reason"] == "game_subtitle"
                   and r["lip_motion"] is not None and (r["face"] or 0) >= float(scfg["face_min"])]
        if learned:
            db.meta_set(self.conn, key, (history + learned)[-int(scfg["lip_history"]):])
        dropped = [r for r in gate["runs"] if not r["keep"]]
        return gate["kept"], {"mode": scfg["mode"], "lip_source": gate["lip_source"], "runs": len(gate["runs"]),
                              "lip_threshold": round(scfg["lip_motion_min"], 4), "lip_history": len(history),
                              "dropped_runs": len(dropped),
                              "dropped_by": {k: sum(1 for r in dropped if r["reason"] == k)
                                             for k in ("game_subtitle", "lips_still")},
                              "speaker_s": round(time.time() - t0, 2)}

    def pipeline(self, cand) -> None:
        c = self.cfg["clip"]
        cdir = Path(cand["dir"])
        cdir.mkdir(parents=True, exist_ok=True)
        editor.forget(self.conn, cand)  # rendered again from scratch: an earlier edit goes with it
        snippet = self._snippet_for(cand)
        work = self.work_root / cand["id"]
        work.mkdir(parents=True, exist_ok=True)
        t0 = cand["snippet_t0"]
        snip_len = cand["snippet_end"] - t0
        shift = float(c["refine_max_shift_s"])
        s_rel, e_rel = cand["clamp_start"] - t0, cand["clamp_end"] - t0
        if topclips.is_top(cand):  # a downloaded Twitch clip: all of it (Twitch's category is one of theirs)
            interval, span = None, (t0, cand["snippet_end"])
        else:
            interval = self.conn.execute("SELECT * FROM eligible_intervals WHERE id=?",
                                         (cand["eligible_interval_id"],)).fetchone()
            span = eligibility.verified_span(interval, self.margin)
        lo = max(0.0, span[0] - t0)
        hi = min(snip_len, span[1] - t0)

        # ASR over the clip plus room to refine boundaries.
        a_ss = max(lo, s_rel - shift)
        a_end = min(hi, e_rel + shift)
        wav = work / "audio.wav"
        render.extract_audio(snippet, a_ss, a_end - a_ss, wav)
        tr = self.asr.transcribe(str(wav))
        for seg in tr["segments"]:
            seg["start"] += a_ss
            seg["end"] += a_ss
            for w in seg["words"]:
                w["start"] += a_ss
                w["end"] += a_ss
        (cdir / "transcript.json").write_text(json.dumps(tr, ensure_ascii=False))

        # Speech-aware boundaries: do not start or stop mid-sentence, never move the
        # reaction outside the clip, never leave the verified category span.
        r_s, r_e = s_rel, e_rel
        for seg in tr["segments"]:
            if seg["start"] < r_s < seg["end"] and r_s - seg["start"] <= shift:
                r_s = max(lo, seg["start"] - 0.15)
            if seg["start"] < r_e < seg["end"] and seg["end"] - r_e <= shift:
                r_e = min(hi, seg["end"] + 0.3)
        # Consecutive sentences can chain the nudges: keep the total move within refine_max_shift_s.
        r_s, r_e = max(r_s, s_rel - shift), min(r_e, e_rel + shift)
        r_s = min(r_s, cand["media_onset"] - t0 - 3)
        r_s = max(r_s, lo)
        cut = cuts.select(r_s, r_e, cand["media_onset"] - t0, cand["media_peak"] - t0,
                          tr["segments"], c, preset=cand["preset"], source=cand["source"])
        r_s, r_e = cut.start, cut.end
        dur = r_e - r_s
        words = [w for seg in tr["segments"] for w in seg["words"]]
        # The webcam as last measured, checked against this clip's own frames (layout.py).
        rcfg, layout_info = layout.render_settings(
            self.conn, self.cfg, cand,
            lambda box: layout.face_share_clip(snippet, r_s, r_e, box, self.cfg["speaker"]["face_model"],
                                               int(self.cfg["layout"]["check_frames"])))
        prefix = "" if cand["preset"] == "short" else f"{cand['preset']}_"
        cap_words, speaker_info = self._streamer_words(cand, snippet, words, r_s, r_e, rcfg, cdir, prefix)
        cap_words = caption_text.clean_words(cap_words, rcfg)  # lingo fixes, masked profanity
        srt = cdir / f"{prefix}captions.srt"
        ass = work / "captions.ass"
        style = write_files(cap_words, r_s, r_e, rcfg, rcfg.get("caption_style", "classic"), cand["login"], ass, srt)
        shutil.copy(ass, cdir / f"{prefix}captions.ass")
        # The exact caption words in clip time, for the clip editor (editor.py)
        editor.save_words(cdir, prefix, cap_words, r_s, r_e, style)
        info = media.probe(snippet)
        fps = 30.0
        for st in info.get("streams", []):
            if st.get("codec_type") == "video" and st.get("r_frame_rate", "0/1") != "0/0":
                n, d = st["r_frame_rate"].split("/")
                fps = float(n) / float(d or 1)
        out_cap = cdir / f"{prefix}portrait.mp4"
        out_clean = cdir / f"{prefix}portrait_clean.mp4"
        rinfo = render.render(snippet, r_s, dur, rcfg, ass, out_cap, out_clean, fps)
        thumb_at = min(max(0.5, cand["media_peak"] - t0 - r_s), max(0.5, dur - 0.5))
        render.thumbnail(out_cap, thumb_at, cdir / f"{prefix}thumb.jpg")

        clip_text = " ".join(w["word"].strip() for w in words if r_s <= w["start"] < r_e)
        chat = {}
        try:
            chat = json.loads((Path(cand["dir"] if not cand["parent_id"] else snippet.parent) / "chat.json").read_text())
        except (OSError, json.JSONDecodeError):
            pass
        refined_start, refined_end = t0 + r_s, t0 + r_e
        meta = {
            "candidate_id": cand["id"], "preset": cand["preset"], "channel": cand["login"], "stream_id": cand["stream_id"],
            "run_id": cand["run_id"], "config_hash": cand["config_hash"], "revision": cand["revision"],
            "times_utc_epoch": {
                "chat_onset": cand["chat_onset"], "chat_peak": cand["chat_peak"], "chat_end": cand["chat_end"],
                "latency_offset_s": cand["latency_offset"], "media_onset": cand["media_onset"], "media_peak": cand["media_peak"],
                "original_start": cand["src_start"], "original_end": cand["src_end"],
                "clamped_start": cand["clamp_start"], "clamped_end": cand["clamp_end"],
                "refined_start": refined_start, "refined_end": refined_end,
                "snippet_t0": t0, "snippet_end": cand["snippet_end"],
            },
            "eligibility": ({"interval_id": interval["id"], "game_id": interval["game_id"], "first_obs": interval["first_obs"],
                             "last_obs": interval["last_obs"], "closed": interval["closed"],
                             "close_reason": interval["close_reason"], "verified_span": span} if interval else
                            {"source": topclips.SOURCE, "twitch_clip": topclips.info(cand), "verified_span": span}),
            "detection": {"peak_ratio": cand["peak_ratio"], "peak_capped": cand["peak_capped"], "peak_unique": cand["peak_unique"],
                          "baseline_capped": cand["baseline_capped"], "baseline_unique": cand["baseline_unique"],
                          "flags": _flags(cand)},
            "asr": {k: tr.get(k) for k in ("model", "device", "compute_type", "asr_s", "load_s", "language", "gap_fill_words")},
            "render": {**rinfo, "layout": rcfg.get("layout", rcfg["default_layout"]), "duration_s": round(dur, 2),
                       "subtitle_version": 3, "caption_style": style,
                       "facecam": rcfg.get("facecam") if rcfg.get("layout") == "gameplay_facecam" else None,
                       "facecam_height": rcfg.get("facecam_height"), "layout_from": layout_info},
            "speaker": speaker_info,
            "cut": {**cut.evidence(), "render_config_hash": behaviour_hash(self.cfg)},
            "files": {"portrait": out_cap.name, "clean": out_clean.name, "srt": srt.name, "snippet": str(snippet)},
            "rendered_at": time.time(),
        }
        (cdir / f"{prefix}meta.json").write_text(json.dumps(meta, indent=1))
        evidence = {"candidate_id": cand["id"], "channel": cand["login"], "transcript": clip_text,
                    "caption_text": " ".join(w["word"].strip() for w in cap_words if r_s <= w["start"] < r_e),
                    "features": meta["detection"], "duration_s": round(dur, 2),
                    "pre_roll_s": round(cand["media_onset"] - refined_start, 2),
                    "post_peak_s": round(refined_end - cand["media_peak"], 2),
                    "cut": meta["cut"],
                    "chat_excerpt": chat.get("excerpt", [])[-40:]}
        (cdir / f"{prefix}evidence.json").write_text(json.dumps(evidence, ensure_ascii=False))
        day = datetime.fromtimestamp(cand["media_onset"]).strftime("%Y-%m-%d")
        disp = self.conn.execute("SELECT COALESCE(resolved_name, display, login) FROM channels WHERE login=?",
                                 (cand["login"],)).fetchone()[0]
        game = watch.game_for(self.conn, self.cfg, cand["game_id"])
        tags = " ".join(dict.fromkeys(game["tags"]))
        (cdir / f"{prefix}post.txt").write_text(
            f"{disp} | {game['short']}\n\nClip from twitch.tv/{cand['login']} ({day}).\n"
            f"{tags} #{cand['login']}\n\n"
            f"[Check clipping permission before posting. Candidate {cand['id']}]\n", encoding="utf-8")
        shutil.rmtree(work, ignore_errors=True)
        self._set(cand["id"], status="ready", status_reason=None, refined_start=refined_start, refined_end=refined_end,
                  asr_s=tr["asr_s"] + tr["load_s"], render_s=rinfo["render_s"], ready_at=time.time(), error=None)
        log.info("ready %s (%.1fs, asr %.1fs, render %.1fs)", cand["id"], dur, tr["asr_s"], rinfo["render_s"])

    # -- story preset ----------------------------------------------------------
    def enqueue_story(self, parent_id: str) -> str:
        p = self.conn.execute("SELECT * FROM candidates WHERE id=?", (parent_id,)).fetchone()
        if p is None or p["snippet_t0"] is None:
            raise ValueError("parent has no extracted snippet")
        c = self.cfg["clip"]
        from .detector import boundaries

        s, e = boundaries(p["media_onset"], p["media_peak"], p["chat_end"] - p["latency_offset"], c["story_pre_roll_s"],
                          c["post_roll_s"], c["min_len_s"], c["story_max_len_s"])
        s, e = max(s, p["snippet_t0"]), min(e, p["snippet_end"])
        cid = f"{parent_id}-story"
        cols = [k for k in p.keys() if k not in ("id", "preset", "parent_id", "dir", "status", "status_reason",
                                                   "clamp_start", "clamp_end", "queued_at", "ready_at", "attempts",
                                                   "error", "daily_sample", "refined_start", "refined_end")]
        vals = [p[k] for k in cols]
        self.conn.execute(
            f"INSERT OR IGNORE INTO candidates(id,preset,parent_id,dir,status,clamp_start,clamp_end,queued_at,{','.join(cols)}) "
            f"VALUES(?,?,?,?,?,?,?,?,{','.join('?' * len(cols))})",
            (cid, "story", parent_id, p["dir"], "queued", s, e, time.time(), *vals))
        return cid

    # -- non-spike evaluation windows -------------------------------------------
    def sample_eval(self, now: float | None = None) -> None:
        """Every 4-hour block: one random eligible, recorded 60 s window away from candidates."""
        now = now or time.time()
        rc = self.cfg["review"]
        block = 4 * 3600
        b1 = (int(now) // block) * block
        b0 = b1 - block
        done = db.meta_get(self.conn, "eval_blocks_done", []) or []
        if b0 in done:
            return
        rng = random.Random(f"{rc['eval_seed']}-{b0}")
        win = float(rc["eval_window_s"])
        excl = float(rc["eval_exclusion_s"])
        tol = float(self.cfg["clip"]["gap_tolerance_s"])
        spans = []
        for iv in self.conn.execute("SELECT * FROM eligible_intervals WHERE last_obs>? AND first_obs<?", (b0, b1)):
            s, e = eligibility.verified_span(iv, self.margin)
            s, e = max(s, b0), min(e, b1)
            if e - s < win:
                continue
            segs = media.load_segments(self.conn, iv["login"], iv["stream_id"], s, e)
            for run in media.runs(segs, tol):
                rs, re_ = max(s, run[0].pdt), min(e, run[-1].end)
                if re_ - rs >= win:
                    spans.append((iv["login"], iv["stream_id"], rs, re_, run))
        chosen = None
        total = sum(sp[3] - sp[2] - win for sp in spans)
        for _ in range(30):
            if total <= 0:
                break
            x = rng.uniform(0, total)
            for login, sid, rs, re_, run in spans:
                room = re_ - rs - win
                if x <= room:
                    t = rs + x
                    near = self.conn.execute(
                        "SELECT COUNT(*) FROM candidates WHERE login=? AND stream_id=? AND src_end>? AND src_start<?",
                        (login, sid, t - excl, t + win + excl)).fetchone()[0]
                    if not near:
                        chosen = (login, sid, t, run)
                    break
                x -= room
            if chosen:
                break
        if chosen:
            login, sid, t, run = chosen
            eid = f"eval-{login}-{sid}-{int(t)}"
            day = datetime.fromtimestamp(t).strftime("%Y-%m-%d")
            edir = Path(self.cfg["paths"]["media_root"]) / "eval" / day / eid
            edir.mkdir(parents=True, exist_ok=True)
            try:
                p0, p1, _method = media.extract_snippet(run, t, t + win, edir / "window.mp4", self.work_root / eid)
                run_row = db.active_run(self.conn)
                self.conn.execute(
                    "INSERT OR IGNORE INTO eval_windows(id,login,stream_id,run_id,t_start,t_end,created_at,sample_rule,dir,status) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (eid, login, sid, run_row["run_id"] if run_row else "acceptance", p0, p1, time.time(),
                     f"4h-block uniform over eligible recorded time, seed {rc['eval_seed']}-{b0}, "
                     f"excluding +-{excl:.0f}s around candidates", str(edir), "ready"))
                db.event(self.conn, "eval_window", login, {"id": eid})
            except Exception as exc:
                # Leave the block open: the next check (5 min) samples it again instead of losing it.
                log.warning("eval extraction failed: %s", exc)
                db.event(self.conn, "eval_window_failed", login, f"{type(exc).__name__}: {exc}"[:300])
                return
        done = [b for b in done if b > now - 14 * 86400] + [b0]
        db.meta_set(self.conn, "eval_blocks_done", done)

    # -- helpers -------------------------------------------------------------
    def _set(self, cid: str, **fields) -> None:
        db.update(self.conn, "candidates", "id", cid, **fields)

    def _fail_or_retry(self, cand, err: str, stage: str) -> None:
        attempts = (cand["attempts"] or 0) + 1
        if attempts >= 3:
            self._set(cand["id"], status="failed", status_reason="error", error=err[:1000], attempts=attempts)
        else:
            self._set(cand["id"], status=stage, error=err[:1000], attempts=attempts)
        db.event(self.conn, "candidate_error", cand["login"], {"id": cand["id"], "err": err[:300], "attempt": attempts})


def candidate_digest(cand_id: str) -> str:
    return hashlib.sha256(cand_id.encode()).hexdigest()[:8]
