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
    "paths": {
        "state_db": "/var/lib/clips/state.db",
        "media_root": "/srv/clips-media",
        "work_root": "/var/cache/clips/work",
        "reports_root": "/var/lib/clips/reports",
        "token_file": "/var/lib/clips/secrets/twitch_token.json",
        "web_password_file": "/etc/clips/secrets/web_password",
        "state_backup_dir": "/var/lib/clips/backup",
    },
    "twitch": {
        "client_id": "",
        "scopes": ["user:read:chat"],
        "category_name": "Grand Theft Auto VI",
        # Names resolved for exclusion reporting only; never eligible.
        "excluded_category_names": ["Grand Theft Auto V"],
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
    },
    "asr": {
        "model": "large-v3-turbo",
        "device": "cuda",
        "compute_type": "int8_float16",
        "language": "en",
        "beam_size": 5,
        "unload_after_idle_s": 7200,
    },
    "render": {
        "encoder": "h264_nvenc",
        "fallback_encoder": "libx264",
        "width": 1080,
        "height": 1920,
        "max_fps": 60,
        "default_layout": "fullwidth_blur",
        "font": "Noto Sans",
        "font_size": 66,
        "caption_max_words": 4,
        "caption_max_chars": 24,
        "caption_max_dur_s": 2.2,
        "caption_uppercase": False,
        "credit": True,
        "channels": {},
    },
    "budget": {
        "heavy_concurrency": 1,
        "per_channel_per_hour": 6,
        "global_per_hour": 20,
        "deferred_max_age_h": 12,
    },
    "retention": {
        "raw_quota_gb": 450,
        "raw_max_age_h": 48,
        "derived_quota_gb": 220,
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
    },
    "channels": [],
}

BEHAVIOUR_SECTIONS = ("twitch", "capture", "chat", "detect", "clip", "asr", "render", "budget")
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
