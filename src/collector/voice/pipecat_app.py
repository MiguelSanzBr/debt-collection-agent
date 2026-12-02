"""Pipecat wiring: transport audio -> STT -> VoiceSession -> TTS -> transport audio.

Needs the optional group (`uv sync --extra voice`) and is never imported by the package or tests.
# shortcut: not exercised against a real call (no STT/TTS keys here); the tested core is
# VoiceSession + to_speech. Run it once with real services before relying on it.
"""

from pipecat.frames.frames import Frame, TextFrame, TranscriptionFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

from collector.voice.session import VoiceSession


class VoiceTurnProcessor(FrameProcessor):
    """Turns each final transcription into the agent's speakable reply."""

    def __init__(self, session: VoiceSession) -> None:
        super().__init__()
        self.session = session

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            await self.push_frame(TextFrame(await self.session.on_transcript(frame.text)))
        else:
            await self.push_frame(frame, direction)


def build_pipeline(transport, stt, tts, session: VoiceSession) -> Pipeline:  # type: ignore[no-untyped-def]
    """`stt`/`tts` are Pipecat services (e.g. WhisperSTTService, PiperTTSService)."""
    return Pipeline([transport.input(), stt, VoiceTurnProcessor(session), tts, transport.output()])
