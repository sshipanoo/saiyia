# Hardware / client flow (curl)

Full path a device team needs before writing firmware.

## 0. Run the gateway

```bash
cp .env.example .env
# Required: SECRET_KEY (32+ chars), DB_PASSWORD, and one provider key
# DATABASE_URL password must match DB_PASSWORD (default user/db: voice)
python3 -c "import secrets; print(secrets.token_hex(32))"   # → SECRET_KEY
docker compose up -d --build
curl -s http://127.0.0.1:8000/api/v1/health
```

Or: `./examples/e2e_smoke.sh`

## 1. User account (phone app / provisioning tool)

```bash
export BASE=http://127.0.0.1:8000/api/v1

curl -s -X POST "$BASE/auth/register" \
  -H 'Content-Type: application/json' \
  -d '{"email":"maker@example.com","password":"MakerPass1x"}'

# → access_token (JWT). Or login:
export USER_JWT=$(curl -s -X POST "$BASE/auth/login" \
  -H 'Content-Type: application/json' \
  -d '{"email":"maker@example.com","password":"MakerPass1x"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["access_token"])')
```

## 2. Device token (flash this — never email/password)

```bash
export DEVICE_TOKEN=$(curl -s -X POST "$BASE/auth/devices" \
  -H "Authorization: Bearer $USER_JWT" \
  -H 'Content-Type: application/json' \
  -d '{"name":"desk-bot-01"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["token"])')

echo "$DEVICE_TOKEN"   # saiyia_d_…  shown once
```

## 3. Chat (from hardware)

```bash
curl -s -X POST "$BASE/chat/completions" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"stream":false,"messages":[{"role":"user","content":"hi"}]}'
```

Streaming: set `"stream": true` and read SSE/chunked body.

## 4. TTS (stream PCM — good for I2S)

```bash
curl -s -N -X POST "$BASE/audio/tts/stream" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"input":{"text":"Hello from saiyia"},"voice":"longxiaochun_v2"}' \
  -o /tmp/out.pcm -D /tmp/tts.headers
# Sample rate is in Content-Type: audio/L16; rate=22050; channels=1
```

## 5. File ASR

```bash
B64=$(base64 < /path/to/short.wav | tr -d '\n')
curl -s -X POST "$BASE/asr" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d "{\"audio\":\"$B64\",\"format\":\"wav\",\"language_hints\":[\"en\"]}"
```

## 6. Realtime ASR WebSocket

```
wss://YOUR_HOST/api/v1/asr/stream?token=saiyia_d_…
```

Protocol is a transparent relay to `REALTIME_ASR_WS_URL` (default DashScope). See main README.

## 7. Quota / cost control

```bash
curl -s "$BASE/auth/usage" -H "Authorization: Bearer $DEVICE_TOKEN"
```

Over limit → HTTP **429** `daily_quota_exceeded`. Tune in `.env` (`QUOTA_ENABLED`, `DAILY_*`).

## Security checklist for hardware

- [ ] Only `saiyia_d_…` on the PCB / NVS — never user password
- [ ] TLS in production (`https` / `wss`)
- [ ] Rotate device: `DELETE /auth/devices/{id}` then create a new one
- [ ] Provider API keys stay only on the server
