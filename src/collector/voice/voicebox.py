"""STT and TTS through Voicebox (voicebox.sh), over its OpenAI-compatible routes.

Another keyless, OpenAI-compatible audio server works by changing `VOICEBOX_URL` and the voice.
"""

from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import NamedTuple

import httpx2
from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from collector.settings import Settings

LANGUAGE = "pt"
TIMEOUT_S = 120  # the first call after Voicebox starts loads the model into memory


class VoiceUnavailable(Exception):
    """Voicebox did not answer."""


class VoiceFailed(Exception):
    """Voicebox answered with an error; its message says what to fix."""


class Voice(NamedTuple):
    transcribe: Callable[[bytes, str], Awaitable[str]]
    speak: Callable[[str], Awaitable[bytes]]


@contextmanager
def _errors(url: str) -> Iterator[None]:
    try:
        yield
    except APIConnectionError as e:
        raise VoiceUnavailable(f"Voicebox não respondeu em {url}") from e
    except APIStatusError as e:
        body = e.body
        message = body.get("message") if isinstance(body, dict) else None
        raise VoiceFailed(str(message or e.message)) from e


def voicebox(settings: Settings, http_client: httpx2.AsyncClient | None = None) -> Voice:
    url = settings.voicebox_url
    client = AsyncOpenAI(
        base_url=f"{url}/v1", api_key="voicebox", max_retries=0, timeout=TIMEOUT_S,
        http_client=http_client,
    )  # fmt: skip

    async def transcribe(audio: bytes, filename: str) -> str:
        with _errors(url):
            result = await client.audio.transcriptions.create(
                model=settings.voicebox_stt_model, file=(filename, audio), language=LANGUAGE
            )
        return result.text.strip()

    async def speak(text: str) -> bytes:
        with _errors(url):
            response = await client.audio.speech.create(
                model=settings.voicebox_tts_model, voice=settings.voicebox_voice, input=text,
                response_format="wav",
            )  # fmt: skip
        return response.content

    return Voice(transcribe, speak)
