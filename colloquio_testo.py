"""Colloquio reale da tastiera contro il backend avviato (consuma quota LLM).

Uso: python colloquio_testo.py [url]   (default http://127.0.0.1:8001)
"""

import sys

import httpx

from corsi import CORSI_ITS
from profilo import PAURE_DISPONIBILI, STILI_GESTIONE_PROBLEMI, TIMORI_CRITICI


def scegli(titolo: str, opzioni: list[str]) -> str:
    print(f"\n{titolo}")
    for numero, voce in enumerate(opzioni, 1):
        print(f"  {numero}. {voce}")
    while True:
        scelta = input("Numero: ").strip()
        if scelta.isdecimal() and 1 <= int(scelta) <= len(opzioni):
            return opzioni[int(scelta) - 1]


def invia(client: httpx.Client, percorso: str, corpo: dict) -> dict:
    risposta = client.post(percorso, json=corpo)
    if risposta.status_code != 200:
        sys.exit(f"Errore {risposta.status_code} su {percorso}: {risposta.text}")
    return risposta.json()


def main() -> None:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8001"
    base = {
        "corso": scegli("Corso", list(CORSI_ITS)),
        "profilo_soft_skill": {
            "ansia_principale": scegli("Cosa ti spaventa di più?", PAURE_DISPONIBILI),
            "stile_gestione_problemi": scegli("Come reagisci a un problema?", STILI_GESTIONE_PROBLEMI),
            "timore_critico": scegli("Perché potrebbe andare male?", TIMORI_CRITICI),
        },
    }
    with httpx.Client(base_url=url, timeout=120) as client:
        avvio = invia(client, "/api/session/start", base)
        domanda, valutazioni = avvio["questionText"], []
        while domanda:
            print(f"\nHR: {domanda}")
            turno = invia(client, "/api/session/turn", base | {
                "sessionId": avvio["sessionId"],
                "domanda": domanda[:500],
                "trascrizione": input("Tu: ")[:2000],
            })
            voti = turno["valutazione"]
            valutazioni.append({k: voti[k] for k in ("chiarezza", "struttura_star", "esempi_concreti")})
            for chiave, valore in voti.items():
                print(f"  {chiave}: {valore}")
            domanda = turno["prossimaDomanda"]
        report = invia(client, "/api/session/end", base | {
            "sessionId": avvio["sessionId"],
            "valutazioni": valutazioni,
        })["report"]
    print("\n=== REPORT ===")
    for chiave, valore in report.items():
        print(f"{chiave}: {valore}")


if __name__ == "__main__":
    main()
