# 对接文档：一条连接完成语音对话

[English](voice-session.md) | 中文

`WS /api/v1/voice/session` 让设备只做两件事：**把麦克风 PCM 推上来，把收到的 PCM 播出去**。识别、对话、合成、多轮上下文和打断都在服务端完成。

```
设备 ──PCM──▶ saiyia ──▶ 实时识别 ──整句──▶ 大模型（流式）──逐句──▶ 语音合成 ──PCM──▶ 设备
```

## 1. 准备设备 token

在电脑或配网 App 上，用账号 JWT 创建一次设备 token，烧进设备（详见 [curl 全流程](../examples/curl_hardware_flow.md)）：

```bash
curl -s -X POST "$BASE/auth/devices" \
  -H "Authorization: Bearer $USER_JWT" \
  -H 'Content-Type: application/json' \
  -d '{"name":"客厅机器人"}'
# 返回 saiyia_d_…，只显示一次
```

## 2. 建立连接

```
wss://<你的网关>/api/v1/voice/session?token=saiyia_d_…
```

也可以用请求头 `Authorization: Bearer saiyia_d_…`。连上后 **10 秒内** 必须发 `start`：

```json
{
  "type": "start",
  "system_prompt": "你是一只叫豆豆的小狗，说话简短可爱。",
  "voice": "longxiaochun_v2",
  "language_hints": ["zh", "en"],
  "barge_in": true
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `system_prompt` | 否 | 角色人设，最长 4000 字（`VOICE_MAX_SYSTEM_PROMPT_CHARS`）；不填用 `VOICE_DEFAULT_SYSTEM_PROMPT` |
| `voice` | 否 | 合成音色，取值看服务商（DashScope CosyVoice 如 `longxiaochun_v2`，OpenAI 如 `alloy`） |
| `language_hints` | 否 | 识别语种提示，默认 `["zh","en"]` |
| `barge_in` | 否 | 默认 `true`：回答过程中用户开口就打断。设备**没有回声消除**时建议设 `false`，否则自己播放的声音会把自己打断 |

服务端就绪后回：

```json
{"type":"ready","input_sample_rate":16000,"output_sample_rate":22050}
```

## 3. 上行：推麦克风音频

收到 `ready` 后，持续发送**二进制帧**：16 kHz、16-bit、单声道、小端序的裸 PCM。每帧大小不限，建议 20–100 ms（640–3200 字节），越小延迟越低。

不需要自己判断用户什么时候说完——服务端根据识别结果的句尾自动断句。

## 4. 下行：事件和音频

| 事件 | 含义 | 设备该做什么 |
|---|---|---|
| `{"type":"asr.partial","text"}` | 识别中的临时文字 | 可选：屏幕显示 |
| `{"type":"asr.final","text","turn"}` | 一句话说完，开始回答第 `turn` 轮 | 可选：显示“思考中” |
| `{"type":"reply.text","delta","turn"}` | 回答文字（增量） | 可选：屏幕显示 |
| `{"type":"tts.start","sample_rate","turn"}` | 后面的二进制帧是本轮语音 | 按 `sample_rate` 配置播放（DashScope 22050，OpenAI 24000） |
| 二进制帧 | 16-bit 单声道 PCM | 直接写入 I2S / 扬声器 |
| `{"type":"tts.end","turn"}` | 本轮语音发完 | 播完缓冲区后回到聆听状态 |
| `{"type":"reply.done","text","turn"}` | 本轮完整回答文字 | 可选：记录 |
| `{"type":"interrupted","turn"}` | 本轮被打断 | **立即清空播放缓冲区** |
| `{"type":"error","code","message"}` | 出错 | 见下表 |

一轮的典型顺序：

```
asr.partial … asr.final → reply.text … → tts.start → <PCM> … → tts.end → reply.done
```

## 5. 打断

- **自动**（`barge_in: true`）：回答期间识别到用户在说话，服务端停止生成和合成，发 `interrupted`。
- **手动**：设备发 `{"type":"interrupt"}`，比如按下按键时。
- 收到 `interrupted` 后清空还没播的音频。被打断的回答只把**已经完整发出语音的句子**记进上下文，下一轮模型知道自己说到了哪里。

## 6. 结束

设备发 `{"type":"stop"}` 或直接断开。单次连接最长 `VOICE_SESSION_MAX_SECONDS`（默认 600 秒），到时服务端发 `session_time_limit` 错误并关闭，设备重连即可（上下文会清空）。

## 7. 错误码与关闭码

| `error.code` | 说明 |
|---|---|
| `bad_start` | 首条消息不是合法的 `start`，或 10 秒内没发 |
| `provider_not_configured` | 网关没配置识别或合成服务商的 Key |
| `asr_unavailable` | 连不上识别服务 |
| `reply_failed` | 本轮对话或合成失败，**连接保持**，可以继续说下一句 |
| `daily_quota_exceeded` | 今日用量用完 |
| `session_time_limit` | 单次连接到达时长上限 |
| `upstream_error` | 识别服务中途出错 |

| WebSocket 关闭码 | 说明 |
|---|---|
| `1000` | 正常结束 |
| `1008` | `start` 不合法 |
| `1011` | 上游服务出错 |
| `1013` | 服务商未配置 |
| `4000` | 单次连接到时 |
| `4001` | token 无效 |
| `4008` | 今日用量用完 |

## 8. 用量计算

每次连接计 1 次 `asr_stream_sessions`，每轮计 1 次 `chat_requests`，合成按字数计 `tts_chars`。查询：`GET /api/v1/auth/usage`。

## 9. 不写固件先试一下

用 Python 把一个 16 kHz 单声道 WAV 推上去，回复存成 `reply.pcm`：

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
            for i in range(0, len(pcm), 3200):       # 100 ms 一帧
                await ws.send(pcm[i:i + 3200])
                await asyncio.sleep(0.1)
            await ws.send(b"\x00" * 32000 * 2)        # 2 秒静音，帮助断句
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

播放：`ffplay -f s16le -ar 22050 -ac 1 reply.pcm`（采样率以 `tts.start` 为准）。

## 10. ESP32 接入要点

- 用 [ESP-SR](https://github.com/espressif/esp-sr) 做唤醒词和回声消除（AEC），唤醒后再建立连接；有 AEC 才能放心开 `barge_in`。
- 上行用 I2S 麦克风 16 kHz 采集，直接发二进制帧。
- 下行收到 `tts.start` 后按其采样率配置 I2S 输出；收到 `interrupted` 时清空 DMA 缓冲。
- 生产环境用 `wss://` 并校验证书。

## 说明

- 实时识别使用 DashScope 实时识别协议（`REALTIME_ASR_WS_URL`），模型由 `REALTIME_ASR_MODEL` 指定（默认 `paraformer-realtime-v2`，也可用 `fun-asr-realtime`）。对话和合成跟随 `CHAT_PROVIDER` / `TTS_PROVIDER`。
- 上下文只保存在本次连接内，最多保留 `VOICE_HISTORY_TURNS`（默认 10）轮，断开即清空，服务端不存对话记录。
