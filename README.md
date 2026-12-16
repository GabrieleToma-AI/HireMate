# HireMate

[![CI](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml/badge.svg)](https://github.com/GabrieleToma-AI/HireMate/actions/workflows/test.yml)

https://github.com/user-attachments/assets/c9372b21-0e61-46a3-9029-72e8cac83e16

HireMate ti allena al colloquio di lavoro. Un intervistatore virtuale 3D ti fa sei domande a voce, tu rispondi al microfono e alla fine ricevi un report con voti, punti di forza e consigli.

È pensato per gli studenti degli ITS ICT del Piemonte. È tutto in italiano e il CV è facoltativo.

## Cosa ti serve

| | PC Windows | Telefono |
|---|---|---|
| Cosa usi | Gioco 3D con avatar | Pagina web |
| Come rispondi | A voce, dal microfono | Scrivendo |
| Account e progressi | Sì | No |
| Requisiti | Windows 10 o 11 a 64 bit, scheda video DirectX 12, microfono, 6 GB liberi | Un browser |

Serve solo una connessione a Internet: il server di HireMate è già online, non devi installare Python né avere chiavi. Chi ha un Mac o Linux può usare la pagina web, non il gioco.

## Giocare sul PC

1. Installa [Git per Windows](https://git-scm.com/download/win) e lascia le opzioni predefinite, che includono Git LFS.
2. Apri **PowerShell** o il **Prompt dei comandi** in una cartella fuori da OneDrive e lancia:

   ```powershell
   git clone https://github.com/GabrieleToma-AI/HireMate.git
   ```

   Il download occupa circa 5 GB. Non usare "Download ZIP" di GitHub: il gioco sarebbe incompleto.
3. Percorso `Esplora Risorse` -> `Questo PC` -> `C:` -> `Utenti` -> `"MioUtente"` -> `HireMate` -> `gioco` -> `UnemploymentSim.exe`. Se Windows mostra "PC protetto", scegli **Ulteriori informazioni** e poi **Esegui comunque**: il programma non è firmato.
4. Registrati con un nickname e un PIN di 4 cifre, scegli il corso e rispondi a tre domande sulle tue paure. Se vuoi, carica il CV in PDF.
5. Scegli l'orario del colloquio: mattina, pomeriggio o sera. Cambia la luce dell'ufficio, non le domande.
6. Rispondi alle sei domande e leggi il report.

Il primo avvio del gioco può richiedere alcuni minuti, anche con la finestra ferma. Anche il server può impiegare circa un minuto a rispondere se nessuno lo usa da un po': in quel caso aspetta e riprova.

| Comando | Azione |
|---|---|
| Spazio (tieni premuto) | Parla; rilascia per inviare |
| Mouse | Guardati intorno |
| Rotella | Zoom |
| Esc oppure P | Pausa |

## Usarlo dal telefono

Apri **<https://hiremate-ocb7.onrender.com/static/colloquio.html>**. Funziona da qualsiasi rete, anche dal browser del PC.

## Se qualcosa non va

| Problema | Soluzione |
|---|---|
| "server HireMate non raggiungibile" | Controlla Internet, aspetta un minuto e riprova: il server potrebbe essere in avvio |
| "servizio IA non disponibile" o errore 503 | Il servizio di IA o di trascrizione non risponde: riprova più tardi |
| Errore 429 | I colloqui disponibili per oggi sono finiti: riprova domani |
| Il gioco non si apre | Dalla cartella `HireMate` lancia `git lfs pull` |
| Il gioco va a scatti | Abbassa la qualità in Impostazioni > Grafica. Il gioco parte limitato a 60 fotogrammi al secondo: il limite si cambia lì |

Per aggiornare HireMate lancia `git pull` dalla sua cartella.

## Come viene calcolato il punteggio

Ogni risposta riceve tre voti da 1 a 10. Il punteggio finale, da 0 a 100, pesa chiarezza 40%, struttura STAR (situazione, compito, azione, risultato) 30% ed esempi concreti 30%.

La paura che scegli all'inizio è legata a uno dei tre voti. La superi quando quel voto arriva in media a 7,5.

## I tuoi dati

- Il server salva profilo, informazioni estratte dal CV, domande, risposte trascritte, voti e report. Non inserire dati che non vuoi condividere con il gruppo che lo gestisce.
- Il PIN è salvato solo come hash, mai in chiaro. Il PDF del CV non viene conservato.
- Le risposte e il CV vengono inviati al servizio di IA, l'audio a ElevenLabs.

## Per gli sviluppatori

Backend in Python 3.14 con FastAPI, gioco in Unreal Engine 5.8, dati su Supabase. L'IA prova in ordine FreeLLMAPI, Gemini e DeepSeek; punteggi e paura superata li calcola Python.

| Percorso | Contenuto |
|---|---|
| `main.py`, `routers/` | Server ed endpoint |
| `agenti/` | Intervistatore, valutatore, report, lettura del CV, voce e trascrizione |
| `database/` | Schema SQL, client Supabase e client in memoria |
| `corsi.py`, `profilo.py` | Corsi, paure e regole |
| `static/colloquio.html` | Pagina web |
| `gioco/` | Gioco per Windows; `dividi_dati.py` porta qui una nuova versione |
| `prova_senza_chiavi.py`, `verifica_ambiente.py` | Prova con servizi finti e controllo delle chiavi |

Con il server acceso, la documentazione delle API è su `http://127.0.0.1:8010/docs`.

### Usare un proprio server

Serve [Python 3.14](https://www.python.org/downloads/). Dalla cartella `HireMate`:

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Nel file `.env` inserisci le tue chiavi:

| Riga | A cosa serve | Obbligatoria |
|---|---|---|
| `DEEPSEEK_API_KEY` oppure `GEMINI_API_KEY` | L'IA che fa le domande e valuta. Ne basta una | Sì |
| `ELEVENLABS_STT_API_KEY` | Trascrive la voce | Sì per il gioco, no per la pagina web |
| `ELEVENLABS_API_KEY` e `ELEVENLABS_VOICE_ID` | La voce dell'intervistatore. Senza, le domande si leggono | No |
| `SUPABASE_URL` e `SUPABASE_KEY` | Conservano account e report. Senza, spariscono quando spegni il server. Esegui una volta [`database/schema.sql`](database/schema.sql) | No |
| `JWT_SECRET` | Un testo lungo e casuale. Senza, bisogna rifare l'accesso a ogni riavvio | No |

Il file `.env` non va mai condiviso né caricato su GitHub.

1. In `gioco\ServerHireMate.txt` sostituisci l'ultima riga con `http://127.0.0.1:8010`.
2. Controlla le chiavi con `.\venv\Scripts\python.exe verifica_ambiente.py`.
3. Avvia il server con `.\venv\Scripts\python.exe main.py` e lascia aperta la finestra.

Per provare senza chiavi, avvia `prova_senza_chiavi.py` al posto di `main.py`: domande, voti e trascrizioni sono finti.

### Mettere il server online

Il server pubblico è su Render e le chiavi stanno solo lì, mai nel repository. Chiunque può leggere un repository pubblico, quindi una chiave caricata qui andrebbe considerata rubata.

A ogni modifica di `main`, GitHub prepara l'immagine `ghcr.io/gabrieletoma-ai/hiremate`, che contiene il server senza gioco e senza `.env`. Render non si aggiorna da solo: dopo una modifica scegli **Manual Deploy**. Per creare un nuovo server su [Render](https://render.com/docs/deploying-an-image):

1. Su Render scegli **New > Web Service > Existing Image** e inserisci l'indirizzo dell'immagine.
2. Scegli il piano **Free** e carica le chiavi con **Add variable > Import from .env**.
3. Scrivi l'indirizzo ottenuto in `gioco\ServerHireMate.txt`.

Il piano gratuito si spegne dopo 15 minuti senza richieste: il primo accesso successivo richiede circa un minuto.

Il server accetta al massimo `LIMITE_GIORNALIERO` richieste al giorno. Nell'immagine sono 300, circa 20 colloqui. Imposta anche un tetto di spesa sui siti dei servizi a pagamento.

## Il team

Progetto di studenti ITS: un gruppo di AI engineer per il backend e un gruppo AR/VR e game per l'avatar e il gioco.
