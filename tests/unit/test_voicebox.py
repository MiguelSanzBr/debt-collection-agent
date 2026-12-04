import json

import httpx2
import pytest

from collector.settings import Settings
from collector.voice.voicebox import VoiceFailed, VoiceUnavailable, voicebox


def client(handler) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.MockTransport(handler))


async def test_transcribe_sends_portuguese_audio_to_whisper():
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={"text": "  quero pagar à vista  "})

    voice = voicebox(Settings(), client(handler))
    assert await voice.transcribe(b"RIFF-audio", "voz.webm") == "quero pagar à vista"
    request = seen[0]
    assert str(request.url) == "http://127.0.0.1:17493/v1/audio/transcriptions"
    body = request.content
    assert b'name="model"\r\n\r\nturbo' in body
    assert b'name="language"\r\n\r\npt' in body
    assert b'filename="voz.webm"' in body and b"RIFF-audio" in body


async def test_speak_returns_wav_in_the_configured_voice():
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, content=b"RIFFwav", headers={"content-type": "audio/wav"})

    voice = voicebox(Settings(voicebox_voice="kokoro:pm_alex"), client(handler))
    assert await voice.speak("oi") == b"RIFFwav"
    assert str(seen[0].url) == "http://127.0.0.1:17493/v1/audio/speech"
    assert json.loads(seen[0].content) == {
        "model": "tts-1", "voice": "kokoro:pm_alex", "input": "oi", "response_format": "wav",
    }  # fmt: skip


async def test_voicebox_error_keeps_its_message():
    def handler(request: httpx2.Request) -> httpx2.Response:
        error = {"message": "Whisper model 'turbo' is not downloaded yet.", "type": "x"}
        return httpx2.Response(400, json={"error": error})

    with pytest.raises(VoiceFailed, match="not downloaded yet"):
        await voicebox(Settings(), client(handler)).transcribe(b"a", "voz.wav")


async def test_voicebox_down_is_unavailable():
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("connection refused", request=request)

    with pytest.raises(VoiceUnavailable, match="127.0.0.1:17493"):
        await voicebox(Settings(), client(handler)).speak("oi")
