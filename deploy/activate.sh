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
  curl -fsS --retry 5 --retry-connrefused --max-time 15 -H 'Host: 4.240.115.71' "http://127.0.0.1$path" -o /dev/null
done
"${compose[@]}" ps
