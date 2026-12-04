from dataclasses import dataclass

import pytest

from collector.domain.phases import Phase
from collector.turn import TurnResult
from collector.voice.session import VoiceSession
from collector.voice.speech import to_speech


def test_amounts_are_spoken_in_words():
    assert to_speech("Total de R$ 1.234,56.") == (
        "Total de mil duzentos e trinta e quatro reais e cinquenta e seis centavos."
    )
    assert to_speech("R$ 1.038,00") == "mil e trinta e oito reais"
    assert to_speech("R$ 1,00") == "um real"
    assert to_speech("R$ 0,50") == "cinquenta centavos"
    assert to_speech("R$ 2.500.000,00") == "dois milhões e quinhentos mil reais"
    assert to_speech("R$ 100,00") == "cem reais"
    assert to_speech("R$ 101,00") == "cento e um reais"


def test_exact_millions_take_de():
    assert to_speech("R$ 1.000.000,00") == "um milhão de reais"
    assert to_speech("R$ 2.000.000,00") == "dois milhões de reais"
    assert to_speech("R$ 2.000.000,50") == "dois milhões de reais e cinquenta centavos"


def test_out_of_range_and_invalid_values_stay_as_written():
    assert to_speech("R$ 1.000.000.000,00") == "R$ 1.000.000.000,00"
    assert to_speech("vence 31/02/2026") == "vence 31/02/2026"


def test_installments_and_percent_spoken():
    assert to_speech("em 24x") == "em vinte e quatro vezes"
    assert to_speech("em 1x") == "em uma vez"
    assert to_speech("21x") == "vinte e uma vezes"
    assert to_speech("desconto de 45%") == "desconto de quarenta e cinco por cento"
    assert to_speech("Opção 1: à vista") == "Opção um: à vista"


def test_counts_of_feminine_nouns_agree_in_every_word():
    assert to_speech("em 201x") == "em duzentas e uma vezes"
    assert to_speech("em 101x") == "em cento e uma vezes"
    assert to_speech("2002x") == "duas mil e duas vezes"
    assert to_speech("2000002x") == "dois milhões e duas vezes"  # milhão não flexiona
    # número solto: o TTS lê o algarismo no masculino ("dois parcelas")
    assert to_speech("em 2 parcelas de R$ 10,00") == "em duas parcelas de dez reais"
    assert to_speech("Você ainda tem 1 tentativa.") == "Você ainda tem uma tentativa."
    assert to_speech("em 22 prestações") == "em vinte e duas prestações"
    assert to_speech("2 dias") == "2 dias"


def test_dates_spoken():
    assert to_speech("vence em 04/12/2026") == (
        "vence em quatro de dezembro de dois mil e vinte e seis"
    )
    assert to_speech("01/01/2027") == "primeiro de janeiro de dois mil e vinte e sete"


def test_pix_code_is_never_read_aloud():
    code = "00020126580014br.gov.bcb.pix0136abcdef12-3456"
    out = to_speech(f"Segue o pagamento.\nPix copia e cola: {code}\nObrigada!")
    assert code not in out and "00020126" not in out
    assert "o código Pix foi enviado por mensagem" in out
    assert "Obrigada!" in out


def test_cnpj_digits_are_not_read_aloud():
    # Ditado por voz, o CNPJ vira 14 números seguidos; o nome do credor basta na fala.
    text = "Falo em nome de Banco Exemplo (CNPJ 12.345.678/0001-90). Sua dívida"
    assert to_speech(text) == "Falo em nome de Banco Exemplo. Sua dívida"
    text = "Sua dívida é com a Loja Exemplo, CNPJ 12.345.678/0001-90. O valor"
    assert to_speech(text) == "Sua dívida é com a Loja Exemplo. O valor"


@dataclass
class FakeTurns:
    calls: list[tuple[str, str]]

    async def open(self, debtor_id):
        self.calls.append(("open", debtor_id))
        return TurnResult("c1", "Olá, aqui é a Ana.", Phase.IDENTIFICATION, "t", {})

    async def handle(self, conversation_id, text):
        self.calls.append((conversation_id, text))
        return TurnResult("c1", "Fica em R$ 50,00 em 2x.", Phase.NEGOTIATION, "t", {})


async def test_session_round_trip_with_fake_turn_service():
    turns = FakeTurns([])
    session = VoiceSession(turns, "d1")
    first = await session.on_transcript("oi")  # no start(): the greeting is not dropped
    assert first == "Olá, aqui é a Ana. Fica em cinquenta reais em duas vezes."
    assert await session.on_transcript("tudo bem") == "Fica em cinquenta reais em duas vezes."
    assert turns.calls == [("open", "d1"), ("c1", "oi"), ("c1", "tudo bem")]
    assert (await turns.handle("c1", "x")).reply == "Fica em R$ 50,00 em 2x."


async def test_session_audio_uses_injected_stt_and_tts():
    async def stt(audio: bytes) -> str:
        return audio.decode()

    async def tts(text: str) -> bytes:
        return text.encode()

    session = VoiceSession(FakeTurns([]), "d1", stt=stt, tts=tts)
    assert await session.start() == "Olá, aqui é a Ana."
    assert await session.on_audio(b"oi") == b"Fica em cinquenta reais em duas vezes."


async def test_session_refuses_when_conversation_cannot_open():
    class Closed(FakeTurns):
        async def open(self, debtor_id):
            return ["opted_out"]

    with pytest.raises(RuntimeError, match="opted_out"):
        await VoiceSession(Closed([]), "d1").on_transcript("oi")
