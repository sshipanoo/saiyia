"""Realtime (streaming) speech recognition used by the voice session pipeline.

Unlike WS /asr/stream (a protocol-agnostic byte relay), the voice pipeline has
to *understand* recognition results to know when the user finished a sentence,
so it needs an adapter per protocol. Interface:

    await asr.start(language_hints)      # open upstream, wait until ready
    await asr.send_audio(pcm_bytes)      # 16 kHz / 16-bit / mono / little-endian
    async for ev in asr.events(): ...    # ASREvent(text, final)
    await asr.close()

To add a provider: implement RealtimeASR and return it from get_realtime_asr().
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from typing import AsyncIterator, Protocol

import websockets

from app.config import Settings

logger = logging.getLogger("saiyia.realtime_asr")

INPUT_SAMPLE_RATE = 16000


@dataclass
class ASREvent:
    text: str
    final: bool


class RealtimeASR(Protocol):
    async def start(self, language_hints: list[str]) -> None: ...

    async def send_audio(self, chunk: bytes) -> None: ...

    def events(self) -> AsyncIterator[ASREvent]: ...

    async def close(self) -> None: ...


class RealtimeASRError(RuntimeError):
    pass


class DashScopeRealtimeASR:
    """DashScope paraformer-realtime-v2 over its duplex WebSocket protocol:
    run-task -> task-started -> binary PCM frames -> result-generated events
    (sentence_end marks a finished sentence) -> finish-task -> task-finished."""

    def __init__(self, url: str, auth_header: str, model: str = "paraformer-realtime-v2"):
        self.url = url
        self.auth_header = auth_header
        self.model = model
        self.task_id = uuid.uuid4().hex
        self._ws = None

    async def _connect(self):
        headers = {"Authorization": self.auth_header} if self.auth_header else {}
        try:
            return await websockets.connect(self.url, additional_headers=headers, max_size=None)
        except TypeError:
            return await websockets.connect(self.url, extra_headers=headers, max_size=None)

    async def start(self, language_hints: list[str]) -> None:
        self._ws = await self._connect()
        await self._ws.send(json.dumps({
            "header": {"action": "run-task", "task_id": self.task_id, "streaming": "duplex"},
            "payload": {
                "task_group": "audio", "task": "asr", "function": "recognition",
                "model": self.model,
                "parameters": {
                    "format": "pcm",
                    "sample_rate": INPUT_SAMPLE_RATE,
                    "punctuation_prediction_enabled": True,
                    "language_hints": language_hints,
                },
                "input": {},
            },
        }))
        # Wait for task-started before audio may flow
        async for msg in self._ws:
            if isinstance(msg, (bytes, bytearray)):
                continue
            header = json.loads(msg).get("header", {})
            ev = header.get("event")
            if ev == "task-started":
                return
            if ev == "task-failed":
                raise RealtimeASRError(header.get("error_message") or "ASR task failed")
        raise RealtimeASRError("ASR upstream closed before task-started")

    async def send_audio(self, chunk: bytes) -> None:
        if self._ws is not None and chunk:
            await self._ws.send(chunk)

    async def events(self) -> AsyncIterator[ASREvent]:
        if self._ws is None:
            return
        async for msg in self._ws:
            if isinstance(msg, (bytes, bytearray)):
                continue
            data = json.loads(msg)
            header = data.get("header", {})
            ev = header.get("event")
            if ev == "result-generated":
                sentence = (data.get("payload", {}).get("output", {}) or {}).get("sentence") or {}
                text = sentence.get("text") or ""
                yield ASREvent(text=text, final=bool(sentence.get("sentence_end")))
            elif ev == "task-failed":
                raise RealtimeASRError(header.get("error_message") or "ASR task failed")
            elif ev == "task-finished":
                return

    async def close(self) -> None:
        if self._ws is None:
            return
        try:
            await self._ws.send(json.dumps({
                "header": {"action": "finish-task", "task_id": self.task_id, "streaming": "duplex"},
                "payload": {"input": {}},
            }))
        except Exception:
            pass
        try:
            await self._ws.close()
        except Exception:
            pass
        self._ws = None


def get_realtime_asr(settings: Settings) -> RealtimeASR:
    """The pipeline speaks DashScope's realtime protocol at REALTIME_ASR_WS_URL
    (DashScope by default)."""
    auth = settings.realtime_asr_auth_header or (
        f"Bearer {settings.alibaba_api_key}" if settings.alibaba_api_key else ""
    )
    if not auth and settings.realtime_asr_ws_url.startswith("wss://dashscope"):
        raise ValueError("ALIBABA_API_KEY / REALTIME_ASR_AUTH_HEADER is not set")
    return DashScopeRealtimeASR(settings.realtime_asr_ws_url, auth, settings.realtime_asr_model)
