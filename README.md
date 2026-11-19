# stream-clips

Self-hosted pipeline that watches a list of Twitch channels, records only the time they
spend in one verified category (configured for **Grand Theft Auto VI**), detects chat
activity spikes per channel and turns them into captioned 1080x1920 portrait clips for
manual review. Everything runs locally: no paid APIs, subscriptions or upload services,
and nothing is published automatically.

## How it works

```mermaid
flowchart LR
  M[clips-monitor<br>Helix poll, category gate,<br>slots, token refresh] -->|desired_capture| R[clips-record@login<br>one per channel]
  M --> C[clips-chat<br>one EventSub WebSocket,<br>per-channel detectors]
  R -->|segments + PDT manifest| S[(SQLite state<br>/var/lib/clips)]
  C -->|candidates| S
  S --> W[clips-worker<br>extract, ASR, captions,<br>render, fair queue]
  W --> V[clips-web<br>private review]
  S --> P[clips-report.timer<br>run reports]
```

- **Timing**: every recorded HLS segment keeps Twitch's `EXT-X-PROGRAM-DATE-TIME`; chat
  uses EventSub message timestamps. Both are Twitch clocks, so alignment does not drift
  with download arrival. Missing spans are stored as explicit gaps (`missed_segments`,
  `ad`, `recorder_restart`, `pdt_jump`, `chat_disconnected`, `chat_restart`).
- **Eligibility**: only the verified category ID counts. Intervals run from the first to
  the last observation in the category; edges caused by a category change are trimmed by
  `boundary_margin_s`. Candidates are clamped to these spans. Stale metadata never
  extends an interval.
- **Detection** (per channel): 10 s windows every 1 s, per-sender cap, median baseline of
  the previous 5 min, trigger at 3x with a unique-chatter floor, onset/peak/end, merge
  within 20 s, raid and gift-bomb flags. Candidate = 25 s before the reaction onset to
  15 s after the peak, mapped from chat time to media time with the measured delivery
  latency. A restarted chat service primes its baselines from the chat archive.
- **Processing**: one shared worker. Snippet extraction (stream copy) runs first so the
  source survives raw retention; then ASR (faster-whisper large-v3-turbo on the GPU),
  speech-aware boundary refinement, captions and an NVENC render. Round-robin across
  channels; hourly per-channel and global budgets defer (never drop) extra candidates.
- **Measurement**: a run (`clips run start --days 7`) freezes the config hash and code
  revision and produces daily and final reports, including a random "miss check" sample
  of non-spike windows to estimate what the detector misses.

## Requirements

| Need | Notes |
|---|---|
| Linux host or container | Developed on Debian 13 in an unprivileged Proxmox LXC |
| NVIDIA GPU with NVENC and CUDA 12 | ASR and encoding run on the GPU; in a container the user-space libraries must match the host driver |
| ffmpeg 7 with `h264_nvenc` and `libass`, Python 3.13, sqlite3 | See the header of `requirements.txt` |
| Disk | Raw video is about 3.7 GB per hour per 1080p60 stream; raw retention is capped by `retention.raw_quota_gb` |
| Twitch account and developer app | Public client type, device code flow, scope `user:read:chat` only |

## Setup

1. **User and directories** (as root):
   ```sh
   useradd --system --home /var/lib/clips --shell /usr/sbin/nologin clips
   install -d -o root -g clips -m 0750 /etc/clips /etc/clips/secrets
   install -d -o clips -g clips -m 0750 /var/lib/clips /var/cache/clips /srv/clips-media
   install -d -o clips -g clips -m 0700 /var/lib/clips/secrets
   ```
2. **Python environment**: `python3 -m venv /var/cache/clips/venv && /var/cache/clips/venv/bin/pip install -r requirements.txt`
3. **Speech model** (downloaded once, loaded offline afterwards):
   ```sh
   HF_HOME=/var/cache/clips/hf /var/cache/clips/venv/bin/python -c \
     "from huggingface_hub import snapshot_download; print(snapshot_download('mobiuslabsgmbh/faster-whisper-large-v3-turbo'))"
   ```
   Put the printed path in `asr.model`.
4. **Twitch app**: register an application in the Twitch developer console with client
   type **Public** (the form requires an HTTPS redirect URL such as `https://localhost`;
   the device code flow does not use it). Copy the Client ID.
5. **Config**: copy `config/clips.example.toml` to `/etc/clips/clips.toml` (0640
   root:clips) and set `twitch.client_id`, the channel list, `run.timezone` and
   `web.bind`.
6. **Review-site password**:
   `openssl rand -base64 18 > /etc/clips/secrets/web_password && chown root:clips /etc/clips/secrets/web_password && chmod 0640 /etc/clips/secrets/web_password`
7. **Install a release**: on Proxmox, copy `deploy/deploy.env.example` to
   `deploy/deploy.env`, fill it in and run `deploy/deploy.sh`. Elsewhere, copy the tree
   to `/opt/clips/releases/<rev>` and run `deploy/install.sh <rev>` as root.
8. **Twitch login**: `clips auth login`, then approve the code shown in a browser.
9. **Start a measured run** when the services look healthy: `clips run start --days 7`.

## Security notes

- The review site uses HTTP Basic auth **without TLS**. The default bind is `127.0.0.1`;
  bind it to a private LAN or VPN address, or put a TLS reverse proxy in front. Do not
  expose it to the internet.
- Secrets never go in the config file or in git: the Twitch token is
  `/var/lib/clips/secrets/twitch_token.json` (0600, clips) and the review password is
  `/etc/clips/secrets/web_password` (0640, root:clips).
- The Twitch token only has `user:read:chat`; the app never posts, uploads or publishes.
- Clips contain other people's streams. Get permission before reposting anything.

## Management (on the service host, or prefix with `pct exec <ctid> --` on Proxmox)

| Task | Command |
|---|---|
| Status | `clips status` (or `--json`) |
| Services | `systemctl status 'clips-*'` |
| Logs | `journalctl -u clips-monitor -u clips-chat -u clips-worker -f`, recorder: `journalctl -u clips-record@<login>` |
| Stop everything | `systemctl stop 'clips-*'` |
| Start everything | `systemctl start clips-monitor clips-chat clips-worker clips-web 'clips-record@*' clips-report.timer clips-retention.timer clips-backup-state.timer` |
| Twitch login | `clips auth login` (device code), `clips auth status` |
| Measured run | `clips run start --days 7`, `clips run status` |
| Reports | `clips report` (files in `/var/lib/clips/reports/<run>/`); any window: `clips report --last-hours 6` |
| Candidates | `clips candidates --status ready` |
| Story version | `clips story <candidate-id>` |
| Render again | `clips rerender <candidate-id>` (after a layout change; old video kept as `portrait.prev.mp4`) |
| Detector replay | `clips replay-detect /srv/clips-media/chat/<login>/<stream>.jsonl --set detect.trigger_ratio=2.5` |
| Retention | `clips retention --dry-run` |

`pct exec` does not put `/usr/local/bin` on PATH: use `/usr/local/bin/clips` there.

## Deploy, upgrade, roll back

`deploy/deploy.sh` packages this tree, names it by content hash, unpacks it into
`/opt/clips/releases/<rev>` and switches `/opt/clips/current`. Recorders that are
capturing keep running until `deploy/deploy.sh --restart-recorders`. Roll back with
`bash /opt/clips/releases/<old-rev>/deploy/install.sh <old-rev>` on the service host.

## Files

| What | Where | Back up |
|---|---|---|
| Code releases | `/opt/clips/releases/<rev>`, active `/opt/clips/current` | optional |
| Config | `/etc/clips/clips.toml`, `/etc/clips/clips.env` | yes |
| Secrets | `/var/lib/clips/secrets/twitch_token.json`, `/etc/clips/secrets/web_password` | yes |
| State, ratings | `/var/lib/clips/state.db` (+ `backup/` copies at 01:30) | yes |
| Reports | `/var/lib/clips/reports/<run>/` | yes |
| Raw video, chat, clips | `/srv/clips-media/{raw,chat,candidates,eval}` | no, large and regenerated |
| venv, model, scratch | `/var/cache/clips` | no, rebuild from `requirements.txt` |

## Tests

- `python -m unittest tests.test_core`: detector, eligibility, admission, gaps, captions,
  chat resume and queue fairness. Tests that need the runtime packages skip without them.
- `tests/synthetic_pipeline.py`: end-to-end timing check with a fake live HLS source
  (ads, missing segments, a discontinuity) through the real recorder and worker. Run it
  on the service host; it needs ffmpeg and the GPU.
