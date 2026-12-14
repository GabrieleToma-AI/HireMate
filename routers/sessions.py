import json
import logging
import os
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException
from pydantic import AfterValidator, BaseModel, Field, field_validator

from agenti.interviewer import genera_domanda
from agenti.llm import LLMError
from agenti.reporter import genera_report_finale
from agenti.tts import genera_audio
from corsi import CorsoNonValidoError, get_dettagli_corso
from database.client import DbClient
from database.fake_client import FakeDbClient
from database.supabase_client import SupabaseClient
from profilo import PAURE_DISPONIBILI, STILI_GESTIONE_PROBLEMI, TIMORI_CRITICI

logger = logging.getLogger(__name__)

router = APIRouter()

DOMANDE_PER_COLLOQUIO = 6

MAX_TRASCRIZIONE = 2000
MAX_DOMANDA = 500
MAX_CV_JSON = 4096

_SESSION_DB_CLIENT: DbClient | None = None
_SEGNAPOSTO_DB = {"", "segnaposto", "https://xxx.supabase.co"}


def get_session_db() -> DbClient:
    """Restituisce SupabaseClient se configurato, altrimenti FakeDbClient in-memory."""
    global _SESSION_DB_CLIENT
    if _SESSION_DB_CLIENT is not None:
        return _SESSION_DB_CLIENT

    url = (os.getenv("SUPABASE_URL") or "").strip()
    key = (os.getenv("SUPABASE_KEY") or "").strip()
    if url not in _SEGNAPOSTO_DB and key not in _SEGNAPOSTO_DB:
        try:
            _SESSION_DB_CLIENT = SupabaseClient()
            return _SESSION_DB_CLIENT
        except Exception as exc:  # noqa: BLE001
            logger.warning("Supabase non disponibile, attivo fallback in-memory: %s", exc)

    _SESSION_DB_CLIENT = FakeDbClient()
    return _SESSION_DB_CLIENT


def valida_cv_json(valore: dict | None) -> dict | None:
    """Rifiuta un cv_json oltre MAX_CV_JSON byte (UTF-8)."""
    if valore is None:
        return None
    dimensione = len(json.dumps(valore, ensure_ascii=False).encode("utf-8"))
    if dimensione > MAX_CV_JSON:
        raise ValueError(
            f"cv_json troppo grande: {dimensione} byte (massimo {MAX_CV_JSON})"
        )
    return valore


CvJson = Annotated[dict | None, AfterValidator(valida_cv_json)]

# ==========================================
# MODELLI PYDANTIC (I "Contratti" dei dati)
# ==========================================


class ProfiloSoftSkill(BaseModel):
    ansia_principale: str
    stile_gestione_problemi: str
    timore_critico: str

    @field_validator("ansia_principale")
    @classmethod
    def ansia_valida(cls, valore: str) -> str:
        if valore not in PAURE_DISPONIBILI:
            raise ValueError(f"Ansia non valida: '{valore}'")
        return valore

    @field_validator("stile_gestione_problemi")
    @classmethod
    def stile_valido(cls, valore: str) -> str:
        if valore not in STILI_GESTIONE_PROBLEMI:
            raise ValueError(f"Stile non valido: '{valore}'")
        return valore

    @field_validator("timore_critico")
    @classmethod
    def timore_valido(cls, valore: str) -> str:
        if valore not in TIMORI_CRITICI:
            raise ValueError(f"Timore non valido: '{valore}'")
        return valore


class Valutazione(BaseModel):
    chiarezza: float = Field(ge=0, le=10)
    struttura_star: float = Field(ge=0, le=10)
    esempi_concreti: float = Field(ge=0, le=10)


class ValutazioneCompleta(Valutazione):
    suggerimento: str = ""
    better_answer: str = ""


class SessionStartRequest(BaseModel):
    corso: str
    profilo_soft_skill: ProfiloSoftSkill
    cv_json: CvJson = None

    @field_validator("corso")
    @classmethod
    def corso_valido(cls, valore: str) -> str:
        get_dettagli_corso(valore)
        return valore


class SessionStartResponse(BaseModel):
    sessionId: str
    turnId: str
    questionText: str
    audioUrl: str | None = None
    visemes: list = Field(default_factory=list)
    gesture: str = "explain"


class EndSessionRequest(BaseModel):
    sessionId: str | None = None
    corso: str
    profilo_soft_skill: ProfiloSoftSkill
    valutazioni: list[Valutazione] = Field(default_factory=list)
    report_precedente: dict | None = None

    @field_validator("corso")
    @classmethod
    def corso_valido(cls, valore: str) -> str:
        get_dettagli_corso(valore)
        return valore


class EndSessionResponse(BaseModel):
    report: dict


class Turno(BaseModel):
    domanda: str = Field(max_length=MAX_DOMANDA)
    trascrizione: str = Field(max_length=MAX_TRASCRIZIONE)


class TurnRequest(BaseModel):
    sessionId: str | None = None
    corso: str
    profilo_soft_skill: ProfiloSoftSkill
    cv_json: CvJson = None
    domanda: str = Field(max_length=MAX_DOMANDA)
    trascrizione: str = Field(max_length=MAX_TRASCRIZIONE)
    cronologia: list[Turno] = Field(default_factory=list)

    @field_validator("corso")
    @classmethod
    def corso_valido(cls, valore: str) -> str:
        get_dettagli_corso(valore)
        return valore


class TurnResponse(BaseModel):
    turnId: str
    valutazione: ValutazioneCompleta
    prossimaDomanda: str | None = None
    colloquio_terminato: bool = False
    audioUrl: str | None = None
    visemes: list = Field(default_factory=list)
    gesture: str = "explain"


# ==========================================
# ENDPOINT API
# ==========================================


@router.post("/start", response_model=SessionStartResponse)
async def start_session(
    request: SessionStartRequest,
    authorization: str | None = Header(default=None),
):
    """Avvia una nuova sessione, genera la prima domanda e il relativo audio/visemi."""
    try:
        domanda = await genera_domanda(
            corso=request.corso,
            profilo_soft_skill=request.profilo_soft_skill.model_dump(),
            cv_json=request.cv_json,
        )

        # Sessione persistita subito: /turn ha una FK su sessions(id) e /end
        # legge i turni dal DB. Senza Authorization la sessione resta anonima;
        # Authorization invalida o scaduta risponde 401.
        session_id = str(uuid4())
        user_id = None
        if authorization:
            from routers.users import _utente_auth

            user_id = _utente_auth(authorization)["sub"]
        get_session_db().create_session(
            {"id": session_id, "corso": request.corso, "user_id": user_id}
        )

        turn_id = f"turn-{uuid4().hex}"
        audio_url, visemes = await genera_audio(
            domanda,
            session_id=session_id,
            turn_id=turn_id,
        )

        return SessionStartResponse(
            sessionId=session_id,
            turnId=turn_id,
            questionText=domanda,
            audioUrl=audio_url,
            visemes=visemes,
            gesture="explain",
        )

    except CorsoNonValidoError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LLMError as e:
        logger.warning("LLM non disponibile su /start: %s", e)
        raise HTTPException(status_code=503, detail="Servizio LLM non disponibile, riprova.") from e
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Errore interno su /start")
        raise HTTPException(status_code=500, detail="Errore interno del server.") from e


@router.post("/end", response_model=EndSessionResponse)
async def end_session(request: EndSessionRequest):
    """Chiude la sessione aggregando i voti salvati sul server e calcola il report finale."""
    try:
        valutazioni_effettive: list[dict] = []

        # Fonte di verità lato server: legge i turni persistiti per sessionId
        if request.sessionId:
            turni_salvati = get_session_db().get_turns(request.sessionId)
            valutazioni_effettive = [
                {
                    "chiarezza": t["chiarezza"],
                    "struttura_star": t["struttura_star"],
                    "esempi_concreti": t["esempi_concreti"],
                }
                for t in turni_salvati
                if "chiarezza" in t and "struttura_star" in t and "esempi_concreti" in t
            ]

        # Fallback di transizione solo se sul server non ci sono turni salvati
        if not valutazioni_effettive:
            valutazioni_effettive = [v.model_dump() for v in request.valutazioni]

        if not valutazioni_effettive:
            raise HTTPException(
                status_code=422,
                detail="Nessuna valutazione disponibile per chiudere la sessione.",
            )

        report = await genera_report_finale(
            corso=request.corso,
            profilo_soft_skill=request.profilo_soft_skill.model_dump(),
            valutazioni=valutazioni_effettive,
            report_precedente=request.report_precedente,
        )
        return EndSessionResponse(report=report)

    except HTTPException:
        raise
    except CorsoNonValidoError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except LLMError as e:
        logger.warning("LLM non disponibile su /end: %s", e)
        raise HTTPException(status_code=503, detail="Servizio LLM non disponibile, riprova.") from e
    except Exception as e:
        logger.exception("Errore interno su /end")
        raise HTTPException(status_code=500, detail="Errore interno del server.") from e