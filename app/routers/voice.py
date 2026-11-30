"""Voice session pipeline: one WebSocket does a whole spoken conversation.

    WS /api/v1/voice/session

The device streams microphone PCM up and plays PCM coming down; the server
runs realtime ASR -> streaming chat -> sentence-by-sentence streaming TTS for
every turn, keeps the conversation history, and supports barge-in (the user
starts talking while the assistant is still answering -> the answer is
cancelled and an `interrupted` event tells the device to flush playback).

Protocol (JSON text frames unless noted):

  client -> server
    {"type":"start", "system_prompt"?, "voice"?, "language_hints"?, "barge_in"?}
    <binary>  PCM 16 kHz / 16-bit / mono / little-endian, any frame size
    {"type":"interrupt"}       cancel the current answer
    {"type":"stop"}            end the session

  server -> client
    {"type":"ready", "input_sample_rate":16000, "output_sample_rate":N}
    {"type":"asr.partial", "text"}           still speaking
    {"type":"asr.final", "text", "turn"}     sentence finished, answering starts
    {"type":"reply.text", "delta", "turn"}   streamed answer text
    {"type":"tts.start", "sample_rate", "turn"}   PCM follows as binary frames
    <binary>  PCM, 16-bit / mono at tts.start's sample_rate
    {"type":"tts.end", "turn"}
    {"type":"reply.done", "text", "turn"}
    {"type":"interrupted", "turn"}           drop any buffered audio of that turn
    {"type":"error", "code", "message"}

Close codes: 4001 unauthorized, 4008 quota exceeded, 1008 bad start message,
1013 provider not configured, 4000 session time limit reached.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import AsyncIterator, Callable, Optional

import httpx
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from app.config import Settings, get_settings
from app.providers.chat import default_chat_model, resolve_chat_endpoint
from app.providers.realtime_asr import INPUT_SAMPLE_RATE, RealtimeASR, get_realtime_asr
from app.providers.tts import TTSProvider, default_tts_voice, get_tts_provider
from app.routers.proxy import _ws_authenticate
from app.usage import check_and_consume

router = APIRouter()
logger = logging.getLogger("saiyia.voice")

START_TIMEOUT_SECONDS = 10.0


# --- Replaceable building blocks (tests swap these for fakes) --------------

async def stream_chat(settings: Settings, messages: list[dict]) -> AsyncIterator[str]:
    """Streams assistant text deltas from the configured OpenAI-compatible
    chat endpoint."""
    endpoint = resolve_chat_endpoint(settings)
    payload = {"model": default_chat_model(settings), "messages": messages, "stream": True}
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
        async with client.stream(
            "POST",
            f"{endpoint.base_url}{endpoint.completions_path}",
            headers={"Authorization": f"Bearer {endpoint.api_key}", "Content-Type": "application/json"},
            json=payload,
        ) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread())[:300]
                raise RuntimeError(f"chat upstream {resp.status_code}: {body!r}")
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    return
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                for choice in chunk.get("choices") or []:
                    delta = (choice.get("delta") or {}).get("content")
                    if delta:
                        yield delta


async def consume_quota(settings: Settings, user_id: int, kind: str, amount: int = 1) -> None:
    """Raises HTTPException(429) when the daily quota is exhausted."""
    if not settings.quota_enabled:
        return
    from app.database import AsyncSessionLocal
    async with AsyncSessionLocal() as db:
        await check_and_consume(db, user_id, kind, amount, settings)


authenticate: Callable = _ws_authenticate
asr_factory: Callable[[Settings], RealtimeASR] = get_realtime_asr
tts_factory: Callable[[Settings], TTSProvider] = get_tts_provider
chat_streamer: Callable[[Settings, list[dict]], AsyncIterator[str]] = stream_chat
quota: Callable = consume_quota


# --- Sentence splitting -----------------------------------------------------

# CJK terminators end a sentence immediately; ASCII ones only when followed by
# whitespace, so "3.14" or "e.g." mid-stream aren't cut.
_SENTENCE_END = re.compile(r"[。！？；…\n]+|[.!?;]+(?=\s)")
_SOFT_BREAK = re.compile(r"[，、,：:]")
MAX_SENTENCE_CHARS = 120


def split_sentences(buffer: str) -> tuple[list[str], str]:
    """Returns (complete sentences, leftover). Very long runs without a
    terminator are cut at the last soft break so TTS can start early."""
    out: list[str] = []
    start = 0
    for m in _SENTENCE_END.finditer(buffer):
        piece = buffer[start:m.end()].strip()
        if piece:
            out.append(piece)
        start = m.end()
    rest = buffer[start:]
    if len(rest) > MAX_SENTENCE_CHARS:
        cut = None
        for m in _SOFT_BREAK.finditer(rest):
            cut = m.end()
        cut = cut or MAX_SENTENCE_CHARS
        if rest[:cut].strip():
            out.append(rest[:cut].strip())
        rest = rest[cut:]
    return out, rest


class _QuotaExceeded(Exception):
    def __init__(self, detail):
        super().__init__(str(detail))
        self.detail = detail


# --- Session ----------------------------------------------------------------

class VoiceSession:
    def __init__(self, ws: WebSocket, settings: Settings, user_id: int, asr: RealtimeASR,
                 tts: TTSProvider, system_prompt: str, voice: str, barge_in: bool):
        self.ws = ws
        self.settings = settings
        self.user_id = user_id
        self.asr = asr
        self.tts = tts
        self.system_prompt = system_prompt
        self.voice = voice
        self.barge_in = barge_in
        self.history: list[dict] = []
        self.turn = 0
        self.reply_task: Optional[asyncio.Task] = None
        self._send_lock = asyncio.Lock()
        self.quota_error: Optional[_QuotaExceeded] = None
        self.quota_hit = asyncio.Event()

    async def send_json(self, obj: dict) -> None:
        async with self._send_lock:
            await self.ws.send_text(json.dumps(obj, ensure_ascii=False))

    async def send_bytes(self, data: bytes) -> None:
        async with self._send_lock:
            await self.ws.send_bytes(data)

    def _reply_active(self) -> bool:
        return self.reply_task is not None and not self.reply_task.done()

    async def interrupt(self) -> None:
        if not self._reply_active():
            return
        task = self.reply_task
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        await self.send_json({"type": "interrupted", "turn": self.turn})

    async def _consume(self, kind: str, amount: int) -> None:
        try:
            await quota(self.settings, self.user_id, kind, amount)
        except HTTPException as exc:
            if exc.status_code == 429:
                raise _QuotaExceeded(exc.detail)
            raise

    def _messages(self, user_text: str) -> list[dict]:
        keep = max(self.settings.voice_history_turns, 0) * 2
        history = self.history[-keep:] if keep else []
        return [{"role": "system", "content": self.system_prompt}, *history,
                {"role": "user", "content": user_text}]

    async def _reply(self, turn: int, user_text: str) -> None:
        spoken: list[str] = []          # sentences whose audio was fully sent
        full_text: list[str] = []
        sentences: asyncio.Queue = asyncio.Queue()
        tts_started = False

        async def produce() -> None:
            buf = ""
            async for delta in chat_streamer(self.settings, self._messages(user_text)):
                full_text.append(delta)
                await self.send_json({"type": "reply.text", "delta": delta, "turn": turn})
                buf += delta
                done, buf = split_sentences(buf)
                for s in done:
                    await sentences.put(s)
            if buf.strip():
                await sentences.put(buf.strip())
            await sentences.put(None)

        async def speak() -> None:
            nonlocal tts_started
            while True:
                sentence = await sentences.get()
                if sentence is None:
                    return
                await self._consume("tts_chars", len(sentence))
                if not tts_started:
                    tts_started = True
                    await self.send_json({"type": "tts.start", "sample_rate": self.tts.sample_rate, "turn": turn})
                async for chunk in self.tts.synthesize_stream(sentence, self.voice):
                    if chunk:
                        await self.send_bytes(chunk)
                spoken.append(sentence)

        try:
            await self._consume("chat", 1)
            producer = asyncio.create_task(produce())
            speaker = asyncio.create_task(speak())
            try:
                await asyncio.gather(producer, speaker)
            finally:
                for t in (producer, speaker):
                    if not t.done():
                        t.cancel()
                await asyncio.gather(producer, speaker, return_exceptions=True)
            if tts_started:
                await self.send_json({"type": "tts.end", "turn": turn})
            await self.send_json({"type": "reply.done", "text": "".join(full_text), "turn": turn})
        except asyncio.CancelledError:
            raise
        except _QuotaExceeded as exc:
            self.quota_error = exc
            self.quota_hit.set()
            await self._send_error("daily_quota_exceeded", exc.detail)
        except Exception as exc:
            logger.warning("voice reply failed: user=%d %s", self.user_id, exc)
            await self._send_error("reply_failed", str(exc)[:200])
        finally:
            # Keep only what the user actually heard, so after a barge-in the
            # next turn's context matches the conversation as it happened.
            answer = "".join(spoken)
            self.history.append({"role": "user", "content": user_text})
            if answer:
                self.history.append({"role": "assistant", "content": answer})

    async def on_final(self, text: str) -> None:
        await self.interrupt()
        self.turn += 1
        await self.send_json({"type": "asr.final", "text": text, "turn": self.turn})
        self.reply_task = asyncio.create_task(self._reply(self.turn, text))

    async def asr_loop(self) -> None:
        async for ev in self.asr.events():
            text = (ev.text or "").strip()
            if not text:
                continue
            if ev.final:
                await self.on_final(text)
            else:
                if self.barge_in and self._reply_active():
                    await self.interrupt()
                await self.send_json({"type": "asr.partial", "text": text})
            if self.quota_error:
                return

    async def client_loop(self) -> None:
        while True:
            msg = await self.ws.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("bytes") is not None:
                await self.asr.send_audio(msg["bytes"])
            elif msg.get("text") is not None:
                try:
                    data = json.loads(msg["text"])
                except json.JSONDecodeError:
                    continue
                kind = data.get("type") if isinstance(data, dict) else None
                if kind == "interrupt":
                    await self.interrupt()
                elif kind == "stop":
                    return

    async def _send_error(self, code: str, message) -> None:
        try:
            await self.send_json({"type": "error", "code": code, "message": message})
        except Exception:
            pass  # client already gone

    async def quota_watch(self) -> None:
        await self.quota_hit.wait()


def _parse_start(raw: str, settings: Settings) -> dict:
    data = json.loads(raw)
    if not isinstance(data, dict) or data.get("type") != "start":
        raise ValueError('first message must be {"type":"start", ...}')
    prompt = data.get("system_prompt") or settings.voice_default_system_prompt
    if not isinstance(prompt, str) or len(prompt) > settings.voice_max_system_prompt_chars:
        raise ValueError(f"system_prompt must be a string of at most {settings.voice_max_system_prompt_chars} chars")
    hints = data.get("language_hints") or ["zh", "en"]
    if not isinstance(hints, list) or not all(isinstance(h, str) for h in hints):
        raise ValueError("language_hints must be a list of strings")
    voice = data.get("voice") or default_tts_voice(settings)
    if not isinstance(voice, str):
        raise ValueError("voice must be a string")
    return {"system_prompt": prompt, "language_hints": hints, "voice": voice,
            "barge_in": bool(data.get("barge_in", True))}


async def _close(ws: WebSocket, code: int, reason: str = "") -> None:
    try:
        await ws.close(code=code, reason=reason[:120])
    except Exception:
        pass


@router.websocket("/voice/session")
async def voice_session(ws: WebSocket):
    settings = get_settings()
    await ws.accept()

    user = await authenticate(ws)
    if not user:
        await _close(ws, 4001, "Unauthorized")
        return
    user_id = user.id

    try:
        await quota(settings, user_id, "asr_stream", 1)
    except HTTPException as exc:
        reason = "quota exceeded"
        if isinstance(exc.detail, dict):
            reason = str(exc.detail.get("error", reason))
        await _close(ws, 4008, reason)
        return

    try:
        first = await asyncio.wait_for(ws.receive(), timeout=START_TIMEOUT_SECONDS)
        if first["type"] == "websocket.disconnect":
            return
        if first.get("text") is None:
            raise ValueError('first message must be {"type":"start", ...}')
        opts = _parse_start(first["text"], settings)
    except (asyncio.TimeoutError, ValueError, json.JSONDecodeError) as exc:
        msg = "start message timeout" if isinstance(exc, asyncio.TimeoutError) else str(exc)
        try:
            await ws.send_text(json.dumps({"type": "error", "code": "bad_start", "message": msg}))
        except Exception:
            pass
        await _close(ws, 1008, "bad start")
        return

    try:
        asr = asr_factory(settings)
        tts = tts_factory(settings)
        if chat_streamer is stream_chat:
            resolve_chat_endpoint(settings)
    except ValueError as exc:
        await ws.send_text(json.dumps({"type": "error", "code": "provider_not_configured", "message": str(exc)}))
        await _close(ws, 1013, "provider not configured")
        return

    session = VoiceSession(ws, settings, user_id, asr, tts, opts["system_prompt"],
                           opts["voice"], opts["barge_in"])
    tasks: list[asyncio.Task] = []
    close_code, close_reason = 1000, ""
    try:
        try:
            await asr.start(opts["language_hints"])
        except Exception as exc:
            logger.warning("voice ASR start failed: user=%d %s", user_id, exc)
            await session.send_json({"type": "error", "code": "asr_unavailable", "message": str(exc)[:200]})
            close_code, close_reason = 1011, "asr unavailable"
            return

        await session.send_json({"type": "ready", "input_sample_rate": INPUT_SAMPLE_RATE,
                                 "output_sample_rate": tts.sample_rate})
        logger.info("voice session: user=%d started", user_id)

        tasks = [asyncio.create_task(session.client_loop()),
                 asyncio.create_task(session.asr_loop()),
                 asyncio.create_task(session.quota_watch())]
        done, _ = await asyncio.wait(tasks, timeout=settings.voice_session_max_seconds,
                                     return_when=asyncio.FIRST_COMPLETED)
        if not done:
            await session.send_json({"type": "error", "code": "session_time_limit",
                                     "message": f"session exceeded {settings.voice_session_max_seconds}s"})
            close_code, close_reason = 4000, "session time limit"
        elif session.quota_error:
            close_code, close_reason = 4008, "daily_quota_exceeded"
        else:
            for t in done:
                exc = t.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    logger.warning("voice session error: user=%d %s", user_id, exc)
                    try:
                        await session.send_json({"type": "error", "code": "upstream_error",
                                                 "message": str(exc)[:200]})
                    except Exception:
                        pass
                    close_code, close_reason = 1011, "upstream error"
    except WebSocketDisconnect:
        pass
    finally:
        if session.reply_task and not session.reply_task.done():
            session.reply_task.cancel()
        for t in tasks:
            if not t.done():
                t.cancel()
        pending = [t for t in [*tasks, session.reply_task] if t is not None]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        await asr.close()
        await _close(ws, close_code, close_reason)
        logger.info("voice session: user=%d ended (%d turns)", user_id, session.turn)
