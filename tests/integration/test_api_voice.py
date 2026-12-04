from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from collector.api import create_app
from collector.bootstrap import build
from collector.settings import Settings
from collector.voice.voicebox import Voice, VoiceFailed, VoiceUnavailable

heard: list[object] = []
TRANSCRIPT = ["quero pagar à vista"]


async def transcribe(audio: bytes, filename: str) -> str:
    heard.append((audio, filename))
    return TRANSCRIPT[0]


async def speak(text: str) -> bytes:
    heard.append(text)
    return b"RIFFwav"


@pytest.fixture
async def client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    monkeypatch.setenv("SANDBOX_UI_ENABLED", "true")  # voz é do chat de teste
    heard.clear()
    TRANSCRIPT[0] = "quero pagar à vista"
    container = await build(Settings())
    app = create_app(replace(container, voice=Voice(transcribe, speak)))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c
    await container.engine.dispose()


def post_audio(client: httpx.AsyncClient, body: bytes, mime: str = "audio/webm;codecs=opus"):
    return client.post("/voice/transcribe", content=body, headers={"Content-Type": mime})


async def test_transcribe_returns_text_latency_and_metric(client) -> None:
    r = await post_audio(client, b"audio")
    assert r.status_code == 200
    assert r.json()["text"] == "quero pagar à vista" and r.json()["latency_ms"] >= 0
    assert heard == [(b"audio", "voz.webm")]
    metrics = (await client.get("/metrics")).text
    assert 'collector_voice_latency_seconds_count{stage="stt"}' in metrics


@pytest.mark.parametrize(
    ("mime", "filename"),
    [("audio/ogg;codecs=opus", "voz.ogg"), ("audio/mp4", "voz.m4a"), ("audio/wav", "voz.wav"),
     ("audio/mpeg", "voz.mp3")],
)  # fmt: skip
async def test_transcribe_names_the_file_by_content_type(client, mime, filename) -> None:
    assert (await post_audio(client, b"a", mime)).status_code == 200
    assert heard == [(b"a", filename)]


async def test_transcribe_rejects_bad_audio_before_voicebox(client) -> None:
    assert (await post_audio(client, b"a", "text/plain")).status_code == 415
    assert (await post_audio(client, b"")).status_code == 400
    assert (await post_audio(client, b"a" * (10 * 1024 * 1024 + 1))).status_code == 413
    assert heard == []


async def test_silence_is_not_sent_as_a_message(client) -> None:
    TRANSCRIPT[0] = ""
    r = await post_audio(client, b"silence")
    assert r.status_code == 422 and r.json()["detail"] == "Não entendi o áudio. Fale de novo."


async def test_voicebox_errors_reach_the_chat(client, monkeypatch: pytest.MonkeyPatch) -> None:
    container = client._transport.app.state.container  # type: ignore[attr-defined]

    async def down(*args: object) -> str:
        raise VoiceUnavailable("Voicebox não respondeu em http://127.0.0.1:17493")

    async def failed(*args: object) -> bytes:
        raise VoiceFailed("Whisper model 'turbo' is not downloaded yet.")

    monkeypatch.setattr(container, "voice", Voice(down, failed))
    r = await post_audio(client, b"a")
    assert r.status_code == 503 and "127.0.0.1:17493" in r.json()["detail"]
    r = await client.post("/voice/speak", json={"text": "oi"})
    assert r.status_code == 502 and r.json()["detail"] == (
        "Voicebox: Whisper model 'turbo' is not downloaded yet."
    )


async def test_speak_reads_amounts_in_words_and_returns_wav(client) -> None:
    r = await client.post("/voice/speak", json={"text": "Fica em R$ 50,00 em 2x."})
    assert r.status_code == 200 and r.headers["content-type"] == "audio/wav"
    assert r.content == b"RIFFwav" and int(r.headers["x-latency-ms"]) >= 0
    assert heard == ["Fica em cinquenta reais em duas vezes."]
    assert (await client.post("/voice/speak", json={"text": ""})).status_code == 422
