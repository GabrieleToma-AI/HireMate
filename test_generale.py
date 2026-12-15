"""Test end-to-end di HireMate tramite l'API Swagger (OpenAPI).

Cosa fa
-------
1. Legge `/openapi.json` (la specifica che alimenta Swagger UI) e verifica che
   il contratto esposto contenga tutti gli endpoint e i campi attesi.
2. Percorre TUTTO il processo con chiamate HTTP reali:
   health -> validazioni 4xx -> auth -> CV -> /start -> 6 turni -> /end -> update-fear.
3. Controlla anche il servizio statico degli audio e il fallback TTS.

Prerequisiti
------------
1. Dipendenze installate: `pip install -r requirements.txt` (serve `bcrypt`).
2. Integrazione Stream 2 completata: il server deve esporre `/api/session/turn`
   (i file `routers_turn.py` / `agenti_tts.py` vanno messi nei path importabili
   attesi da `main.py`: `routers/turn.py` e `agenti/tts.py`, oppure aggiorna gli
   import di `main.py` e `routers_sessions.py` di conseguenza).
3. Server attivo: `python main.py` su http://127.0.0.1:8010.
4. `.env` con le chiavi LLM. `SUPABASE_URL/SUPABASE_KEY/JWT_SECRET` sono
   opzionali: senza, la sezione auth viene SALTATA con un avviso.
5. ElevenLabs TTS è opzionale: senza chiavi il contratto prevede `audioUrl=None`
   e `visemes=[]` (fallback atteso, non un errore).

Attenzione: consuma quota LLM (circa 16 chiamate). NON fa parte della CI.

Uso
---
    python test_generale.py
    python test_generale.py --base-url http://127.0.0.1:8010 --timeout 120
    python test_generale.py --senza-auth

Codici di uscita: 0 = tutto ok, 1 = test falliti, 2 = prerequisiti mancanti.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time

import httpx

sys.stdout.reconfigure(encoding="utf-8")

# ---------------------------------------------------------------------------
# Costanti del contratto (devono coincidere con profilo.py / corsi.py)
# ---------------------------------------------------------------------------
CORSO = "Cyber Security Specialist"
PROFILO = {
    "ansia_principale": "Non saper parlare di me stesso",
    "stile_gestione_problemi": "Faccio ricerche infinite finché non trovo la soluzione",
    "timore_critico": "Non mi sono preparato abbastanza sull'azienda",
}
METRICA_ATTESA = "chiarezza"  # "Non saper parlare di me stesso" -> chiarezza
PIN = "4821"
NUOVA_PAURA = "Fare una figuraccia con il recruiter"
CV_FALLBACK = {
    "competenze": ["Python", "Docker", "Kubernetes"],
    "progetti": ["Rete aziendale virtuale per esercitazione ITS"],
}
TURNI_ATTESI = 6
MAX_TRASCRIZIONE = 2000

TRASCRIZIONI = [
    "In un progetto scolastico ho coordinato un gruppo di tre persone: abbiamo diviso i task, "
    "io ho preparato il piano e alla fine abbiamo consegnato in tempo.",
    "Durante uno stage ho trovato un errore di configurazione nel firewall: ho isolato i log, "
    "confrontato le regole e documentato la correzione al tutor.",
    "Quando un compagno non riusciva a completare la sua parte ho proposto una sessione di "
    "pair programming e abbiamo risolto insieme il problema in due ore.",
    "Ho scelto il corso ITS perché volevo un percorso pratico: ho imparato Python, reti e "
    "gestione dei sistemi, e ora vorrei lavorare in un team di sicurezza informatica.",
    "Un professore mi ha chiesto di presentare un progetto alla classe: mi sono preparato "
    "con le slide, ho fatto le prove e ho gestito le domande con calma.",
    "Il mio punto debole è la teoria astratta, quindi la affianco sempre a esercizi concreti: "
    "così ricordo meglio e porto esempi reali ai colloqui.",
]

# Endpoint che il server deve esporre (percorso -> metodi HTTP).
ENDPOINT_ATTESI = {
    "/": {"get"},
    "/api/health": {"get"},
    "/api/session/start": {"post"},
    "/api/session/turn": {"post"},
    "/api/session/end": {"post"},
    "/api/cv/parse": {"post"},
    "/api/users/register": {"post"},
    "/api/users/login": {"post"},
    "/api/users/update-fear": {"patch"},
    "/api/users/me": {"get"},
}

# Schemi OpenAPI che il contratto congelato richiede (nome schema -> campi).
SCHEMI_ATTESI = {
    "ProfiloSoftSkill": [
        "ansia_principale",
        "stile_gestione_problemi",
        "timore_critico",
    ],
    "SessionStartResponse": [
        "sessionId",
        "turnId",
        "questionText",
        "audioUrl",
        "visemes",
        "gesture",
    ],
    "TurnRequest": [
        "sessionId",
        "corso",
        "profilo_soft_skill",
        "cv_json",
        "domanda",
        "trascrizione",
        "cronologia",
    ],
    "TurnResponse": [
        "turnId",
        "valutazione",
        "prossimaDomanda",
        "colloquio_terminato",
        "audioUrl",
        "visemes",
        "gesture",
    ],
    "EndSessionResponse": ["report"],
    "RegisterRequest": ["nickname", "pin", "corso", "profilo_soft_skill"],
    "LoginRequest": ["nickname", "pin"],
    "UpdateFearRequest": ["nuova_paura"],
}

METRICHE = ("chiarezza", "struttura_star", "esempi_concreti")

esiti = {"passati": 0, "falliti": 0, "saltati": 0}
note_salti: list[str] = []


def verifica(condizione: bool, messaggio: str) -> None:
    if not condizione:
        raise AssertionError(messaggio)


async def esegui(nome: str, funzione) -> bool:
    """Esegue un caso: ✅ se passa, ❌ e messaggio se fallisce."""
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


def crea_pdf_con_testo(testo: str) -> bytes:
    """Costruisce un PDF minimo valido con una riga di testo (come test_enorme)."""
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
# Prerequisiti: server attivo e contratto Swagger completo
# ---------------------------------------------------------------------------
async def verifica_prerequisiti(client: httpx.AsyncClient) -> tuple[dict | None, int]:
    """Controlla server e openapi.json. Restituisce (specifica, codice_uscita)."""
    try:
        salute = await client.get("/api/health")
    except httpx.ConnectError:
        print(f"❌ Server non attivo su {client.base_url}")
        print("   Avvia il server con `python main.py` e rilancia questo test.")
        return None, 2
    except httpx.TimeoutException:
        print("❌ Timeout contattando il server: verifica che risponda su /api/health.")
        return None, 2

    if salute.status_code != 200:
        print(f"❌ /api/health ha risposto {salute.status_code}: {salute.text[:200]}")
        return None, 2

    specifica_risposta = await client.get("/openapi.json")
    if specifica_risposta.status_code != 200:
        print(f"❌ /openapi.json ha risposto {specifica_risposta.status_code}.")
        return None, 2
    specifica = specifica_risposta.json()
    percorsi = specifica.get("paths", {})

    mancanti = []
    for percorso, metodi in ENDPOINT_ATTESI.items():
        disponibili = percorsi.get(percorso, {})
        for metodo in metodi:
            if metodo not in disponibili:
                mancanti.append(f"{metodo.upper()} {percorso}")

    if mancanti:
        print("❌ Il server non espone tutti gli endpoint del contratto Swagger:")
        for voce in mancanti:
            print(f"   - {voce}")
        if any("/api/session/turn" in voce for voce in mancanti):
            print("   → manca /api/session/turn: integra il router dei turni di Collega 2")
            print("     (file atteso `routers/turn.py`, importabile da `main.py`) e riavvia il server.")
        print("   Controlla anche `pip install -r requirements.txt` e `python main.py`.")
        return None, 2

    return specifica, 0


# ---------------------------------------------------------------------------
# Casi
# ---------------------------------------------------------------------------
async def caso_swagger(client: httpx.AsyncClient, specifica: dict) -> None:
    docs = await client.get("/docs")
    verifica(docs.status_code == 200, f"/docs: {docs.status_code}")
    verifica("swagger" in docs.text.lower(), "/docs non sembra la Swagger UI")

    schemi = specifica.get("components", {}).get("schemas", {})
    for nome_schema, campi in SCHEMI_ATTESI.items():
        verifica(nome_schema in schemi, f"schema '{nome_schema}' assente in OpenAPI")
        proprieta = schemi[nome_schema].get("properties", {})
        for campo in campi:
            verifica(
                campo in proprieta,
                f"schema '{nome_schema}': campo '{campo}' assente in Swagger",
            )


async def caso_health(client: httpx.AsyncClient) -> None:
    radice = await client.get("/")
    verifica(radice.status_code == 200, f"GET /: {radice.status_code}")
    verifica(radice.json().get("status") == "success", "GET /: status inatteso")

    salute = await client.get("/api/health")
    verifica(salute.status_code == 200, f"GET /api/health: {salute.status_code}")
    dati = salute.json()
    verifica(dati.get("status") == "healthy", "GET /api/health: status inatteso")
    verifica("llm" in dati, "GET /api/health: campo 'llm' mancante")


async def caso_cors(client: httpx.AsyncClient) -> None:
    origine = "http://localhost:5173"
    risposta = await client.get("/api/health", headers={"Origin": origine})
    verifica(risposta.status_code == 200, f"CORS: /api/health {risposta.status_code}")
    ammessa = risposta.headers.get("access-control-allow-origin")
    verifica(
        ammessa in (origine, "*"),
        f"CORS: header 'access-control-allow-origin' = {ammessa!r} per Origin {origine}; "
        "controlla CORS_ALLOW_ORIGINS nel .env",
    )


async def caso_validazioni(client: httpx.AsyncClient) -> None:
    risposta = await client.post(
        "/api/session/start",
        json={"corso": "Corso Inventato", "profilo_soft_skill": PROFILO},
    )
    verifica(
        risposta.status_code == 422,
        f"corso inventato: atteso 422, ottenuto {risposta.status_code}",
    )

    profilo_invalido = dict(PROFILO)
    profilo_invalido["ansia_principale"] = "Paura inventata"
    risposta = await client.post(
        "/api/session/start",
        json={"corso": CORSO, "profilo_soft_skill": profilo_invalido},
    )
    verifica(
        risposta.status_code == 422,
        f"profilo inventato: atteso 422, ottenuto {risposta.status_code}",
    )

    risposta = await client.post("/api/session/turn", json={})
    verifica(
        risposta.status_code == 422,
        f"/turn senza campi: atteso 422, ottenuto {risposta.status_code}",
    )

    risposta = await client.post(
        "/api/cv/parse",
        files={"file": ("cv.txt", b"ciao", "text/plain")},
    )
    verifica(
        risposta.status_code == 415,
        f"CV non PDF: atteso 415, ottenuto {risposta.status_code}",
    )

    risposta = await client.post(
        "/api/cv/parse",
        files={"file": ("cv.pdf", b"", "application/pdf")},
    )
    verifica(
        risposta.status_code == 400,
        f"CV vuoto: atteso 400, ottenuto {risposta.status_code}",
    )

    risposta = await client.post(
        "/api/session/end",
        json={
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "valutazioni": [
                {"chiarezza": 11, "struttura_star": 8, "esempi_concreti": 8}
            ],
        },
    )
    verifica(
        risposta.status_code == 422,
        f"/end con voto 11: atteso 422, ottenuto {risposta.status_code}",
    )

    risposta = await client.post(
        "/api/users/register",
        json={
            "nickname": "e2e_pin_non_cifre",
            "pin": "abcd",
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
        },
    )
    verifica(
        risposta.status_code == 422,
        f"register con PIN non numerico: atteso 422, ottenuto {risposta.status_code}",
    )


async def sezione_auth(
    client: httpx.AsyncClient, stato: dict, senza_auth: bool
) -> None:
    nome = "Auth: register, login, /me e token"
    if senza_auth:
        salta(nome, "--senza-auth")
        return

    nickname = f"e2e{int(time.time()) % 1_000_000:06d}"
    corpo_registrazione = {
        "nickname": nickname,
        "pin": PIN,
        "corso": CORSO,
        "profilo_soft_skill": PROFILO,
    }
    registrazione = await client.post("/api/users/register", json=corpo_registrazione)

    if registrazione.status_code in (500, 503):
        salta(
            nome,
            f"register ha risposto {registrazione.status_code}: Supabase non configurato "
            "(.env senza SUPABASE_URL/SUPABASE_KEY/JWT_SECRET)",
        )
        return

    async def flusso() -> None:
        verifica(
            registrazione.status_code == 200,
            f"register: {registrazione.status_code} {registrazione.text[:300]}",
        )
        dati = registrazione.json()
        verifica(bool(dati.get("user_id")), "register: user_id mancante o vuoto")
        verifica(
            isinstance(dati.get("token"), str) and dati["token"],
            "register: token mancante",
        )
        stato["token"] = dati["token"]
        stato["nickname"] = nickname

        doppione = await client.post("/api/users/register", json=corpo_registrazione)
        verifica(
            doppione.status_code == 422,
            f"nickname duplicato: atteso 422, ottenuto {doppione.status_code}",
        )

        login = await client.post(
            "/api/users/login", json={"nickname": nickname, "pin": PIN}
        )
        verifica(
            login.status_code == 200,
            f"login: {login.status_code} {login.text[:200]}",
        )
        verifica(bool(login.json().get("token")), "login: token mancante")
        stato["token"] = login.json()["token"]

        pin_errato = "0000" if PIN != "0000" else "9999"
        sbagliato = await client.post(
            "/api/users/login", json={"nickname": nickname, "pin": pin_errato}
        )
        verifica(
            sbagliato.status_code == 401,
            f"login con PIN errato: atteso 401, ottenuto {sbagliato.status_code}",
        )

        senza_token = await client.get("/api/users/me")
        verifica(
            senza_token.status_code == 401,
            f"/me senza token: atteso 401, ottenuto {senza_token.status_code}",
        )

        intestazioni = {"Authorization": f"Bearer {stato['token']}"}
        utente = await client.get("/api/users/me", headers=intestazioni)
        verifica(
            utente.status_code == 200,
            f"/me: {utente.status_code} {utente.text[:200]}",
        )
        dati_utente = utente.json()
        verifica(
            dati_utente.get("nickname") == nickname,
            f"/me: nickname inatteso {dati_utente.get('nickname')!r}",
        )
        verifica(
            dati_utente.get("ansia_principale") == PROFILO["ansia_principale"],
            "/me: ansia_principale diversa dal profilo registrato",
        )

        falso = await client.get(
            "/api/users/me", headers={"Authorization": "Bearer token-non-valido"}
        )
        verifica(
            falso.status_code == 401,
            f"/me con token falso: atteso 401, ottenuto {falso.status_code}",
        )

    await esegui(nome, flusso)


async def caso_cv(client: httpx.AsyncClient, stato: dict) -> None:
    pdf = crea_pdf_con_testo("Python Docker Kubernetes")
    risposta = await client.post(
        "/api/cv/parse",
        files={"file": ("cv.pdf", pdf, "application/pdf")},
    )
    verifica(
        risposta.status_code == 200,
        f"/api/cv/parse: {risposta.status_code} {risposta.text[:300]} "
        "(se 503: LLM non disponibile, controlla le chiavi nel .env)",
    )
    dati = risposta.json()
    cv_json = dati.get("cv_json")
    verifica(isinstance(cv_json, dict), "cv_json non è un oggetto")
    for campo in ("competenze", "progetti"):
        verifica(
            isinstance(cv_json.get(campo), list),
            f"cv_json.{campo} non è una lista",
        )
    stato["cv_json"] = cv_json


async def verifica_audio(
    client: httpx.AsyncClient,
    audio_url: str | None,
    visemes: list,
    contesto: str,
) -> None:
    """Fallback TTS o file statico raggiungibile: entrambi sono contratti validi."""
    verifica(isinstance(visemes, list), f"{contesto}: visemes non è una lista")
    if audio_url is None:
        verifica(
            visemes == [],
            f"{contesto}: audioUrl null ma visemes={visemes!r} (fallback: devono essere [])",
        )
        return
    verifica(
        isinstance(audio_url, str) and audio_url.startswith("/static/"),
        f"{contesto}: audioUrl inatteso {audio_url!r}",
    )
    risposta = await client.get(audio_url)
    verifica(
        risposta.status_code == 200,
        f"{contesto}: GET {audio_url} -> {risposta.status_code}",
    )
    verifica(len(risposta.content) > 0, f"{contesto}: audio vuoto su {audio_url}")
    verifica(
        all(
            isinstance(v, dict)
            and isinstance(v.get("time"), int)
            and isinstance(v.get("visemeId"), int)
            for v in visemes
        ),
        f"{contesto}: visemes in formato inatteso {visemes!r}",
    )


async def caso_start(client: httpx.AsyncClient, stato: dict) -> None:
    risposta = await client.post(
        "/api/session/start",
        json={
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "cv_json": stato.get("cv_json") or CV_FALLBACK,
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/api/session/start: {risposta.status_code} {risposta.text[:300]} "
        "(se 503: LLM non disponibile, controlla le chiavi nel .env)",
    )
    dati = risposta.json()
    for campo in (
        "sessionId",
        "turnId",
        "questionText",
        "audioUrl",
        "visemes",
        "gesture",
    ):
        verifica(campo in dati, f"/start: campo '{campo}' mancante nella risposta")
    verifica(bool(dati["sessionId"]), "/start: sessionId vuoto")
    verifica(
        str(dati["turnId"]).startswith("turn-"),
        f"/start: turnId inatteso {dati['turnId']!r}",
    )
    verifica(
        isinstance(dati["questionText"], str) and len(dati["questionText"]) > 20,
        "/start: questionText troppo corto",
    )
    verifica(dati["gesture"] == "explain", f"/start: gesture {dati['gesture']!r}")

    await verifica_audio(client, dati["audioUrl"], dati["visemes"], "/start")

    stato["sessione"] = dati
    stato["domanda"] = dati["questionText"]
    stato["cronologia"] = []
    stato["valutazioni"] = []
    print(f"     sessione {dati['sessionId'][:12]}… domanda: {dati['questionText'][:90]}…")


async def caso_turni(client: httpx.AsyncClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata: /start è fallito")
    for numero in range(1, TURNI_ATTESI + 1):
        risposta = await client.post(
            "/api/session/turn",
            json={
                "sessionId": stato["sessione"]["sessionId"],
                "corso": CORSO,
                "profilo_soft_skill": PROFILO,
                "cv_json": stato.get("cv_json") or CV_FALLBACK,
                "domanda": stato["domanda"],
                "trascrizione": TRASCRIZIONI[numero - 1][:MAX_TRASCRIZIONE],
                "cronologia": stato["cronologia"],
            },
        )
        verifica(
            risposta.status_code == 200,
            f"/turn n.{numero}: {risposta.status_code} {risposta.text[:300]}",
        )
        dati = risposta.json()
        verifica(
            str(dati.get("turnId", "")).startswith("turn-"),
            f"/turn n.{numero}: turnId inatteso {dati.get('turnId')!r}",
        )

        valutazione = dati.get("valutazione") or {}
        for metrica in METRICHE:
            voto = valutazione.get(metrica)
            verifica(
                isinstance(voto, (int, float)) and 1 <= int(voto) <= 10,
                f"/turn n.{numero}: valutazione.{metrica} fuori da 1-10 ({voto!r})",
            )

        verifica(
            isinstance(dati.get("visemes"), list),
            f"/turn n.{numero}: visemes non è una lista",
        )
        if numero < TURNI_ATTESI:
            await verifica_audio(
                client, dati.get("audioUrl"), dati["visemes"], f"/turn n.{numero}"
            )

        stato["valutazioni"].append(
            {metrica: int(valutazione[metrica]) for metrica in METRICHE}
        )
        stato["cronologia"].append(
            {
                "domanda": stato["domanda"],
                "trascrizione": TRASCRIZIONI[numero - 1][:MAX_TRASCRIZIONE],
            }
        )

        if numero < TURNI_ATTESI:
            verifica(
                dati.get("colloquio_terminato") is False,
                f"/turn n.{numero}: colloquio_terminato deve essere False",
            )
            prossima = dati.get("prossimaDomanda")
            verifica(
                isinstance(prossima, str) and len(prossima) > 10,
                f"/turn n.{numero}: prossimaDomanda mancante o troppo corta",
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
            verifica(
                dati.get("audioUrl") is None and dati.get("visemes") == [],
                f"/turn n.{numero}: all'ultimo turno audioUrl=None e visemes=[]",
            )
        print(f"     turno {numero}/{TURNI_ATTESI} valutato")


async def caso_settimo(client: httpx.AsyncClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata")
    risposta = await client.post(
        "/api/session/turn",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "domanda": "Domanda extra oltre il limite?",
            "trascrizione": "Risposta extra.",
        },
    )
    verifica(
        risposta.status_code == 400,
        f"7° turno: atteso 400 (colloquio già terminato), ottenuto {risposta.status_code}",
    )


def calcola_attesi(valutazioni: list[dict]) -> dict:
    """Ripete in Python la regola del Reporter: medie, overall e paura superata."""
    medie = {
        metrica: sum(v[metrica] for v in valutazioni) / len(valutazioni)
        for metrica in METRICHE
    }
    overall = round(
        (
            medie["chiarezza"] * 0.4
            + medie["struttura_star"] * 0.3
            + medie["esempi_concreti"] * 0.3
        )
        * 10,
        1,
    )
    return {
        "medie": medie,
        "stats": {metrica: round(valore, 1) for metrica, valore in medie.items()},
        "overall": overall,
        "paura_superata": round(medie[METRICA_ATTESA], 1) >= 7.5,
    }


async def caso_end(client: httpx.AsyncClient, stato: dict) -> None:
    verifica("sessione" in stato, "sessione non avviata")
    verifica(stato.get("valutazioni"), "nessun turno completato: impossibile chiudere")
    attesi = calcola_attesi(stato["valutazioni"])

    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            # Voti finti bassi: con sessionId il server deve usare i turni salvati,
            # non questi valori mandati dal client.
            "valutazioni": [
                {"chiarezza": 1, "struttura_star": 1, "esempi_concreti": 1}
            ],
            "report_precedente": None,
        },
    )
    verifica(
        risposta.status_code == 200,
        f"/api/session/end: {risposta.status_code} {risposta.text[:300]}",
    )
    report = risposta.json().get("report")
    verifica(isinstance(report, dict), "/end: 'report' mancante o non oggetto")

    for campo in (
        "overall_previous",
        "overall_current",
        "stats_previous",
        "stats_current",
        "paura_attuale",
        "metrica_paura",
        "paura_superata",
        "prossime_paure",
        "badges",
        "improvements",
        "final_tip",
    ):
        verifica(campo in report, f"/end: campo '{campo}' mancante nel report")

    verifica(
        report["overall_previous"] == 0.0,
        "prima sessione: overall_previous deve essere 0.0",
    )
    for metrica in METRICHE:
        atteso = attesi["stats"][metrica]
        ottenuto = report["stats_current"].get(metrica)
        verifica(
            isinstance(ottenuto, (int, float)) and abs(float(ottenuto) - atteso) <= 0.15,
            f"stats_current.{metrica}={ottenuto!r}, atteso ~{atteso}: il server deve "
            "calcolare dalle valutazioni dei turni, non da quelle del client",
        )
    verifica(
        abs(float(report["overall_current"]) - attesi["overall"]) <= 0.15,
        f"overall_current={report['overall_current']!r}, atteso ~{attesi['overall']}",
    )
    verifica(
        report["paura_attuale"] == PROFILO["ansia_principale"],
        f"paura_attuale inattesa: {report['paura_attuale']!r}",
    )
    verifica(
        report["metrica_paura"] == METRICA_ATTESA,
        f"metrica_paura={report['metrica_paura']!r}, atteso {METRICA_ATTESA!r}",
    )
    verifica(
        report["paura_superata"] is attesi["paura_superata"],
        f"paura_superata={report['paura_superata']!r}, atteso {attesi['paura_superata']!r}",
    )
    attese_prossime = 3 if attesi["paura_superata"] else 0
    verifica(
        len(report["prossime_paure"]) == attese_prossime,
        f"prossime_paure: {len(report['prossime_paure'])}, attese {attese_prossime}",
    )
    if attese_prossime:
        verifica(
            PROFILO["ansia_principale"] not in report["prossime_paure"],
            "prossime_paure non deve contenere la paura attuale",
        )
    verifica(
        isinstance(report["badges"], list)
        and isinstance(report["improvements"], list)
        and isinstance(report["final_tip"], str),
        "badges/improvements/final_tip di tipo inatteso",
    )
    stato["report"] = report
    print(
        f"     overall {report['overall_current']}/100, "
        f"paura superata: {report['paura_superata']}"
    )


async def caso_end_bis(client: httpx.AsyncClient, stato: dict) -> None:
    verifica("report" in stato, "primo report non disponibile")
    report_1 = stato["report"]
    risposta = await client.post(
        "/api/session/end",
        json={
            "sessionId": stato["sessione"]["sessionId"],
            "corso": CORSO,
            "profilo_soft_skill": PROFILO,
            "valutazioni": [
                {"chiarezza": 10, "struttura_star": 10, "esempi_concreti": 10}
            ],
            "report_precedente": report_1,
        },
    )
    verifica(
        risposta.status_code == 200,
        f"secondo /end: {risposta.status_code} {risposta.text[:300]}",
    )
    report_2 = risposta.json().get("report", {})
    verifica(
        report_2.get("overall_previous") == report_1["overall_current"],
        f"overall_previous={report_2.get('overall_previous')!r}, "
        f"atteso il current precedente {report_1['overall_current']!r}",
    )
    verifica(
        report_2.get("stats_previous") == report_1["stats_current"],
        "stats_previous deve coincidere con stats_current della sessione precedente",
    )
    verifica(
        report_2.get("paura_superata") == report_1["paura_superata"],
        "sticky: la paura superata deve restare superata per la stessa paura",
    )


async def caso_update_fear(client: httpx.AsyncClient, stato: dict) -> None:
    intestazioni = {"Authorization": f"Bearer {stato['token']}"}
    risposta = await client.patch(
        "/api/users/update-fear",
        json={"nuova_paura": NUOVA_PAURA},
        headers=intestazioni,
    )
    verifica(
        risposta.status_code == 200,
        f"update-fear: {risposta.status_code} {risposta.text[:300]}",
    )
    verifica(
        risposta.json().get("ansia_principale") == NUOVA_PAURA,
        "update-fear: ansia_principale non aggiornata nella risposta",
    )

    utente = await client.get("/api/users/me", headers=intestazioni)
    verifica(utente.status_code == 200, f"/me dopo update-fear: {utente.status_code}")
    verifica(
        utente.json().get("ansia_principale") == NUOVA_PAURA,
        "/me non riflette la nuova paura",
    )

    senza_token = await client.patch(
        "/api/users/update-fear", json={"nuova_paura": NUOVA_PAURA}
    )
    verifica(
        senza_token.status_code == 401,
        f"update-fear senza token: atteso 401, ottenuto {senza_token.status_code}",
    )

    non_valida = await client.patch(
        "/api/users/update-fear",
        json={"nuova_paura": "Paura inventata"},
        headers=intestazioni,
    )
    verifica(
        non_valida.status_code == 422,
        f"update-fear con paura inventata: atteso 422, ottenuto {non_valida.status_code}",
    )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def leggi_argomenti() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Test end-to-end di HireMate via API Swagger (OpenAPI)."
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8010",
        help="URL del server (default http://127.0.0.1:8010)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Timeout per singola richiesta in secondi (default 120)",
    )
    parser.add_argument(
        "--senza-auth",
        action="store_true",
        help="Salta la sezione auth (utile se il DB Supabase non è configurato)",
    )
    return parser.parse_args()


async def main() -> int:
    argomenti = leggi_argomenti()
    print("🌐 TEST GENERALE END-TO-END (via Swagger/OpenAPI) — consuma quota LLM\n")
    print(f"Server: {argomenti.base_url}")
    print(
        "Nota: senza chiavi ElevenLabs il fallback TTS (audioUrl=None, visemes=[]) è "
        "considerato corretto.\n"
    )
    print("=" * 70)

    async with httpx.AsyncClient(
        base_url=argomenti.base_url, timeout=argomenti.timeout
    ) as client:
        specifica, codice_uscita = await verifica_prerequisiti(client)
        if specifica is None:
            return codice_uscita

        print("\n📋 CONTRATTO SWAGGER")
        await esegui(
            "Swagger: /docs, endpoint e schemi OpenAPI",
            lambda: caso_swagger(client, specifica),
        )

        print("\n🔌 SERVIZIO E GUARDRAIL")
        await esegui("GET / e GET /api/health", lambda: caso_health(client))
        await esegui("CORS: origine del frontend ammessa", lambda: caso_cors(client))
        await esegui(
            "Validazioni input: 422/415/400", lambda: caso_validazioni(client)
        )

        print("\n🔐 AUTH (Supabase opzionale)")
        stato: dict = {}
        await sezione_auth(client, stato, argomenti.senza_auth)

        print("\n📄 CV")
        await esegui("CV: PDF -> cv_json", lambda: caso_cv(client, stato))

        print("\n🎤 COLLOQUIO")
        avviata = await esegui(
            "/start: prima domanda e audio", lambda: caso_start(client, stato)
        )
        if avviata:
            turni_ok = await esegui(
                f"/turn: {TURNI_ATTESI} turni, valutazioni e chiusura",
                lambda: caso_turni(client, stato),
            )
            if turni_ok:
                await esegui(
                    "/turn: il 7° turno viene rifiutato",
                    lambda: caso_settimo(client, stato),
                )
                await esegui(
                    "/end: report finale calcolato dal server",
                    lambda: caso_end(client, stato),
                )
                if "report" in stato:
                    await esegui(
                        "/end: overall_previous e sticky della paura",
                        lambda: caso_end_bis(client, stato),
                    )

        print("\n👤 PROFILO UTENTE")
        if stato.get("token"):
            await esegui(
                "Auth: PATCH update-fear e /me aggiornato",
                lambda: caso_update_fear(client, stato),
            )
        else:
            salta(
                "Auth: PATCH update-fear e /me aggiornato",
                "token assente (DB non configurato o --senza-auth)",
            )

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
    if esiti["saltati"]:
        print("\n✅ NESSUN FALLIMENTO (attenzione: ci sono sezioni saltate)")
        return 0
    print("\n🎉 TUTTI I TEST SONO PASSATI")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))