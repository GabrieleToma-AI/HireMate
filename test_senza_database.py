"""Test end-to-end SENZA DATABASE di HireMate, tramite le API HTTP reali.

Cosa verifica
-------------
Il backend in modalità "senza Supabase": il DB cade su `FakeDbClient` in-memory
e il colloquio deve funzionare lo stesso. Le chiamate passano dalle vere API
HTTP (Swagger/OpenAPI), non da funzioni interne:

1. contratto Swagger/OpenAPI e health;
2. auth in-memory: register, login, /me, nickname duplicato;
3. CV reale via LLM, poi /start, 6 turni e /end con i turni letti dal server;
4. **audio Azure vero**: `audioUrl` non nullo, `visemes` non vuoti e MP3
   scaricabile da `/static/...` (niente fallback silenzioso);
5. riavvio del server: utenti e turni devono sparire (è la prova che senza DB
   i dati sono volatili) e la registrazione ricomincia da zero.

Prerequisiti (.env)
-------------------
- `AZURE_SPEECH_KEY` e `AZURE_SPEECH_REGION` **reali** (TTS vero, non fallback);
- `GEMINI_API_KEY` o `DEEPSEEK_API_KEY` per l'LLM;
- `SUPABASE_URL`/`SUPABASE_KEY` **assenti o segnaposto** (questo test è senza DB);
- `pip install -r requirements.txt` (include `azure-cognitiveservices-speech`);
- nessun server richiesto: lo script avvia e ferma da solo uvicorn sulla porta
  di test (default 8012).

Uso
---
    python test_senza_database.py
    python test_senza_database.py --porta 8012 --timeout 240

Codici di uscita: 0 = tutto ok, 1 = test falliti, 2 = prerequisiti mancanti.

Consuma quota LLM e Azure: NON fa parte della CI.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import os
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
from test_generale_con_api import (
    BASE_DIR,
    SEGNAPOSTO,
    attendi_server,
    avvia_server,
    ferma_server,
)

sys.stdout.reconfigure(encoding="utf-8")

PIN = "5813"
MIN_BYTES_AUDIO = 1000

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


def controlla_ambiente() -> tuple[list[str], list[str]]:
    """Restituisce (variabili mancanti, problemi di configurazione)."""
    mancanti: list[str] = []
    problemi: list[str] = []

    for nome in ("AZURE_SPEECH_KEY", "AZURE_SPEECH_REGION"):
        valore = valore_env(nome)
        if valore in SEGNAPOSTO or valore.startswith("inserisci"):
            mancanti.append(nome)

    for nome in ("SUPABASE_URL", "SUPABASE_KEY"):
        valore = valore_env(nome)
        if valore and valore not in SEGNAPOSTO and not valore.startswith("inserisci"):
            problemi.append(
                f"{nome} è impostato: questo test richiede la modalità senza DB "
                "(metti un segnaposto o commenta la riga nel .env)"
            )

    if not (valore_env("GEMINI_API_KEY") or valore_env("DEEPSEEK_API_KEY")):
        mancanti.append("GEMINI_API_KEY (o DEEPSEEK_API_KEY)")

    try:
        if importlib.util.find_spec("azure.cognitiveservices.speech") is None:
            mancanti.append("pacchetto azure-cognitiveservices-speech")
    except ModuleNotFoundError:
        mancanti.append("pacchetto azure-cognitiveservices-speech")

    return mancanti, problemi


# ---------------------------------------------------------------------------
# Casi (tutte le chiamate passano dalle API HTTP)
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
        "/api/cv/parse", files={"file": ("cv.txt", b"ciao", "text/plain")}
    )
    verifica(risposta.status_code == 415, f"CV non PDF: {risposta.status_code}")


async def caso_auth(client: httpx.AsyncClient, stato: dict) -> None:
    nickname = f"nodb{int(time.time()) % 1_000_000:06d}"
    corpo = {
        "nickname": nickname,
        "pin": PIN,
        "corso": CORSO,
        "profilo_soft_skill": PROFILO,
    }
    registrazione = await client.post("/api/users/register", json=corpo)
    verifica(
        registrazione.status_code == 200,
        f"register: {registrazione.status_code} {registrazione.text[:300]}",
    )
    dati = registrazione.json()
    verifica(bool(dati.get("user_id")) and bool(dati.get("token")), "register incompleto")

    doppione = await client.post("/api/users/register", json=corpo)
    verifica(doppione.status_code == 422, f"nickname duplicato: {doppione.status_code}")

    login = await client.post(
        "/api/users/login", json={"nickname": nickname, "pin": PIN}
    )
    verifica(login.status_code == 200, f"login: {login.status_code}")
    token = login.json()["token"]

    pin_errato = "0000" if PIN != "0000" else "9999"
    sbagliato = await client.post(
        "/api/users/login", json={"nickname": nickname, "pin": pin_errato}
    )
    verifica(sbagliato.status_code == 401, f"PIN errato: {sbagliato.status_code}")

    utente = await client.get("/api/users/me", headers={"Authorization": f"Bearer {token}"})
    verifica(utente.status_code == 200, f"/me: {utente.status_code}")
    verifica(utente.json().get("nickname") == nickname, "/me: nickname inatteso")

    stato["nickname"] = nickname
    stato["token"] = token
    stato["corpo_registrazione"] = corpo
    print(f"     utente in-memory {nickname}")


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


async def verifica_audio_azure(
    client: httpx.AsyncClient, audio_url: str | None, visemes: list, contesto: str
) -> None:
    verifica(
        audio_url is not None,
        f"{contesto}: audioUrl=None -> TTS in fallback. Controlla AZURE_SPEECH_KEY/"
        "AZURE_SPEECH_REGION nel .env e riavvia il server",
    )
    verifica(
        isinstance(audio_url, str) and audio_url.startswith("/static/"),
        f"{contesto}: audioUrl inatteso {audio_url!r}",
    )
    verifica(
        isinstance(visemes, list) and len(visemes) > 0,
        f"{contesto}: visemes vuoti con audio reale (voce/regione Azure?)",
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
    verifica(
        risposta.status_code == 200,
        f"{contesto}: GET {audio_url} -> {risposta.status_code}",
    )
    verifica(
        len(risposta.content) > MIN_BYTES_AUDIO,
        f"{contesto}: MP3 troppo piccolo ({len(risposta.content)} byte)",
    )


async def caso_start(client: httpx.AsyncClient, stato: dict) -> None:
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
    await verifica_audio_azure(client, dati.get("audioUrl"), dati.get("visemes"), "/start")

    stato["sessione"] = dati
    stato["domanda"] = dati["questionText"]
    stato["cronologia"] = []
    stato["valutazioni"] = []
    print(f"     sessione in-memory {dati['sessionId'][:12]}… con audio Azure")


async def caso_turni(client: httpx.AsyncClient, stato: dict) -> None:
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
            f"/turn n.{numero}: {risposta.status_code} {risposta.text[:300]}",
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
            verifica(isinstance(prossima, str) and len(prossima) > 10, f"/turn n.{numero}: prossimaDomanda mancante")
            await verifica_audio_azure(
                client, dati.get("audioUrl"), dati.get("visemes"), f"/turn n.{numero}"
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
        print(f"     turno {numero}/{TURNI_ATTESI} (audio Azure)")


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
            # voti finti: il server deve usare i turni salvati in memoria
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
    for metrica in METRICHE:
        atteso = attesi["stats"][metrica]
        ottenuto = report.get("stats_current", {}).get(metrica)
        verifica(
            isinstance(ottenuto, (int, float)) and abs(float(ottenuto) - atteso) <= 0.2,
            f"stats_current.{metrica}={ottenuto!r} atteso ~{atteso}",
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
    print(
        f"     report in-memory: overall {report.get('overall_current')}, "
        f"paura superata {report.get('paura_superata')}"
    )


async def caso_update_fear(client: httpx.AsyncClient, stato: dict) -> None:
    intestazioni = {"Authorization": f"Bearer {stato['token']}"}
    risposta = await client.patch(
        "/api/users/update-fear",
        json={"nuova_paura": NUOVA_PAURA},
        headers=intestazioni,
    )
    verifica(risposta.status_code == 200, f"update-fear: {risposta.status_code}")
    utente = await client.get("/api/users/me", headers=intestazioni)
    verifica(
        utente.json().get("ansia_principale") == NUOVA_PAURA,
        "update-fear non riflesso da /me",
    )


# ---------------------------------------------------------------------------
# Casi dopo il riavvio: senza DB i dati devono sparire
# ---------------------------------------------------------------------------
async def caso_utente_sparito(client: httpx.AsyncClient, stato: dict) -> None:
    risposta = await client.post(
        "/api/users/login",
        json={"nickname": stato["nickname"], "pin": PIN},
    )
    verifica(
        risposta.status_code == 401,
        f"login dopo riavvio: {risposta.status_code} -> l'utente è persistito: "
        "il DB non è in modalità senza database",
    )
    print("     utente in-memory sparito dopo il riavvio (atteso)")

    con_token = await client.get(
        "/api/users/me", headers={"Authorization": f"Bearer {stato['token']}"}
    )
    verifica(
        con_token.status_code == 404,
        f"/me con vecchio token dopo riavvio: {con_token.status_code}, atteso 404",
    )


async def caso_turni_spariti(client: httpx.AsyncClient, stato: dict) -> None:
    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "valutazioni": [],
            "report_precedente": None,
        },
    )
    verifica(
        risposta.status_code == 422,
        f"/end con vecchia sessione dopo riavvio: {risposta.status_code} "
        "(atteso 422: i turni non sono persistiti senza DB)",
    )
    print("     turni in-memory spariti dopo il riavvio (atteso)")


async def caso_riregistrazione(client: httpx.AsyncClient, stato: dict) -> None:
    risposta = await client.post(
        "/api/users/register", json=stato["corpo_registrazione"]
    )
    verifica(
        risposta.status_code == 200,
        f"re-register dopo riavvio: {risposta.status_code} "
        "(memoria azzerata: lo stesso nickname deve essere di nuovo libero)",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def leggi_argomenti() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test end-to-end di HireMate SENZA database, via API HTTP, con TTS Azure reale."
    )
    parser.add_argument("--porta", type=int, default=8012, help="porta del server di test (default 8012)")
    parser.add_argument("--timeout", type=float, default=240.0, help="timeout per richiesta (secondi)")
    parser.add_argument(
        "--avvio-timeout", type=float, default=90.0, help="attesa massima per l'avvio del server (secondi)"
    )
    return parser.parse_args()


async def main() -> int:
    argomenti = leggi_argomenti()
    load_dotenv(BASE_DIR / ".env")

    print("🧪 TEST END-TO-END SENZA DATABASE (API HTTP + Azure TTS reale)\n")
    print(f"Porta di test: {argomenti.porta}   (consuma quota LLM e Azure)\n")

    mancanti, problemi = controlla_ambiente()
    if mancanti or problemi:
        if mancanti:
            print("❌ Prerequisiti mancanti nel .env:")
            for nome in mancanti:
                print(f"   - {nome}")
        if problemi:
            print("❌ Configurazione non adatta al test SENZA database:")
            for testo in problemi:
                print(f"   - {testo}")
        return 2

    base_url = f"http://127.0.0.1:{argomenti.porta}"
    stato: dict = {}
    processo = None

    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=argomenti.timeout) as client:
            if await attendi_server(client, 2):
                print(f"❌ La porta {argomenti.porta} è già occupata: usa --porta diversa.")
                return 2

            processo = avvia_server(argomenti.porta)
            if not await attendi_server(client, argomenti.avvio_timeout):
                print("❌ Il server non risponde: controlla i log con `python main.py`.")
                return 2
            print("=" * 70)
            await esegui("Swagger /docs e contratto OpenAPI", lambda: caso_swagger(client))
            await esegui("GET /api/health", lambda: caso_health(client))
            await esegui("Validazioni 422/415", lambda: caso_validazioni(client))

            print("\n🔐 AUTH IN-MEMORY (nessun DB)")
            await esegui("register/login/me", lambda: caso_auth(client, stato))

            print("\n📄 CV (LLM reale)")
            await esegui("PDF -> cv_json", lambda: caso_cv(client, stato))

            print("\n🎤 COLLOQUIO (turni in-memory, audio Azure reale)")
            avviata = await esegui("/start con audio Azure", lambda: caso_start(client, stato))
            if avviata:
                await esegui(
                    f"/turn x{TURNI_ATTESI} con audio e valutazioni",
                    lambda: caso_turni(client, stato),
                )
                await esegui("7° turno rifiutato", lambda: caso_settimo(client, stato))
                await esegui("/end con turni in-memory", lambda: caso_end(client, stato))

            if stato.get("token"):
                await esegui(
                    "update-fear e /me (in-memory)", lambda: caso_update_fear(client, stato)
                )

            if stato.get("nickname") and stato.get("sessione"):
                print("\n♻️ RIAVVIO: senza DB i dati devono sparire")
                ferma_server(processo)
                await asyncio.sleep(1)  # lascia liberare la porta su Windows
                processo = avvia_server(argomenti.porta)
                if not await attendi_server(client, argomenti.avvio_timeout):
                    print("❌ Il server non è ripartito dopo il riavvio.")
                    return 2
                await esegui(
                    "Utente non persistito dopo riavvio (401)", lambda: caso_utente_sparito(client, stato)
                )
                await esegui(
                    "Turni non persistiti dopo riavvio (422)", lambda: caso_turni_spariti(client, stato)
                )
                await esegui(
                    "Nickname di nuovo libero dopo riavvio (200)",
                    lambda: caso_riregistrazione(client, stato),
                )
            else:
                salta("Fase di riavvio", "fase 1 incompleta")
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
        print("\n❌ ALCUNI TEST SONO FALLITI")
        return 1
    print("\n🎉 TUTTI I TEST SENZA DATABASE SONO PASSATI")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
