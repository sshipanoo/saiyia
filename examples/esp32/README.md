# ESP32 + saiyia (minimal path)

This is a **reference sketch**, not a full product firmware. Goal: prove that a board can talk to your self-hosted gateway with a **device token only**.

## What you need

1. saiyia running and reachable from the board (same LAN or public HTTPS)
2. A device token created on a laptop (see [../curl_hardware_flow.md](../curl_hardware_flow.md))
3. Arduino IDE or PlatformIO + board with WiFi (ESP32)
4. Libraries: **ArduinoJson**, **HTTPClient** (built-in for ESP32)

## Flash credentials

Put into the sketch (or NVS / preferences in production):

| Key | Value |
|-----|--------|
| WiFi SSID / password | your network |
| `SAIYIA_BASE` | e.g. `http://192.168.1.10:8000` (LAN) or `https://api.yourdomain.com` |
| `DEVICE_TOKEN` | `saiyia_d_…` from `POST /auth/devices` |

**Never** put `ALIBABA_API_KEY` / `OPENAI_API_KEY` or user email/password on the device.

## Sketch

See [saiyia_chat_demo.ino](./saiyia_chat_demo.ino):

1. Connect WiFi  
2. `POST /api/v1/chat/completions` with `Authorization: Bearer saiyia_d_…`  
3. Print assistant text to Serial  

Next steps for a real product (left to you):

- Local wake word (e.g. ESP-SR) → open `WS /api/v1/voice/session?token=…` — one connection does ASR → chat → TTS with barge-in; see [docs/voice-session.md](../../docs/voice-session.md)  
- Or drive the steps yourself: `WS /api/v1/asr/stream` + `POST /audio/tts/stream` to I2S  
- TLS cert validation for production HTTPS  

## Verify without a board

```bash
# From any machine that can reach the gateway:
export DEVICE_TOKEN='saiyia_d_…'
curl -s -X POST "http://GATEWAY/api/v1/chat/completions" \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"stream":false,"messages":[{"role":"user","content":"hi"}]}'
```

If this works, the ESP32 sketch is only HTTP + WiFi glue.

## Commercial use

Open source is free for **noncommercial** use. Shipping a product or using it inside a company → see [COMMERCIAL.md](../../COMMERCIAL.md).
