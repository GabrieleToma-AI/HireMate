"""Backend vero con IA, voce e trascrizione finte: prova l'avatar senza chiavi API.

Uso: python prova_senza_chiavi.py   poi apri UnemploymentSim.exe

Passa dagli stessi endpoint di main.py; di finto ci sono solo le risposte dei servizi
esterni. Al posto della voce si sente un bip per parola.
"""

import math
from array import array
from pathlib import Path

import uvicorn

import main
from agenti import llm, tts
from database.fake_client import FakeDbClient
from routers import sessions, transcribe, users


async def llm_finto(system_prompt: str, user_prompt: str, temperature: float) -> dict:
    """Un solo dizionario con i campi di tutti gli agenti: ognuno legge i suoi."""
    numero = system_prompt.count("\n- D: ") + 1
    return {
        "domanda": f"Domanda di prova numero {numero}. Raccontami un problema che hai risolto durante il corso.",
        "chiarezza": 8,
        "struttura_star": 6,
        "esempi_concreti": 7,
        "suggerimento": "Suggerimento di prova: aggiungi il risultato finale.",
        "better_answer": "Risposta di esempio: [un tuo esempio reale].",
        "badges": ["Chiarezza", "Esempi"],
        "improvements": ["Chiudi con il risultato", "Cita un numero"],
        "final_tip": "Consiglio di prova.",
        "competenze": ["Python", "SQL"],
        "progetti": ["Progetto di prova"],
    }


async def stt_finto(pcm_audio: bytes, sample_rate: int) -> str:
    secondi = len(pcm_audio) / (sample_rate * 2)
    return f"Risposta di prova: ricevuti {secondi:.1f} secondi di audio dal microfono."


async def tts_finto(testo: str, file_pcm: Path, *_config) -> None:
    """Un bip per parola, in PCM16 mono 24 kHz come ElevenLabs: fa muovere la bocca all'avatar."""
    bip = array("h", (int(8000 * math.sin(i * 2 * math.pi * 180 / 24000)) for i in range(4800)))
    pausa = array("h", [0] * 2400)
    file_pcm.parent.mkdir(parents=True, exist_ok=True)
    file_pcm.write_bytes((bip + pausa).tobytes() * len(testo.split()))


def attiva_servizi_finti() -> None:
    llm._chiama_freellmapi = llm_finto
    transcribe.trascrivi_pcm = stt_finto
    tts._configurazione_elevenlabs = lambda: ("finta", "finta", "finta")
    tts._sintetizza = tts_finto
    users._DB_CLIENT = sessions._SESSION_DB_CLIENT = FakeDbClient()


if __name__ == "__main__":
    attiva_servizi_finti()
    print("MODALITA' DI PROVA: domande, voti e trascrizioni sono finti.")
    uvicorn.run(main.app, host="127.0.0.1", port=8010)
