#!/usr/bin/env bash
# M1 demo: scan a public repo through the API and print the Markdown report.
#   docker compose -f infra/docker-compose.yml up -d --build
#   infra/demo-m1.sh [owner/repo] [ref]
set -euo pipefail
API=${API:-http://localhost:8000}
REPO=${1:-transmissions11/solmate}
REF=${2:-main}

if [[ -z "${CT_API_KEY:-}" ]]; then
  CT_API_KEY=$(docker compose -f "$(dirname "$0")/docker-compose.yml" exec -T api \
    python -m ct_api.manage create-org --name demo | sed -n 's/^api_key=//p')
fi

resp=$(curl -sS -X POST "$API/v1/scans" \
  -H "Authorization: Bearer $CT_API_KEY" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: demo-$REPO-$REF" \
  -d "{\"repo_url\": \"https://github.com/$REPO\", \"ref\": \"$REF\"}")
echo "$resp"
status_url=$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["status_url"])' "$resp")

while :; do
  status=$(curl -sS "$API$status_url" -H "Authorization: Bearer $CT_API_KEY" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["status"], d.get("error_code") or "", d.get("error") or "")')
  echo "$status" >&2
  case "$status" in complete*) break ;; failed*) exit 1 ;; esac
  sleep 2
done

curl -sS "$API$status_url/report" -H "Authorization: Bearer $CT_API_KEY"
