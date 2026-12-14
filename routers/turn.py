"""Router dei turni del colloquio — POST /api/session/turn (Stream 2)."""

import logging
from uuid import uuid4

from fastapi import APIRouter, HTTPException

from agenti.evaluator import valuta_risposta
from agenti.interviewer import genera_domanda
from agenti.llm import LLMError
from agenti.tts import genera_audio
from corsi import CorsoNonValidoError
from routers.sessions import (
    DOMANDE_PER_COLLOQUIO,
    TurnRequest,
    TurnResponse,
    ValutazioneCompleta,
    get_session_db,
)

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post("/turn", response_model=TurnResponse)
async def process_turn(request: TurnRequest):
    """Valuta la risposta dello studente, salva il turno e genera la domanda successiva."""
    try:
        db = get_session_db()
        turni_db = db.get_turns(request.sessionId) if request.sessionId else []

        # Storico precedente: fonte server se presente nel DB, altrimenti payload client
        if turni_db:
            storico_precedente = [
                {
                    "domanda": t.get("domanda", ""),
                    "trascrizione": t.get("trascrizione", ""),
                }
                for t in turni_db
            ]
        else:
            storico_precedente = [t.model_dump() for t in request.cronologia]

        numero_turno = len(storico_precedente) + 1
        if numero_turno > DOMANDE_PER_COLLOQUIO:
            raise HTTPException(
                status_code=400,
                detail="Colloquio già terminato: raggiunto il numero massimo di turni.",
            )

        profilo_dict = request.profilo_soft_skill.model_dump()

        # 1. Valutazione server-side della risposta corrente
        valutazione_raw = await valuta_risposta(
            corso=request.corso,
            profilo_soft_skill=profilo_dict,
            domanda=request.domanda,
            trascrizione=request.trascrizione,
            cv_json=request.cv_json,
        )
        valutazione = ValutazioneCompleta(**valutazione_raw)

        # 2. Persistenza del turno (DB reale o fallback in-memory)
        session_id_effettivo = request.sessionId or uuid4().hex
        if request.sessionId:
            db.save_turn(
                {
                    "session_id": request.sessionId,
                    "numero": numero_turno,
                    "domanda": request.domanda,
                    "trascrizione": request.trascrizione,
                    "chiarezza": int(valutazione.chiarezza),
                    "struttura_star": int(valutazione.struttura_star),
                    "esempi_concreti": int(valutazione.esempi_concreti),
                    "suggerimento": valutazione.suggerimento,
                    "better_answer": valutazione.better_answer,
                }
            )

        turn_id = f"turn-{uuid4().hex}"

        # 3. Chiusura deterministica al 6° turno
        if numero_turno >= DOMANDE_PER_COLLOQUIO:
            return TurnResponse(
                turnId=turn_id,
                valutazione=valutazione,
                prossimaDomanda=None,
                colloquio_terminato=True,
                audioUrl=None,
                visemes=[],
                gesture="explain",
            )

        # 4. Generazione domanda successiva con cronologia aggiornata + TTS/Visemi
        cronologia_aggiornata = storico_precedente + [
            {"domanda": request.domanda, "trascrizione": request.trascrizione}
        ]
        prossima_domanda = await genera_domanda(
            corso=request.corso,
            profilo_soft_skill=profilo_dict,
            cv_json=request.cv_json,
            cronologia=cronologia_aggiornata,
        )
        audio_url, visemes = await genera_audio(
            prossima_domanda,
            session_id=session_id_effettivo,
            turn_id=turn_id,
        )

        return TurnResponse(
            turnId=turn_id,
            valutazione=valutazione,
            prossimaDomanda=prossima_domanda,
            colloquio_terminato=False,
            audioUrl=audio_url,
            visemes=visemes,
            gesture="explain",
        )

    except HTTPException:
        raise
    except CorsoNonValidoError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LLMError as e:
        logger.warning("LLM non disponibile su /turn: %s", e)
        raise HTTPException(status_code=503, detail="Servizio LLM non disponibile, riprova.") from e
    except Exception as e:
        logger.exception("Errore interno su /turn")
        raise HTTPException(status_code=500, detail="Errore interno del server.") from e