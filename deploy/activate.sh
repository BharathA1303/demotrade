#!/usr/bin/env bash
# Called only on the VM. The temporary registry token arrives on stdin.
set -euo pipefail
cd /opt/demotrade
umask 077
test -s .env && test -s firebase-credentials.json || { echo "Missing VPS credentials"; exit 1; }
export IMAGE_TAG="${1:?Missing release tag}"
auth=$(mktemp -d)
trap 'rm -f "$auth/config.json"; rmdir "$auth" || true' EXIT
docker --config "$auth" login ghcr.io -u "${2:?Missing actor}" --password-stdin
compose=(docker compose -p brokerdemo -f docker-compose.demo.yml)
"${compose[@]}" config -q
docker --config "$auth" compose -p brokerdemo -f docker-compose.demo.yml pull
"${compose[@]}" up -d --no-build --wait --wait-timeout 300
printf 'IMAGE_TAG=%s\n' "$IMAGE_TAG" > .release
"${compose[@]}" exec -T demo-backend python -c 'from config.firebase import init_firebase; import firebase_admin; init_firebase(); firebase_admin.get_app()'

sudo -n /usr/local/sbin/activate-brokerdemo-nginx
for path in /health /api/health /; do
  # A reload can return while old workers still serve the default site.
  for attempt in {1..10}; do
    status=$(curl -sS --max-time 5 --resolve papertrade.ddns.net:443:127.0.0.1 \
      -o /dev/null -w '%{http_code}' "https://papertrade.ddns.net$path") || status=000
    echo "GET $path -> $status (attempt $attempt)"
    if [[ $status == 200 ]]; then break; fi
    if [[ $attempt == 10 ]]; then exit 1; fi
    sleep 2
  done
done
"${compose[@]}" ps
