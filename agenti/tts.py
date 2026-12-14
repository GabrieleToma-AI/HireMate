"""Modulo Voce (TTS) per HireMate — Stream 2.

Genera audio PCM16 mono a 24 kHz tramite ElevenLabs.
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
# PCM16 little-endian mono 24 kHz senza header: pronto per PlayReplyPCM16 di Unreal.
# pcm_44100 richiede il piano Pro; pcm_24000 e pcm_16000 sono disponibili sugli altri piani.
OUTPUT_FORMAT_PCM = "pcm_24000"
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
    file_pcm: Path,
    chiave: str,
    voice_id: str,
    modello: str,
) -> None:
    """Esegue la sintesi ElevenLabs su file PCM."""
    voice_url = quote(voice_id, safe="")  # evita URL strani da valori errati nel .env
    url = f"{ELEVENLABS_TTS_URL}/{voice_url}"

    async with httpx.AsyncClient(timeout=TIMEOUT_TTS_SECONDS) as client:
        risposta = await client.post(
            url,
            params={"output_format": OUTPUT_FORMAT_PCM},
            headers={"xi-api-key": chiave, "Content-Type": "application/json"},
            json={"text": testo, "model_id": modello},
        )

    risposta.raise_for_status()
    if not risposta.content:
        raise RuntimeError("Risposta audio vuota da ElevenLabs.")  # nessun file PCM vuoto

    file_pcm.parent.mkdir(parents=True, exist_ok=True)
    file_pcm.write_bytes(risposta.content)


async def genera_audio(
    testo: str,
    session_id: str,
    turn_id: str,
    base_dir: Path | None = None,
) -> tuple[str | None, list[dict]]:
    """Genera un file PCM16 per il client Unreal.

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
    file_pcm = root_audio / session_id / f"{turn_id}.pcm"

    try:
        await asyncio.wait_for(
            _sintetizza(
                testo_pulito,
                file_pcm,
                chiave,
                voice_id,
                modello,
            ),
            timeout=TIMEOUT_TTS_SECONDS,
        )
        audio_url = f"/static/audio/{session_id}/{turn_id}.pcm"
        return audio_url, []
    except Exception as exc:  # noqa: BLE001 - ripiego silenzioso garantito
        if isinstance(exc, httpx.HTTPStatusError):
            logger.warning("TTS fallback silenzioso attivato: errore HTTP %s", exc.response.status_code)
        else:
            logger.warning("TTS fallback silenzioso attivato: %s", type(exc).__name__)
        if file_pcm.exists():
            try:
                file_pcm.unlink()
            except OSError:
                pass
        return None, []
