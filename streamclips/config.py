"""Configuration loading.

All tunables live in one TOML file (default /etc/clips/clips.toml, override with
CLIPS_CONFIG). Defaults below are merged under the file. The behaviour hash covers
the sections that change what gets detected or rendered, so reports can tell which
configuration produced a candidate.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import tomllib
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "automation": {
        "enabled": True,  # existing installations keep running; pause from Settings
        "recording": True,
        "processing": True,
        "drafting": True,
        "publishing": True,  # a gate only; platform publishing remains off until configured
        "discovery": True,
    },
    "paths": {
        "state_db": "/var/lib/clips/state.db",
        "media_root": "/srv/clips-media",
        "work_root": "/var/cache/clips/work",
        "reports_root": "/var/lib/clips/reports",
        "token_file": "/var/lib/clips/secrets/twitch_token.json",
        "web_password_file": "/etc/clips/secrets/web_password",
        "state_backup_dir": "/var/lib/clips/backup",
        "log_dir": "/var/log/clips",
    },
    "twitch": {
        "client_id": "",
        "scopes": ["user:read:chat"],
        # The default category for every streamer, exactly as Twitch names it; more per streamer on
        # the Streamers page.
        "category_name": "Just Chatting",
        # Names resolved for exclusion reporting only; never eligible.
        "excluded_category_names": [],
        "poll_interval_s": 20,
        # A channel's metadata older than this is "stale": no new eligibility.
        "metadata_max_age_s": 75,
        # Recorders stop if metadata stays stale this long.
        "stale_stop_s": 300,
        # Trimmed from eligible-interval edges that come from a category change.
        "boundary_margin_s": 10,
        "helix_timeout_s": 10,
    },
    "capture": {
        "max_recordings": 2,
        "quality": ["1080p60", "1080p", "936p60", "720p60", "best"],
        "chunk_seconds": 60,
        "playlist_poll_s": 1.0,
        "segment_timeout_s": 10,
        "desired_poll_s": 2.0,
        "admission_policy": "least_covered",
    },
    "chat": {
        "keepalive_timeout_s": 30,
        "idle_close_s": 60,
        "ignore_users": [
            "nightbot", "streamelements", "moobot", "fossabot", "streamlabs",
            "soundalerts", "sery_bot", "wizebot", "botrixoficial", "kofistreambot",
            "pokemoncommunitygame", "own3d", "blerp", "frostytoolsdotcom", "tangiabot",
        ],
        "ignore_commands": True,
        "flush_interval_s": 2.0,
        "excerpt_max": 80,
    },
    "detect": {
        "window_s": 10,
        "hop_s": 1,
        "baseline_s": 300,
        "warmup_s": 120,
        "resume_max_gap_s": 60,
        "trigger_ratio": 3.0,
        "end_ratio": 1.5,
        "settle_s": 5,
        "min_unique_abs": 6,
        "min_unique_ratio": 2.0,
        "min_baseline_msgs": 2.0,
        "sender_cap": 3,
        "merge_gap_s": 20,
        "max_event_s": 90,
        "onset_lookback_s": 30,
        "eval_delay_s": 3,
        "raid_suppress_s": 90,
        "giftbomb_suppress_s": 45,
        "giftbomb_min": 5,
    },
    "clip": {
        "pre_roll_s": 25,
        "post_roll_s": 15,
        "min_len_s": 20,
        "max_len_s": 60,
        # Added to the measured playlist delivery latency to map chat time to media time.
        "latency_extra_s": 3.0,
        "default_latency_s": 6.0,
        "story_pre_roll_s": 55,
        "story_max_len_s": 90,
        # Snippet covers the story pre-roll so a 60-90 s version can be rendered later.
        "snippet_pad_before_s": 40,
        "snippet_pad_after_s": 15,
        "refine_max_shift_s": 5,
        "media_wait_max_s": 900,
        "gap_tolerance_s": 0.6,
        # First post-pilot quality experiment: propose only until explicitly enabled.
        "cut_mode": "off",  # off | shadow (record proposal) | on (render proposal)
        "tight_pre_roll_s": 10,
        "tight_post_peak_s": 8,
        "tight_min_len_s": 20,
        "tight_max_len_s": 40,
    },
    "asr": {
        "model": "large-v3-turbo",
        "device": "cuda",
        "compute_type": "int8_float16",
        "language": "en",
        "beam_size": 5,
        "unload_after_idle_s": 7200,
        # Second pass without the voice filter, filling only the gaps the first left (asr.py):
        # screaming and shouting over loud gameplay, which the filter drops.
        "gap_fill": True,
        "gap_fill_pad_s": 0.25,  # gaps start and end this far from what the first pass heard
        "gap_fill_min_gap_s": 1.0,  # shorter gaps are not transcribed again
        "gap_fill_max_no_speech": 0.5,
        "gap_fill_min_logprob": -0.8,
        "gap_fill_min_db": -35.0,  # loudness (dBFS) of the gap and of each line: screams are loud, invented text is usually quiet
        "gap_fill_min_rel_db": 1.0,  # loudest half second of a gap line vs the streamer's normal talking in the clip
    },
    "render": {
        "encoder": "h264_nvenc",
        "fallback_encoder": "libx264",
        "width": 1080,
        "height": 1920,
        "max_fps": 60,
        "max_file_mb": 95,  # video bitrate ceiling per clip so every file fits (Instagram refuses uploads over ~100 MB)
        "default_layout": "fullwidth_blur",
        "font": "Noto Sans",
        "font_size": 66,
        "caption_max_words": 4,
        "caption_max_chars": 24,
        "caption_max_dur_s": 2.2,
        "caption_uppercase": False,
        # Animated captions: gamer | highlight | bounce (streamclips/caption_style.py), or classic.
        "caption_style": "gamer",
        # Caption text (streamclips/caption_text.py): profanity shown as first letter + asterisks,
        # extra words to mask, and extra whole-word fixes for misheard lingo ({"heard": "meant"}).
        "censor": True,
        "censor_words": [],
        "caption_fixes": {},
        "credit": True,
        "channels": {},
    },
    # Captions show only the streamer's speech: game dialogue is recognised by the game's own
    # on-screen subtitles and, on channels with a facecam box, by the streamer's lips not moving.
    "speaker": {
        "mode": "on",  # on | shadow (decide and log, keep every word) | off
        "game_subtitle_box": [0.15, 0.80, 0.70, 0.18],  # x, y, w, h fractions of the source frame
        "subtitle_match": 0.5,  # share of a run's words found, in order, in the game subtitle
        # Lip motion is relative to the clip's quiet moments (1.0 = as still as when nobody talks).
        # Threshold per channel: the lip_quantile of lip motion seen during the game's own
        # subtitled lines on that channel (last lip_history runs), clamped to min..max; min is
        # used until lip_min_samples such lines were seen. Streamers often talk over game lines,
        # so the median works better than a high quantile.
        "lip_motion_min": 1.5,
        "lip_motion_max": 2.2,
        "lip_quantile": 0.5,
        "lip_min_samples": 15,
        "lip_history": 300,
        "face_min": 0.5,
        "face_model": "/var/cache/clips/models/face_landmarker.task",
    },
    "budget": {
        "heavy_concurrency": 1,
        "per_channel_per_hour": 6,
        "global_per_hour": 20,
        "deferred_max_age_h": 12,
    },
    "retention": {
        "raw_quota_gb": 450,
        "raw_max_age_h": 12,  # raw is read to cut each clip's source (minutes) and for miss-check windows (up to 8 h)
        "derived_quota_gb": 220,
    },
    # Clip video clean-up (runs with retention). Thumbnails, captions, transcripts and post text
    # are always kept; only the large video files go.
    "cleanup": {
        "enabled": True,
        "posted_after_h": 24,  # posted by the app (Instagram); "Done" on the post desk deletes at once
        "rejected_after_h": 1,  # time to change your mind; learning uses tags, notes and transcripts, which stay
        "held_after_h": 24,  # drafts held back from the day's shortlist (posts.shortlist_per_day)
        "unreviewed_after_h": 72,  # never approved: drafts, clips without a draft, deferred, failed
        "source_after_h": 24,  # snippet.mp4 and portrait.prev.mp4, only needed to render again
        "keep_review_set_days": 7,  # the run's daily review set and reviewed clips stay this long after the run
    },
    # The owner's taste: approvals and rejections per streamer (post desk and review site) scale
    # that streamer's clip budget, recording-slot share and draft ranking. See taste.py.
    "taste": {
        "enabled": True,
        "prior": 2,  # neutral decisions assumed per side, so a few decisions move it gently
        "min_factor": 0.25,
        "max_factor": 1.5,
        "score_bonus": 4.0,  # ranking: + score_bonus * (approval weight - 0.5)
        "backfill_min_factor": 1.0,  # clips over the hourly budget are rendered later only at or above this
        "slots": True,  # weight recording slots by taste when streamers wait for one
        "examples": 6,  # recent approved and rejected clips shown to the caption model
        # How posted clips did with viewers (analytics.py) joins the owner's decisions once
        # audience_min_clips clips have counted numbers: weight = (1 - s) * owner + s * audience,
        # s = audience_share * n / (n + audience_prior) for a streamer with n counted clips.
        "audience_share": 0.5,
        "audience_prior": 3,
        "audience_min_clips": 10,
        "audience_min_age_h": 48,  # numbers count once read this long after posting (views keep growing)
        "audience_views_weight": 0.7,  # a clip's result: views percentile * this + engagement percentile * the rest
        "audience_hold_weight": 0.2,  # where the platform gives average watch time: share of the clip watched, out of views
        "audience_window_days": 60,  # clips compared against each other
    },
    # Entering how posted clips did (analytics.py, Results page). Scoring settings are in [taste].
    "analytics": {
        "due_after_h": 72,  # posted clips ask for their numbers after this
        "due_window_days": 30,  # and stop asking after this
        "max_upload_mb": 6,  # screenshot upload limit
        # Clip traits known before review (category, length, chat reaction) that do well with viewers rank
        # drafts up a little: once trait_min_clips clips have counted numbers, for groups of trait_min_group.
        "trait_min_clips": 20,
        "trait_min_group": 5,
        "trait_max_lift": 0.15,  # at most +/- 15% on the ranking score
        # Numbers of posts on Instagram and Facebook are read from Meta by the app (metastats.py), this
        # many days after posting.
        "meta_read_days": [1, 3, 7, 14, 21, 28],
        "meta_check_min": 10,  # how often the posts service looks for numbers due
    },
    "scout": {  # streamer suggestions from Twitch (scout.py, Find streamers page); changes nothing by itself
        "enabled": True,
        "categories": [],  # Twitch category ids to scout; empty: the default category (twitch.category_name)
        "languages": ["en"],  # stream languages suggested (captions are English)
        "sample_every_min": 10,  # clips-scout.timer runs every 10 minutes
        "top_n": 300,  # most watched live streams written down per sample
        "daily_at": "07:30",  # local time: the daily Twitch clips fetch
        "clip_candidates": 60,  # streamers whose clips are fetched daily (most hours seen), plus the watched ones
        "clip_fetch_max": 300,  # clips per streamer per day
        "sweep_days": 7,  # first run: Twitch's top clips of the category over this many days, for a quick start
        "sweep_max": 1000,
        "min_clip_views": 50,  # a clip moment counts with at least this many views
        "min_hours": 3,  # suggested only with this many hours seen in the window (less while sampling is young)
        "keep_days": 14,
        "show": 30,  # suggestions listed
        "w_moments": 0.35,  # score: clip moments per hour (how clippable)
        "w_hours": 0.25,  # hours streamed in the category
        "w_free": 0.2,  # streams while a recorder is free
        "w_viewers": 0.2,  # typical viewers (log scale)
    },
    "topclips": {  # Twitch's own popular clips of the watched streamers, a few a day (topclips.py)
        "enabled": True,
        "daily_at": "08:00",  # local time (run.timezone); clips-topclips.timer checks every hour
        "window_h": 24,  # clips made in the past this many hours
        "rank_from": 50,  # moments ranked by views across all streamers: the pool is ranks rank_from to rank_to
        "rank_to": 100,
        "picks": 5,  # made into clips per day, at random from the pool
        "max_per_streamer": 2,
        "min_len_s": 10,
        "max_len_s": 60,
        "fetch_max": 500,  # clips fetched per streamer
        "score_ratio": 4.0,  # no chat for these: they rank on Posts like a 4x chat spike
    },
    "layout": {  # where each streamer's webcam is (layout.py), measured by the caption model's vision
        "enabled": True,
        "recheck_min": 30,  # measure again this often while recording (also at every stream or recording start)
        "retry_min": 5,  # after a measurement that gave no answer
        "frames": 3,  # frames per measurement, a few seconds apart; the majority wins
        "check_frames": 6,  # per clip: frames checked for a face inside the measured webcam
        "min_face_share": 0.34,  # share of those frames with a face for the webcam to count as still there
        "avatar_layout": "fullwidth_blur",  # an avatar instead of a camera: whole stream (or gameplay_facecam)
        "fit_cam_height": True,  # the webcam band takes the webcam's shape, within these heights (of 1920)
        "cam_height_min": 560,
        "cam_height_max": 860,
        "reconcile_h": 6,  # a changed layout renders this recent undecided clips again
        "reconcile_max": 20,  # at most this many per measurement
        "keep_days": 7,  # measured frames kept for the Streamers page
    },
    "review": {
        "daily_target": 8,
        "eval_windows_per_day": 3,
        "eval_window_s": 60,
        "eval_exclusion_s": 45,
        "eval_seed": 20261119,
    },
    "run": {
        "days": 7,
        "report_hour": 8,
        "timezone": "UTC",
    },
    "web": {
        "bind": "127.0.0.1",
        "port": 8090,
        "user": "clips",
        # Client addresses allowed to reach the site; empty = any. Behind a Tailscale subnet
        # router or `tailscale serve` on the host, every tailnet request arrives from the host's
        # LAN address, so listing only that address (plus 127.0.0.1) keeps the site tailnet-only.
        "allow_from": [],
    },
    # Local language model (llama.cpp's llama-server) that drafts post captions. With `url`
    # empty the posts service starts its own server on a free localhost port when there is
    # work and stops it after `idle_unload_s`, so the GPU memory is only held while drafting.
    # Point `url` at a shared OpenAI-compatible server instead to skip the local one; then clips
    # never starts a local server, and waits and tries again while the shared one is away.
    "llm": {
        "url": "",
        # Shared server only: a file holding its API key on one line (for example under
        # /etc/clips/secrets, readable by the clips user only). Sent as a Bearer token, never
        # logged. "" = the server needs no key.
        "api_key_file": "",
        "ca_file": "",  # https with your own certificate: the CA certificate to trust
        # "schema" = the server forces the answer's format; "object" = for servers that refuse a
        # schema: it is asked for in the prompt and checked afterwards.
        "json_mode": "schema",
        # Model servers in order of preference ([[llm.servers]]: id, name, url, model_name, vision,
        # api_key_file, ca_file, json_mode, slot, top_p, top_k, presence_penalty, guest). The first
        # one that answers and can do the job is used, or the one chosen on the Settings page. See models.py.
        "servers": [],
        # Servers in Proxmox containers that share a GPU (their `guest` is the container's number):
        # lets the Settings page stop one and start the other. token_file holds
        # user@realm!name=secret of a token that may only start and stop those containers.
        "proxmox": {"url": "", "node": "", "token_file": "", "ca_file": ""},
        "slot": -1,  # pin every request to this server slot (llama.cpp id_slot); -1 = server picks
        # Requests may carry images (thumbnail, webcam frames, screenshots); unset = on when
        # mmproj is set, off with a shared server.
        "vision": None,
        # Sampling sent with each request; unset = the server's own default.
        "top_p": None,
        "top_k": None,
        "presence_penalty": None,
        # New clips' drafts wait while another slot of a shared server is busy, unless a posting
        # time or the daily auto-pick is less than this many minutes away. Review-site requests
        # never wait.
        "defer_max_min": 60,
        "server_bin": "/var/cache/clips/llm/current/llama-server",
        "model": "/var/cache/clips/llm/models/Qwen3.8-27B-UD-Q4_K_M.gguf",
        "model_name": "Qwen3.8-27B-UD-Q4_K_M",
        "mmproj": "/var/cache/clips/llm/models/Qwen3.8-27B-mmproj-F16.gguf",  # vision part; "" = text only
        "ctx": 8192,
        "gpu_layers": 999,
        "threads": 2,
        "min_free_vram_gb": 19.5,
        "idle_unload_s": 600,
        "start_timeout_s": 300,
        "request_timeout_s": 180,
        "temperature": 0.9,
        "max_tokens": 700,
        # llama-server keeps a host-RAM prompt cache (default 8 GB) and context checkpoints
        # (default 32 per slot) that grow with every request. Inside the service's memory limit
        # that ends in requests stalling for minutes after a few drafts. Every request here is
        # a different clip, so there is nothing worth caching: 0 turns both off.
        "cache_ram_mb": 0,
        "ctx_checkpoints": 0,
        "extra_args": [],
    },
    # Post desk: captions, hashtags, picks and the posting plan. TikTok posts are made by hand
    # from the review site; Instagram can be published by the app (see "instagram").
    "posts": {
        "enabled": True,
        "options": 3,  # caption options drafted per clip
        "use_thumbnail": True,  # show the model the clip's still frame (needs llm.vision)
        "max_caption_chars": 90,
        # Always first for the default category (empty: its own hashtag, e.g. #JustChatting); then the
        # channel tag, then up to extra_tags from the pool.
        "fixed_tags": [],
        "channel_tags": {},  # login -> tag; default is #<login> without trailing underscores
        "extra_tags": 2,
        "max_tags": 4,
        "hashtag_pool": ["#twitchclips", "#gamingclips", "#gaming", "#funnymoments", "#streamer", "#fails", "#clips"],
        # The pool for clips in other categories than the default one (watch.game_for); the
        # category's own hashtag comes first instead of fixed_tags.
        "other_hashtag_pool": ["#twitchclips", "#gamingclips", "#gaming", "#funnymoments", "#streamer", "#fails",
                               "#clips"],
        "credit": "\U0001F3AE twitch.tv/{login}",
        "lookback_h": 48,  # draft captions for ready clips this recent
        # Only the best clips of each day wait for review (by score, decided ones included); the
        # rest are held back (own tab, cleaned up like any unreviewed clip). 0 = review every draft.
        "shortlist_per_day": 15,
        "shortlist_per_streamer": 4,
        "shortlist_moment_s": 300,  # clips of the same stream closer than this are one moment
        "goal_enabled": True,
        "min_per_day": 2,  # auto-pick tops the day up to this when nothing was approved
        "max_per_day": 4,
        "autopick": True,
        "autopick_at": "18:00",  # local time (run.timezone)
        "autopick_hours": 36,  # pick from drafts this recent
        "slots": ["12:00", "16:00", "19:00", "21:30"],  # suggested posting times, local
        "feedback_notes": 12,  # newest style notes passed to the model
        "edit_examples": 6,  # newest caption edits passed to the model as examples
        # Where clips get posted: tiktok, instagram, facebook (Reels), youtube (Shorts). Shown on
        # the clip page (posting and results) and the Results page.
        "platforms": ["tiktok", "instagram", "facebook", "youtube"],
        "audience_examples": 3,  # posted clips that did best and worst, shown to the caption model
    },
    # The nudity check before an auto-picked clip goes out by itself (safety.py): the caption model
    # looks at frames of the whole clip. Anything but a clear answer holds the clip for the owner,
    # so it needs a model with vision (llm.mmproj). Off: auto-picks go out without that look.
    "safety": {
        "enabled": True,
        "frame_every_s": 0.5,  # about 13 s of work per 10 s of clip on an RTX 3090
        "max_frames": 240,  # longer clips: the same number, further apart
        "frames_per_request": 6,  # must fit llm.ctx
        "frame_width": 480,
        "second_look_width": 720,  # frames of a group that was not clear, one per request
    },
    # Instagram Reels publishing through Meta's official API (Instagram API with Facebook Login).
    # The video is uploaded straight from this host, so it never needs a public link; that
    # path needs the Instagram professional account linked to a Facebook Page. Connect with
    # `clips ig login` (stores the Page token in token_path, 0600).
    "instagram": {
        "enabled": False,
        # "off": only the "Publish to Instagram now" button; "approved": approved posts go out
        # at their slot; "all": approved and auto-picked posts go out at their slot.
        "auto_publish": "off",
        "min_gap_min": 120,  # automatic posts at least this far apart (a backlog drains slowly)
        "max_overdue_h": 72,  # automatic publishing skips planned posts older than this
        "max_attempts": 4,  # automatic tries per post before it waits for the owner (and tells them)
        "retry_after_min": [10, 30, 60],  # pause after the 1st, 2nd, 3rd... failed try; the last repeats
        "share_to_feed": True,  # show the reel in the profile grid too, not only the Reels tab
        "audio_kbps": 128,  # Reels spec; the video stream is copied as is
        "max_upload_mb": 95,  # larger copies (older clips) are re-encoded
        "max_video_kbps": 10000,  # video bitrate cap for that re-encode
        # Instagram answers ProcessingFailedError when its work on the upload passes about 30 s;
        # sending again to the same container then usually finishes. When the container refuses
        # (or every send fails the same way), a fresh container gets the video, up to
        # containers_per_try per try; then the post waits retry_after_min.
        "upload_tries": 3,
        "upload_retry_s": 10,
        "containers_per_try": 3,
        "api_version": "v27.0",
        "graph": "https://graph.facebook.com",
        "rupload": "https://rupload.facebook.com/ig-api-upload",
        "poll_s": 15,
        "process_timeout_s": 900,  # Instagram's processing of the uploaded video
        "request_timeout_s": 60,
        "upload_timeout_s": 900,
        "token_path": "/var/lib/clips/secrets/instagram.json",
        "tmp_dir": "/var/cache/clips/tmp",
    },
    # Facebook Reels on the Page linked to Instagram (facebook.py), with the same login (clips ig login).
    # The video copy, its temp folder and the token come from [instagram].
    "facebook": {
        "enabled": False,
        "auto_publish": "off",  # as instagram.auto_publish: "off", "approved" or "all"
        "min_gap_min": 120,
        "max_overdue_h": 72,
        "max_attempts": 4,
        "retry_after_min": [10, 30, 60],
        "api_version": "v27.0",
        "graph": "https://graph.facebook.com",
        "rupload": "https://rupload.facebook.com/video-upload",
        "poll_s": 15,
        "process_timeout_s": 900,
        "request_timeout_s": 60,
        "upload_timeout_s": 900,
    },
    # Discord messages to the owner (notify.py) through a channel webhook, stored by
    # `clips notify set` (0600; never printed). Nothing is sent until a webhook is stored.
    "notify": {
        "enabled": True,
        # "failed": a post that will not go out by itself any more; "retry": each failed try that
        # another follows; "published": each post that went out
        "events": ["failed"],
        "site_url": "",  # review site address for clip links, e.g. http://clips.example.ts.net:8090
        "username": "clips",
        "webhook_path": "/var/lib/clips/secrets/discord.json",
        "timeout_s": 10,
    },
    "channels": [],
}

BEHAVIOUR_SECTIONS = ("twitch", "capture", "chat", "detect", "clip", "asr", "render", "speaker", "budget", "taste",
                      "layout", "topclips")
BEHAVIOUR_EXCLUDE = {("twitch", "client_id")}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


class Config(dict):
    """Plain dict with a couple of helpers."""

    path: str = ""

    def channel_logins(self) -> list[str]:
        """[[channels]]: only the first seed of the watch list now (watch.seed); the list itself is
        the channels table."""
        return [c["login"].lower() for c in self.get("channels", []) if c.get("enabled", True)]

    def channel(self, login: str) -> dict:
        for c in self.get("channels", []):
            if c["login"].lower() == login.lower():
                return c
        return {"login": login}

    def render_for(self, login: str) -> dict:
        base = {k: v for k, v in self["render"].items() if k != "channels"}
        return _merge(base, self["render"].get("channels", {}).get(login.lower(), {}))


def load(path: str | None = None) -> Config:
    path = path or os.environ.get("CLIPS_CONFIG", "/etc/clips/clips.toml")
    data: dict = {}
    if path and Path(path).exists():
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    cfg = Config(_merge(DEFAULTS, data))
    cfg.path = path or ""
    return cfg


def override(cfg: Config, assignments: list[str]) -> Config:
    """Apply `section.key=value` overrides (value parsed as TOML/JSON scalar)."""
    out = Config(copy.deepcopy(dict(cfg)))
    out.path = cfg.path
    for item in assignments:
        dotted, _, raw = item.partition("=")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = out
        parts = dotted.split(".")
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = value
    return out


def behaviour_hash(cfg: dict) -> str:
    subset = {}
    for section in BEHAVIOUR_SECTIONS:
        sec = dict(cfg.get(section, {}))
        for s, k in BEHAVIOUR_EXCLUDE:
            if s == section:
                sec.pop(k, None)
        subset[section] = sec
    subset["channels"] = cfg.get("channels", [])
    blob = json.dumps(subset, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:12]
