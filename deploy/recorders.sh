#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 slugb0t
# SPDX-License-Identifier: MIT
# Starts and stops the per-streamer recorder units (clips-record@<login>) to match the watch list in
# the state database (channels.enabled). Runs as root from clips-recorders.service, which
# clips-recorders.path starts when the review site changes the watch list (it writes
# /var/lib/clips/watchlist.stamp), and clips-recorders.timer every 5 minutes as a safety net.
# The database is only read, as the clips user; no app code runs as root. Running recorders are
# never restarted here (deploys do that, see install.sh).
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
DB=/var/lib/clips/state.db
WANT=$(runuser -u clips -- sqlite3 -readonly -cmd ".timeout 15000" "$DB" \
  "SELECT login FROM channels WHERE enabled=1 ORDER BY cfg_order")
declare -A keep=()
for l in $WANT; do
  if [[ ! $l =~ ^[a-z0-9_]{1,25}$ ]]; then
    echo "skipped a login that is not a Twitch login: ${l:0:30}"
    continue
  fi
  keep[$l]=1
  if ! systemctl is-enabled -q "clips-record@$l" || ! systemctl is-active -q "clips-record@$l"; then
    systemctl enable -q --now "clips-record@$l"
    echo "started clips-record@$l"
  fi
done
for u in $(systemctl list-units --all --plain --no-legend 'clips-record@*' | awk '{print $1}'); do
  l=${u#clips-record@}
  l=${l%.service}
  if [[ -z ${keep[$l]:-} ]]; then
    systemctl disable -q --now "$u"
    echo "stopped $u"
  fi
done
