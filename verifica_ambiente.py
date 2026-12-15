"""Verifica rapida dell'ambiente HireMate (nessun costo LLM, nessun server).

Controlla il `.env` e la raggiungibilità reale dei servizi:
1. chiavi LLM: sono valide? (`GET /models`, nessun token consumato);
2. ElevenLabs: chiave STT presente; chiave TTS: la chiave è valida? (endpoint ufficiale `GET /v1/user`,
   nessun costo e nessuna sintesi);
3. Supabase: URL + chiave, tipo di chiave (service/secret vs publishable/anon)
   e presenza delle 4 tabelle (`users`, `sessions`, `turns`, `fears_history`);
4. `JWT_SECRET` per i token dell'app.

Uso
---
    python verifica_ambiente.py

Uscita: 0 = tutto ok, 1 = problemi trovati, 2 = `.env` mancante.

Nota: non stampa mai i valori delle chiavi.
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
SEGNAPOSTO = {"", "segnaposto", "https://xxx.supabase.co", "inserisci_la_tua_chiave_elevenlabs"}

TABELLE = ("users", "sessions", "turns", "fears_history")


def valore(nome: str) -> str:
    return (os.getenv(nome) or "").strip()


def tipo_chiave_supabase(chiave: str) -> tuple[str, bool]:
    """Restituisce (descrizione, va_bene_per_backend)."""
    if chiave.startswith("sb_secret_"):
        return "secret key (ok per backend)", True
    if chiave.startswith("sb_publishable_"):
        return "publishable key (NON va bene: serve la secret/service key)", False
    parti = chiave.split(".")
    if len(parti) == 3:
        try:
            payload = parti[1] + "=" * (-len(parti[1]) % 4)
            dati = json.loads(base64.urlsafe_b64decode(payload))
            ruolo = dati.get("role")
            ok = ruolo == "service_role"
            descrizione = f"JWT con role={ruolo}"
            if not ok:
                descrizione += " (serve service_role)"
            return descrizione, ok
        except Exception:
            return "JWT (payload non leggibile)", False
    return "formato sconosciuto", False


def controlla_llm() -> int:
    """Basta un provider funzionante: gli altri sono riserve."""
    print("=== LLM ===")
    provider = []
    if base := valore("FREELLMAPI_BASE_URL"):
        provider.append(("FreeLLMAPI", base, {"Authorization": f"Bearer {valore('FREELLMAPI_API_KEY')}"}))
    if chiave := valore("GEMINI_API_KEY"):
        provider.append(("Gemini", "https://generativelanguage.googleapis.com/v1beta", {"x-goog-api-key": chiave}))
    if chiave := valore("DEEPSEEK_API_KEY"):
        base = valore("DEEPSEEK_BASE_URL") or "https://api.deepseek.com"
        provider.append(("DeepSeek", base, {"Authorization": f"Bearer {chiave}"}))

    funzionanti = 0
    for nome, base, intestazioni in provider:
        try:
            stato = httpx.get(f"{base.rstrip('/')}/models", headers=intestazioni, timeout=15).status_code
        except httpx.HTTPError as errore:
            stato = type(errore).__name__
        funzionanti += stato == 200
        print(f"  {'✅' if stato == 200 else '⚠️ '} {nome}: {stato}")
    if funzionanti:
        return 0
    print("  ❌ nessuna IA funzionante: il colloquio risponde 503. Serve una chiave valida nel .env")
    return 1


def controlla_stt() -> int:
    print("\n=== ELEVENLABS (STT, microfono del gioco) ===")
    chiave = valore("ELEVENLABS_STT_API_KEY")
    if chiave in SEGNAPOSTO or chiave.startswith("inserisci"):
        print("  ❌ ELEVENLABS_STT_API_KEY mancante: il gioco non puo' trascrivere le risposte")
        return 1
    print("  ✅ chiave STT presente (non verificata)")
    return 0


def controlla_elevenlabs() -> int:
    print("\n=== ELEVENLABS (TTS) ===")
    chiave = valore("ELEVENLABS_API_KEY")
    voice_id = valore("ELEVENLABS_VOICE_ID")

    problemi = 0
    if chiave in SEGNAPOSTO or chiave.startswith("inserisci"):
        print("  ❌ ELEVENLABS_API_KEY mancante o segnaposto")
        problemi += 1
    if voice_id in SEGNAPOSTO or voice_id.startswith("inserisci"):
        print("  ❌ ELEVENLABS_VOICE_ID mancante o segnaposto")
        problemi += 1
    if problemi:
        return problemi

    url = "https://api.elevenlabs.io/v1/user"
    try:
        risposta = httpx.get(url, headers={"xi-api-key": chiave}, timeout=15)
        if risposta.status_code == 200:
            print(f"  ✅ ElevenLabs ha risposto {risposta.status_code} (GET /v1/user, nessuna sintesi fatta)")
            try:
                dati = risposta.json()
            except ValueError:
                dati = {}
            sottoscrizione = dati.get("subscription") if isinstance(dati, dict) else {}
            if not isinstance(sottoscrizione, dict):
                sottoscrizione = {}
            usati = sottoscrizione.get("character_count")
            limite = sottoscrizione.get("character_limit")
            if isinstance(usati, int) and isinstance(limite, int):
                print(f"  caratteri usati/limite: {usati}/{limite}")
            return 0
        print(f"  ❌ ElevenLabs ha risposto {risposta.status_code}")
        if risposta.status_code in (401, 403):
            print('     La chiave potrebbe non avere il permesso "Utente".')
        return 1
    except httpx.HTTPError as errore:
        print(f"  ❌ errore di rete verso ElevenLabs: {type(errore).__name__}")
        return 1


def controlla_supabase() -> int:
    print("\n=== SUPABASE (DB) ===")
    url = valore("SUPABASE_URL").rstrip("/")
    chiave = valore("SUPABASE_KEY")

    problemi = 0
    if not url or url in SEGNAPOSTO:
        print("  ❌ SUPABASE_URL mancante")
        problemi += 1
    elif not url.startswith("https://"):
        print(f"  ❌ SUPABASE_URL inattesa: {url[:30]}...")
        problemi += 1
    if not chiave or chiave in SEGNAPOSTO:
        print("  ❌ SUPABASE_KEY mancante")
        problemi += 1
    if problemi:
        return problemi

    descrizione, chiave_ok = tipo_chiave_supabase(chiave)
    print(f"  chiave: {descrizione}")
    if not chiave_ok:
        print(
            "  ⚠️  il backend deve usare la chiave **secret** (Supabase → Project Settings\n"
            "      → API keys): `sb_secret_...` oppure la vecchia `service_role`."
        )
        problemi += 1

    intestazioni = {"apikey": chiave, "Authorization": f"Bearer {chiave}"}
    tabelle_mancanti: list[str] = []
    for tabella in TABELLE:
        try:
            risposta = httpx.get(
                f"{url}/rest/v1/{tabella}?select=*&limit=1",
                headers=intestazioni,
                timeout=15,
            )
            if risposta.status_code == 200:
                print(f"  ✅ tabella {tabella}")
            elif risposta.status_code == 404 and "PGRST205" in risposta.text:
                print(f"  ❌ tabella {tabella} non esiste")
                tabelle_mancanti.append(tabella)
            elif risposta.status_code in (401, 403):
                print(f"  ❌ tabella {tabella}: permesso negato ({risposta.status_code})")
                problemi += 1
            else:
                print(f"  ❌ tabella {tabella}: HTTP {risposta.status_code} {risposta.text[:120]}")
                problemi += 1
        except httpx.HTTPError as errore:
            print(f"  ❌ tabella {tabella}: errore di rete {type(errore).__name__}")
            problemi += 1

    if tabelle_mancanti:
        print(
            "\n  → Lo schema non è applicato: apri Supabase → SQL Editor → incolla ed\n"
            "    esegui il contenuto di `database/schema.sql` (una volta sola)."
        )
        problemi += len(tabelle_mancanti)
    return problemi


def controlla_jwt() -> int:
    print("\n=== AUTH (JWT) ===")
    segreto = valore("JWT_SECRET")
    if segreto in SEGNAPOSTO:
        print("  ❌ JWT_SECRET mancante: token firmati con il default pubblico del codice")
        return 1
    if len(segreto) < 32:
        print(f"  ⚠️  JWT_SECRET corto ({len(segreto)} caratteri): consigliati almeno 32")
        return 0
    print("  ✅ JWT_SECRET impostato")
    return 0


def main() -> int:
    percorso = BASE_DIR / ".env"
    if not percorso.exists():
        print(f"❌ .env non trovato in {BASE_DIR}")
        return 2
    load_dotenv(percorso)

    print(f"Verifica ambiente HireMate — {BASE_DIR}\n")
    problemi = 0
    problemi += controlla_llm()
    problemi += controlla_stt()
    problemi += controlla_elevenlabs()
    problemi += controlla_supabase()
    problemi += controlla_jwt()

    print("\n" + "=" * 66)
    if problemi:
        print(f"❌ {problemi} problema/i da correggere (dettagli sopra).")
        print("   Poi rilancia `python verifica_ambiente.py`.")
        return 1
    print("✅ Ambiente pronto: puoi lanciare `python test_generale_con_api.py`")
    return 0


if __name__ == "__main__":
    sys.exit(main())
