"""Test "funzionante" degli agenti HireMate, attraverso le API HTTP.

Cosa verifica
-------------
Gli agenti veri (Interviewer, Evaluator, Reporter, CV Parser) e il cablaggio
delle API, senza database e senza servizi esterni: l'LLM viene simulato, ma la
logica Python degli agenti è quella reale. Quindi il test resta **verde anche
senza Supabase/ElevenLabs validi**: serve a dimostrare cosa funziona del backend.

Copre, tutto via endpoint `/api/...` con `TestClient`:
1. `/start` → l'Interviewer costruisce la domanda e il prompt giusto;
2. `/turn` → l'Evaluator clampa i voti 1-10 e l'Interviewer riceve la cronologia;
3. 6 turni completi → `colloquio_terminato`, 7° turno rifiutato con 400;
4. `/end` → il Reporter calcola medie, overall 40/30/30, paura superata,
   sticky, reset quando cambia la paura, `prossime_paure`;
5. `/api/cv/parse` → il CV Parser estrae testo dal PDF (pypdf reale) e produce
   `cv_json` con lo schema atteso;
6. auth in-memory (`/api/users/*`) con FakeDbClient, per completezza del flusso.

100% offline: nessuna rete, nessuna chiave. Con `--live` esegue in più 3
chiamate reali (Interviewer, Evaluator, Reporter) per verificare i provider LLM.

Uso
---
    python test_funzionante.py             # offline, nessuna quota
    python test_funzionante.py --live      # + 3 chiamate LLM reali

Uscita: 0 = tutto ok, 1 = test falliti.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import sys
import time
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from pypdf import PdfWriter

import agenti.cv_parser as cv_parser_module
import agenti.evaluator as evaluator_module
import agenti.interviewer as interviewer_module
import agenti.reporter as reporter_module
import routers.sessions as sessions_module
import routers.turn as turn_module
import routers.users as users_module
from database.fake_client import FakeDbClient
from main import app

sys.stdout.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# Contratto di prova
# ---------------------------------------------------------------------------
CORSO = "Cyber Security Specialist"
PROFILO = {
    "ansia_principale": "Non saper parlare di me stesso",
    "stile_gestione_problemi": "Faccio ricerche infinite finché non trovo la soluzione",
    "timore_critico": "Non mi sono preparato abbastanza sull'azienda",
}
PROFILO_ALTRA_PAURA = dict(PROFILO)
PROFILO_ALTRA_PAURA["ansia_principale"] = "Fare una figuraccia con il recruiter"
CV = {"competenze": ["Python", "Docker"], "progetti": ["Audit rete locale"]}
PIN = "4821"
DOMANDE = [f"Domanda numero {i}: raccontami un'esperienza concreta." for i in range(1, 10)]
METRICHE = ("chiarezza", "struttura_star", "esempi_concreti")

esiti = {"passati": 0, "falliti": 0}
totale_casi = 0


def verifica(condizione: bool, messaggio: str) -> None:
    if not condizione:
        raise AssertionError(messaggio)


def esegui(nome: str, funzione) -> bool:
    global totale_casi
    totale_casi += 1
    try:
        risultato = funzione()
        if asyncio.iscoroutine(risultato):
            asyncio.run(risultato)
    except Exception as errore:  # noqa: BLE001 - il test riporta qualsiasi guasto
        esiti["falliti"] += 1
        print(f"  ❌ {nome} -> {type(errore).__name__}: {errore}")
        return False
    esiti["passati"] += 1
    print(f"  ✅ {nome}")
    return True


def crea_pdf_vuoto() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def crea_pdf_con_testo(testo: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({testo}) Tj ET".encode("latin-1")
    oggetti = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(oggetti, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(oggetti) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(oggetti) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n"
    ).encode()
    return bytes(out)


# ---------------------------------------------------------------------------
# Test degli agenti (tramite API)
# ---------------------------------------------------------------------------
def test_interviewer_via_start(client: TestClient, stato: dict) -> None:
    mock_llm = AsyncMock(return_value={"domanda": DOMANDE[0]})

    with (
        patch("agenti.interviewer.chiama_llm_json", new=mock_llm),
        patch(
            "routers.sessions.genera_audio",
            new=AsyncMock(return_value=(None, [])),
        ),
    ):
        risposta = client.post(
            "/api/session/start",
            json={"corso": CORSO, "profilo_soft_skill": PROFILO, "cv_json": CV},
        )

    verifica(risposta.status_code == 200, f"/start: {risposta.status_code} {risposta.text[:300]}")
    dati = risposta.json()
    verifica(dati["questionText"] == DOMANDE[0], "interviewer: domanda non passata")
    verifica(bool(dati["sessionId"]), "sessionId vuoto")
    verifica(dati["audioUrl"] is None and dati["visemes"] == [], "fallback TTS inatteso")
    verifica(dati["gesture"] == "explain", "gesture inattesa")

    verifica(mock_llm.await_count == 1, "interviewer: una sola chiamata LLM attesa")
    kwargs = mock_llm.await_args.kwargs
    prompt = kwargs["system_prompt"]
    verifica(kwargs["temperature"] == 0.8, f"interviewer: temperatura {kwargs['temperature']}")
    verifica(CORSO in prompt, "interviewer: il corso non è nel prompt")
    verifica(PROFILO["ansia_principale"] in prompt, "interviewer: l'ansia non è nel prompt")
    verifica("Python" in prompt and "Docker" in prompt, "interviewer: il CV non è nel prompt")
    stato["sessione"] = dati
    stato["domanda"] = dati["questionText"]


def test_evaluator_via_turn(client: TestClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata")
    # L'LLM dell'Evaluator restituisce valori sballati: il clamp Python deve
    # riportarli a interi 1-10 (42 -> 10, "9" -> 9, -3 -> 1).
    mock_eval = AsyncMock(
        return_value={
            "chiarezza": 42,
            "struttura_star": "9",
            "esempi_concreti": -3,
            "suggerimento": "Usa il metodo STAR.",
            "better_answer": "Situazione, compito, azione, risultato.",
        }
    )
    mock_intervista = AsyncMock(return_value={"domanda": DOMANDE[1]})

    with (
        patch("agenti.evaluator.chiama_llm_json", new=mock_eval),
        patch("agenti.interviewer.chiama_llm_json", new=mock_intervista),
        patch("routers.turn.genera_audio", new=AsyncMock(return_value=(None, []))),
    ):
        risposta = client.post(
            "/api/session/turn",
            json={
                "sessionId": stato["sessione"]["sessionId"],
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "cv_json": CV,
                "domanda": stato["domanda"],
                "trascrizione": "Ho gestito un progetto di rete con due compagni.",
            },
        )

    verifica(risposta.status_code == 200, f"/turn: {risposta.status_code} {risposta.text[:300]}")
    dati = risposta.json()
    valutazione = dati["valutazione"]
    verifica(valutazione["chiarezza"] == 10, f"clamp chiarezza: {valutazione['chiarezza']}")
    verifica(valutazione["struttura_star"] == 9, f"clamp star: {valutazione['struttura_star']}")
    verifica(valutazione["esempi_concreti"] == 1, f"clamp esempi: {valutazione['esempi_concreti']}")
    verifica(valutazione["suggerimento"] == "Usa il metodo STAR.", "suggerimento non passato")
    verifica(dati["colloquio_terminato"] is False, "primo turno: non deve terminare")
    verifica(dati["prossimaDomanda"] == DOMANDE[1], "interviewer: prossima domanda non passata")

    kwargs_eval = mock_eval.await_args.kwargs
    verifica(kwargs_eval["temperature"] == 0.2, "evaluator: temperatura non 0.2")
    verifica("<trascrizione>" in kwargs_eval["system_prompt"], "evaluator: tag trascrizione assente")
    verifica("<domanda>" in kwargs_eval["system_prompt"], "evaluator: tag domanda assente")
    stato["domanda"] = DOMANDE[1]


def test_turni_completi(client: TestClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata")
    mock_eval = AsyncMock(
        return_value={
            "chiarezza": 8,
            "struttura_star": 9,
            "esempi_concreti": 1,
            "suggerimento": "Continua.",
            "better_answer": "Esempio ideale.",
        }
    )
    contatore = {"n": 1}

    def intervista(*args, **kwargs):
        contatore["n"] += 1
        return {"domanda": DOMANDE[contatore["n"]]}

    mock_intervista = AsyncMock(side_effect=intervista)

    with (
        patch("agenti.evaluator.chiama_llm_json", new=mock_eval),
        patch("agenti.interviewer.chiama_llm_json", new=mock_intervista),
        patch("routers.turn.genera_audio", new=AsyncMock(return_value=(None, []))),
    ):
        # Il turno 1 è già stato fatto nel caso precedente: ne mancano 5.
        for _ in range(5):
            risposta = client.post(
                "/api/session/turn",
                json={
                    "sessionId": stato["sessione"]["sessionId"],
                    "corso": CORSO,
                    "profilo_soft_skill": PROFILO,
                    "cv_json": CV,
                    "domanda": stato["domanda"],
                    "trascrizione": "Risposta concreta con esempi.",
                },
            )
            verifica(risposta.status_code == 200, f"/turn: {risposta.status_code} {risposta.text[:200]}")
            dati = risposta.json()
            stato["domanda"] = dati.get("prossimaDomanda") or stato["domanda"]

        verifica(
            dati["colloquio_terminato"] is True,
            "sesto turno: colloquio_terminato deve essere True",
        )
        verifica(dati["prossimaDomanda"] is None, "sesto turno: prossimaDomanda deve essere None")
        verifica(dati["audioUrl"] is None and dati["visemes"] == [], "sesto turno: audio atteso nullo")

    # L'Interviewer al turno 2+ ha ricevuto la cronologia.
    prompt_intervista = mock_intervista.await_args.kwargs["system_prompt"]
    verifica("<Cronologia>" in prompt_intervista, "interviewer: cronologia assente dal prompt")

    # I turni sono salvati nel DB in-memory.
    turni = sessions_module.get_session_db().get_turns(stato["sessione"]["sessionId"])
    verifica(len(turni) == 6, f"turni salvati: {len(turni)} (attesi 6)")

    # Il settimo turno viene rifiutato.
    with (
        patch("agenti.evaluator.chiama_llm_json", new=AsyncMock(return_value={})),
        patch("agenti.interviewer.chiama_llm_json", new=AsyncMock(return_value={"domanda": "? "})),
        patch("routers.turn.genera_audio", new=AsyncMock(return_value=(None, []))),
    ):
        settimo = client.post(
            "/api/session/turn",
            json={
                "sessionId": stato["sessione"]["sessionId"],
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "domanda": "Domanda extra?",
                "trascrizione": "Risposta extra.",
            },
        )
    verifica(settimo.status_code == 400, f"7° turno: {settimo.status_code} (atteso 400)")
    stato["turni_valori"] = [(t["chiarezza"], t["struttura_star"], t["esempi_concreti"]) for t in turni]


def test_reporter_via_end(client: TestClient, stato: dict) -> None:
    verifica("turni_valori" in stato, "turni non completati")
    mock_llm = AsyncMock(
        return_value={
            "badges": ["Comunicatore", "Preparato"],
            "improvements": ["Aggiungi numeri", "Struttura meglio"],
            "final_tip": "Continua a esercitarti.",
        }
    )

    with patch("agenti.reporter.chiama_llm_json", new=mock_llm):
        # 1) /end con sessionId: il Reporter deve usare i turni del server,
        #    ignorando i voti finti del client.
        risposta = client.post(
            "/api/session/end",
            json={
                "sessionId": stato["sessione"]["sessionId"],
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "valutazioni": [{"chiarezza": 1, "struttura_star": 1, "esempi_concreti": 1}],
            },
        )
        verifica(risposta.status_code == 200, f"/end: {risposta.status_code} {risposta.text[:300]}")
        report = risposta.json()["report"]
        # Turno 1 (clamp): 10/9/1; turni 2-6: 8/9/1.
        # Medie: chiarezza (10+5*8)/6 = 8.33, star 9, esempi 1.
        verifica(report["stats_current"]["chiarezza"] == 8.3, f"stats chiarezza: {report['stats_current']}")
        verifica(report["stats_current"]["struttura_star"] == 9.0, "stats star inattese")
        verifica(report["stats_current"]["esempi_concreti"] == 1.0, "stats esempi inattese")
        # overall 40/30/30: (8.333*.4 + 9*.3 + 1*.3) * 10 = 63.3
        verifica(report["overall_current"] == 63.3, f"overall: {report['overall_current']}")
        verifica(report["overall_previous"] == 0.0, "prima sessione: overall_previous deve essere 0")
        verifica(report["metrica_paura"] == "chiarezza", f"metrica: {report['metrica_paura']}")
        verifica(report["paura_superata"] is True, "chiarezza 8 >= 7.5: paura superata")
        verifica(len(report["prossime_paure"]) == 3, "attese 3 prossime paure")
        verifica(PROFILO["ansia_principale"] not in report["prossime_paure"], "paura attuale tra le prossime")
        verifica(report["badges"] == ["Comunicatore", "Preparato"], "badges non passati")
        verifica(report["final_tip"] == "Continua a esercitarti.", "final_tip non passato")

        stato["report_alto"] = report

        # 2) voti bassi e nessuna sessione: la paura NON è superata.
        basso = client.post(
            "/api/session/end",
            json={
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "valutazioni": [{"chiarezza": 2, "struttura_star": 2, "esempi_concreti": 2}],
            },
        )
        verifica(basso.status_code == 200, f"/end bassi: {basso.status_code}")
        report_basso = basso.json()["report"]
        verifica(report_basso["paura_superata"] is False, "con 2/10 la paura non deve essere superata")
        verifica(report_basso["prossime_paure"] == [], "prossime_paure vuote se non superata")
        verifica(report_basso["overall_current"] == 20.0, f"overall basso: {report_basso['overall_current']}")

        # 3) sticky: stessa paura già superata -> resta superata.
        sticky = client.post(
            "/api/session/end",
            json={
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "valutazioni": [{"chiarezza": 3, "struttura_star": 3, "esempi_concreti": 3}],
                "report_precedente": stato["report_alto"],
            },
        )
        verifica(sticky.status_code == 200, f"/end sticky: {sticky.status_code}")
        report_sticky = sticky.json()["report"]
        verifica(report_sticky["paura_superata"] is True, "sticky: la paura deve restare superata")
        verifica(
            report_sticky["overall_previous"] == 63.3,
            f"overall_previous: {report_sticky['overall_previous']}",
        )

        # 4) reset: cambia la paura -> la promozione riparte da false.
        reset = client.post(
            "/api/session/end",
            json={
                "corso": CORSO,
                "profilo_soft_skill": PROFILO_ALTRA_PAURA,
                "valutazioni": [{"chiarezza": 10, "struttura_star": 2, "esempi_concreti": 10}],
                "report_precedente": stato["report_alto"],
            },
        )
        verifica(reset.status_code == 200, f"/end reset: {reset.status_code}")
        report_reset = reset.json()["report"]
        verifica(report_reset["paura_attuale"] == PROFILO_ALTRA_PAURA["ansia_principale"], "paura attuale errata")
        verifica(
            report_reset["metrica_paura"] == "struttura_star",
            f"metrica per 'figuraccia': {report_reset['metrica_paura']}",
        )
        verifica(report_reset["paura_superata"] is False, "paura cambiata: la promozione deve ripartire da false")


def test_cv_parser_via_api(client: TestClient) -> None:
    mock_llm = AsyncMock(
        return_value={"competenze": ["Python", "Docker"], "progetti": ["Audit rete locale"]}
    )
    with patch("agenti.cv_parser.chiama_llm_json", new=mock_llm):
        risposta = client.post(
            "/api/cv/parse",
            files={"file": ("cv.pdf", crea_pdf_con_testo("Python Docker"), "application/pdf")},
        )
    verifica(risposta.status_code == 200, f"/api/cv/parse: {risposta.status_code} {risposta.text[:300]}")
    cv_json = risposta.json()["cv_json"]
    verifica(cv_json == {"competenze": ["Python", "Docker"], "progetti": ["Audit rete locale"]}, f"cv_json inatteso: {cv_json}")

    # Il testo estratto dal PDF deve essere passato all'LLM (pypdf reale).
    kwargs = mock_llm.await_args.kwargs
    verifica("Python Docker" in kwargs["user_prompt"], "cv_parser: testo del PDF non nel prompt")
    verifica(kwargs["temperature"] == 0.2, "cv_parser: temperatura non 0.2")

    # PDF senza testo -> 400 (errore del parser, non dell'LLM).
    risposta = client.post(
        "/api/cv/parse",
        files={"file": ("vuoto.pdf", crea_pdf_vuoto(), "application/pdf")},
    )
    verifica(risposta.status_code == 400, f"PDF vuoto: {risposta.status_code} (atteso 400)")


def test_auth_fake_via_api(client: TestClient) -> None:
    nickname = f"funz{int(time.time()) % 1_000_000:06d}"
    corpo = {"nickname": nickname, "pin": PIN, "corso": CORSO, "profilo_soft_skill": PROFILO}
    registrazione = client.post("/api/users/register", json=corpo)
    verifica(registrazione.status_code == 200, f"register: {registrazione.status_code} {registrazione.text[:200]}")
    token = registrazione.json()["token"]

    login = client.post("/api/users/login", json={"nickname": nickname, "pin": PIN})
    verifica(login.status_code == 200, f"login: {login.status_code}")

    intestazioni = {"Authorization": f"Bearer {token}"}
    utente = client.get("/api/users/me", headers=intestazioni)
    verifica(utente.status_code == 200 and utente.json()["nickname"] == nickname, "/me inatteso")

    aggiornato = client.patch(
        "/api/users/update-fear",
        json={"nuova_paura": "Restare senza parole"},
        headers=intestazioni,
    )
    verifica(aggiornato.status_code == 200, f"update-fear: {aggiornato.status_code}")


# ---------------------------------------------------------------------------
# Modalità live: 3 chiamate reali per verificare i provider LLM
# ---------------------------------------------------------------------------
async def live_interviewer() -> None:
    from agenti.interviewer import genera_domanda

    domanda = await genera_domanda(corso=CORSO, profilo_soft_skill=PROFILO, cv_json=CV)
    verifica(isinstance(domanda, str) and len(domanda) > 15, f"domanda live troppo corta: {domanda!r}")
    print(f"     domanda live: {domanda[:90]}…")


async def live_evaluator() -> None:
    from agenti.evaluator import valuta_risposta

    risultato = await valuta_risposta(
        corso=CORSO,
        profilo_soft_skill=PROFILO,
        domanda=DOMANDE[0],
        trascrizione="Nel progetto ho coordinato due compagni e consegnato in tempo.",
        cv_json=CV,
    )
    for metrica in METRICHE:
        verifica(
            isinstance(risultato.get(metrica), int) and 1 <= risultato[metrica] <= 10,
            f"evaluator live: {metrica}={risultato.get(metrica)!r}",
        )
    verifica(isinstance(risultato.get("suggerimento"), str), "evaluator live: suggerimento mancante")
    print(f"     valutazione live: {risultato['chiarezza']}/{risultato['struttura_star']}/{risultato['esempi_concreti']}")


async def live_reporter() -> None:
    from agenti.reporter import genera_report_finale

    report = await genera_report_finale(
        corso=CORSO,
        profilo_soft_skill=PROFILO,
        valutazioni=[
            {"chiarezza": 8, "struttura_star": 8, "esempi_concreti": 8},
            {"chiarezza": 9, "struttura_star": 8, "esempi_concreti": 7},
        ],
    )
    verifica(report["overall_current"] == 80.5, f"reporter live: overall {report['overall_current']}")
    verifica(report["paura_superata"] is True, "reporter live: paura deve essere superata")
    verifica(len(report["prossime_paure"]) == 3, "reporter live: prossime_paure")
    verifica(isinstance(report["final_tip"], str), "reporter live: final_tip mancante")
    print(f"     report live: overall {report['overall_current']}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def leggi_argomenti() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test funzionante degli agenti HireMate via API (offline; --live per i provider reali)."
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="aggiunge 3 chiamate LLM reali (Interviewer, Evaluator, Reporter)",
    )
    return parser.parse_args()


def main() -> int:
    argomenti = leggi_argomenti()

    # Offline garantito: il DB è fake e le chiavi Supabase presenti nel .env
    # non vengono usate.
    sessions_module._SESSION_DB_CLIENT = FakeDbClient()
    users_module._DB_CLIENT = FakeDbClient()

    client = TestClient(app)
    stato: dict = {}

    print("🧩 TEST FUNZIONANTE DEGLI AGENTI (via API HTTP, offline)\n")
    print("=" * 70)

    print("\n🎤 INTERVIEWER")
    esegui("Interviewer via /start", lambda: test_interviewer_via_start(client, stato))

    print("\n📊 EVALUATOR (clamp voti)")
    esegui("Evaluator via /turn", lambda: test_evaluator_via_turn(client, stato))

    print("\n🔁 6 TURNI E CHIUSURA")
    esegui("6 turni e 7° rifiutato", lambda: test_turni_completi(client, stato))

    print("\n📈 REPORTER (regole di gamification)")
    esegui("Reporter via /end", lambda: test_reporter_via_end(client, stato))

    print("\n📄 CV PARSER")
    esegui("CV Parser via /api/cv/parse", lambda: test_cv_parser_via_api(client))

    print("\n🔐 AUTH IN-MEMORY")
    esegui("Auth via /api/users/*", lambda: test_auth_fake_via_api(client))

    if argomenti.live:
        print("\n🌐 MODALITÀ LIVE (3 chiamate LLM reali, consuma quota)")
        esegui("Interviewer live", live_interviewer)
        esegui("Evaluator live", live_evaluator)
        esegui("Reporter live", live_reporter)

    print("\n" + "=" * 70)
    print(f"TOTALE: {totale_casi}   PASSATI: {esiti['passati']}   FALLITI: {esiti['falliti']}")
    print("=" * 70)
    if esiti["falliti"]:
        print("\n❌ ALCUNI TEST SONO FALLITI")
        return 1
    print("\n🎉 TUTTI I TEST FUNZIONANO")
    return 0


if __name__ == "__main__":
    sys.exit(main())
