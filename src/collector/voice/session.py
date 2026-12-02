from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from collector.voice.speech import to_speech

STT = Callable[[bytes], Awaitable[str]]
TTS = Callable[[str], Awaitable[bytes]]


class Turns(Protocol):
    async def open(self, debtor_id: str) -> Any: ...
    async def handle(self, conversation_id: str, text: str) -> Any: ...


class VoiceSession:
    """One phone call: transcript in, speakable text out, over the same TurnService."""

    def __init__(
        self, turns: Turns, debtor_id: str, stt: STT | None = None, tts: TTS | None = None
    ) -> None:
        self.turns = turns
        self.debtor_id = debtor_id
        self.stt = stt
        self.tts = tts
        self.conversation_id: str | None = None

    async def start(self) -> str:
        """Open the conversation and return the spoken greeting."""
        result = await self.turns.open(self.debtor_id)
        if isinstance(result, list):
            raise RuntimeError(f"conversation not opened: {', '.join(result)}")
        self.conversation_id = result.conversation_id
        return to_speech(result.reply)

    async def on_transcript(self, text: str) -> str:
        """The first call without start() opens the call and says the greeting before the reply."""
        greeting = "" if self.conversation_id else await self.start() + " "
        assert self.conversation_id is not None
        result = await self.turns.handle(self.conversation_id, text)
        return greeting + to_speech(result.reply)

    async def on_audio(self, audio: bytes) -> bytes:
        if self.stt is None or self.tts is None:
            raise RuntimeError("stt and tts are required for audio")
        return await self.tts(await self.on_transcript(await self.stt(audio)))
