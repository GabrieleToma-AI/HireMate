# 📋 HIREMATE — Simulatore di colloqui

[![CI](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml/badge.svg)](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml)

Simulatore di colloqui HR per studenti degli ITS ICT del Piemonte. Lo studente sceglie il corso, risponde a tre domande sulle proprie paure e (se vuole) carica il CV; il sistema fa domande comportamentali, valuta le risposte e produce un report gamificato.

- **Lingua:** italiano.
- **Target:** studenti junior IT (tono professionale e diretto).
- **Team:** 3 AI engineer (backend Python) + 3 AR/VR & game (frontend).
- **Stack:** Python 3.14, FastAPI, Pydantic v2, Gemini / DeepSeek / FreeLLMAPI, Supabase, ElevenLabs (voce e trascrizione), Unreal Engine 5.8 (gioco con avatar 3D).

Il repository contiene tutto: backend e gioco, già pronto da avviare. Istruzioni per giocare in [`gioco/LEGGIMI.txt`](gioco/LEGGIMI.txt).

---

## 📊 Stato avanzamento lavori (15/12/2026)

| Funzionalità | Stato |
|---|---|
| Lettura del CV in PDF | ✅ codice e test offline |
| Colloquio: avvio, 6 turni con valutazione, report finale | ✅ codice e test offline |
| Regola "paura superata" | ✅ codice e test offline |
| Registrazione, login, cambio paura | ✅ codice e test offline |
| Database Supabase (senza configurazione usa la memoria) | 🟡 codice pronto, da verificare sul servizio vero |
| Voce dell'avatar (ElevenLabs TTS; `visemes=[]`) | 🟡 codice pronto, da verificare sul servizio vero |
| Trascrizione del microfono (ElevenLabs STT) | 🟡 codice pronto, da verificare sul servizio vero |
| Chiavi API e verifica con i servizi reali | 🟡 da completare |
| Gioco Unreal con avatar 3D | ✅ collegato: colloquio completo provato con servizi finti |

- Suite offline verdi quando Supabase e ElevenLabs **non** sono configurati. Con le chiavi nel `.env`, `test_enorme.py` e `test_turns_tts.py` falliscono in parte.

---

## 🔄 Come funziona

```text
1. (facoltativo) registrazione o login   ──► token
2. (facoltativo) CV in PDF               ──► cv_json
3. corso + profilo + cv_json             ──► /start ──► prima domanda
4. risposta dello studente               ──► /turn  ──► voti + prossima domanda   (6 volte)
5. chiusura                              ──► /end   ──► report
```

```text
Gioco Unreal ─ HTTP/JSON ─► main.py ─► routers/ ─► agenti/ ─► modelli LLM e ElevenLabs
                                      └──────► database/ (Supabase o memoria)
```

Idee chiave:

- **L'IA scrive, Python decide:** punteggi e promozione sono calcoli fissi.
- **L'IA può guastarsi:** si provano in ordine FreeLLMAPI → Gemini → DeepSeek; se falliscono tutti, risposta `503`.
- **I servizi sono sostituibili:** senza Supabase i dati restano in memoria, senza ElevenLabs il colloquio continua senza audio.

---

## 🧭 Profilazione (3 domande)

| Campo | Domanda | Risposte ammesse |
|---|---|---|
| `ansia_principale` | Cosa ti spaventa di più all'idea di fare un colloquio? | Restare senza parole · Non sembrare abbastanza preparato tecnicamente · Fare una figuraccia con il recruiter · Non saper parlare di me stesso |
| `stile_gestione_problemi` | Quando ti trovi di fronte a un problema difficile, come reagisci? | Mi blocco e mi faccio prendere dal panico · Chiedo subito aiuto a un collega o a un tutor · Faccio ricerche infinite finché non trovo la soluzione · Mi prendo una pausa e ci riprovo con calma |
| `timore_critico` | Se il colloquio andasse male, quale pensi sarebbe il motivo principale? | Non ho saputo spiegare bene le mie competenze · Ero troppo in ansia e non riuscivo a concentrarmi · Non ho abbastanza esperienza tecnica per il ruolo · Non mi sono preparato abbastanza sull'azienda |

Una risposta fuori lista viene rifiutata con `422`, senza chiamare l'IA. I corsi ammessi sono 14 (elenco in `corsi.py`).

---

## 🎯 Punteggi e "paura superata"

Ogni risposta riceve tre voti da 1 a 10. Il punteggio finale (0-100) pesa **chiarezza 40%, struttura STAR 30%, esempi concreti 30%**.

| Paura | Metrica che la misura |
|---|---|
| Restare senza parole | `chiarezza` |
| Non sembrare abbastanza preparato tecnicamente | `esempi_concreti` |
| Fare una figuraccia con il recruiter | `struttura_star` |
| Non saper parlare di me stesso | `chiarezza` |

La paura è superata quando la **sua** metrica arriva in media a **7.5/10**, e resta superata finché la paura è la stessa. Il report indica la `metrica_paura` e propone le altre 3 paure.

---

## 🔌 API

Server locale: `http://127.0.0.1:8010` — documentazione interattiva su `/docs`.

| Metodo e percorso | Riceve | Restituisce |
|---|---|---|
| `GET /` | — | messaggio di benvenuto |
| `GET /api/health` | — | stato del servizio (testo fisso) |
| `POST /api/users/register` | nickname, PIN di 4 cifre, corso, profilo | `user_id`, `token` |
| `POST /api/users/login` | nickname, PIN | `user_id`, `token` |
| `GET /api/users/me` | token | dati dell'utente |
| `PATCH /api/users/update-fear` | token, `nuova_paura` | paura aggiornata |
| `POST /api/cv/parse` | PDF (max 5 MB), `user_id` facoltativo | `cv_json` |
| `POST /api/session/start` | corso, profilo, `cv_json` | `sessionId`, prima domanda, audio |
| `POST /api/session/transcribe` | token, `session_id`, `sample_rate`, audio PCM16 (max 30 s) | `text` |
| `POST /api/session/turn` (`TurnRequest`) | corso, profilo, domanda, trascrizione, `sessionId` o `cronologia` | voti, suggerimento, prossima domanda, audio |
| `POST /api/session/end` | corso, profilo, `sessionId` o `valutazioni`, `report_precedente` | report finale |

**Limiti:** trascrizione 2000 caratteri, domanda 500, `cv_json` 4096 byte.

**Errori:** `400` richiesta non accettabile · `401` accesso negato · `413` file troppo grande · `415` file non PDF · `422` dati non validi · `500` errore interno · `503` IA non disponibile.

**Sicurezza:** il PIN è salvato solo come hash bcrypt, l'accesso usa un token a scadenza, dopo 3 errori il login si blocca temporaneamente, le chiavi stanno solo nel `.env`.

---

## 🏗️ Struttura

| File o cartella | Cosa fa |
|---|---|
| `main.py` | Avvia FastAPI e collega i router |
| `routers/` | Endpoint: sessioni, turni, utenti, CV |
| `agenti/` | Intervistatore, valutatore, report, lettura CV, voce, collegamento ai modelli |
| `database/` | Schema SQL, client Supabase e client in memoria |
| `corsi.py`, `profilo.py` | Dati fissi e regole |
| `gioco/` | Gioco Unreal per Windows, istruzioni e `dividi_dati.py` per pubblicarne una nuova versione |
| `prova_senza_chiavi.py` | Backend con IA, voce e trascrizione finte, per provare il gioco senza chiavi |
| `test_*.py` | Test |
| `verifica_ambiente.py` | Controlla che le chiavi del `.env` funzionino, senza consumare quota LLM |

---

## ⚙️ Avvio

Clona fuori da OneDrive: il repository occupa circa 5,5 GB. Serve Git LFS, già incluso in Git per Windows; "Download ZIP" non basta.

```powershell
git clone https://github.com/GabrieleToma-AI/HireMate.git
cd HireMate
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env    # solo la prima volta, poi inserisci le chiavi
python main.py
```

Poi apri `gioco\UnemploymentSim.exe`. Gioco e server usano la porta `8010`.

Senza chiavi API avvia `python prova_senza_chiavi.py` al posto di `main.py`: il gioco funziona dall'inizio al report, con domande, voti e trascrizioni finte.

Le variabili sono descritte in `.env.example`; per il database va eseguito `database/schema.sql` su Supabase. Il file `.env` non va mai committato.

---

## 🧪 Test

| Comando | Cosa verifica | Casi |
|---|---|---|
| `python test_enorme.py` | suite principale | 89 |
| `python test_hardening_input.py` | limiti di input | 10 |
| `python test_avatar.py` | chiamate del gioco Unreal, nello stesso ordine | 5 |
| `python test_stt.py` | trascrizione del microfono | 20 |
| `python test_turns_tts.py` | turni e voce | 11 |
| `python test_auth.py` | registrazione e accesso | 11 |
| `python test_db.py` | database in memoria | 9 |
| `python test_reporter.py` | regola "paura superata" | — |

Per ora vanno eseguite senza chiavi Supabase e ElevenLabs attive. La CI su GitHub esegue le prime tre su ogni push e pull request verso `main`. Gli altri script `test_*.py` e `python test_enorme.py --live` usano un server acceso o servizi reali.

---

## 👥 Divisione del lavoro

| Area | Responsabile |
|---|---|
| IA, API, test e documenti | Stream 3 |
| Database, autenticazione, CV | Collega 1 |
| Turni del colloquio e voce | Collega 2 |
| Interfaccia e avatar 3D | Team AR/VR & game |

---

## 📚 Altri documenti

[`FUNZIONAMENTO.md`](FUNZIONAMENTO.md) (guida al codice) · [`RECAP.md`](RECAP.md) (diario dei lavori) · [`TODO.md`](TODO.md) (attività) · [`AGENTS.md`](AGENTS.md) (regole per l'assistente). Per lo stato aggiornato fa fede questo README.

---

## 🚀 NEXT STEPS

1. **Completare le chiavi API** e verificare con `verifica_ambiente.py` che modelli, Supabase e ElevenLabs rispondano.
2. **Rendere i test indipendenti dal `.env`** e aggiungere alla CI le suite che mancano.
3. **Chiudere i punti di sicurezza:** token richiesto per salvare il CV, nessun segreto di riserva nel codice, `/end` che usa solo i dati del server.
4. **Completare la persistenza:** collegare le sessioni all'utente e salvare il report finale.
5. **Provare la demo completa con le chiavi vere:** registrazione, CV, 6 turni, report, cambio paura.
6. **Allineare gli altri documenti** (`TODO.md`, `FUNZIONAMENTO.md`, `AGENTS.md`) allo stato attuale.
