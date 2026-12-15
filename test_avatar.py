"""Contratto fra il gioco Unreal (UnemploymentSim.exe) e il backend.

Ripete offline le chiamate HTTP del gioco, nello stesso ordine e formato.
Uso: python test_avatar.py
"""

import re
import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import main
from agenti import cv_parser, llm
from prova_senza_chiavi import attiva_servizi_finti, llm_finto

sys.stdout.reconfigure(encoding="utf-8")

CORSO = "Cloud Specialist"
PROFILO = {
    "ansia_principale": "Restare senza parole",
    "stile_gestione_problemi": "Mi prendo una pausa e ci riprovo con calma",
    "timore_critico": "Ero troppo in ansia e non riuscivo a concentrarmi",
}
PCM_1S = b"\x00\x10" * 48000
client = TestClient(main.app)


def llm_con(**campi):
    async def risposta(*args):
        return await llm_finto(*args) | campi
    return patch.object(llm, "_chiama_freellmapi", risposta)


def ok(risposta) -> dict:
    assert risposta.status_code == 200, f"{risposta.status_code}: {risposta.text}"
    return risposta.json()


def registra(nickname: str) -> tuple[dict, dict]:
    account = ok(client.post("/api/users/register", json={
        "nickname": nickname, "pin": "1234", "corso": CORSO, "profilo_soft_skill": PROFILO}))
    return account, {"Authorization": f"Bearer {account['token']}"}


def carica_cv(user_id: str):
    with patch.object(cv_parser, "estrai_testo_pdf", return_value="testo del CV"):
        return client.post("/api/cv/parse", data={"user_id": user_id},
                           files={"file": ("cv.pdf", b"%PDF-1.4", "application/pdf")})


def test_porta_del_gioco():
    """Il gioco deve cercare il server dove lo avvia `python main.py`."""
    righe = Path("gioco/ServerHireMate.txt").read_text(encoding="utf-8").splitlines()
    indirizzo = next(r.strip() for r in righe if r.strip() and not r.startswith("#"))
    porta = re.search(r"port=(\d+)", Path("main.py").read_text(encoding="utf-8")).group(1)
    assert indirizzo == f"http://127.0.0.1:{porta}", indirizzo


def test_colloquio_completo():
    account, auth = registra("avatar_completo")
    base = {"corso": CORSO, "profilo_soft_skill": PROFILO, "cv_json": ok(carica_cv(account["user_id"]))["cv_json"]}

    avvio = ok(client.post("/api/session/start", json=base, headers=auth))
    sessione, domanda, audio = avvio["sessionId"], avvio["questionText"], avvio["audioUrl"]
    for numero in range(1, 7):
        pcm = client.get(audio)
        assert pcm.status_code == 200 and len(pcm.content) > 48000, "audio della domanda non scaricabile"
        testo = ok(client.post(
            f"/api/session/transcribe?session_id={sessione}&sample_rate=48000",
            content=PCM_1S, headers=auth | {"Content-Type": "application/octet-stream"}))["text"]
        turno = ok(client.post("/api/session/turn", headers=auth, json=base | {
            "sessionId": sessione, "domanda": domanda, "trascrizione": testo}))
        assert turno["valutazione"]["suggerimento"]
        assert turno["colloquio_terminato"] is (numero == 6)
        domanda, audio = turno["prossimaDomanda"], turno["audioUrl"]

    fine = base | {"sessionId": sessione, "report_precedente": None}
    report = ok(client.post("/api/session/end", json=fine, headers=auth))["report"]
    assert report.keys() >= {
        "overall_previous", "overall_current", "stats_previous", "stats_current", "paura_attuale",
        "metrica_paura", "paura_superata", "prossime_paure", "badges", "improvements", "final_tip"}
    assert report["paura_superata"] and len(report["prossime_paure"]) == 3

    nuova = report["prossime_paure"][0]
    ok(client.patch("/api/users/update-fear", json={"nuova_paura": nuova}, headers=auth))
    login = ok(client.post("/api/users/login", json={"nickname": "avatar_completo", "pin": "1234"}))
    io = ok(client.get("/api/users/me", headers={"Authorization": f"Bearer {login['token']}"}))
    assert io["ansia_principale"] == nuova and io["cv_json"] == base["cv_json"]


def test_senza_cv():
    """Il CV e' facoltativo: registrazione e colloquio funzionano anche senza."""
    _, auth = registra("avatar_senza_cv")
    assert ok(client.get("/api/users/me", headers=auth))["cv_json"] is None
    base = {"corso": CORSO, "profilo_soft_skill": PROFILO}
    avvio = ok(client.post("/api/session/start", json=base, headers=auth))
    ok(client.post("/api/session/turn", headers=auth, json=base | {
        "sessionId": avvio["sessionId"], "domanda": avvio["questionText"], "trascrizione": "ok"}))


def test_domanda_lunga():
    """Il gioco rimanda la domanda cosi' com'e': /turn non deve rifiutarla."""
    _, auth = registra("avatar_domanda")
    base = {"corso": CORSO, "profilo_soft_skill": PROFILO}
    with llm_con(domanda="parola " * 120):
        avvio = ok(client.post("/api/session/start", json=base, headers=auth))
        ok(client.post("/api/session/turn", headers=auth, json=base | {
            "sessionId": avvio["sessionId"], "domanda": avvio["questionText"], "trascrizione": "ok"}))


def test_cv_lungo():
    """Il cv_json prodotto da /cv/parse deve essere accettato da /start."""
    account, auth = registra("avatar_cv")
    with llm_con(progetti=[f"Progetto {n}: " + "descrizione " * 20 for n in range(30)]):
        cv = ok(carica_cv(account["user_id"]))["cv_json"]
    assert cv["progetti"] and cv["competenze"]
    ok(client.post("/api/session/start", headers=auth, json={
        "corso": CORSO, "profilo_soft_skill": PROFILO, "cv_json": cv}))


def test_server_riavviato():
    """Senza Supabase gli account spariscono al riavvio, ma il gioco conserva il token."""
    account, auth = registra("avatar_riavvio")
    attiva_servizi_finti()
    ok(carica_cv(account["user_id"]))
    risposta = client.patch("/api/users/update-fear", headers=auth,
                            json={"nuova_paura": "Non saper parlare di me stesso"})
    assert risposta.status_code == 401, risposta.status_code


if __name__ == "__main__":
    falliti = 0
    for nome, prova in [(n, f) for n, f in globals().items() if n.startswith("test_")]:
        attiva_servizi_finti()
        try:
            prova()
            print(f"  ✅ {nome}")
        except Exception as errore:  # noqa: BLE001 - il runner riporta ogni errore e continua
            falliti += 1
            print(f"  ❌ {nome}: {type(errore).__name__} {errore}")
    sys.exit(1 if falliti else 0)
