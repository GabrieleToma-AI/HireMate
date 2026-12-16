"""Porta in gioco/ una nuova versione del gioco, in file da 48 MB al massimo.

GitHub rifiuta i file oltre 100 MB. Qui si usano le partizioni previste da Unreal
(nome.ucas, nome_s1.ucas, ...): il gioco le legge direttamente, non c'è niente da
ricomporre dopo il clone. I dati già presenti restano dove sono e quelli nuovi
vanno in partizioni nuove, così chi aggiorna scarica solo le differenze.

    python gioco/dividi_dati.py "C:\\percorso\\Job Interview Sim"
"""
import shutil
import struct
import sys
from hashlib import sha1
from pathlib import Path

GIOCO = Path(__file__).parent
PAKS = Path("UnemploymentSim/Content/Paks")
PARTE = 48 * 1024 * 1024
ALLINEAMENTO = 2048
FIRMATO = 0b100
# Adattati per questo repository: una nuova versione non deve sostituirli.
NOSTRI = {"ServerHireMate.txt", "LEGGIMI.txt"}


def percorso(base: Path, indice: int) -> Path:
    return base.with_name(f"{base.name}_s{indice}.ucas" if indice else f"{base.name}.ucas")


def leggi_indice(base: Path) -> tuple[bytearray, int, int, list[tuple[int, int, int]]]:
    """Restituisce indice, numero e dimensione delle partizioni, blocchi (voce, posizione, lunghezza)."""
    utoc = base.with_name(base.name + ".utoc")
    toc = bytearray(utoc.read_bytes())
    if toc[:16] != b"-==--==--==--==-" or toc[16] != 8:
        raise SystemExit(f"{utoc.name}: formato Unreal non previsto")
    if toc[80] & FIRMATO:
        raise SystemExit(f"{utoc.name}: contenitore firmato, non si può dividere")
    testata, voci, blocchi = struct.unpack_from("<3I", toc, 20)
    partizioni, = struct.unpack_from("<I", toc, 52)
    semi, parte, senza_hash = struct.unpack_from("<IQI", toc, 84)
    tabella = testata + voci * 22 + (semi + senza_hash) * 4
    elenco = []
    for voce in range(tabella, tabella + blocchi * 12, 12):
        posizione = int.from_bytes(toc[voce:voce + 5], "little")
        # Unreal legge ogni blocco arrotondato a 16 byte.
        lunghezza = (int.from_bytes(toc[voce + 5:voce + 8], "little") + 15) & ~15
        elenco.append((voce, posizione, lunghezza))
    return toc, partizioni, parte, elenco


def leggi_blocchi(base: Path, partizioni: int, parte: int, posizioni: list[tuple[int, int]]):
    """Legge i blocchi (posizione, lunghezza) nell'ordine dato."""
    aperti = [percorso(base, n).open("rb") for n in range(partizioni)]
    try:
        for posizione, lunghezza in posizioni:
            indice, dentro = divmod(posizione, parte) if partizioni > 1 else (0, posizione)
            aperti[indice].seek(dentro)
            dati = aperti[indice].read(lunghezza)
            if len(dati) != lunghezza:
                raise SystemExit(f"{percorso(base, indice).name}: file incompleto")
            yield dati
    finally:
        for aperto in aperti:
            aperto.close()


def aggiorna_dati(nuova: Path, base: Path) -> int:
    """Porta i dati di nuova in base. Restituisce quante partizioni sono."""
    toc, partizioni_nuova, parte_nuova, blocchi = leggi_indice(nuova)
    origine = [(posizione, lunghezza) for _, posizione, lunghezza in blocchi]
    utoc = base.with_name(base.name + ".utoc")

    # shortcut: i blocchi non più usati restano nelle partizioni vecchie (2 MB su 2 GB
    # al primo aggiornamento). Se diventano tanti, cancella i dati in gioco/ e rilancia.
    presenti, partizioni = {}, 0
    if utoc.exists():
        _, n, parte, vecchi = leggi_indice(base)
        if n > 1 and parte == PARTE:
            partizioni = n
            vecchie = [(posizione, lunghezza) for _, posizione, lunghezza in vecchi]
            for (posizione, _), dati in zip(vecchie, leggi_blocchi(base, n, parte, vecchie)):
                presenti.setdefault(sha1(dati).digest(), []).append(posizione)

    provvisori, finali, libera, uscita, precedente = [], [], partizioni * PARTE, None, 0
    for (voce, vecchia, lunghezza), dati in zip(blocchi, leggi_blocchi(nuova, partizioni_nuova, parte_nuova, origine)):
        impronta = sha1(dati).digest()
        if impronta in presenti:
            # Tra copie uguali sceglie la più vicina, per non far saltare la lettura.
            posizione = min(presenti[impronta], key=lambda p: abs(p - precedente))
        else:
            posizione = libera + (vecchia - libera) % ALLINEAMENTO
            if posizione // PARTE != (posizione + lunghezza - 1) // PARTE:
                posizione = (posizione // PARTE + 1) * PARTE + vecchia % ALLINEAMENTO
            if posizione // PARTE == partizioni + len(provvisori):
                if uscita:
                    uscita.close()
                provvisori.append(percorso(base, posizione // PARTE).with_suffix(".tmp"))
                uscita = provvisori[-1].open("wb")
            uscita.seek(posizione % PARTE)
            uscita.write(dati)
            libera = posizione + lunghezza
            presenti[impronta] = [posizione]
        toc[voce:voce + 5] = posizione.to_bytes(5, "little")
        finali.append((posizione, lunghezza))
        precedente = posizione + lunghezza
    if uscita:
        uscita.close()

    for n, provvisorio in enumerate(provvisori, partizioni):
        provvisorio.replace(percorso(base, n))
    partizioni += len(provvisori)
    confronto = zip(leggi_blocchi(nuova, partizioni_nuova, parte_nuova, origine),
                    leggi_blocchi(base, partizioni, PARTE, finali), strict=True)
    if any(a != b for a, b in confronto):
        raise SystemExit(f"{base.name}: copia diversa dall'originale, indice non aggiornato")
    struct.pack_into("<I", toc, 52, partizioni)
    struct.pack_into("<Q", toc, 88, PARTE)
    utoc.write_bytes(toc)
    return partizioni


def aggiorna(origine: Path, gioco: Path = GIOCO) -> None:
    if not (origine / PAKS).is_dir():
        raise SystemExit(f"Nessun gioco in {origine}")
    for file in sorted(origine.rglob("*")):
        relativo = file.relative_to(origine)
        if file.is_dir() or "Saved" in relativo.parts or str(relativo) in NOSTRI:
            continue
        arrivo = gioco / relativo
        if file.suffix == ".ucas" and file.stat().st_size > PARTE:
            continue
        if file.suffix == ".utoc" and file.with_suffix(".ucas").stat().st_size > PARTE:
            print(f"{file.stem}: {aggiorna_dati(file.with_suffix(''), arrivo.with_suffix(''))} file")
            continue
        arrivo.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(file, arrivo)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    aggiorna(Path(sys.argv[1]))
