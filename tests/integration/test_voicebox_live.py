import pytest

from collector.settings import Settings
from collector.voice.voicebox import voicebox

# Voicebox rodando (docker compose --profile voz up -d voicebox) com Whisper e Kokoro baixados


@pytest.mark.live
async def test_voicebox_speaks_and_hears_portuguese() -> None:
    voice = voicebox(Settings())
    wav = await voice.speak("Consigo pagar à vista na sexta-feira.")
    assert wav[:4] == b"RIFF"
    heard = (await voice.transcribe(wav, "voz.wav")).lower()
    assert "vista" in heard and "sexta" in heard
