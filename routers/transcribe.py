"""Trascrizione vocale autenticata per HireMate — POST /api/session/transcribe."""

import logging
import time
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Request

from agenti.stt import STTError, trascrivi_pcm
from routers.sessions import get_session_db
from routers.users import _utente_auth

logger = logging.getLogger(__name__)

router = APIRouter()

MAX_TRANSCRIBE_BYTES = 4 * 1024 * 1024
MAX_TRANSCRIBE_SECONDS = 30.0
MIN_TRANSCRIBE_SECONDS = 0.1
FREQUENZE_AMMESSE = {8000, 16000, 24000, 44100, 48000}
CONTENT_TYPE_PCM = "application/octet-stream"

RATE_LIMIT_RICHIESTE = 20
RATE_LIMIT_FINESTRA_SECONDI = 60.0
_richieste_utente: dict[str, list[float]] = {}


def _errore(status_code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail=detail)


def _richiesta_consentita(user_id: str) -> bool:
    """Sliding window in-memory: 20 richieste per minuto per utente."""
    ora = time.monotonic()
    inizio_finestra = ora - RATE_LIMIT_FINESTRA_SECONDI
    precedenti = [t for t in _richieste_utente.get(user_id, []) if t > inizio_finestra]
    if len(precedenti) >= RATE_LIMIT_RICHIESTE:
        _richieste_utente[user_id] = precedenti
        return False
    precedenti.append(ora)
    _richieste_utente[user_id] = precedenti
    return True


async def _leggi_pcm_limitato(request: Request, max_bytes: int) -> bytes:
    """Legge il corpo a pezzi e interrompe con 413 oltre il limite di dimensione."""
    pezzi: list[bytes] = []
    dimensione_totale = 0
    async for pezzo in request.stream():
        if not pezzo:
            continue
        dimensione_totale += len(pezzo)
        if dimensione_totale > max_bytes:
            raise HTTPException(status_code=413, detail="Audio troppo grande.")
        pezzi.append(pezzo)
    return b"".join(pezzi)


@router.post("/transcribe")
async def transcribe(
    request: Request,
    session_id: UUID,
    sample_rate: int,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    """Trascrive audio PCM16 mono little-endian inviato in corpo binario."""
    utente = _utente_auth(authorization)
    user_id = str(utente["sub"])
    session_id_str = str(session_id)

    if sample_rate not in FREQUENZE_AMMESSE:
        raise _errore(422, "sample_rate non ammesso.")

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != CONTENT_TYPE_PCM:
        raise _errore(422, "Content-Type deve essere application/octet-stream.")

    content_length = request.headers.get("content-length")
    if content_length:
        try:
            dimensione_dichiarata = int(content_length)
        except ValueError as exc:
            raise _errore(422, "Content-Length non valido.") from exc
        if dimensione_dichiarata > MAX_TRANSCRIBE_BYTES:
            raise _errore(413, "Audio troppo grande.")
        if dimensione_dichiarata < 0:
            raise _errore(422, "Content-Length non valido.")

    pcm_audio = await _leggi_pcm_limitato(request, MAX_TRANSCRIBE_BYTES)
    dimensione = len(pcm_audio)
    if dimensione == 0:
        raise _errore(422, "Audio vuoto.")
    if dimensione % 2:
        raise _errore(422, "Audio PCM16 con numero di byte dispari.")
    if dimensione > MAX_TRANSCRIBE_BYTES:
        raise _errore(413, "Audio troppo grande.")

    durata_secondi = dimensione / (sample_rate * 2)
    if durata_secondi < MIN_TRANSCRIBE_SECONDS:
        raise _errore(422, "Audio troppo breve.")
    if durata_secondi > MAX_TRANSCRIBE_SECONDS:
        raise _errore(413, "Audio troppo lungo.")

    sessione = get_session_db().get_session(session_id_str)
    if sessione is None or str(sessione.get("user_id") or "") != user_id:
        raise _errore(404, "Sessione non trovata.")

    if not _richiesta_consentita(user_id):
        raise HTTPException(
            status_code=429,
            detail="Troppe richieste, riprova più tardi.",
            headers={"Retry-After": str(int(RATE_LIMIT_FINESTRA_SECONDI))},
        )

    try:
        testo = await trascrivi_pcm(pcm_audio, sample_rate)
    except STTError as exc:
        logger.warning("STT servizio non disponibile.")
        raise _errore(503, "Servizio STT non disponibile, riprova.") from exc

    return {"text": testo}
