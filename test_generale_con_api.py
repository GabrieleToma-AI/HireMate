"""Test REALE end-to-end di HireMate con i servizi veri (non fallback).

Differenza con `test_generale.py`:
- richiede **Supabase** e **Azure TTS** configurati davvero (niente in-memory,
  niente audio nullo): se mancano, il test si ferma subito con codice 2;
- avvia da solo **due** processi uvicorn sullo stesso server (prima e dopo un
  riavvio) per verificare la **persistenza reale su database**;
- verifica l'audio vero: `audioUrl` non nullo, `visemes` non vuoti, MP3
  scaricabile da `/static/...`;
- verifica che `/turn` salvi i turni nel DB e che `/end` li rilegga dal DB
  anche dopo il riavvio del server.

Prerequisiti (nel `.env`, mai committare i valori reali)
--------------------------------------------------------
- `SUPABASE_URL`, `SUPABASE_KEY` reali (non segnaposto) e `JWT_SECRET`;
- `AZURE_SPEECH_KEY`, `AZURE_SPEECH_REGION` reali (+ `AZURE_SPEECH_VOICE` opzionale);
- `GEMINI_API_KEY` o `DEEPSEEK_API_KEY` per l'LLM;
- `pip install -r requirements.txt` (include `azure-cognitiveservices-speech`).

Uso
---
    python test_generale_con_api.py
    python test_generale_con_api.py --porta 8010 --timeout 180

Codici di uscita: 0 = tutto ok, 1 = test falliti, 2 = prerequisiti mancanti.

Nota sul codice attuale: se Supabase è configurato ma `/start` non crea la riga
in `sessions`, il primo `/turn` risponde 500 (FK `turns.session_id`). Questo
test lo segnala esplicitamente: è il divario da chiudere perché il flusso reale
sia verde. Senza credenziali reali il test NON può passare: è voluto.

Consuma quota LLM e Azure: NON fa parte della CI.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

from test_generale import (
    CORSO,
    ENDPOINT_ATTESI,
    METRICA_ATTESA,
    METRICHE,
    NUOVA_PAURA,
    PROFILO,
    SCHEMI_ATTESI,
    TRASCRIZIONI,
    TURNI_ATTESI,
    calcola_attesi,
    crea_pdf_con_testo,
)

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
PIN = "7391"
MIN_BYTES_AUDIO = 1000
SEGNAPOSTO = {
    "",
    "segnaposto",
    "https://xxx.supabase.co",
    "inserisci_la_tua_chiave_azure",
}

esiti = {"passati": 0, "falliti": 0, "saltati": 0}
note_salti: list[str] = []


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------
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


def salta(nome: str, motivo: str) -> None:
    esiti["saltati"] += 1
    note_salti.append(f"{nome}: {motivo}")
    print(f"  ⏭️  {nome} -> SALTATO: {motivo}")


def valore_env(nome: str) -> str:
    return (os.getenv(nome) or "").strip()


def controlla_configurazione(richiedi_audio: bool = True) -> list[str]:
    """Restituisce le variabili mancanti/segnaposto per un test coi servizi veri."""
    mancanti: list[str] = []
    nomi = ["SUPABASE_URL", "SUPABASE_KEY", "JWT_SECRET"]
    if richiedi_audio:
        nomi += ["AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION"]
    for nome in nomi:
        valore = valore_env(nome)
        if valore in SEGNAPOSTO or valore.startswith("inserisci"):
            mancanti.append(nome)
    if not (valore_env("GEMINI_API_KEY") or valore_env("DEEPSEEK_API_KEY")):
        mancanti.append("GEMINI_API_KEY (o DEEPSEEK_API_KEY)")
    return mancanti


# ---------------------------------------------------------------------------
# Gestione dei processi uvicorn
# ---------------------------------------------------------------------------
def avvia_server(porta: int) -> subprocess.Popen:
    comando = [
        sys.executable,
        "-B",
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(porta),
        "--log-level",
        "warning",
    ]
    return subprocess.Popen(
        comando,
        cwd=str(BASE_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def ferma_server(processo: subprocess.Popen | None) -> None:
    if processo is None or processo.poll() is not None:
        return
    processo.terminate()
    try:
        processo.wait(timeout=10)
    except subprocess.TimeoutExpired:
        processo.kill()
        processo.wait(timeout=5)


async def attendi_server(client: httpx.AsyncClient, secondi: float) -> bool:
    scadenza = time.monotonic() + secondi
    while time.monotonic() < scadenza:
        try:
            risposta = await client.get("/api/health")
            if risposta.status_code == 200:
                return True
        except httpx.TransportError:
            pass
        await asyncio.sleep(1)
    return False


# ---------------------------------------------------------------------------
# Casi fase 1 (server appena avviato)
# ---------------------------------------------------------------------------
async def caso_swagger(client: httpx.AsyncClient) -> None:
    docs = await client.get("/docs")
    verifica(docs.status_code == 200 and "swagger" in docs.text.lower(), "/docs non disponibile")

    specifica = (await client.get("/openapi.json")).json()
    percorsi = specifica.get("paths", {})
    mancanti = [
        f"{metodo.upper()} {percorso}"
        for percorso, metodi in ENDPOINT_ATTESI.items()
        for metodo in metodi
        if metodo not in percorsi.get(percorso, {})
    ]
    verifica(not mancanti, f"endpoint assenti in OpenAPI: {mancanti}")

    schemi = specifica.get("components", {}).get("schemas", {})
    for nome, campi in SCHEMI_ATTESI.items():
        verifica(nome in schemi, f"schema '{nome}' assente in OpenAPI")
        for campo in campi:
            verifica(
                campo in schemi[nome].get("properties", {}),
                f"schema '{nome}': campo '{campo}' assente",
            )


async def caso_health(client: httpx.AsyncClient) -> None:
    risposta = await client.get("/api/health")
    verifica(risposta.status_code == 200, f"/api/health: {risposta.status_code}")
    verifica(risposta.json().get("status") == "healthy", "health non healthy")


async def caso_validazioni(client: httpx.AsyncClient) -> None:
    risposta = await client.post(
        "/api/session/start",
        json={"corso": "Corso Inventato", "profilo_soft_skill": PROFILO},
    )
    verifica(risposta.status_code == 422, f"corso invalido: {risposta.status_code}")

    risposta = await client.post(
        "/api/cv/parse",
        files={"file": ("cv.txt", b"ciao", "text/plain")},
    )
    verifica(risposta.status_code == 415, f"CV non PDF: {risposta.status_code}")

    risposta = await client.post(
        "/api/users/register",
        json={
            "nickname": "api_pin_non_cifre",
            "pin": "abcd",
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
        },
    )
    verifica(risposta.status_code == 422, f"PIN non numerico: {risposta.status_code}")


async def caso_registrazione(
    client: httpx.AsyncClient, stato: dict
) -> None:
    nickname = f"reale{int(time.time()) % 1_000_000:06d}"
    corpo = {
        "nickname": nickname,
        "pin": PIN,
        "corso": CORSO,
        "profilo_soft_skill": PROFILO,
    }
    registrazione = await client.post("/api/users/register", json=corpo)
    verifica(
        registrazione.status_code == 200,
        f"register: {registrazione.status_code} {registrazione.text[:300]} "
        "(stato 500 = Supabase non raggiungibile o schema non applicato)",
    )
    dati = registrazione.json()
    verifica(bool(dati.get("user_id")) and bool(dati.get("token")), "register incompleto")

    doppione = await client.post("/api/users/register", json=corpo)
    verifica(doppione.status_code == 422, f"nickname duplicato: {doppione.status_code}")

    login = await client.post(
        "/api/users/login", json={"nickname": nickname, "pin": PIN}
    )
    verifica(login.status_code == 200, f"login: {login.status_code}")
    stato["token"] = login.json()["token"]
    stato["nickname"] = nickname

    pin_errato = "0000" if PIN != "0000" else "9999"
    sbagliato = await client.post(
        "/api/users/login", json={"nickname": nickname, "pin": pin_errato}
    )
    verifica(sbagliato.status_code == 401, f"PIN errato: {sbagliato.status_code}")

    utente = await client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {stato['token']}"}
    )
    verifica(utente.status_code == 200, f"/me: {utente.status_code}")
    verifica(utente.json().get("nickname") == nickname, "/me: nickname inatteso")
    print(f"     utente reale {nickname} creato")


async def caso_cv(client: httpx.AsyncClient, stato: dict) -> None:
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
    verifica(isinstance(cv_json.get("competenze"), list), "competenze non è una lista")
    stato["cv_json"] = cv_json


async def verifica_audio_reale(
    client: httpx.AsyncClient,
    audio_url: str | None,
    visemes: list,
    contesto: str,
    richiedi_audio: bool = True,
) -> None:
    if not richiedi_audio:
        # Modalità --senza-audio: interessa solo che il contratto sia coerente.
        if audio_url is None:
            verifica(
                visemes == [],
                f"{contesto}: audioUrl null ma visemes non vuoti",
            )
            return
    verifica(
        audio_url is not None,
        f"{contesto}: audioUrl=None -> TTS in fallback. Servono AZURE_SPEECH_KEY/"
        "AZURE_SPEECH_REGION reali e il pacchetto azure-cognitiveservices-speech",
    )
    verifica(
        isinstance(audio_url, str) and audio_url.startswith("/static/"),
        f"{contesto}: audioUrl inatteso {audio_url!r}",
    )
    verifica(
        isinstance(visemes, list) and len(visemes) > 0,
        f"{contesto}: visemes vuoti con audio reale",
    )
    verifica(
        all(
            isinstance(v, dict)
            and isinstance(v.get("time"), int)
            and isinstance(v.get("visemeId"), int)
            for v in visemes
        ),
        f"{contesto}: formato visemes inatteso {visemes[:3]!r}",
    )
    risposta = await client.get(audio_url)
    verifica(risposta.status_code == 200, f"{contesto}: GET {audio_url} -> {risposta.status_code}")
    verifica(
        len(risposta.content) > MIN_BYTES_AUDIO,
        f"{contesto}: MP3 troppo piccolo ({len(risposta.content)} byte)",
    )


async def caso_start(
    client: httpx.AsyncClient, stato: dict, richiedi_audio: bool = True
) -> None:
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
        f"/start: {risposta.status_code} {risposta.text[:300]}",
    )
    dati = risposta.json()
    verifica(bool(dati.get("sessionId")), "/start: sessionId vuoto")
    verifica(
        str(dati.get("turnId", "")).startswith("turn-"),
        f"/start: turnId inatteso {dati.get('turnId')!r}",
    )
    await verifica_audio_reale(
        client, dati.get("audioUrl"), dati.get("visemes"), "/start", richiedi_audio
    )

    stato["sessione"] = dati
    stato["domanda"] = dati["questionText"]
    stato["cronologia"] = []
    stato["valutazioni"] = []
    print(f"     sessione reale {dati['sessionId'][:12]}…")


async def caso_turni(
    client: httpx.AsyncClient, stato: dict, richiedi_audio: bool = True
) -> None:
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
            f"/turn n.{numero}: {risposta.status_code} {risposta.text[:300]} "
            "(500: manca la riga in `sessions` creata da /start -> FK turns.session_id)",
        )
        dati = risposta.json()
        valutazione = dati.get("valutazione") or {}
        for metrica in METRICHE:
            voto = valutazione.get(metrica)
            verifica(
                isinstance(voto, (int, float)) and 1 <= int(voto) <= 10,
                f"/turn n.{numero}: {metrica} fuori da 1-10 ({voto!r})",
            )
        stato["valutazioni"].append(
            {metrica: int(valutazione[metrica]) for metrica in METRICHE}
        )
        stato["cronologia"].append(
            {"domanda": stato["domanda"], "trascrizione": TRASCRIZIONI[numero - 1]}
        )

        if numero < TURNI_ATTESI:
            verifica(
                dati.get("colloquio_terminato") is False,
                f"/turn n.{numero}: colloquio_terminato deve essere False",
            )
            prossima = dati.get("prossimaDomanda")
            verifica(
                isinstance(prossima, str) and len(prossima) > 10,
                f"/turn n.{numero}: prossimaDomanda mancante",
            )
            await verifica_audio_reale(
                client,
                dati.get("audioUrl"),
                dati.get("visemes"),
                f"/turn n.{numero}",
                richiedi_audio,
            )
            stato["domanda"] = prossima
        else:
            verifica(
                dati.get("colloquio_terminato") is True,
                f"/turn n.{numero}: atteso colloquio_terminato=True",
            )
            verifica(
                dati.get("prossimaDomanda") is None,
                f"/turn n.{numero}: prossimaDomanda deve essere null",
            )
        print(f"     turno reale {numero}/{TURNI_ATTESI}")


async def caso_settimo(client: httpx.AsyncClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata")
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
    verifica(risposta.status_code == 400, f"7° turno: {risposta.status_code}")


async def caso_end(client: httpx.AsyncClient, stato: dict) -> None:
    verifica(stato.get("valutazioni"), "nessun turno completato")
    attesi = calcola_attesi(stato["valutazioni"])
    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            # voti finti: il server deve leggere i turni dal DB
            "valutazioni": [
                {"chiarezza": 1, "struttura_star": 1, "esempi_concreti": 1}
            ],
            "report_precedente": None,
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/end: {risposta.status_code} {risposta.text[:300]}",
    )
    report = risposta.json().get("report", {})
    verifica(isinstance(report, dict) and report, "/end: report vuoto")
    for metrica in METRICHE:
        atteso = attesi["stats"][metrica]
        ottenuto = report.get("stats_current", {}).get(metrica)
        verifica(
            isinstance(ottenuto, (int, float)) and abs(float(ottenuto) - atteso) <= 0.2,
            f"stats_current.{metrica}={ottenuto!r} atteso ~{atteso}: /end non sta "
            "leggendo i turni dal DB",
        )
    verifica(
        abs(float(report.get("overall_current", 0)) - attesi["overall"]) <= 0.2,
        f"overall_current={report.get('overall_current')!r} atteso ~{attesi['overall']}",
    )
    verifica(
        report.get("paura_attuale") == PROFILO["ansia_principale"],
        "paura_attuale inattesa",
    )
    verifica(
        report.get("metrica_paura") == METRICA_ATTESA,
        f"metrica_paura={report.get('metrica_paura')!r}",
    )
    verifica(
        report.get("paura_superata") is attesi["paura_superata"],
        "paura_superata incoerente con le medie dei turni",
    )
    stato["report"] = report
    stato["stats"] = attesi["stats"]
    print(
        f"     report reale: overall {report.get('overall_current')}, "
        f"paura superata {report.get('paura_superata')}"
    )


# ---------------------------------------------------------------------------
# Casi fase 2 (dopo il riavvio del server: prova la persistenza reale)
# ---------------------------------------------------------------------------
async def caso_login_dopo_riavvio(client: httpx.AsyncClient, stato: dict) -> None:
    verifica(stato.get("nickname"), "utente della fase 1 non disponibile")
    risposta = await client.post(
        "/api/users/login",
        json={"nickname": stato["nickname"], "pin": PIN},
    )
    verifica(
        risposta.status_code == 200,
        f"login dopo riavvio: {risposta.status_code} -> l'utente non è persistito "
        "(DB non configurato o fallback in-memory)",
    )
    stato["token"] = risposta.json()["token"]
    print(f"     utente {stato['nickname']} ritrovato dopo il riavvio")


async def caso_end_dopo_riavvio(client: httpx.AsyncClient, stato: dict) -> None:
    verifica(stato.get("report"), "report della fase 1 non disponibile")
    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "valutazioni": [
                {"chiarezza": 10, "struttura_star": 10, "esempi_concreti": 10}
            ],
            "report_precedente": stato["report"],
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/end dopo riavvio: {risposta.status_code} {risposta.text[:300]}",
    )
    report = risposta.json().get("report", {})
    verifica(
        report.get("stats_previous") == stato["stats"],
        "i turni non sono persistiti: stats_previous diverso da prima del riavvio",
    )
    verifica(
        report.get("overall_previous") == stato["report"].get("overall_current"),
        "overall_previous diverso dal report precedente",
    )
    print("     turni e report ritrovati dopo il riavvio")


async def caso_update_fear(client: httpx.AsyncClient, stato: dict) -> None:
    verifica(stato.get("token"), "token non disponibile")
    intestazioni = {"Authorization": f"Bearer {stato['token']}"}
    risposta = await client.patch(
        "/api/users/update-fear",
        json={"nuova_paura": NUOVA_PAURA},
        headers=intestazioni,
    )
    verifica(risposta.status_code == 200, f"update-fear: {risposta.status_code} {risposta.text[:200]}")
    utente = await client.get("/api/users/me", headers=intestazioni)
    verifica(utente.status_code == 200, f"/me dopo update-fear: {utente.status_code}")
    verifica(
        utente.json().get("ansia_principale") == NUOVA_PAURA,
        "update-fear non persistito su DB",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def leggi_argomenti() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test REALE E2E di HireMate con Supabase e Azure TTS veri."
    )
    parser.add_argument("--porta", type=int, default=8010, help="porta del server di test (default 8010)")
    parser.add_argument("--timeout", type=float, default=180.0, help="timeout per richiesta (secondi)")
    parser.add_argument(
        "--avvio-timeout",
        type=float,
        default=90.0,
        help="attesa massima per l'avvio del server (secondi)",
    )
    parser.add_argument(
        "--senza-audio",
        action="store_true",
        help="richiede solo DB+LLM veri: accetta il fallback TTS (audioUrl=None)",
    )
    return parser.parse_args()


async def main() -> int:
    argomenti = leggi_argomenti()
    load_dotenv(BASE_DIR / ".env")
    richiedi_audio = not argomenti.senza_audio

    print("🔬 TEST REALE END-TO-END (Supabase + Azure TTS + LLM veri)\n")
    print(f"Porta di test: {argomenti.porta}   (consuma quota LLM e Azure)")
    print(
        "Audio Azure richiesto: "
        + ("sì" if richiedi_audio else "no (--senza-audio: audio in fallback ammesso)")
        + "\n"
    )

    mancanti = controlla_configurazione(richiedi_audio)
    if mancanti:
        print("❌ Prerequisiti mancanti nel .env per un test coi servizi veri:")
        for nome in mancanti:
            print(f"   - {nome}")
        print("\n   Configura i valori reali (mai committarli) e rilancia.")
        print("   Senza Supabase/Azure questo test non può passare: usa test_generale.py")
        print("   per la variante con fallback in-memory.")
        return 2

    base_url = f"http://127.0.0.1:{argomenti.porta}"
    stato: dict = {}
    processo: subprocess.Popen | None = None

    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=argomenti.timeout) as client:
            # La porta deve essere libera: non vogliamo riusare/killare un server altrui.
            if await attendi_server(client, 2):
                print(f"❌ La porta {argomenti.porta} è già occupata: usa --porta diversa.")
                return 2

            processo = avvia_server(argomenti.porta)
            if not await attendi_server(client, argomenti.avvio_timeout):
                print("❌ Il server non risponde: controlla i log con `python main.py`.")
                return 2
            print("=" * 70)
            print("\n📋 CONTRATTO E GUARDRAIL")
            await esegui("Swagger /docs e contratto OpenAPI", lambda: caso_swagger(client))
            await esegui("GET /api/health", lambda: caso_health(client))
            await esegui("Validazioni 422/415", lambda: caso_validazioni(client))

            print("\n🔐 AUTH REALE (Supabase)")
            await esegui("register/login/me sul DB", lambda: caso_registrazione(client, stato))

            print("\n📄 CV (LLM reale)")
            await esegui("PDF -> cv_json", lambda: caso_cv(client, stato))

            print("\n🎤 COLLOQUIO")
            etichetta_audio = (
                "audio Azure reale" if richiedi_audio else "audio in fallback"
            )
            avviata = await esegui(
                f"/start ({etichetta_audio})",
                lambda: caso_start(client, stato, richiedi_audio),
            )
            if avviata:
                await esegui(
                    f"/turn x{TURNI_ATTESI} e persistenza DB",
                    lambda: caso_turni(client, stato, richiedi_audio),
                )
                await esegui("7° turno rifiutato", lambda: caso_settimo(client, stato))
                await esegui("/end dal DB", lambda: caso_end(client, stato))

            if stato.get("sessione") and stato.get("nickname"):
                print("\n♻️ PERSISTENZA REALE (riavvio del server)")
                ferma_server(processo)
                await asyncio.sleep(1)  # lascia liberare la porta su Windows
                processo = avvia_server(argomenti.porta)
                if not await attendi_server(client, argomenti.avvio_timeout):
                    print("❌ Il server non è ripartito dopo il riavvio.")
                    return 2
                await esegui(
                    "Login dopo riavvio (utente su DB)",
                    lambda: caso_login_dopo_riavvio(client, stato),
                )
                if stato.get("report"):
                    await esegui(
                        "Turni e report dopo riavvio (DB)",
                        lambda: caso_end_dopo_riavvio(client, stato),
                    )
                if stato.get("token"):
                    await esegui(
                        "update-fear persistito su DB",
                        lambda: caso_update_fear(client, stato),
                    )
            else:
                salta(
                    "Fase di persistenza (riavvio server)",
                    "fase 1 incompleta: nessuna sessione/utente reale creato",
                )
    finally:
        ferma_server(processo)

    totale = esiti["passati"] + esiti["falliti"] + esiti["saltati"]
    print("\n" + "=" * 70)
    print(
        f"TOTALE: {totale}   PASSATI: {esiti['passati']}   "
        f"FALLITI: {esiti['falliti']}   SALTATI: {esiti['saltati']}"
    )
    print("=" * 70)
    for nota in note_salti:
        print(f"  ⏭️  {nota}")
    if esiti["falliti"]:
        print("\n❌ ALCUNI TEST SONO FALLITI (servizi reali non allineati)")
        return 1
    print("\n🎉 TUTTI I TEST REALI SONO PASSATI")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
