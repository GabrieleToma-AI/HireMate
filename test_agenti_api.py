"""Test dal vivo degli agenti HireMate su una porta, tramite le API HTTP.

A differenza di `test_funzionante.py` (che usa TestClient in-process e simula
l'LLM), questo file parla con un **server vero** su una porta:

    terminale 1:  python main.py                 (oppure uvicorn su un'altra porta)
    terminale 2:  python test_agenti_api.py --url http://127.0.0.1:8000

Verifica gli agenti reali (LLM vero, nessun mock):
- **CV Parser**  → `POST /api/cv/parse` (PDF → competenze/progetti)
- **Interviewer** → `POST /api/session/start` (prima domanda) e prossime domande nei turni
- **Evaluator**   → `POST /api/session/turn` (voti 1-10, suggerimento, better answer)
- **Reporter**    → `POST /api/session/end` (medie, overall 40/30/30, paura superata,
  sticky, prossime paure)

Audio: senza ElevenLabs valido il fallback (`audioUrl=None`, `visemes=[]`) è accettato;
con `--con-audio` viene richiesto l'MP3 reale.

Prerequisiti del server
-----------------------
- LLM configurato nel `.env` (GEMINI_API_KEY o DEEPSEEK_API_KEY);
- se Supabase non è pronto/valido, avvia il server in modalità memoria:

      $env:SUPABASE_URL=''; $env:SUPABASE_KEY=''; python main.py

  (le variabili già presenti nella shell non vengono sovrascritte dal `.env`,
  quindi il backend usa il FakeDbClient in-memory).

Consuma quota LLM (circa 15 chiamate): NON fa parte della CI.
Uscita: 0 = tutto ok, 1 = test falliti, 2 = server non raggiungibile o contratto incompleto.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import httpx

from test_generale import (
    CORSO,
    METRICA_ATTESA,
    METRICHE,
    PROFILO,
    TRASCRIZIONI,
    TURNI_ATTESI,
    calcola_attesi,
    crea_pdf_con_testo,
)

sys.stdout.reconfigure(encoding="utf-8")

MIN_BYTES_AUDIO = 1000
ENDPOINT_RICHIESTI = (
    "/api/session/start",
    "/api/session/turn",
    "/api/session/end",
    "/api/cv/parse",
    "/api/health",
)

esiti = {"passati": 0, "falliti": 0}


def verifica(condizione: bool, messaggio: str) -> None:
    if not condizione:
        raise AssertionError(messaggio)


async def esegui(nome: str, funzione) -> bool:
    try:
        await funzione()
    except Exception as errore:  # noqa: BLE001 - il test riporta qualsiasi guasto
        esiti["falliti"] += 1
        print(f"  ❌ {nome} -> {type(errore).__name__}: {errore}")
        return False
    esiti["passati"] += 1
    print(f"  ✅ {nome}")
    return True


async def verifica_prerequisiti(client: httpx.AsyncClient) -> int:
    try:
        salute = await client.get("/api/health")
    except httpx.ConnectError:
        print(f"❌ Server non raggiungibile su {client.base_url}")
        print("   Avvialo con `python main.py` (o uvicorn) e rilancia questo test.")
        return 2
    except httpx.TimeoutException:
        print(f"❌ Timeout su {client.base_url}/api/health")
        return 2

    if salute.status_code != 200:
        print(f"❌ /api/health ha risposto {salute.status_code}")
        return 2

    specifica = (await client.get("/openapi.json")).json()
    percorsi = set(specifica.get("paths", {}).keys())
    mancanti = [p for p in ENDPOINT_RICHIESTI if p not in percorsi]
    if mancanti:
        print(f"❌ Endpoint mancanti sul server: {mancanti}")
        print("   Integra/riavvia il server con `routers/turn.py` e `routers/sessions.py` aggiornati.")
        return 2
    return 0


# ---------------------------------------------------------------------------
# Casi sugli agenti (LLM reale, via HTTP)
# ---------------------------------------------------------------------------
async def verifica_audio(
    client: httpx.AsyncClient,
    audio_url: str | None,
    visemes: list,
    contesto: str,
    richiedi_audio: bool,
) -> None:
    verifica(isinstance(visemes, list), f"{contesto}: visemes non è una lista")
    if audio_url is None:
        verifica(visemes == [], f"{contesto}: fallback TTS con visemes={visemes!r}")
        if richiedi_audio:
            raise AssertionError(
                f"{contesto}: --con-audio richiesto ma audioUrl=None (ElevenLabs non configurato)"
            )
        return
    verifica(
        isinstance(audio_url, str) and audio_url.startswith("/static/"),
        f"{contesto}: audioUrl inatteso {audio_url!r}",
    )
    risposta = await client.get(audio_url)
    verifica(risposta.status_code == 200, f"{contesto}: GET {audio_url} -> {risposta.status_code}")
    verifica(len(risposta.content) > MIN_BYTES_AUDIO, f"{contesto}: MP3 troppo piccolo")


async def caso_health(client: httpx.AsyncClient) -> None:
    salute = await client.get("/api/health")
    verifica(salute.status_code == 200 and salute.json().get("status") == "healthy", "/api/health non healthy")


async def caso_cv_parser(client: httpx.AsyncClient, stato: dict) -> None:
    pdf = crea_pdf_con_testo("Python Docker Kubernetes")
    risposta = await client.post(
        "/api/cv/parse", files={"file": ("cv.pdf", pdf, "application/pdf")}
    )
    verifica(
        risposta.status_code == 200,
        f"/api/cv/parse: {risposta.status_code} {risposta.text[:300]}",
    )
    cv_json = risposta.json().get("cv_json")
    verifica(isinstance(cv_json, dict), "cv_json non è un oggetto")
    for campo in ("competenze", "progetti"):
        verifica(isinstance(cv_json.get(campo), list), f"cv_json.{campo} non è una lista")
    verifica(len(cv_json["competenze"]) > 0, "CV Parser: nessuna competenza estratta")
    stato["cv_json"] = cv_json


async def caso_interviewer_start(client: httpx.AsyncClient, stato: dict, richiedi_audio: bool) -> None:
    risposta = await client.post(
        "/api/session/start",
        json={
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "cv_json": stato.get("cv_json"),
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/api/session/start: {risposta.status_code} {risposta.text[:300]}",
    )
    dati = risposta.json()
    verifica(bool(dati.get("sessionId")), "sessionId vuoto")
    verifica(str(dati.get("turnId", "")).startswith("turn-"), f"turnId inatteso {dati.get('turnId')!r}")
    domanda = dati.get("questionText", "")
    verifica(isinstance(domanda, str) and len(domanda) > 20, f"Interviewer: domanda troppo corta {domanda!r}")
    verifica(dati.get("gesture") == "explain", f"gesture inattesa {dati.get('gesture')!r}")
    await verifica_audio(client, dati.get("audioUrl"), dati.get("visemes"), "/start", richiedi_audio)

    stato["sessione"] = dati
    stato["domanda"] = domanda
    stato["valutazioni"] = []
    stato["cronologia"] = []
    print(f"     domanda Interviewer: {domanda[:100]}…")


async def caso_turni(client: httpx.AsyncClient, stato: dict, richiedi_audio: bool) -> None:
    verifica("sessione" in stato, "sessione non avviata")
    for numero in range(1, TURNI_ATTESI + 1):
        risposta = await client.post(
            "/api/session/turn",
            json={
                "sessionId": stato["sessione"]["sessionId"],
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "cv_json": stato.get("cv_json"),
                "domanda": stato["domanda"],
                "trascrizione": TRASCRIZIONI[numero - 1],
                "cronologia": stato["cronologia"],
            },
        )
        verifica(
            risposta.status_code == 200,
            f"/api/session/turn n.{numero}: {risposta.status_code} {risposta.text[:300]}",
        )
        dati = risposta.json()
        valutazione = dati.get("valutazione") or {}

        # Evaluator: voti interi 1-10 e campi testuali.
        for metrica in METRICHE:
            voto = valutazione.get(metrica)
            verifica(
                isinstance(voto, (int, float)) and 1 <= int(voto) <= 10,
                f"Evaluator: {metrica} fuori da 1-10 ({voto!r})",
            )
        verifica(
            isinstance(valutazione.get("suggerimento"), str),
            "Evaluator: suggerimento mancante",
        )
        verifica(
            isinstance(valutazione.get("better_answer"), str),
            "Evaluator: better_answer mancante",
        )
        stato["valutazioni"].append({m: int(valutazione[m]) for m in METRICHE})
        stato["cronologia"].append(
            {"domanda": stato["domanda"], "trascrizione": TRASCRIZIONI[numero - 1]}
        )

        # Interviewer: prossima domanda oppure chiusura al sesto turno.
        if numero < TURNI_ATTESI:
            verifica(
                dati.get("colloquio_terminato") is False,
                f"Interviewer: colloquio_terminato inatteso al turno {numero}",
            )
            prossima = dati.get("prossimaDomanda")
            verifica(
                isinstance(prossima, str) and len(prossima) > 10,
                f"Interviewer: prossimaDomanda mancante al turno {numero}",
            )
            await verifica_audio(
                client, dati.get("audioUrl"), dati.get("visemes"), f"/turn n.{numero}", richiedi_audio
            )
            stato["domanda"] = prossima
            print(f"     turno {numero}/{TURNI_ATTESI}: {prossima[:80]}…")
        else:
            verifica(
                dati.get("colloquio_terminato") is True,
                "Interviewer: il colloquio deve chiudersi al 6° turno",
            )
            verifica(dati.get("prossimaDomanda") is None, "6° turno: prossimaDomanda deve essere None")
            print(f"     turno {numero}/{TURNI_ATTESI}: colloquio terminato")

    # 7° turno rifiutato.
    risposta = await client.post(
        "/api/session/turn",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "domanda": "Domanda extra?",
            "trascrizione": "Risposta extra.",
        },
    )
    verifica(risposta.status_code == 400, f"7° turno: {risposta.status_code} (atteso 400)")


async def caso_reporter(client: httpx.AsyncClient, stato: dict) -> None:
    verifica(stato.get("valutazioni"), "nessun turno completato")
    attesi = calcola_attesi(stato["valutazioni"])

    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            # voti finti: il Reporter deve usare i turni salvati dal server
            "valutazioni": [{"chiarezza": 1, "struttura_star": 1, "esempi_concreti": 1}],
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/api/session/end: {risposta.status_code} {risposta.text[:300]}",
    )
    report = risposta.json().get("report", {})
    for campo in (
        "overall_previous",
        "overall_current",
        "stats_current",
        "paura_attuale",
        "metrica_paura",
        "paura_superata",
        "prossime_paure",
        "badges",
        "improvements",
        "final_tip",
    ):
        verifica(campo in report, f"Reporter: campo '{campo}' mancante")

    for metrica in METRICHE:
        atteso = attesi["stats"][metrica]
        ottenuto = report["stats_current"].get(metrica)
        verifica(
            isinstance(ottenuto, (int, float)) and abs(float(ottenuto) - atteso) <= 0.2,
            f"Reporter: stats_current.{metrica}={ottenuto!r} atteso ~{atteso}",
        )
    verifica(
        abs(float(report["overall_current"]) - attesi["overall"]) <= 0.2,
        f"Reporter: overall={report['overall_current']!r} atteso ~{attesi['overall']}",
    )
    verifica(
        report["metrica_paura"] == METRICA_ATTESA,
        f"Reporter: metrica_paura={report['metrica_paura']!r}",
    )
    verifica(
        report["paura_superata"] is attesi["paura_superata"],
        "Reporter: paura_superata incoerente con le medie",
    )
    attese_prossime = 3 if attesi["paura_superata"] else 0
    verifica(
        len(report["prossime_paure"]) == attese_prossime,
        f"Reporter: prossime_paure={len(report['prossime_paure'])}, attese {attese_prossime}",
    )
    verifica(
        isinstance(report.get("badges"), list)
        and isinstance(report.get("improvements"), list)
        and isinstance(report.get("final_tip"), str),
        "Reporter: badges/improvements/final_tip di tipo inatteso",
    )
    stato["report"] = report
    print(
        f"     report Reporter: overall {report['overall_current']}, "
        f"paura superata {report['paura_superata']}"
    )

    # Secondo /end: overall_previous e sticky.
    sticky = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "valutazioni": [{"chiarezza": 10, "struttura_star": 10, "esempi_concreti": 10}],
            "report_precedente": stato["report"],
        },
    )
    verifica(sticky.status_code == 200, f"secondo /end: {sticky.status_code}")
    report_2 = sticky.json().get("report", {})
    verifica(
        report_2.get("overall_previous") == report["overall_current"],
        f"Reporter: overall_previous={report_2.get('overall_previous')!r}",
    )
    verifica(
        report_2.get("paura_superata") == report["paura_superata"],
        "Reporter: sticky non rispettato",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def leggi_argomenti() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test dal vivo degli agenti HireMate su una porta, via API HTTP."
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000",
        help="URL del server (default http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="timeout per richiesta in secondi (default 120)",
    )
    parser.add_argument(
        "--con-audio",
        action="store_true",
        help="richiede l'audio ElevenLabs reale (di default il fallback è accettato)",
    )
    return parser.parse_args()


async def main() -> int:
    argomenti = leggi_argomenti()
    richiedi_audio = argomenti.con_audio
    print("🌐 TEST AGENTI SU PORTA (API HTTP, LLM reale) — consuma quota LLM\n")
    print(f"Server: {argomenti.url}")
    print(f"Audio richiesto: {'sì (--con-audio)' if richiedi_audio else 'no (fallback accettato)'}\n")

    async with httpx.AsyncClient(base_url=argomenti.url, timeout=argomenti.timeout) as client:
        codice = await verifica_prerequisiti(client)
        if codice:
            return codice

        stato: dict = {}
        print("=" * 70)
        await esegui("GET /api/health", lambda: caso_health(client))
        await esegui("CV Parser via /api/cv/parse", lambda: caso_cv_parser(client, stato))
        avviata = await esegui(
            "Interviewer via /start", lambda: caso_interviewer_start(client, stato, richiedi_audio)
        )
        if avviata:
            await esegui(
                f"Evaluator + Interviewer sui {TURNI_ATTESI} turni",
                lambda: caso_turni(client, stato, richiedi_audio),
            )
            if stato.get("valutazioni"):
                await esegui("Reporter via /end", lambda: caso_reporter(client, stato))

    totale = esiti["passati"] + esiti["falliti"]
    print("\n" + "=" * 70)
    print(f"TOTALE: {totale}   PASSATI: {esiti['passati']}   FALLITI: {esiti['falliti']}")
    print("=" * 70)
    if esiti["falliti"]:
        print("\n❌ ALCUNI TEST SONO FALLITI")
        return 1
    print("\n🎉 TUTTI GLI AGENTI RISPOSTONO BENE SULLA PORTA")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
