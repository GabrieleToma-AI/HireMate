"""Trascrizione vocale (STT) per HireMate tramite ElevenLabs.

Riceve PCM16 mono little-endian, lo incapsula in WAV in memoria e restituisce
il testo trascritto. Audio, testo e segreti non vengono salvati o registrati.
"""

import asyncio
import io
import logging
import os
import wave

import httpx

logger = logging.getLogger(__name__)

ELEVENLABS_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
DEFAULT_ELEVENLABS_STT_MODEL = "scribe_v2"
TIMEOUT_STT_SECONDS = float(os.getenv("ELEVENLABS_STT_TIMEOUT_SECONDS", "30.0"))
_VALORI_SEGNAPOSTO = {"", "segnaposto", "inserisci_la_tua_chiave_elevenlabs_stt", "inserisci_la_tua_chiave_elevenlabs"}


class STTError(Exception):
    """Errore controllato del servizio di trascrizione."""


def _configurazione_elevenlabs() -> tuple[str, str] | None:
    """Restituisce (key, model_id) se la chiave è configurata, altrimenti None."""
    chiave = (os.getenv("ELEVENLABS_STT_API_KEY") or "").strip()
    if chiave in _VALORI_SEGNAPOSTO:
        return None

    modello = (os.getenv("ELEVENLABS_STT_MODEL_ID") or "").strip()
    if not modello or modello in _VALORI_SEGNAPOSTO:
        modello = DEFAULT_ELEVENLABS_STT_MODEL
    return chiave, modello


def _pcm16_in_wav(pcm_audio: bytes, sample_rate: int) -> bytes:
    """Incapsula PCM16 mono little-endian in un file WAV in memoria."""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm_audio)
    return output.getvalue()


async def trascrivi_pcm(pcm_audio: bytes, sample_rate: int) -> str:
    """Trascrive PCM16 mono little-endian e restituisce il testo."""
    config = _configurazione_elevenlabs()
    if config is None:
        logger.info("STT ElevenLabs non configurato.")
        raise STTError("Servizio STT non disponibile.") from None

    chiave, modello = config
    wav_audio = _pcm16_in_wav(pcm_audio, sample_rate)

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_STT_SECONDS) as client:
            risposta = await asyncio.wait_for(
                client.post(
                    ELEVENLABS_STT_URL,
                    headers={"xi-api-key": chiave},
                    data={"model_id": modello, "language_code": "it"},
                    files={"file": ("audio.wav", wav_audio, "audio/wav")},
                ),
                timeout=TIMEOUT_STT_SECONDS,
            )
        risposta.raise_for_status()
    except httpx.HTTPStatusError as exc:
        logger.warning("STT errore HTTP %s", exc.response.status_code)
        raise STTError("Servizio STT non disponibile.") from None
    except Exception as exc:  # noqa: BLE001 - errore esterno controllato, senza dettagli sensibili
        logger.warning("STT errore %s", type(exc).__name__)
        raise STTError("Servizio STT non disponibile.") from None

    try:
        payload = risposta.json()
        testo = payload.get("text") if isinstance(payload, dict) else None
    except ValueError as exc:
        logger.warning("STT errore %s", type(exc).__name__)
        raise STTError("Servizio STT non disponibile.") from None

    if not isinstance(testo, str):
        logger.warning("STT errore RispostaNonValida")
        raise STTError("Servizio STT non disponibile.") from None
    return testo
