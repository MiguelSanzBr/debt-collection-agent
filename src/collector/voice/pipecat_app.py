"""Pipecat wiring: transport audio -> STT -> VoiceSession -> TTS -> transport audio.

Needs `uv pip install pipecat-ai` (see docs/voz.md); never imported by the package or tests.
# shortcut: pipecat-ai is not in pyproject/uv.lock because it would change the core lock (it
# downgrades protobuf); this is an unexercised integration (no STT/TTS keys). Add the `voice`
# extra only when it is run for real.
# shortcut: not run against a real call; the tested core is VoiceSession + to_speech.
"""

from typing import Any

from collector.voice.session import VoiceSession


def build_pipeline(transport: Any, stt: Any, tts: Any, session: VoiceSession) -> Any:
    """`stt`/`tts` are Pipecat services (e.g. WhisperSTTService, PiperTTSService)."""
    from pipecat.frames.frames import Frame, TextFrame, TranscriptionFrame
    from pipecat.pipeline.pipeline import Pipeline
    from pipecat.processors.frame_processor import FrameDirection, FrameProcessor

    class VoiceTurnProcessor(FrameProcessor):  # type: ignore[misc]  # pipecat opcional, sem tipos
        """Turns each final transcription into the agent's speakable reply."""

        async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
            await super().process_frame(frame, direction)
            if isinstance(frame, TranscriptionFrame):
                await self.push_frame(TextFrame(await session.on_transcript(frame.text)))
            else:
                await self.push_frame(frame, direction)

    return Pipeline([transport.input(), stt, VoiceTurnProcessor(), tts, transport.output()])
