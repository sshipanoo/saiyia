# saiyia

**[English](README.md) | [Español](README.es.md) | [中文](README.zh.md) | [日本語](README.ja.md)**

Open-source **voice AI gateway** for hardware and apps: accounts + chat / ASR / TTS proxy so devices never hold third-party API keys. Built for companion robots, ESP32-class boards, mobile, and web clients.

**Links:** [saiyia.com](https://saiyia.com) · [X @saiyiaHQ](https://x.com/saiyiaHQ) · [Commercial licensing](COMMERCIAL.md)

| | |
|--|--|
| **Noncommercial** (personal, research, hobby) | Free — [PolyForm Noncommercial 1.0.0](LICENSE) |
| **Commercial** (product, company, OEM) | Requires a license — see **[COMMERCIAL.md](COMMERCIAL.md)** |

## 📘 Integration docs — start here

**Building a talking device?** Open one WebSocket, push mic PCM, play the PCM that comes back. Recognition, LLM, speech synthesis, conversation memory and barge-in all run on the gateway.

| Guide | For |
|---|---|
| **[Voice session: one connection, whole conversation](docs/voice-session.md)** ([中文](docs/voice-session.zh.md)) | Robots, toys, ESP32 boards — **recommended** |
| [curl walkthrough: account → device token → first call](examples/curl_hardware_flow.md) | Provisioning and quick testing |
| [ESP32 sketch](examples/esp32/) | Minimal board example |
| [Individual endpoints](#api-surface) (chat / TTS / ASR) | Apps that want to drive each step themselves |

### 20-minute path

```bash
cp .env.example .env
# Set SECRET_KEY (32+ hex), DB_PASSWORD, DATABASE_URL (same password), ALIBABA_API_KEY or OPENAI_API_KEY
docker compose up -d --build
curl -s http://127.0.0.1:8000/api/v1/health
chmod +x examples/e2e_smoke.sh && ./examples/e2e_smoke.sh
```

- Full curl flow: [examples/curl_hardware_flow.md](examples/curl_hardware_flow.md)
- ESP32 sketch: [examples/esp32/](examples/esp32/)
- Voice session protocol: [docs/voice-session.md](docs/voice-session.md)

## Design choices

Kept deliberately minimal — it only does "accounts + AI capability proxy": no payment/subscription system (the `User` model has no subscription fields at all, every account is equal), no multi-device data sync, no admin panel. There **is** optional per-user **daily usage quota** (cost control for self-hosted deploys) and **device tokens** for hardware so devices never store email/password. Whether to charge money, how to charge, whether to persist conversation history — still left for you to implement on top.

## Provider support

Chat, speech-to-text, and text-to-speech each pick a provider **independently** — you're not locked into one vendor for everything. Set `CHAT_PROVIDER` / `ASR_PROVIDER` / `TTS_PROVIDER` in your `.env`:

| Provider | Chat | File-based ASR | Streaming TTS | Notes |
|---|---|---|---|---|
| `dashscope` (default) | ✅ | ✅ (native speaker diarization) | ✅ | Alibaba Cloud Model Studio |
| `openai` | ✅ | ✅ (Whisper, no diarization) | ✅ | Also works with any OpenAI-compatible endpoint (Groq, Together, DeepSeek, a self-hosted vLLM server, etc.) for chat by pointing `OPENAI_BASE_URL` elsewhere |

**Adding a provider isn't a fork-the-whole-project affair** — see `app/providers/`: `chat.py` just resolves a `(base_url, api_key)` pair (most LLM providers are OpenAI-compatible, so this usually needs no new code at all), while `tts.py` and `asr.py` each define a small `Protocol` interface you implement once per vendor. Real-time streaming ASR (`WS /asr/stream`) needs no adapter at all — it's a transparent byte/text relay, so it works with *any* WebSocket-based realtime speech API; just point `REALTIME_ASR_WS_URL` / `REALTIME_ASR_AUTH_HEADER` at it.

## API surface

| Endpoint | Description |
|---|---|
| `POST /api/v1/auth/register` `/login` `/me` `/logout` `/change-password` `/delete-account` | Account system, JWT auth, `token_version` revokes user JWTs on logout/password change |
| `POST /api/v1/auth/devices` `GET /devices` `PATCH /devices/{id}` `DELETE /devices/{id}` | **Device tokens** for hardware (`saiyia_d_…`). Create with user JWT; use on device as `Authorization: Bearer …` |
| `GET /api/v1/auth/usage` | Today's usage vs daily quota (UTC). Over limit → HTTP 429 on proxy routes |
| `POST /api/v1/chat/completions` | Proxies to whichever provider `CHAT_PROVIDER` selects (OpenAI-compatible format, streaming supported) |
| `POST /api/v1/audio/tts` | One-shot speech synthesis, returns a complete MP3 |
| `POST /api/v1/audio/tts/stream` | Streaming speech synthesis, emits raw PCM as it's generated (sample rate depends on the provider — carried in the response's `Content-Type`), low first-byte latency, good for play-as-you-receive |
| `POST /api/v1/asr` | Full-recording transcription |
| `WS /api/v1/asr/stream` | Real-time streaming speech recognition relay, text comes back as you speak |
| `WS /api/v1/voice/session` | **Full voice conversation on one connection**: mic PCM up → ASR → streaming chat → sentence-by-sentence TTS → PCM down, multi-turn context and barge-in. See [docs/voice-session.md](docs/voice-session.md) |

## Quick start

```bash
cp .env.example .env   # SECRET_KEY, DB_PASSWORD + matching DATABASE_URL, provider API key
docker compose up -d --build
curl http://localhost:8000/api/v1/health
./examples/e2e_smoke.sh
```

## Hardware integration guide (e.g. ESP32)

Easiest path: **[voice session](docs/voice-session.md)** — one WebSocket does the whole conversation. The sections below describe the individual endpoints, for clients that want to orchestrate ASR → chat → TTS themselves. See also **[examples/curl_hardware_flow.md](examples/curl_hardware_flow.md)** and **[examples/esp32/](examples/esp32/)**.

### Auth

**User JWT (apps / provisioning):**

```bash
# register or login → access_token (JWT)
curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"your-password1"}'
```

**Device token (recommended for ESP32 / hardware):** create once with a user JWT, flash the secret onto the device, never store the account password on the PCB.

```bash
# 1) create device (requires user JWT)
curl -s -X POST http://localhost:8000/api/v1/auth/devices \
  -H "Authorization: Bearer $USER_JWT" \
  -H 'Content-Type: application/json' \
  -d '{"name":"living-room-bot"}'
# → { "token": "saiyia_d_…", "id": 1, ... }  # shown only once

# 2) use on every AI call / WebSocket
curl -s -X POST http://localhost:8000/api/v1/chat/completions \
  -H "Authorization: Bearer $DEVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"model":"qwen-plus","messages":[{"role":"user","content":"hi"}]}'
```

- Logout / password change **revokes user JWTs only** — device tokens stay valid until `DELETE /api/v1/auth/devices/{id}`.
- Device tokens **cannot** create more devices or change password (management endpoints require a user JWT).

If your WebSocket client can't set custom headers on the handshake (native browser WebSocket), pass the token as a query string: `wss://.../asr/stream?token=xxx` — JWT or `saiyia_d_…` both work.

### Daily usage quota

Optional cost control (UTC day). Defaults are set in env; disable with `QUOTA_ENABLED=false`.

```bash
curl -s http://localhost:8000/api/v1/auth/usage -H "Authorization: Bearer $TOKEN"
```

When a limit is hit, proxy routes return **429** with `daily_quota_exceeded`.

### Real-time speech recognition protocol

`WS /api/v1/asr/stream` is a **transparent relay** to whichever WebSocket endpoint `REALTIME_ASR_WS_URL` points at (Alibaba Cloud DashScope's paraformer-realtime-v2 by default) — the server only handles auth and forwarding, it doesn't touch message content. With the default DashScope provider, after connecting:

1. Send a JSON text frame to start a recognition task:

```json
{
  "header": { "action": "run-task", "task_id": "<32-char hex random id>", "streaming": "duplex" },
  "payload": {
    "task_group": "audio",
    "task": "asr",
    "function": "recognition",
    "model": "paraformer-realtime-v2",
    "parameters": {
      "format": "pcm",
      "sample_rate": 16000,
      "punctuation_prediction_enabled": true
    },
    "input": {}
  }
}
```

2. Once you receive `{"header":{"event":"task-started"}}`, start streaming **binary frames**: raw PCM at 16kHz / 16-bit / mono / little-endian. Frame size is up to you — anywhere from tens to hundreds of milliseconds, smaller means lower latency.

3. The server will push text frames back as recognition progresses:

```json
{"header":{"event":"result-generated"},"payload":{"output":{"sentence":{"text":"hello","sentence_end":false}}}}
```

`sentence_end: false` is an interim result (still speaking), `true` means that sentence is final.

4. When done, send `finish-task`:

```json
{"header":{"action":"finish-task","task_id":"<same as above>","streaming":"duplex"},"payload":{"input":{}}}
```

If you point `REALTIME_ASR_WS_URL` at a different provider (e.g. OpenAI's Realtime API), follow that provider's own message format instead — the relay itself is protocol-agnostic.

**On ESP32, we recommend using [ESP-SR](https://github.com/espressif/esp-sr) for local wake-word detection and hardware-level acoustic echo cancellation (AEC).** Open this WebSocket and start streaming after wake-word detection fires — this is what makes "the user can interrupt while the AI is talking" work well; the AEC is handled by ESP-SR's audio front-end, no extra work needed at the server or application layer.

### Speech synthesis

`POST /api/v1/audio/tts/stream`, body:

```json
{ "input": { "text": "text to synthesize" }, "voice": "longxiaochun_v2" }
```

The response is a raw PCM stream — check the `Content-Type` header (`audio/L16; rate=<N>; channels=1`) for the actual sample rate, since it depends on the provider (DashScope: 22050Hz, OpenAI: 24000Hz). Feed it straight to your audio output (e.g. ESP32's I2S playback) as you receive it, no decoding needed. The `voice` value is provider-specific — DashScope's CosyVoice voices vs. OpenAI's (`alloy`, `echo`, `fable`, ...).

### Chat

`POST /api/v1/chat/completions`, OpenAI-compatible format (a `messages` array), supports `"stream": true` for token-by-token streaming output. Pipe the streamed tokens straight into TTS and you have a full "listen → think → speak" loop.

## Language support

Language coverage depends entirely on which provider each capability uses — the gateway itself doesn't restrict anything.

| Capability | How language is controlled | DashScope coverage | OpenAI coverage |
|---|---|---|---|
| `chat/completions` | No restriction for either provider — the model replies in whatever language your prompt uses | Chinese, English, Japanese, Korean, French, German, Spanish and other mainstream languages all work | Same — broad multilingual coverage |
| `asr` (file transcription) | `language_hints` field in the request body (DashScope) or auto-detect / a single language code (OpenAI Whisper) | Chinese (incl. dialects like Cantonese), English, Japanese, Korean — see the [paraformer-v2 docs](https://help.aliyun.com/zh/model-studio/paraformer-speech-recognition) | Whisper covers 50+ languages including Spanish, French, German, and most of the languages DashScope doesn't — if you need broad European-language ASR, `ASR_PROVIDER=openai` is the easier path |
| `asr/stream` (real-time) | Whatever the upstream `REALTIME_ASR_WS_URL` provider supports | paraformer-realtime-v2's language set (same as above) | N/A by default — point `REALTIME_ASR_WS_URL` at an OpenAI-compatible realtime endpoint if you want this |
| `audio/tts` / `/tts/stream` | `voice` parameter, provider-specific voice list | Chinese (incl. regional accents) and English are the primary coverage — check the [CosyVoice voice list](https://help.aliyun.com/zh/model-studio/cosyvoice-speech-synthesis) | OpenAI's voices are English-first but produce reasonable output in many other languages too |

**tl;dr**: if your hardware targets users speaking European languages, `ASR_PROVIDER=openai` and `TTS_PROVIDER=openai` will get you there faster than trying to force it through DashScope. Chat works well on either.

All server-side strings (error messages, log lines, etc.) are in English by default, with no i18n layer — the gateway just returns the raw text in the `detail` field. If your client targets non-English-speaking users, translate on the client side. PRs adding i18n for server-side messages are welcome.

## Project structure

```
app/
├── config.py           # Environment variable configuration, provider selection, quotas
├── database.py         # User / Device / UsageDaily models + DB connection
├── security.py         # Password hashing, JWT, device token helpers
├── usage.py            # Daily per-user quota checks
├── ratelimit.py         # Per-minute rate limiting
├── main.py              # FastAPI entrypoint
├── providers/
│   ├── chat.py           # Chat endpoint resolver (OpenAI-compatible)
│   ├── tts.py             # TTS provider adapters (DashScope, OpenAI)
│   └── asr.py             # File-based ASR provider adapters (DashScope, OpenAI)
└── routers/
    ├── auth.py            # Register/login, devices, usage
    ├── proxy.py            # Core: chat/ASR/TTS proxy, dispatches to providers
    └── health.py
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE) — free for noncommercial use. **Commercial use requires a separate license** — see **[COMMERCIAL.md](COMMERCIAL.md)**.

## Contact

- Maintainer: **Ma K. Pray** ([@sshipanoo](https://github.com/sshipanoo)) · `mmakpray@gmail.com`
- Website: [https://saiyia.com](https://saiyia.com)
- X: [@saiyiaHQ](https://x.com/saiyiaHQ)
- Commercial / OEM: [COMMERCIAL.md](COMMERCIAL.md)
