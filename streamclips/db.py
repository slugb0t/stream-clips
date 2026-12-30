"""SQLite state store (WAL, shared by all services)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 10

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT, updated_at REAL);

CREATE TABLE IF NOT EXISTS channels (
  login TEXT PRIMARY KEY,
  display TEXT,
  cfg_order INTEGER,
  enabled INTEGER DEFAULT 1,
  broadcaster_id TEXT,
  resolved_name TEXT,
  resolved_at REAL,
  resolve_note TEXT,
  state TEXT DEFAULT 'unresolved',
  live INTEGER DEFAULT 0,
  stream_id TEXT,
  started_at REAL,
  game_id TEXT,
  game_name TEXT,
  title TEXT,
  viewers INTEGER,
  meta_fresh_at REAL,
  desired_capture INTEGER DEFAULT 0,
  desired_since REAL,
  eligible_interval_id INTEGER,
  rec_state TEXT,
  rec_heartbeat REAL,
  rec_last_segment REAL,
  rec_quality TEXT,
  latency_s REAL,
  chat_state TEXT,
  chat_heartbeat REAL,
  chat_last_msg REAL,
  updated_at REAL
);

CREATE TABLE IF NOT EXISTS observations (
  id INTEGER PRIMARY KEY,
  login TEXT, t REAL, ok INTEGER, live INTEGER, stream_id TEXT,
  game_id TEXT, game_name TEXT, title TEXT, viewers INTEGER, err TEXT
);
CREATE INDEX IF NOT EXISTS obs_login_t ON observations(login, t);

CREATE TABLE IF NOT EXISTS eligible_intervals (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, game_id TEXT,
  prev_obs REAL, prev_kind TEXT,
  first_obs REAL, last_obs REAL,
  next_obs REAL, close_reason TEXT,
  closed INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ei_login ON eligible_intervals(login, stream_id);

CREATE TABLE IF NOT EXISTS recordings (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, quality TEXT, container TEXT,
  started_at REAL, ended_at REAL, end_reason TEXT,
  bytes INTEGER DEFAULT 0, segments INTEGER DEFAULT 0, ad_segments INTEGER DEFAULT 0,
  failed_segments INTEGER DEFAULT 0, first_pdt REAL, last_pdt REAL, latency_median REAL
);

CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, recording_id INTEGER,
  path TEXT, manifest TEXT, init_len INTEGER DEFAULT 0,
  pdt_start REAL, pdt_end REAL, bytes INTEGER DEFAULT 0, n_segments INTEGER DEFAULT 0,
  closed INTEGER DEFAULT 0, deleted INTEGER DEFAULT 0, created_at REAL, deleted_at REAL
);
CREATE INDEX IF NOT EXISTS chunks_login_t ON chunks(login, stream_id, pdt_start);

CREATE TABLE IF NOT EXISTS gaps (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, kind TEXT, t_start REAL, t_end REAL, reason TEXT
);
CREATE INDEX IF NOT EXISTS gaps_login ON gaps(login, kind, t_start);

CREATE TABLE IF NOT EXISTS chat_sessions (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, started_at REAL, ended_at REAL, end_reason TEXT,
  messages INTEGER DEFAULT 0, counted INTEGER DEFAULT 0, path TEXT
);

CREATE TABLE IF NOT EXISTS candidates (
  id TEXT PRIMARY KEY,
  login TEXT, stream_id TEXT, run_id TEXT, created_at REAL, config_hash TEXT, revision TEXT,
  preset TEXT DEFAULT 'short', parent_id TEXT,
  chat_onset REAL, chat_peak REAL, chat_end REAL,
  peak_ratio REAL, peak_capped INTEGER, peak_unique INTEGER,
  baseline_capped REAL, baseline_unique REAL, n_msgs INTEGER,
  latency_offset REAL,
  media_onset REAL, media_peak REAL,
  src_start REAL, src_end REAL,
  clamp_start REAL, clamp_end REAL,
  refined_start REAL, refined_end REAL,
  eligible_interval_id INTEGER,
  flags TEXT DEFAULT '[]',
  status TEXT, status_reason TEXT, priority_class TEXT,
  dir TEXT, snippet_t0 REAL, snippet_end REAL,
  extract_s REAL, asr_s REAL, render_s REAL,
  queued_at REAL, started_proc_at REAL, ready_at REAL,
  attempts INTEGER DEFAULT 0, error TEXT,
  daily_sample INTEGER, shadow TEXT
);
CREATE INDEX IF NOT EXISTS cand_status ON candidates(status, login);
CREATE INDEX IF NOT EXISTS cand_created ON candidates(created_at);

CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY,
  target_id TEXT, kind TEXT, t REAL, verdict TEXT, reasons TEXT, note TEXT, seconds REAL
);
CREATE INDEX IF NOT EXISTS reviews_target ON reviews(target_id);

CREATE TABLE IF NOT EXISTS eval_windows (
  id TEXT PRIMARY KEY,
  login TEXT, stream_id TEXT, run_id TEXT, t_start REAL, t_end REAL, created_at REAL,
  sample_rule TEXT, dir TEXT, status TEXT, daily_sample INTEGER, chat_stats TEXT
);

CREATE TABLE IF NOT EXISTS resource_samples (
  t REAL PRIMARY KEY,
  cpu_usec INTEGER, mem_bytes INTEGER, gpu_util INTEGER, vram_used INTEGER,
  net_rx INTEGER, net_tx INTEGER, media_used INTEGER, raw_bytes INTEGER, derived_bytes INTEGER,
  recordings INTEGER, queue_len INTEGER
);

CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY, t REAL, login TEXT, kind TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS events_t ON events(t);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY, started_at REAL, planned_end REAL, ended_at REAL,
  config_hash TEXT, revision TEXT, note TEXT
);

-- Post desk (posts.py): one row per clip that has a drafted post.
-- status: drafting | draft | approved | auto_picked | posted | rejected | regen
CREATE TABLE IF NOT EXISTS posts (
  candidate_id TEXT PRIMARY KEY,
  login TEXT, created_at REAL, updated_at REAL,
  status TEXT, status_by TEXT, status_at REAL,
  options TEXT,            -- JSON list of caption options drafted by the model
  caption TEXT,            -- chosen or edited caption
  hashtags TEXT,           -- JSON list, fixed + channel + extra
  llm_score REAL, llm_reason TEXT, score REAL,
  model TEXT, prompt_version INTEGER, gen_s REAL, error TEXT,
  plan_day TEXT, slot TEXT,
  posted TEXT,             -- JSON {"tiktok": {"at": t, "url": ...}, "instagram": {...}}
  stats TEXT               -- JSON {"tiktok": {"views": n, "likes": n, "comments": n, "at": t}, ...}
);
CREATE INDEX IF NOT EXISTS posts_status ON posts(status, plan_day);

-- Free-text feedback and caption edits; the newest are passed to the caption model.
CREATE TABLE IF NOT EXISTS post_feedback (
  id INTEGER PRIMARY KEY,
  candidate_id TEXT, t REAL, source TEXT, kind TEXT, text TEXT, before TEXT, after TEXT
);
CREATE INDEX IF NOT EXISTS post_feedback_t ON post_feedback(t);

-- The owner's recording choices per streamer (Streamers page). mode: auto | favorite | never.
-- swap_in and skip hold a stream id ("record this stream now", "skip this stream") and end with it.
CREATE TABLE IF NOT EXISTS layouts (
  id INTEGER PRIMARY KEY,
  login TEXT, stream_id TEXT, t REAL, measured_at REAL, kind TEXT, box TEXT, face_share REAL,
  confirmed_until REAL, reason TEXT, frame TEXT, note TEXT, votes TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS layouts_login ON layouts(login, stream_id, t);

CREATE TABLE IF NOT EXISTS layout_requests (login TEXT PRIMARY KEY, t REAL, reason TEXT);

CREATE TABLE IF NOT EXISTS channel_prefs (
  login TEXT PRIMARY KEY, mode TEXT DEFAULT 'auto', swap_in TEXT, skip TEXT, updated_at REAL, updated_by TEXT
);

-- Twitch categories a streamer is recorded in (watch.py). short: the name used in captions and
-- prompts; tag: the hashtag every post of the category starts with.
CREATE TABLE IF NOT EXISTS categories (id TEXT PRIMARY KEY, name TEXT NOT NULL, short TEXT, tag TEXT, added_at REAL);
CREATE TABLE IF NOT EXISTS channel_categories (
  login TEXT, category_id TEXT, added_at REAL, PRIMARY KEY (login, category_id)
);

-- How posted clips did (analytics.py): one row each time the numbers of a clip on a platform
-- are entered. t: when they were read; posted_at: when it went up there.
CREATE TABLE IF NOT EXISTS post_stats (
  id INTEGER PRIMARY KEY,
  candidate_id TEXT, platform TEXT, t REAL, posted_at REAL,
  views INTEGER, likes INTEGER, comments INTEGER, shares INTEGER, reposts INTEGER, saves INTEGER,
  avg_watch_s REAL, full_watch_pct REAL,
  source TEXT, read_id INTEGER, by TEXT
);
CREATE INDEX IF NOT EXISTS post_stats_c ON post_stats(candidate_id, platform, t);

-- Screenshots of a post's numbers waiting for the caption model to read them (clips-posts).
CREATE TABLE IF NOT EXISTS stat_reads (
  id INTEGER PRIMARY KEY,
  candidate_id TEXT, platform_hint TEXT, path TEXT, status TEXT,
  created_at REAL, started_at REAL, done_at REAL, result TEXT, error TEXT
);
CREATE INDEX IF NOT EXISTS stat_reads_status ON stat_reads(status, created_at);

-- Streamer suggestions (scout.py). Every few minutes the most watched live streams of the scouted
-- categories are written down (one row per stream), with how many recorders were busy then.
CREATE TABLE IF NOT EXISTS scout_samples (
  t REAL, login TEXT, user_id TEXT, name TEXT, game_id TEXT, viewers INTEGER, title TEXT, started_at REAL,
  watched INTEGER
);
CREATE INDEX IF NOT EXISTS scout_samples_t ON scout_samples(t);
CREATE INDEX IF NOT EXISTS scout_samples_login ON scout_samples(login, t);
CREATE TABLE IF NOT EXISTS scout_runs (t REAL PRIMARY KEY, ok INTEGER, n INTEGER, recording INTEGER, slots INTEGER,
                                       interval_s REAL, err TEXT);
-- Twitch clips of scouted streamers in the scouted categories (once a day), to count clip moments.
CREATE TABLE IF NOT EXISTS scout_clips (
  id TEXT PRIMARY KEY, login TEXT, game_id TEXT, created_at REAL, views INTEGER, duration REAL,
  video_id TEXT, vod_offset REAL, language TEXT, title TEXT, fetched_at REAL
);
CREATE INDEX IF NOT EXISTS scout_clips_login ON scout_clips(login, created_at);
CREATE TABLE IF NOT EXISTS scout_users (login TEXT PRIMARY KEY, user_id TEXT, name TEXT, image TEXT, type TEXT,
                                        fetched_at REAL);
CREATE TABLE IF NOT EXISTS scout_hidden (login TEXT PRIMARY KEY, at REAL, by TEXT);
-- The categories the Find streamers page scouts, each sampled on its own (scout.py). added_at: from
-- when its sampled hours count (NULL: the first one, since sampling began); swept_at: when its
-- first look at Twitch's top clips ran (NULL: not yet).
CREATE TABLE IF NOT EXISTS scout_categories (id TEXT PRIMARY KEY, name TEXT, added_at REAL, added_by TEXT,
                                             swept_at REAL);
CREATE INDEX IF NOT EXISTS scout_samples_game ON scout_samples(game_id, t);
-- the clip editor (editor.py): the requested edit, and the one the clip's files hold (applied)
CREATE TABLE IF NOT EXISTS clip_edits (
  candidate_id TEXT PRIMARY KEY, state TEXT, edit TEXT, applied TEXT, base_layout TEXT, info TEXT, error TEXT,
  requested_at REAL, done_at REAL, by TEXT
);
"""

# Columns added after the first release: (table, column, type). Added in place, never dropped.
COLUMNS = (
    ("candidates", "purged_at", "REAL"),  # when the clip's video files were deleted (clean-up)
    ("candidates", "purge_note", "TEXT"),  # why: done, posted, rejected, unreviewed
    ("candidates", "source", "TEXT"),  # NULL: our recording; "twitch_top": a downloaded Twitch clip (topclips.py)
    ("candidates", "source_ref", "TEXT"),  # the Twitch clip id
    ("candidates", "source_info", "TEXT"),  # JSON: url, title, views, rank, clipped_by, same_moment
    ("post_feedback", "reasons", "TEXT"),  # JSON list of reject reasons
    ("reviews", "page", "TEXT"),  # where the rating was given: review (pilot page, also NULL) or posts
    ("candidates", "game_id", "TEXT"),  # the Twitch category of the clip; NULL (older clips): the default one
    ("channels", "added_at", "REAL"),  # watch list (watch.py): when and by whom a streamer was added
    ("channels", "added_by", "TEXT"),
    ("channels", "removed_at", "REAL"),  # taken off the watch list; their content is purged by the monitor
    ("channels", "purged_at", "REAL"),  # when that purge finished
    ("posts", "planned_as", "TEXT"),  # approved or auto_picked before it became posted (publish.py: automatic posting)
    ("posts", "safety", "TEXT"),  # JSON: the nudity check's answer and the file it is about (safety.py)
    ("candidates", "edited_dur", "REAL"),  # length after the owner's edit on the site (editor.py); NULL: as rendered
)


def connect(path: str) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table, col, typ in COLUMNS:
        if col not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError as exc:  # another service added it first
                if "duplicate column" not in str(exc):
                    raise
    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")


@contextlib.contextmanager
def tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    try:
        return json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return row[0]


def meta_set(conn, key, value) -> None:
    conn.execute(
        "INSERT INTO meta(key,value,updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), time.time()),
    )


def event(conn, kind: str, login: str | None = None, detail=None) -> None:
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, default=str)
    conn.execute("INSERT INTO events(t,login,kind,detail) VALUES(?,?,?,?)", (time.time(), login, kind, detail))


def active_run(conn, now: float | None = None):
    now = now or time.time()
    return conn.execute(
        "SELECT * FROM runs WHERE started_at<=? AND ended_at IS NULL ORDER BY started_at DESC LIMIT 1", (now,)
    ).fetchone()


def update(conn, table: str, key_col: str, key, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE {table} SET {cols} WHERE {key_col}=?", (*fields.values(), key))
