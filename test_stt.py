"""Test offline per trascrizione vocale (STT): nessuna rete, nessuna chiave."""

import asyncio
import io
import os
import sys
import wave
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

import agenti.stt as stt_module
import routers.sessions as sessions_module
import routers.transcribe as transcribe_module
import routers.users as users_module
from agenti.stt import STTError, trascrivi_pcm
from database.fake_client import FakeDbClient
from main import app
from routers.transcribe import MAX_TRANSCRIBE_BYTES, MAX_TRANSCRIBE_SECONDS

sys.stdout.reconfigure(encoding="utf-8")

CASI_ATTESI = 20

USER_ID = "utente-1"
SESSION_ID = str(uuid4())
PCM_100MS = b"\x00\x01" * (48000 // 10)
CONTENT_TYPE_PCM = "application/octet-stream"
PROFILO = {
    "ansia_principale": "Restare senza parole",
    "stile_gestione_problemi": "Mi blocco e mi faccio prendere dal panico",
    "timore_critico": "Non ho abbastanza esperienza tecnica per il ruolo",
}

esiti = {"passati": 0, "falliti": 0}


def esegui(nome: str, funzione) -> None:
    try:
        risultato = funzione()
        if asyncio.iscoroutine(risultato):
            asyncio.run(risultato)
    except Exception as errore:  # noqa: BLE001
        esiti["falliti"] += 1
        print(f"  ❌ {nome} -> {type(errore).__name__}: {errore}")
    else:
        esiti["passati"] += 1
        print(f"  ✅ {nome}")


def db_con_sessione(user_id: str | None) -> FakeDbClient:
    db = FakeDbClient()
    db.create_session({"id": SESSION_ID, "corso": "SOC Analyst", "user_id": user_id})
    return db


def invia(
    client: TestClient,
    audio: bytes = PCM_100MS,
    session_id: str = SESSION_ID,
    sample_rate: int | str = 48000,
    content_type: str = CONTENT_TYPE_PCM,
    authorization: str | None = None,
):
    query = urlencode({"session_id": session_id, "sample_rate": sample_rate})
    intestazioni = {"Content-Type": content_type}
    if authorization is not None:
        intestazioni["Authorization"] = authorization
    return client.post(f"/api/session/transcribe?{query}", content=audio, headers=intestazioni)


def token_utente(user_id: str = USER_ID) -> str:
    return users_module._token(user_id, "studente")


def con_db(db: FakeDbClient):
    return patch.object(sessions_module, "_SESSION_DB_CLIENT", db)


def reset_rate_limit() -> None:
    transcribe_module._richieste_utente.clear()


# --- Endpoint: autenticazione, sessione, validazione, errori, successo ---

def test_senza_jwt_401():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app))
    assert r.status_code == 401
    mock_stt.assert_not_called()


def test_start_auth_invalida_o_scaduta_401():
    db = FakeDbClient()
    client = TestClient(app)
    body = {"corso": "SOC Analyst", "profilo_soft_skill": PROFILO}
    with (
        con_db(db),
        patch("routers.sessions.genera_domanda", new=AsyncMock(return_value="Domanda?")),
        patch("routers.sessions.genera_audio", new=AsyncMock(return_value=(None, []))),
    ):
        r = client.post("/api/session/start", json=body, headers={"Authorization": "Bearer token-scaduto"})
    assert r.status_code == 401
    assert not db._sessioni


def test_sessione_di_un_altro_utente_404():
    reset_rate_limit()
    with con_db(db_con_sessione("altro-utente")), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), authorization=f"Bearer {token_utente()}")
    assert r.status_code == 404
    mock_stt.assert_not_called()


def test_sessione_anonima_404():
    reset_rate_limit()
    with con_db(db_con_sessione(None)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), authorization=f"Bearer {token_utente()}")
    assert r.status_code == 404
    mock_stt.assert_not_called()


def test_session_id_non_uuid_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), session_id="non-uuid", authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_sample_rate_non_ammesso_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), sample_rate=44101, authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_content_type_errato_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), content_type="audio/wav", authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_audio_vuoto_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), audio=b"", authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_numero_di_byte_dispari_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), audio=PCM_100MS + b"x", authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_audio_troppo_breve_422():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), audio=b"\x00\x01", authorization=f"Bearer {token_utente()}")
    assert r.status_code == 422
    mock_stt.assert_not_called()


def test_audio_troppo_grande_413():
    reset_rate_limit()
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), audio=b"\x00" * (MAX_TRANSCRIBE_BYTES + 2), authorization=f"Bearer {token_utente()}")
    assert r.status_code == 413
    mock_stt.assert_not_called()


def test_audio_troppo_grande_chunked_senza_content_length_413():
    reset_rate_limit()
    def pezzi():
        yield b"\x00" * (MAX_TRANSCRIBE_BYTES + 2)

    client = TestClient(app)
    intestazioni = {"Content-Type": CONTENT_TYPE_PCM, "Authorization": f"Bearer {token_utente()}"}
    query = urlencode({"session_id": SESSION_ID, "sample_rate": 48000})
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = client.post(f"/api/session/transcribe?{query}", content=pezzi(), headers=intestazioni)
    assert r.status_code == 413
    mock_stt.assert_not_called()


def test_audio_troppo_lungo_413():
    reset_rate_limit()
    sample_rate = 48000
    audio = b"\x00\x01" * int(sample_rate * (MAX_TRANSCRIBE_SECONDS + 1))
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=AsyncMock()) as mock_stt:
        r = invia(TestClient(app), audio=audio, sample_rate=sample_rate, authorization=f"Bearer {token_utente()}")
    assert r.status_code == 413
    mock_stt.assert_not_called()


def test_21esima_richiesta_429_e_invalide_non_contano():
    reset_rate_limit()
    async def fake_stt(testo, sample_rate):
        return "ok"

    client = TestClient(app)
    authorization = f"Bearer {token_utente()}"
    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=fake_stt):
        # Richieste invalide prima della 20 valida non consumano la quota.
        for _ in range(5):
            r = invia(client, audio=b"x", authorization=authorization)
            assert r.status_code == 422
        for _ in range(transcribe_module.RATE_LIMIT_RICHIESTE):
            r = invia(client, authorization=authorization)
            assert r.status_code == 200, r.status_code
        r = invia(client, authorization=authorization)
    assert r.status_code == 429


def test_stterror_503_senza_dettagli_interni():
    reset_rate_limit()
    with (
        con_db(db_con_sessione(USER_ID)),
        patch("routers.transcribe.trascrivi_pcm", new=AsyncMock(side_effect=STTError("chiave-segreta testo audio interno"))),
    ):
        r = invia(TestClient(app), authorization=f"Bearer {token_utente()}")
    assert r.status_code == 503
    assert r.json()["detail"] == "Servizio STT non disponibile, riprova."
    assert "chiave-segreta" not in r.text
    assert "testo audio interno" not in r.text


def test_successo():
    reset_rate_limit()
    async def fake_stt(testo: bytes, sample_rate: int) -> str:
        assert testo == PCM_100MS
        assert sample_rate == 48000
        return "Buongiorno, sono pronto."

    with con_db(db_con_sessione(USER_ID)), patch("routers.transcribe.trascrivi_pcm", new=fake_stt) as _:
        r = invia(TestClient(app), authorization=f"Bearer {token_utente()}")
    assert r.status_code == 200
    assert r.json() == {"text": "Buongiorno, sono pronto."}


# --- Client STT: WAV, httpx, chiave separata, log sicuri, errori ---

class FakeHTTPResponse:
    def __init__(self, payload: dict | None = None):
        self.payload = payload or {"text": "ok"}

    def raise_for_status(self):
        return None

    def json(self) -> dict:
        return self.payload


class FakeAsyncClient:
    richieste: list[dict] = []

    def __init__(self, timeout):
        self.timeout = timeout

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, headers=None, data=None, files=None):
        FakeAsyncClient.richieste.append({"url": url, "headers": headers, "data": data, "files": files})
        return FakeHTTPResponse({"text": "Benvenuto."})


async def test_stt_converte_pcm_wav_e_manda_modello_lingua_httpx():
    FakeAsyncClient.richieste = []
    with (
        patch.object(stt_module.httpx, "AsyncClient", FakeAsyncClient),
        patch.dict(os.environ, {"ELEVENLABS_STT_API_KEY": "chiave-finta", "ELEVENLABS_STT_MODEL_ID": "scribe_v2"}, clear=False),
    ):
        testo = await trascrivi_pcm(b"\x00\x01\x02\x03", 48000)
    assert testo == "Benvenuto."
    richiesta = FakeAsyncClient.richieste[-1]
    assert richiesta["url"] == "https://api.elevenlabs.io/v1/speech-to-text"
    assert richiesta["headers"] == {"xi-api-key": "chiave-finta"}
    assert richiesta["data"] == {"model_id": "scribe_v2", "language_code": "it"}
    nome, contenuto, content_type = richiesta["files"]["file"]
    assert nome == "audio.wav"
    assert content_type == "audio/wav"
    with wave.open(io.BytesIO(contenuto), "rb") as wav:
        assert wav.getnchannels() == 1
        assert wav.getsampwidth() == 2
        assert wav.getframerate() == 48000
        assert wav.readframes(2) == b"\x00\x01\x02\x03"


async def test_stt_chiave_non_e_mai_elevenlabs_api_key():
    class FallisceSeChiamato:
        def __init__(self, timeout):
            raise AssertionError("non deve chiamare httpx senza ELEVENLABS_STT_API_KEY")

    with (
        patch.object(stt_module.httpx, "AsyncClient", FallisceSeChiamato),
        patch.dict(os.environ, {"ELEVENLABS_API_KEY": "chiave-tts", "ELEVENLABS_STT_API_KEY": ""}, clear=False),
    ):
        try:
            await trascrivi_pcm(b"\x00\x01", 48000)
        except STTError:
            pass
        else:
            raise AssertionError("senza chiave STT deve fallire")


async def test_stt_log_senza_chiave_testo_audio():
    class ClientConErroreHTTP:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, url, headers=None, data=None, files=None):
            request = httpx.Request("POST", url)
            response = httpx.Response(401, request=request)
            raise httpx.HTTPStatusError("chiave-segreta testo-segreto audio-segreto", request=request, response=response)

    with (
        patch.object(stt_module.httpx, "AsyncClient", ClientConErroreHTTP),
        patch.dict(os.environ, {"ELEVENLABS_STT_API_KEY": "chiave-segreta"}, clear=False),
        patch.object(stt_module.logger, "warning") as mock_warning,
    ):
        try:
            await trascrivi_pcm(b"audio-segreto", 48000)
        except STTError:
            pass
    mock_warning.assert_called_once_with("STT errore HTTP %s", 401)
    log = repr(mock_warning.call_args)
    assert "chiave-segreta" not in log
    assert "testo-segreto" not in log
    assert "audio-segreto" not in log


async def test_stt_errori_controllati():
    class ClientConErrore:
        def __init__(self, timeout):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *args, **kwargs):
            raise RuntimeError("dettaglio interno sensibile")

    with patch.object(stt_module.httpx, "AsyncClient", ClientConErrore), patch.dict(os.environ, {"ELEVENLABS_STT_API_KEY": "chiave-finta"}, clear=False):
        try:
            await trascrivi_pcm(b"\x00\x01", 48000)
        except STTError as errore:
            assert "sensibile" not in str(errore)
        else:
            raise AssertionError("STTError atteso")


def main() -> int:
    print("🎙️ TEST STT ELEVENLABS — offline, senza chiavi, senza rete\n")
    print("=" * 65)
    test_senza_jwt_401_name = test_senza_jwt_401
    casi = [
        ("senza JWT → 401", test_senza_jwt_401_name),
        ("/start Authorization invalida o scaduta → 401", test_start_auth_invalida_o_scaduta_401),
        ("sessione di un altro utente → 404", test_sessione_di_un_altro_utente_404),
        ("sessione anonima → 404", test_sessione_anonima_404),
        ("session_id non UUID → 422", test_session_id_non_uuid_422),
        ("sample_rate non ammesso → 422", test_sample_rate_non_ammesso_422),
        ("Content-Type errato → 422", test_content_type_errato_422),
        ("audio vuoto → 422", test_audio_vuoto_422),
        ("numero di byte dispari → 422", test_numero_di_byte_dispari_422),
        ("audio troppo breve → 422", test_audio_troppo_breve_422),
        ("audio troppo grande → 413", test_audio_troppo_grande_413),
        ("audio troppo grande chunked senza Content-Length → 413", test_audio_troppo_grande_chunked_senza_content_length_413),
        ("audio troppo lungo → 413", test_audio_troppo_lungo_413),
        ("21ª richiesta → 429; invalide non contano", test_21esima_richiesta_429_e_invalide_non_contano),
        ("STTError → 503 senza dettagli interni", test_stterror_503_senza_dettagli_interni),
        ("successo → {text}", test_successo),
        ("PCM→WAV + httpx + model_id + lingua it", test_stt_converte_pcm_wav_e_manda_modello_lingua_httpx),
        ("chiave STT separata da ELEVENLABS_API_KEY", test_stt_chiave_non_e_mai_elevenlabs_api_key),
        ("log senza chiave/testo/audio", test_stt_log_senza_chiave_testo_audio),
        # Il numero casi dichiarati resta allineato sotto.
    ]
    # Ultimo test sul fallback generico, mantenuto separato per leggibilità.
    casi.append(("errori STT controllati senza dettagli", test_stt_errori_controllati))
    # CASI_ATTESI = 20: test agent STT + endpoint + hardening + auth sessione.
    for nome, funzione in casi:
        esegui(nome, funzione)

    totale = esiti["passati"] + esiti["falliti"]
    print("\n" + "=" * 65)
    print(f"TOTALE: {totale}   PASSATI: {esiti['passati']}   FALLITI: {esiti['falliti']}")
    print("=" * 65)
    if totale != CASI_ATTESI:
        print(f"\n❌ Casi eseguiti: {totale}, attesi: {CASI_ATTESI}.")
        return 1
    if esiti["falliti"]:
        print("\n❌ ALCUNI TEST SONO FALLITI")
        return 1
    print("\n🎉 TUTTI I TEST SONO PASSATI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
