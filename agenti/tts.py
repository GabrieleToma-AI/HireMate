"""Modulo Voce (TTS) per HireMate — Stream 2.

Genera audio MP3 tramite ElevenLabs.
In assenza di configurazione o in caso di errore/timeout applica un ripiego
silenzioso (`audioUrl=None`, `visemes=[]`) senza interrompere il colloquio.

I visemi non sono prodotti da ElevenLabs: `visemes` restituisce sempre `[]`.
"""

import asyncio
import logging
import os
from pathlib import Path
from urllib.parse import quote

import httpx

logger = logging.getLogger(__name__)

STATIC_AUDIO_DIR = Path("static") / "audio"
ELEVENLABS_TTS_URL = "https://api.elevenlabs.io/v1/text-to-speech"
DEFAULT_ELEVENLABS_MODEL = "eleven_multilingual_v2"
OUTPUT_FORMAT_MP3 = "mp3_44100_128"
TIMEOUT_TTS_SECONDS = float(os.getenv("ELEVENLABS_TIMEOUT_SECONDS", "8.0"))
_VALORI_SEGNAPOSTO = {"", "segnaposto", "inserisci_la_tua_chiave_elevenlabs"}


def _configurazione_elevenlabs() -> tuple[str, str, str] | None:
    """Restituisce (key, voice_id, model_id) se configurati in modo valido, altrimenti None."""
    chiave = (os.getenv("ELEVENLABS_API_KEY") or "").strip()
    voice_id = (os.getenv("ELEVENLABS_VOICE_ID") or "").strip()
    modello = (os.getenv("ELEVENLABS_MODEL_ID") or DEFAULT_ELEVENLABS_MODEL).strip() or DEFAULT_ELEVENLABS_MODEL

    if chiave in _VALORI_SEGNAPOSTO or voice_id in _VALORI_SEGNAPOSTO:
        return None
    return chiave, voice_id, modello


async def _sintetizza(
    testo: str,
    file_mp3: Path,
    chiave: str,
    voice_id: str,
    modello: str,
) -> None:
    """Esegue la sintesi ElevenLabs su file MP3."""
    voice_url = quote(voice_id, safe="")  # evita URL strani da valori errati nel .env
    url = f"{ELEVENLABS_TTS_URL}/{voice_url}"

    async with httpx.AsyncClient(timeout=TIMEOUT_TTS_SECONDS) as client:
        risposta = await client.post(
            url,
            params={"output_format": OUTPUT_FORMAT_MP3},
            headers={"xi-api-key": chiave, "Content-Type": "application/json"},
            json={"text": testo, "model_id": modello},
        )

    risposta.raise_for_status()
    if not risposta.content:
        raise RuntimeError("Risposta audio vuota da ElevenLabs.")  # nessun file MP3 vuoto

    file_mp3.parent.mkdir(parents=True, exist_ok=True)
    file_mp3.write_bytes(risposta.content)


async def genera_audio(
    testo: str,
    session_id: str,
    turn_id: str,
    base_dir: Path | None = None,
) -> tuple[str | None, list[dict]]:
    """Genera file MP3 per Unity.

    Restituisce `(audioUrl, visemes)`; `visemes` è sempre `[]`.
    In caso di chiavi mancanti, timeout o errore del servizio restituisce `(None, [])`.
    """
    testo_pulito = (testo or "").strip()
    if not testo_pulito:
        return None, []

    config = _configurazione_elevenlabs()
    if config is None:
        logger.info("TTS ElevenLabs non configurato: attivo ripiego silenzioso.")
        return None, []

    chiave, voice_id, modello = config
    root_audio = base_dir if base_dir is not None else STATIC_AUDIO_DIR
    file_mp3 = root_audio / session_id / f"{turn_id}.mp3"

    try:
        await asyncio.wait_for(
            _sintetizza(
                testo_pulito,
                file_mp3,
                chiave,
                voice_id,
                modello,
            ),
            timeout=TIMEOUT_TTS_SECONDS,
        )
        audio_url = f"/static/audio/{session_id}/{turn_id}.mp3"
        return audio_url, []
    except Exception as exc:  # noqa: BLE001 - ripiego silenzioso garantito
        if isinstance(exc, httpx.HTTPStatusError):
            logger.warning("TTS fallback silenzioso attivato: errore HTTP %s", exc.response.status_code)
        else:
            logger.warning("TTS fallback silenzioso attivato: %s", type(exc).__name__)
        if file_mp3.exists():
            try:
                file_mp3.unlink()
            except OSError:
                pass
        return None, []
