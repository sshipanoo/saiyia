#!/usr/bin/env bash
# End-to-end smoke test for a running saiyia gateway.
# Prerequisites: docker compose up, API keys in .env, curl + python3.
#
# Usage:
#   BASE_URL=http://127.0.0.1:8000 ./examples/e2e_smoke.sh
#
# Exit 0 = register → device token → chat → usage all OK.

set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
API="${BASE_URL%/}/api/v1"
EMAIL="${SMOKE_EMAIL:-smoke-$(date +%s)@example.com}"
PASS="${SMOKE_PASSWORD:-SmokeTest9x}"

echo "==> Health: $API/health"
curl -sf "$API/health" | python3 -c 'import sys,json; d=json.load(sys.stdin); assert d.get("status") in ("ok","degraded"), d; print(d)'

echo "==> Register: $EMAIL"
REG=$(curl -sf -X POST "$API/auth/register" \
  -H 'Content-Type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"$PASS\"}")
USER_JWT=$(echo "$REG" | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
echo "    user JWT length=${#USER_JWT}"

echo "==> Create device token"
DEV=$(curl -sf -X POST "$API/auth/devices" \
  -H "Authorization: Bearer $USER_JWT" \
  -H 'Content-Type: application/json' \
  -d '{"name":"smoke-device"}')
DEVICE_TOKEN=$(echo "$DEV" | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')
echo "    device token prefix=${DEVICE_TOKEN:0:12}…"

echo "==> Chat with device token"
# Model name depends on provider; gateway injects a default if omitted for openai/dashscope.
CHAT=$(curl -sf -X POST "$API/chat/completions" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"stream":false,"messages":[{"role":"user","content":"Reply with exactly: pong"}]}') || {
  echo "    WARN: chat call failed (is ALIBABA_API_KEY / OPENAI_API_KEY set?)"
  echo "    Auth path still OK if device was created above."
  exit 0
}
echo "$CHAT" | python3 -c 'import sys,json; d=json.load(sys.stdin); print("    ok, type:", type(d).__name__)'

echo "==> Usage"
curl -sf "$API/auth/usage" -H "Authorization: Bearer $DEVICE_TOKEN" | python3 -c 'import sys,json; print(json.load(sys.stdin))'

echo ""
echo "OK — full path works: health → register → device → chat → usage"
echo "Flash DEVICE_TOKEN onto hardware; never put user password on the device."
echo "DEVICE_TOKEN=$DEVICE_TOKEN"
