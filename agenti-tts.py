"""Modulo Voce (TTS + Visemi) per HireMate — Stream 2.

Genera audio MP3 ed eventi visema tramite Azure Cognitive Services Speech SDK.
In assenza di configurazione o in caso di errore/timeout applica un ripiego
silenzioso (`audioUrl=None`, `visemes=[]`) senza interrompere il colloquio.
"""

import asyncio
import logging
import os
from pathlib import Path

try:
    import azure.cognitiveservices.speech as speechsdk
except ImportError:  # SDK opzionale in ambienti offline/CI senza chiavi
    speechsdk = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)

STATIC_AUDIO_DIR = Path("static") / "audio"
DEFAULT_AZURE_VOICE = "it-IT-IsabellaNeural"
TIMEOUT_TTS_SECONDS = float(os.getenv("AZURE_SPEECH_TIMEOUT_SECONDS", "8.0"))
_VALORI_SEGNAPOSTO = {"", "segnaposto", "inserisci_la_tua_chiave_azure"}


def _configurazione_azure() -> tuple[str, str, str] | None:
    """Restituisce (key, region, voice) se configurati in modo valido, altrimenti None."""
    chiave = (os.getenv("AZURE_SPEECH_KEY") or "").strip()
    regione = (os.getenv("AZURE_SPEECH_REGION") or "").strip()
    voce = (os.getenv("AZURE_SPEECH_VOICE") or DEFAULT_AZURE_VOICE).strip() or DEFAULT_AZURE_VOICE

    if chiave in _VALORI_SEGNAPOSTO or regione in _VALORI_SEGNAPOSTO:
        return None
    return chiave, regione, voce


def _sintetizza_sincrono(
    testo: str,
    file_mp3: Path,
    chiave: str,
    regione: str,
    voce: str,
) -> list[dict]:
    """Esegue la sintesi Azure Speech su file MP3 e cattura i visemi (ms + visemeId)."""
    if speechsdk is None:
        raise RuntimeError("Pacchetto azure-cognitiveservices-speech non installato.")

    speech_config = speechsdk.SpeechConfig(subscription=chiave, region=regione)
    speech_config.speech_synthesis_voice_name = voce
    speech_config.set_speech_synthesis_output_format(
        speechsdk.SpeechSynthesisOutputFormat.Audio16Khz32KBitRateMonoMp3
    )

    file_mp3.parent.mkdir(parents=True, exist_ok=True)
    audio_config = speechsdk.audio.AudioOutputConfig(filename=str(file_mp3))
    synthesizer = speechsdk.SpeechSynthesizer(
        speech_config=speech_config,
        audio_config=audio_config,
    )

    visemi: list[dict] = []

    def _on_viseme(evt) -> None:
        # Azure fornisce audio_offset in tick da 100ns -> 1 ms = 10_000 tick
        tempo_ms = int(getattr(evt, "audio_offset", 0) // 10_000)
        viseme_id = int(getattr(evt, "viseme_id", 0))
        visemi.append({"time": tempo_ms, "visemeId": viseme_id})

    synthesizer.viseme_received.connect(_on_viseme)
    risultato = synthesizer.speak_text_async(testo).get()

    if risultato.reason != speechsdk.ResultReason.SynthesizingAudioCompleted:
        dettaglio = ""
        if risultato.reason == speechsdk.ResultReason.Canceled:
            cancellazione = speechsdk.SpeechSynthesisCancellationDetails(risultato)
            dettaglio = f" ({cancellazione.reason}: {cancellazione.error_details})"
        raise RuntimeError(f"Sintesi Azure non completata: {risultato.reason}{dettaglio}")

    return visemi


async def genera_audio(
    testo: str,
    session_id: str,
    turn_id: str,
    base_dir: Path | None = None,
) -> tuple[str | None, list[dict]]:
    """Genera file MP3 e lista visemi per Unity.

    Restituisce `(audioUrl, visemes)`.
    In caso di chiavi mancanti, timeout o errore del servizio restituisce `(None, [])`.
    """
    testo_pulito = (testo or "").strip()
    if not testo_pulito:
        return None, []

    config = _configurazione_azure()
    if config is None:
        logger.info("TTS Azure non configurato: attivo ripiego silenzioso.")
        return None, []

    chiave, regione, voce = config
    root_audio = base_dir if base_dir is not None else STATIC_AUDIO_DIR
    file_mp3 = root_audio / session_id / f"{turn_id}.mp3"

    try:
        visemi = await asyncio.wait_for(
            asyncio.to_thread(
                _sintetizza_sincrono,
                testo_pulito,
                file_mp3,
                chiave,
                regione,
                voce,
            ),
            timeout=TIMEOUT_TTS_SECONDS,
        )
        audio_url = f"/static/audio/{session_id}/{turn_id}.mp3"
        return audio_url, visemi
    except Exception as exc:  # noqa: BLE001 - ripiego silenzioso garantito
        logger.warning("TTS fallback silenzioso attivato: %s", exc)
        if file_mp3.exists():
            try:
                file_mp3.unlink()
            except OSError:
                pass
        return None, []