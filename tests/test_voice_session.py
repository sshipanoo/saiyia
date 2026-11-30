"""Voice session pipeline tests with fake ASR / chat / TTS (no DB, no network)."""
from __future__ import annotations

import asyncio
import json
import os
from types import SimpleNamespace

os.environ.setdefault("SECRET_KEY", "unit-test-secret-key-32chars-min!!")
os.environ.setdefault("DEBUG", "true")
os.environ.setdefault("QUOTA_ENABLED", "false")

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.providers.realtime_asr import ASREvent
from app.routers import voice


# --- fakes ------------------------------------------------------------------

class FakeASR:
    """Audio frames are commands: b"partial:text" or b"final:text"."""

    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue()
        self.started_with = None
        self.closed = False

    async def start(self, language_hints):
        self.started_with = language_hints

    async def send_audio(self, chunk: bytes):
        kind, _, text = chunk.decode().partition(":")
        await self.queue.put(ASREvent(text=text, final=(kind == "final")))

    async def events(self):
        while True:
            yield await self.queue.get()

    async def close(self):
        self.closed = True


class FakeTTS:
    sample_rate = 22050

    def __init__(self, delay: float = 0.0):
        self.delay = delay
        self.spoken: list[str] = []

    async def synthesize_stream(self, text, voice):
        self.spoken.append(text)
        for i in range(3):
            if self.delay:
                await asyncio.sleep(self.delay)
            yield f"pcm[{text}#{i}]".encode()


def make_chat(chunks, delay: float = 0.0, seen: list | None = None):
    async def _chat(settings, messages):
        if seen is not None:
            seen.append(messages)
        for c in chunks:
            if delay:
                await asyncio.sleep(delay)
            yield c
    return _chat


@pytest.fixture
def setup(monkeypatch):
    state = SimpleNamespace(asr=FakeASR(), tts=FakeTTS(), quota_calls=[], quota_limit={}, seen=[])

    async def fake_auth(ws):
        token = ws.query_params.get("token")
        return SimpleNamespace(id=7) if token == "good" else None

    async def fake_quota(settings, user_id, kind, amount=1):
        state.quota_calls.append((kind, amount))
        used = sum(a for k, a in state.quota_calls if k == kind)
        if kind in state.quota_limit and used > state.quota_limit[kind]:
            raise HTTPException(status_code=429, detail={"error": "daily_quota_exceeded", "kind": kind})

    monkeypatch.setattr(voice, "authenticate", fake_auth)
    monkeypatch.setattr(voice, "quota", fake_quota)
    monkeypatch.setattr(voice, "asr_factory", lambda s: state.asr)
    monkeypatch.setattr(voice, "tts_factory", lambda s: state.tts)
    monkeypatch.setattr(voice, "chat_streamer", make_chat(["你好！", "今天天气", "不错。"], seen=state.seen))

    app = FastAPI()
    app.include_router(voice.router, prefix="/api/v1")
    state.client = TestClient(app)
    return state


def say(ws, command: str):
    """Sends a fake-ASR command as an audio frame."""
    ws.send_bytes(command.encode())


def recv_until(ws, kind, limit=200):
    """Collects frames until a JSON event of `kind`; returns (events, audio)."""
    events, audio = [], []
    for _ in range(limit):
        msg = ws.receive()
        if msg.get("bytes") is not None:
            audio.append(msg["bytes"])
            continue
        ev = json.loads(msg["text"])
        events.append(ev)
        if ev["type"] == kind:
            return events, audio
    raise AssertionError(f"no {kind} event; got {events}")


# --- tests ------------------------------------------------------------------

def test_split_sentences():
    done, rest = voice.split_sentences("你好！今天天气不错。明天")
    assert done == ["你好！", "今天天气不错。"] and rest == "明天"
    done, rest = voice.split_sentences("Pi is 3.14 today. Next")
    assert done == ["Pi is 3.14 today."] and rest == " Next"
    done, rest = voice.split_sentences("a" * 100 + "，" + "b" * 30)
    assert done == ["a" * 100 + "，"] and rest == "b" * 30


def test_full_turn(setup):
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "start", "language_hints": ["en"], "system_prompt": "be brief"}))
        ready = json.loads(ws.receive_text())
        assert ready == {"type": "ready", "input_sample_rate": 16000, "output_sample_rate": 22050}
        assert setup.asr.started_with == ["en"]

        say(ws, "partial:hel")
        say(ws, "final:hello")
        events, audio = recv_until(ws, "reply.done")

        types = [e["type"] for e in events]
        assert types[0] == "asr.partial"
        assert {"type": "asr.final", "text": "hello", "turn": 1} in events
        assert "tts.start" in types and types.index("tts.start") < types.index("tts.end")
        assert events[-1] == {"type": "reply.done", "text": "你好！今天天气不错。", "turn": 1}
        assert setup.tts.spoken == ["你好！", "今天天气不错。"]
        assert audio[0] == "pcm[你好！#0]".encode() and len(audio) == 6

        # second turn carries history
        say(ws, "final:again")
        recv_until(ws, "reply.done")
        msgs = setup.seen[-1]
        assert msgs[0] == {"role": "system", "content": "be brief"}
        assert msgs[1:] == [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "你好！今天天气不错。"},
            {"role": "user", "content": "again"},
        ]
        ws.send_text(json.dumps({"type": "stop"}))
        with pytest.raises(WebSocketDisconnect) as exc:
            for _ in range(50):
                ws.receive_text()
        assert exc.value.code == 1000
    kinds = [k for k, _ in setup.quota_calls]
    assert kinds.count("asr_stream") == 1 and kinds.count("chat") == 2
    assert ("tts_chars", 3) in setup.quota_calls  # len("你好！")
    assert setup.asr.closed


def test_barge_in_interrupts_reply(setup, monkeypatch):
    monkeypatch.setattr(voice, "chat_streamer", make_chat(["第一句。"] + ["很长的回答。"] * 20, delay=0.02))
    setup.tts.delay = 0.02
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "start"}))
        ws.receive_text()
        say(ws, "final:讲个故事")
        recv_until(ws, "tts.start")
        say(ws, "partial:等一下")  # user talks over the answer
        events, _ = recv_until(ws, "interrupted")
        assert events[-1] == {"type": "interrupted", "turn": 1}
        assert "reply.done" not in [e["type"] for e in events]
        events, _ = recv_until(ws, "asr.partial")

        say(ws, "final:等一下")
        events, _ = recv_until(ws, "asr.final")
        assert events[-1]["turn"] == 2
        ws.send_text(json.dumps({"type": "interrupt"}))
        recv_until(ws, "interrupted")
        ws.send_text(json.dumps({"type": "stop"}))


def test_barge_in_can_be_disabled(setup, monkeypatch):
    monkeypatch.setattr(voice, "chat_streamer", make_chat(["一。", "二。"], delay=0.02))
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "start", "barge_in": False}))
        ws.receive_text()
        say(ws, "final:hi")
        recv_until(ws, "asr.final")
        say(ws, "partial:noise")
        events, _ = recv_until(ws, "reply.done")
        assert "interrupted" not in [e["type"] for e in events]
        ws.send_text(json.dumps({"type": "stop"}))


def test_unauthorized(setup):
    with setup.client.websocket_connect("/api/v1/voice/session?token=bad") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4001


def test_session_quota_exceeded(setup):
    setup.quota_limit["asr_stream"] = 0
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 4008


def test_chat_quota_exceeded_mid_session(setup):
    setup.quota_limit["chat"] = 1
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "start"}))
        ws.receive_text()
        say(ws, "final:one")
        recv_until(ws, "reply.done")
        say(ws, "final:two")
        events, _ = recv_until(ws, "error")
        assert events[-1]["code"] == "daily_quota_exceeded"
        with pytest.raises(WebSocketDisconnect) as exc:
            for _ in range(50):
                ws.receive_text()
    assert exc.value.code == 4008


def test_bad_start_message(setup):
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "hello"}))
        err = json.loads(ws.receive_text())
        assert err["code"] == "bad_start"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1008


def test_provider_not_configured(setup, monkeypatch):
    def boom(settings):
        raise ValueError("ALIBABA_API_KEY is not set")
    monkeypatch.setattr(voice, "asr_factory", boom)
    with setup.client.websocket_connect("/api/v1/voice/session?token=good") as ws:
        ws.send_text(json.dumps({"type": "start"}))
        err = json.loads(ws.receive_text())
        assert err["code"] == "provider_not_configured"
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1013
