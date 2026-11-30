# Integration guide: a whole voice conversation on one connection

English | [中文](voice-session.zh.md)

`WS /api/v1/voice/session` leaves the device two jobs: **push microphone PCM up, play the PCM that comes down**. Recognition, chat, synthesis, multi-turn context and barge-in all run on the server.

```
device ──PCM──▶ saiyia ──▶ realtime ASR ──sentence──▶ LLM (streaming) ──per sentence──▶ TTS ──PCM──▶ device
```

## 1. Get a device token

Once, from a laptop or provisioning app, create a device token with the user JWT and flash it (full flow: [curl walkthrough](../examples/curl_hardware_flow.md)):

```bash
curl -s -X POST "$BASE/auth/devices" \
  -H "Authorization: Bearer $USER_JWT" \
  -H 'Content-Type: application/json' \
  -d '{"name":"living-room-robot"}'
# returns saiyia_d_… — shown only once
```

## 2. Connect

```
wss://<your-gateway>/api/v1/voice/session?token=saiyia_d_…
```

An `Authorization: Bearer saiyia_d_…` header works too. Send `start` **within 10 seconds**:

```json
{
  "type": "start",
  "system_prompt": "You are Bean, a playful puppy. Keep answers short.",
  "voice": "alloy",
  "language_hints": ["en"],
  "barge_in": true
}
```

| Field | Required | Meaning |
|---|---|---|
| `system_prompt` | no | Persona, up to 4000 chars (`VOICE_MAX_SYSTEM_PROMPT_CHARS`); defaults to `VOICE_DEFAULT_SYSTEM_PROMPT` |
| `voice` | no | TTS voice, provider-specific (DashScope CosyVoice e.g. `longxiaochun_v2`, OpenAI e.g. `alloy`) |
| `language_hints` | no | Recognition language hints, default `["zh","en"]` |
| `barge_in` | no | Default `true`: the user speaking during an answer interrupts it. Set `false` on devices **without echo cancellation**, or the device's own speaker will interrupt itself |

The server answers:

```json
{"type":"ready","input_sample_rate":16000,"output_sample_rate":22050}
```

## 3. Upstream: microphone audio

After `ready`, keep sending **binary frames** of raw PCM: 16 kHz, 16-bit, mono, little-endian. Any frame size works; 20–100 ms (640–3200 bytes) is a good range — smaller means lower latency.

You don't detect end of speech yourself: the server ends a turn when recognition marks a sentence as finished.

## 4. Downstream: events and audio

| Event | Meaning | Device should |
|---|---|---|
| `{"type":"asr.partial","text"}` | interim recognition | optional: show it |
| `{"type":"asr.final","text","turn"}` | sentence finished, answering turn `turn` | optional: show "thinking" |
| `{"type":"reply.text","delta","turn"}` | answer text, incremental | optional: show it |
| `{"type":"tts.start","sample_rate","turn"}` | binary frames that follow are this turn's speech | configure playback at `sample_rate` (DashScope 22050, OpenAI 24000) |
| binary frame | 16-bit mono PCM | write straight to I2S / speaker |
| `{"type":"tts.end","turn"}` | all speech for this turn sent | drain the buffer, go back to listening |
| `{"type":"reply.done","text","turn"}` | full answer text | optional: log it |
| `{"type":"interrupted","turn"}` | turn was interrupted | **flush the playback buffer now** |
| `{"type":"error","code","message"}` | something failed | see below |

A typical turn:

```
asr.partial … asr.final → reply.text … → tts.start → <PCM> … → tts.end → reply.done
```

## 5. Interrupting

- **Automatic** (`barge_in: true`): if speech is recognized while answering, the server stops generating and synthesizing and sends `interrupted`.
- **Manual**: the device sends `{"type":"interrupt"}`, e.g. on a button press.
- On `interrupted`, drop any unplayed audio. Only sentences whose audio was **fully sent** are kept in the context, so the model knows where it was cut off.

## 6. Ending

Send `{"type":"stop"}` or just disconnect. A connection lasts at most `VOICE_SESSION_MAX_SECONDS` (default 600 s); then the server sends `session_time_limit` and closes. Reconnect to continue (context starts fresh).

## 7. Error and close codes

| `error.code` | Meaning |
|---|---|
| `bad_start` | first message wasn't a valid `start`, or didn't arrive within 10 s |
| `provider_not_configured` | gateway has no ASR or TTS provider key |
| `asr_unavailable` | couldn't reach the recognition service |
| `reply_failed` | this turn's chat or TTS failed — **the connection stays open**, speak again |
| `daily_quota_exceeded` | daily usage used up |
| `session_time_limit` | connection hit its time limit |
| `upstream_error` | recognition failed mid-session |

| WebSocket close code | Meaning |
|---|---|
| `1000` | normal end |
| `1008` | invalid `start` |
| `1011` | upstream error |
| `1013` | provider not configured |
| `4000` | connection time limit |
| `4001` | invalid token |
| `4008` | daily quota exceeded |

## 8. Usage accounting

Each connection counts 1 `asr_stream_sessions`; each turn counts 1 `chat_requests`; synthesized text counts toward `tts_chars`. Check with `GET /api/v1/auth/usage`.

## 9. Try it without firmware

Stream a 16 kHz mono WAV up and save the answer to `reply.pcm`:

```python
# pip install websockets
import asyncio, json, wave, websockets

URL = "ws://127.0.0.1:8000/api/v1/voice/session?token=saiyia_d_…"

async def main():
    async with websockets.connect(URL, max_size=None) as ws:
        await ws.send(json.dumps({"type": "start"}))
        print(await ws.recv())                       # ready
        with wave.open("question_16k_mono.wav") as w:
            pcm = w.readframes(w.getnframes())
        async def upload():
            for i in range(0, len(pcm), 3200):       # 100 ms per frame
                await ws.send(pcm[i:i + 3200])
                await asyncio.sleep(0.1)
            await ws.send(b"\x00" * 32000 * 2)        # 2 s of silence helps end the sentence
        asyncio.create_task(upload())
        with open("reply.pcm", "wb") as out:
            async for msg in ws:
                if isinstance(msg, bytes):
                    out.write(msg)
                    continue
                ev = json.loads(msg)
                print(ev)
                if ev["type"] in ("reply.done", "error"):
                    break
        await ws.send(json.dumps({"type": "stop"}))

asyncio.run(main())
```

Play it: `ffplay -f s16le -ar 22050 -ac 1 reply.pcm` (use the rate from `tts.start`).

## 10. ESP32 notes

- Use [ESP-SR](https://github.com/espressif/esp-sr) for wake word and echo cancellation (AEC); open the connection after wake-up. Only enable `barge_in` with AEC.
- Capture the I2S mic at 16 kHz and send frames as-is.
- On `tts.start`, set I2S output to its sample rate; on `interrupted`, clear the DMA buffer.
- Use `wss://` with certificate validation in production.

## Notes

- Realtime recognition speaks DashScope's realtime protocol (`REALTIME_ASR_WS_URL`); the model is `REALTIME_ASR_MODEL` (default `paraformer-realtime-v2`, `fun-asr-realtime` also works). Chat and TTS follow `CHAT_PROVIDER` / `TTS_PROVIDER`.
- Context lives only within the connection, capped at `VOICE_HISTORY_TURNS` (default 10) turns, and is discarded on disconnect; the server stores no conversation logs.
