# HireMate

[![CI](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml/badge.svg)](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml)

HireMate ti allena al colloquio di lavoro. Un intervistatore virtuale 3D ti fa sei domande a voce, tu rispondi al microfono e alla fine ricevi un report con voti, punti di forza e consigli.

È pensato per gli studenti degli ITS ICT del Piemonte. È tutto in italiano e il CV è facoltativo.

## Cosa ti serve

| | PC Windows | Telefono |
|---|---|---|
| Cosa usi | Gioco 3D con avatar | Pagina web |
| Come rispondi | A voce, dal microfono | Scrivendo |
| Account e progressi | Sì | No |
| Requisiti | Windows 10 o 11 a 64 bit, scheda video DirectX 12, microfono, 6 GB liberi | Android o iPhone, sulla stessa rete Wi-Fi del PC |

Il telefono non funziona da solo: si collega al server HireMate acceso sul PC. Chi ha un Mac o Linux può usare la pagina web, non il gioco.

## Installazione sul PC

Si fa una volta sola.

### 1. Installa i programmi

- [Python 3.14](https://www.python.org/downloads/): durante l'installazione spunta **Add python.exe to PATH**.
- [Git per Windows](https://git-scm.com/download/win): lascia le opzioni predefinite, che includono Git LFS.

### 2. Scarica HireMate

Apri **PowerShell** o il **Prompt dei comandi** in una cartella fuori da OneDrive e lancia:

```powershell
git clone https://github.com/GabrieleToma-AI/HireMate.git
cd HireMate
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Non usare "Download ZIP" di GitHub: il gioco sarebbe incompleto.

### 3. Provalo subito, senza chiavi

```powershell
.\venv\Scripts\python.exe prova_senza_chiavi.py
```

Lascia aperta la finestra e avvia `gioco\UnemploymentSim.exe`. Domande, voti e trascrizioni sono finti, ma vedi tutto il percorso. Per spegnere il server premi `Ctrl+C`.

### 4. Inserisci le chiavi per il colloquio vero

Apri il file `.env` con il Blocco note e compila queste righe:

| Riga | A cosa serve | Obbligatoria |
|---|---|---|
| `DEEPSEEK_API_KEY` oppure `GEMINI_API_KEY` | L'IA che fa le domande e valuta. Ne basta una | Sì |
| `ELEVENLABS_STT_API_KEY` | Trascrive la tua voce | Sì per il gioco, no per la pagina web |
| `ELEVENLABS_API_KEY` e `ELEVENLABS_VOICE_ID` | La voce dell'intervistatore. Senza, le domande si leggono | No |
| `SUPABASE_URL` e `SUPABASE_KEY` | Conservano account e report. Senza, spariscono quando spegni il server | No |
| `JWT_SECRET` | Protegge gli accessi. Scrivi un testo lungo e casuale | Sì |

I servizi possono essere a pagamento: controlla i prezzi sul loro sito. Se usi Supabase, esegui una volta [`database/schema.sql`](database/schema.sql) nel suo SQL Editor.

Il file `.env` contiene le tue chiavi: non condividerlo e non caricarlo su GitHub.

Per controllare le chiavi:

```powershell
.\venv\Scripts\python.exe verifica_ambiente.py
```

Se non usi la voce o Supabase, puoi ignorare i loro ❌.

## Giocare sul PC

1. Dalla cartella `HireMate` avvia il server e lascia aperta la finestra:

   ```powershell
   .\venv\Scripts\python.exe main.py
   ```

2. Apri `gioco\UnemploymentSim.exe`. Se Windows mostra "PC protetto", scegli **Ulteriori informazioni** e poi **Esegui comunque**: il programma non è firmato.
3. Registrati con un nickname e un PIN di 4 cifre, scegli il corso e rispondi a tre domande sulle tue paure. Se vuoi, carica il CV in PDF.
4. Rispondi alle sei domande e leggi il report.

Il primo avvio può richiedere alcuni minuti, anche con la finestra ferma.

| Comando | Azione |
|---|---|
| Spazio (tieni premuto) | Parla; rilascia per inviare |
| Mouse | Guardati intorno |
| Rotella | Zoom |
| Esc oppure P | Pausa |

## Usarlo dal telefono

1. Collega PC e telefono alla stessa rete Wi-Fi.
2. Sul PC, dalla cartella `HireMate`, avvia il server in modo che il telefono lo veda:

   ```powershell
   .\venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8010
   ```

   Se Windows chiede il permesso per la rete, scegli **Consenti**.
3. In un'altra finestra di PowerShell lancia `ipconfig` e cerca **Indirizzo IPv4**, per esempio `192.168.1.20`.
4. Sul telefono apri `http://192.168.1.20:8010/static/colloquio.html`, con il tuo indirizzo al posto di quello dell'esempio.

Usa questa modalità solo su una rete di cui ti fidi, come quella di casa: chiunque sia sulla stessa rete può raggiungere il server. Alcune reti di scuole e locali impediscono ai dispositivi di vedersi.

La stessa pagina funziona anche nel browser del PC: `http://127.0.0.1:8010/static/colloquio.html`.

## Se qualcosa non va

| Problema | Soluzione |
|---|---|
| "server HireMate non raggiungibile" | Il server è spento, oppure la porta in `gioco\ServerHireMate.txt` non è `8010` |
| "servizio IA non disponibile" o errore 503 | Manca o non funziona la chiave dell'IA nel `.env` |
| Il gioco non si apre | Dalla cartella `HireMate` lancia `git lfs pull` |
| Il gioco va a scatti | Abbassa la qualità in Impostazioni > Grafica |
| Il telefono non apre la pagina | Controlla rete Wi-Fi, indirizzo e permesso del firewall |

Per aggiornare HireMate lancia `git pull` e poi `.\venv\Scripts\python.exe -m pip install -r requirements.txt`.

## Come viene calcolato il punteggio

Ogni risposta riceve tre voti da 1 a 10. Il punteggio finale, da 0 a 100, pesa chiarezza 40%, struttura STAR (situazione, compito, azione, risultato) 30% ed esempi concreti 30%.

La paura che scegli all'inizio è legata a uno dei tre voti. La superi quando quel voto arriva in media a 7,5.

## I tuoi dati

- Il PIN è salvato solo come hash, mai in chiaro. Del CV si conservano le informazioni estratte, non il PDF.
- Con Supabase configurato restano salvati profilo, domande, risposte trascritte, voti e report.
- Le risposte e il CV vengono inviati al servizio di IA scelto, l'audio a ElevenLabs.

## Per gli sviluppatori

Backend in Python 3.14 con FastAPI, gioco in Unreal Engine 5.8, dati su Supabase. L'IA prova in ordine FreeLLMAPI, Gemini e DeepSeek; punteggi e paura superata li calcola Python.

| Percorso | Contenuto |
|---|---|
| `main.py`, `routers/` | Server ed endpoint |
| `agenti/` | Intervistatore, valutatore, report, lettura del CV, voce e trascrizione |
| `database/` | Schema SQL, client Supabase e client in memoria |
| `corsi.py`, `profilo.py` | Corsi, paure e regole |
| `static/colloquio.html` | Pagina web |
| `gioco/` | Gioco per Windows; `dividi_dati.py` prepara una nuova versione per GitHub |
| `prova_senza_chiavi.py`, `verifica_ambiente.py` | Prova con servizi finti e controllo delle chiavi |

Con il server acceso, la documentazione delle API è su `http://127.0.0.1:8010/docs`.

### Mettere il server online

Con un solo server online chi gioca non deve installare Python né avere chiavi: le chiavi stanno sul server, mai nel repository. Chiunque può leggere un repository pubblico, quindi una chiave caricata qui andrebbe considerata rubata.

A ogni modifica di `main`, GitHub prepara l'immagine `ghcr.io/gabrieletoma-ai/hiremate`, che contiene il server senza gioco e senza `.env`. Per usarla su [Render](https://render.com/docs/deploying-an-image):

1. Su GitHub rendi pubblico il pacchetto `hiremate`. Serve solo la prima volta.
2. Su Render scegli **New > Web Service > Existing Image** e inserisci l'indirizzo dell'immagine.
3. Scegli il piano **Free** e carica le chiavi con **Add variable > Import from .env**.
4. Scrivi l'indirizzo ottenuto in `gioco\ServerHireMate.txt`.

Il piano gratuito si spegne dopo 15 minuti senza richieste: il primo accesso successivo richiede circa un minuto.

Il server accetta al massimo `LIMITE_GIORNALIERO` richieste al giorno. Nell'immagine sono 300, circa 20 colloqui. Imposta anche un tetto di spesa sui siti dei servizi a pagamento.

## Il team

Progetto di studenti ITS: un gruppo di AI engineer per il backend e un gruppo AR/VR e game per l'avatar e il gioco.
