"""Test offline per Turni (/api/session/turn), TTS + Visemi e chiusura server-side.

Esecuzione:
    python test_turns_tts.py

100% offline: usa mock per LLM e Azure Speech TTS e FakeDbClient in-memory.
"""

import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

import agenti.tts as tts_module
import routers.sessions as sessions_module
from database.fake_client import FakeDbClient
from main import app
from routers.sessions import DOMANDE_PER_COLLOQUIO, MAX_DOMANDA, MAX_TRASCRIZIONE

sys.stdout.reconfigure(encoding="utf-8")
logging.disable(logging.CRITICAL)

CASI_ATTESI = 11

CORSO = "Cyber Security Specialist"
PROFILO = {
    "ansia_principale": "Restare senza parole",
    "stile_gestione_problemi": "Mi blocco e mi faccio prendere dal panico",
    "timore_critico": "Non ho abbastanza esperienza tecnica per il ruolo",
}
CV = {"competenze": ["Python", "Wireshark"], "progetti": ["Audit rete locale"]}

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


# ---------------------------------------------------------------------------
# 1. Test TTS & Visemi
# ---------------------------------------------------------------------------
async def test_tts_fallback_senza_chiavi():
    with patch.dict(os.environ, {"AZURE_SPEECH_KEY": "", "AZURE_SPEECH_REGION": ""}, clear=False):
        audio_url, visemes = await tts_module.genera_audio(
            "Benvenuto al colloquio.",
            session_id="sess-no-key",
            turn_id="turn-1",
        )
    assert audio_url is None
    assert visemes == []


async def test_tts_genera_mp3_e_visemi_unity():
    class FakeResultReason:
        SynthesizingAudioCompleted = "completed"
        Canceled = "canceled"

    class FakeAudioOutputConfig:
        def __init__(self, filename: str):
            self.filename = filename

    class FakeSpeechConfig:
        def __init__(self, subscription: str, region: str):
            self.subscription = subscription
            self.region = region
            self.speech_synthesis_voice_name = ""

        def set_speech_synthesis_output_format(self, fmt):
            self.fmt = fmt

    class FakeSynthesizer:
        def __init__(self, speech_config, audio_config):
            self.audio_config = audio_config
            self._callbacks = []

            class _Signal:
                def __init__(self, parent):
                    self._parent = parent

                def connect(self, cb):
                    self._parent._callbacks.append(cb)

            self.viseme_received = _Signal(self)

        def speak_text_async(self, testo: str):
            Path(self.audio_config.filename).write_bytes(b"FAKE_MP3_BYTES")
            for cb in self._callbacks:
                cb(SimpleNamespace(audio_offset=0, viseme_id=0))
                cb(SimpleNamespace(audio_offset=1_500_000, viseme_id=6))  # 150 ms
                cb(SimpleNamespace(audio_offset=3_200_000, viseme_id=19))  # 320 ms

            class _Future:
                def get(self):
                    return SimpleNamespace(reason=FakeResultReason.SynthesizingAudioCompleted)

            return _Future()

    fake_sdk = SimpleNamespace(
        SpeechConfig=FakeSpeechConfig,
        SpeechSynthesisOutputFormat=SimpleNamespace(Audio16Khz32KBitRateMonoMp3="mp3"),
        ResultReason=FakeResultReason,
        SpeechSynthesizer=FakeSynthesizer,
        audio=SimpleNamespace(AudioOutputConfig=FakeAudioOutputConfig),
    )

    # ignore_cleanup_errors: in ambienti con ACL restrittive (o file ancora aperti)
    # la pulizia della directory temporanea non deve far fallire il test.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        with (
            patch.object(tts_module, "speechsdk", fake_sdk),
            patch.dict(
                os.environ,
                {"AZURE_SPEECH_KEY": "chiave-finta", "AZURE_SPEECH_REGION": "westeurope"},
                clear=False,
            ),
        ):
            audio_url, visemes = await tts_module.genera_audio(
                "Parlami di te.",
                session_id="sess-ok",
                turn_id="turn-1",
                base_dir=Path(tmp_dir),
            )
            assert audio_url == "/static/audio/sess-ok/turn-1.mp3"
            assert visemes == [
                {"time": 0, "visemeId": 0},
                {"time": 150, "visemeId": 6},
                {"time": 320, "visemeId": 19},
            ]
            file_generato = Path(tmp_dir) / "sess-ok" / "turn-1.mp3"
            assert file_generato.exists()
            assert file_generato.read_bytes() == b"FAKE_MP3_BYTES"


async def test_tts_fallback_su_eccezione():
    with (
        patch.dict(
            os.environ,
            {"AZURE_SPEECH_KEY": "chiave-finta", "AZURE_SPEECH_REGION": "westeurope"},
            clear=False,
        ),
        patch.object(
            tts_module,
            "_sintetizza_sincrono",
            side_effect=RuntimeError("Azure timeout / rete giù"),
        ),
    ):
        audio_url, visemes = await tts_module.genera_audio(
            "Test errore.",
            session_id="sess-err",
            turn_id="turn-1",
        )
    assert audio_url is None
    assert visemes == []


# ---------------------------------------------------------------------------
# 2. Test /start con audio
# ---------------------------------------------------------------------------
def test_start_con_audio_e_visemi():
    client = TestClient(app)
    with (
        patch("routers.sessions.genera_domanda", new=AsyncMock(return_value="Prima domanda?")),
        patch(
            "routers.sessions.genera_audio",
            new=AsyncMock(
                return_value=(
                    "/static/audio/s1/t1.mp3",
                    [{"time": 0, "visemeId": 1}, {"time": 120, "visemeId": 4}],
                )
            ),
        ),
    ):
        res = client.post(
            "/api/session/start",
            json={"corso": CORSO, "profilo_soft_skill": PROFILO, "cv_json": CV},
        )
    assert res.status_code == 200
    dati = res.json()
    assert dati["questionText"] == "Prima domanda?"
    assert dati["audioUrl"] == "/static/audio/s1/t1.mp3"
    assert dati["visemes"] == [{"time": 0, "visemeId": 1}, {"time": 120, "visemeId": 4}]


# ---------------------------------------------------------------------------
# 3. Flusso completo 6 turni + chiusura + voti server-side
# ---------------------------------------------------------------------------
def test_flusso_completo_6_turni_e_chiusura_server_side():
    fake_db = FakeDbClient()
    client = TestClient(app)

    domande_finte = [
        "Domanda 1: parlami di te.",
        "Domanda 2: un problema tecnico risolto?",
        "Domanda 3: lavoro in team?",
        "Domanda 4: gestione dello stress?",
        "Domanda 5: un errore commesso?",
        "Domanda 6: obiettivi futuri?",
    ]
    contatore_domande = {"idx": 0}

    async def fake_interviewer(**kwargs):
        i = contatore_domande["idx"]
        contatore_domande["idx"] += 1
        return domande_finte[i]

    async def fake_evaluator(**kwargs):
        # Voti fissi alti sulla chiarezza (>= 7.5) per superare "Restare senza parole"
        return {
            "chiarezza": 8,
            "struttura_star": 7,
            "esempi_concreti": 7,
            "suggerimento": "Ottima esposizione.",
            "better_answer": "Risposta modello.",
        }

    async def fake_tts(testo: str, session_id: str, turn_id: str, base_dir=None):
        return f"/static/audio/{session_id}/{turn_id}.mp3", [{"time": 0, "visemeId": 2}]

    async def fake_report_llm(*args, **kwargs):
        return {
            "badges": ["Comunicatore Chiaro"],
            "improvements": ["Aggiungi metriche"],
            "final_tip": "Continua così.",
        }

    with (
        patch.object(sessions_module, "_SESSION_DB_CLIENT", fake_db),
        patch("routers.sessions.genera_domanda", new=fake_interviewer),
        patch("routers.sessions.genera_audio", new=fake_tts),
        patch("routers.turn.valuta_risposta", new=fake_evaluator),
        patch("routers.turn.genera_domanda", new=fake_interviewer),
        patch("routers.turn.genera_audio", new=fake_tts),
        patch("agenti.reporter.chiama_llm_json", new=fake_report_llm),
    ):
        # 1. Start session
        r_start = client.post(
            "/api/session/start",
            json={"corso": CORSO, "profilo_soft_skill": PROFILO, "cv_json": CV},
        )
        assert r_start.status_code == 200
        start_data = r_start.json()
        session_id = start_data["sessionId"]
        domanda_corrente = start_data["questionText"]
        assert domanda_corrente == domande_finte[0]
        assert start_data["audioUrl"] is not None

        # 2. Esecuzione dei 6 turni
        for turno_num in range(1, DOMANDE_PER_COLLOQUIO + 1):
            r_turn = client.post(
                "/api/session/turn",
                json={
                    "sessionId": session_id,
                    "corso": CORSO,
                    "profilo_soft_skill": PROFILO,
                    "cv_json": CV,
                    "domanda": domanda_corrente,
                    "trascrizione": f"Risposta studente al turno {turno_num}.",
                },
            )
            assert r_turn.status_code == 200, r_turn.text
            t_data = r_turn.json()
            assert t_data["turnId"].startswith("turn-")
            assert t_data["valutazione"]["chiarezza"] == 8

            if turno_num < DOMANDE_PER_COLLOQUIO:
                assert t_data["colloquio_terminato"] is False
                assert t_data["prossimaDomanda"] == domande_finte[turno_num]
                assert t_data["audioUrl"].startswith(f"/static/audio/{session_id}/")
                assert t_data["visemes"] == [{"time": 0, "visemeId": 2}]
                domanda_corrente = t_data["prossimaDomanda"]
            else:
                # Al 6° turno nessuna 7ª domanda, chiusura segnalata
                assert t_data["colloquio_terminato"] is True
                assert t_data["prossimaDomanda"] is None
                assert t_data["audioUrl"] is None
                assert t_data["visemes"] == []

        # Non deve essere stata generata alcuna 7ª domanda
        assert contatore_domande["idx"] == DOMANDE_PER_COLLOQUIO
        assert len(fake_db.get_turns(session_id)) == DOMANDE_PER_COLLOQUIO

        # Un eventuale 7° turno viene rifiutato con 400
        r_extra = client.post(
            "/api/session/turn",
            json={
                "sessionId": session_id,
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "domanda": "Domanda extra?",
                "trascrizione": "Risposta extra.",
            },
        )
        assert r_extra.status_code == 400

        # 3. Chiusura sessione: il server ignora voti falsi del client (es. 1)
        #    e usa i voti salvati nei 6 turni (chiarezza=8 >= 7.5 -> paura superata)
        r_end = client.post(
            "/api/session/end",
            json={
                "sessionId": session_id,
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "valutazioni": [{"chiarezza": 1, "struttura_star": 1, "esempi_concreti": 1}],
            },
        )
        assert r_end.status_code == 200, r_end.text
        report = r_end.json()["report"]
        assert report["stats_current"]["chiarezza"] == 8.0
        assert report["paura_superata"] is True
        assert report["metrica_paura"] == "chiarezza"
        assert len(report["prossime_paure"]) == 3


def test_end_server_side_ignora_voti_gonfiati_dal_client():
    fake_db = FakeDbClient()
    fake_db.save_turn(
        {
            "session_id": "sess-server",
            "numero": 1,
            "domanda": "D1",
            "trascrizione": "R1",
            "chiarezza": 3,
            "struttura_star": 3,
            "esempi_concreti": 3,
        }
    )
    client = TestClient(app)

    async def fake_report_llm(*args, **kwargs):
        return {"badges": [], "improvements": ["Migliora"], "final_tip": "Studia."}

    with (
        patch.object(sessions_module, "_SESSION_DB_CLIENT", fake_db),
        patch("agenti.reporter.chiama_llm_json", new=fake_report_llm),
    ):
        # Il client tenta di inviare 10/10/10, ma il server legge 3/3/3 dal DB
        res = client.post(
            "/api/session/end",
            json={
                "sessionId": "sess-server",
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "valutazioni": [{"chiarezza": 10, "struttura_star": 10, "esempi_concreti": 10}],
            },
        )
    assert res.status_code == 200
    report = res.json()["report"]
    assert report["stats_current"] == {
        "chiarezza": 3.0,
        "struttura_star": 3.0,
        "esempi_concreti": 3.0,
    }
    assert report["paura_superata"] is False


def test_turn_ripiego_silenzioso_se_tts_fallisce():
    fake_db = FakeDbClient()
    client = TestClient(app)

    with (
        patch.object(sessions_module, "_SESSION_DB_CLIENT", fake_db),
        patch(
            "routers.turn.valuta_risposta",
            new=AsyncMock(
                return_value={
                    "chiarezza": 6,
                    "struttura_star": 6,
                    "esempi_concreti": 6,
                    "suggerimento": "Ok",
                    "better_answer": "Meglio",
                }
            ),
        ),
        patch("routers.turn.genera_domanda", new=AsyncMock(return_value="Domanda 2?")),
        patch("routers.turn.genera_audio", new=AsyncMock(return_value=(None, []))),
    ):
        res = client.post(
            "/api/session/turn",
            json={
                "sessionId": "sess-fallback",
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "domanda": "Domanda 1?",
                "trascrizione": "Risposta 1.",
            },
        )
    assert res.status_code == 200
    dati = res.json()
    assert dati["prossimaDomanda"] == "Domanda 2?"
    assert dati["audioUrl"] is None
    assert dati["visemes"] == []


# ---------------------------------------------------------------------------
# 4. Validazione input e gestione errori HTTP
# ---------------------------------------------------------------------------
def test_turn_validazione_limiti_422():
    client = TestClient(app)
    res_trasc = client.post(
        "/api/session/turn",
        json={
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "domanda": "Domanda?",
            "trascrizione": "x" * (MAX_TRASCRIZIONE + 1),
        },
    )
    assert res_trasc.status_code == 422

    res_dom = client.post(
        "/api/session/turn",
        json={
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "domanda": "d" * (MAX_DOMANDA + 1),
            "trascrizione": "Risposta.",
        },
    )
    assert res_dom.status_code == 422


def test_turn_llm_error_503():
    from agenti.llm import LLMError

    fake_db = FakeDbClient()
    client = TestClient(app)
    with (
        patch.object(sessions_module, "_SESSION_DB_CLIENT", fake_db),
        patch("routers.turn.valuta_risposta", new=AsyncMock(side_effect=LLMError("dettaglio-segreto"))),
    ):
        res = client.post(
            "/api/session/turn",
            json={
                "sessionId": "sess-503",
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "domanda": "Domanda?",
                "trascrizione": "Risposta.",
            },
        )
    assert res.status_code == 503
    assert "dettaglio-segreto" not in res.text


def test_end_senza_turni_e_senza_valutazioni_422():
    fake_db = FakeDbClient()
    client = TestClient(app)
    with patch.object(sessions_module, "_SESSION_DB_CLIENT", fake_db):
        res = client.post(
            "/api/session/end",
            json={
                "sessionId": "sess-vuota",
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
            },
        )
    assert res.status_code == 422


def test_openapi_espone_turn():
    client = TestClient(app)
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/session/turn" in paths


def main() -> int:
    print("🎙️ TEST TURNI + TTS/VISEMI — offline, senza chiavi\n")
    print("=" * 65)

    esegui("TTS fallback silenzioso senza chiavi Azure", test_tts_fallback_senza_chiavi)
    esegui("TTS genera MP3 e visemi Unity (time ms + visemeId)", test_tts_genera_mp3_e_visemi_unity)
    esegui("TTS fallback silenzioso su errore/timeout", test_tts_fallback_su_eccezione)
    esegui("POST /api/session/start restituisce audioUrl e visemes", test_start_con_audio_e_visemi)
    esegui("Flusso completo 6 turni + stop 7° turno + /end server-side", test_flusso_completo_6_turni_e_chiusura_server_side)
    esegui("POST /api/session/end ignora voti client se presenti nel DB", test_end_server_side_ignora_voti_gonfiati_dal_client)
    esegui("POST /api/session/turn ripiego silenzioso su errore TTS", test_turn_ripiego_silenzioso_se_tts_fallisce)
    esegui("POST /api/session/turn rifiuta input oltre limite (422)", test_turn_validazione_limiti_422)
    esegui("POST /api/session/turn mappa LLMError -> 503 generico", test_turn_llm_error_503)
    esegui("POST /api/session/end senza voti né turni DB -> 422", test_end_senza_turni_e_senza_valutazioni_422)
    esegui("OpenAPI espone /api/session/turn", test_openapi_espone_turn)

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