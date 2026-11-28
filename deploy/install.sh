#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 slugb0t
# SPDX-License-Identifier: MIT
# Runs on the service host (or inside the container) as root. Activates release <rev> (deploy or rollback).
#   install.sh <rev> [--restart-recorders]
# Recorders that are currently capturing keep running the old code unless
# --restart-recorders is given (a restart creates a short, recorded media gap).
set -euo pipefail
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
REV=${1:?usage: install.sh <rev> [--restart-recorders]}
RESTART_REC=${2:-}
REL=/opt/clips/releases/$REV
[ -d "$REL" ] || { echo "no release $REL"; exit 1; }

ln -sfn "$REL" /opt/clips/current.new && mv -T /opt/clips/current.new /opt/clips/current
install -m 0755 "$REL/deploy/clips" /usr/local/bin/clips
install -m 0644 "$REL"/systemd/*.service "$REL"/systemd/*.timer "$REL"/systemd/*.path /etc/systemd/system/
install -m 0640 -o root -g clips "$REL/deploy/clips.env" /etc/clips/clips.env
systemctl daemon-reload

/usr/local/bin/clips init-db >/dev/null
LOGINS=$(/usr/local/bin/clips status --json | /var/cache/clips/venv/bin/python -c 'import json,sys; print(" ".join(c["login"] for c in json.load(sys.stdin)["channels"]))')
ACTIVE=$(/usr/local/bin/clips status --json | /var/cache/clips/venv/bin/python -c 'import json,sys; print(" ".join(c["login"] for c in json.load(sys.stdin)["channels"] if c["desired"]))')

systemctl enable -q clips-monitor clips-chat clips-worker clips-web clips-posts clips-report.timer clips-retention.timer clips-backup-state.timer clips-topclips.timer clips-scout.timer clips-recorders.path clips-recorders.timer
systemctl restart clips-monitor clips-chat clips-worker clips-web clips-posts
systemctl start clips-report.timer clips-retention.timer clips-backup-state.timer clips-topclips.timer clips-scout.timer
for l in $LOGINS; do
  systemctl enable -q "clips-record@$l"
  if [[ " $ACTIVE " == *" $l "* ]] && [ "$RESTART_REC" != "--restart-recorders" ]; then
    echo "kept running: clips-record@$l (capturing)"
  else
    systemctl restart "clips-record@$l"
  fi
done
# Disable recorders for channels no longer configured.
for u in $(systemctl list-units --all --plain --no-legend 'clips-record@*' | awk '{print $1}'); do
  l=${u#clips-record@}; l=${l%.service}
  [[ " $LOGINS " == *" $l "* ]] || { systemctl disable -q --now "$u"; echo "disabled $u"; }
done
# Between deploys the review site writes this file when the watch list changes, and
# clips-recorders.path starts or stops recorder units (deploy/recorders.sh). Started after the
# loop above, so it never sees a recorder in the middle of its restart.
[ -e /var/lib/clips/watchlist.stamp ] || runuser -u clips -- touch /var/lib/clips/watchlist.stamp
systemctl start clips-recorders.path clips-recorders.timer

runuser -u clips -- sqlite3 /var/lib/clips/state.db \
  "INSERT INTO events(t,kind,detail) VALUES(unixepoch('subsec'),'deploy','$REV')"
# Keep the newest 5 releases plus the active one.
ls -1dt /opt/clips/releases/* | tail -n +6 | while read -r old; do
  [ "$(readlink -f /opt/clips/current)" = "$old" ] || rm -rf "$old"
done
echo "active revision: $REV"
