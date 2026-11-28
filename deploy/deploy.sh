#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 slugb0t
# SPDX-License-Identifier: MIT
# Package this tree, push it into a Proxmox LXC container and activate it.
#   deploy/deploy.sh [--restart-recorders]
# Settings come from the environment or from deploy/deploy.env (not committed):
#   DEPLOY_SSH_HOST  SSH host of the Proxmox node (an ~/.ssh/config alias works)
#   DEPLOY_CTID      container ID that runs the service
# The revision is a content hash of the shipped files (no git commit needed).
# The review site's app (web/, Nuxt) is built here with pnpm and shipped as webui/: the container
# needs no Node.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f deploy/deploy.env ] && . deploy/deploy.env
HOST=${DEPLOY_SSH_HOST:?set DEPLOY_SSH_HOST (see deploy/deploy.env.example)}
CT=${DEPLOY_CTID:?set DEPLOY_CTID (see deploy/deploy.env.example)}
(cd web && export NUXT_TELEMETRY_DISABLED=1 && pnpm install --frozen-lockfile --silent && pnpm generate >/dev/null) \
  || { echo "building the web app failed (needs Node and pnpm; try: pnpm --dir web generate)" >&2; exit 1; }
WEB=web/.output/public
[ -f "$WEB/index.html" ] || { echo "no $WEB/index.html after the build" >&2; exit 1; }
WEBFILES=$(cd "$WEB" && find . -type f | sed 's|^[.]/||' | sort)
FILES=$(find streamclips systemd deploy assets requirements.txt -type f ! -path '*__pycache__*' ! -name 'deploy.env' | sort)
REV=$({ for f in $FILES; do printf '%s  %s\n' "$(sha256sum < "$f" | cut -c1-64)" "$f"; done
        for f in $WEBFILES; do printf '%s  webui/%s\n' "$(sha256sum < "$WEB/$f" | cut -c1-64)" "$f"; done; } \
      | sha256sum | cut -c1-12)
TMP=$(mktemp -d)
mkdir -p "$TMP/$REV"
for f in $FILES; do mkdir -p "$TMP/$REV/$(dirname "$f")"; cp "$f" "$TMP/$REV/$f"; done
mkdir -p "$TMP/$REV/webui" && cp -R "$WEB/." "$TMP/$REV/webui/"
echo "$REV" > "$TMP/$REV/REVISION"
tar -C "$TMP" --owner=0 --group=0 -czf "$TMP/release.tgz" "$REV"
scp -q "$TMP/release.tgz" "$HOST:/tmp/clips-$REV.tgz"
ssh "$HOST" "pct push $CT /tmp/clips-$REV.tgz /tmp/clips-release.tgz && rm /tmp/clips-$REV.tgz && \
  pct exec $CT -- bash -c 'mkdir -p /opt/clips/releases && tar --no-same-owner -xzf /tmp/clips-release.tgz -C /opt/clips/releases && \
  rm /tmp/clips-release.tgz && chmod -R a+rX /opt/clips/releases/$REV && bash /opt/clips/releases/$REV/deploy/install.sh $REV ${1:-}'"
rm -rf "$TMP"
echo "deployed $REV"
