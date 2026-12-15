"""Divide i dati del gioco in file da 48 MB, perché GitHub rifiuta quelli oltre 100 MB.

Usa le partizioni previste da Unreal (nome.ucas, nome_s1.ucas, ...): il gioco le
legge direttamente, non c'è niente da ricomporre dopo il clone.

Nuova versione del gioco: copiala in gioco/ e lancia  python gioco/dividi_dati.py
"""
import struct
import sys
from pathlib import Path

PAKS = Path(__file__).parent / "UnemploymentSim" / "Content" / "Paks"
PARTE = 48 * 1024 * 1024
ALLINEAMENTO = 2048
FIRMATO = 0b100


def percorso(base: Path, indice: int) -> Path:
    return base.with_name(f"{base.name}_s{indice}.ucas" if indice else f"{base.name}.ucas")


def dividi(base: Path, parte: int = PARTE) -> int:
    """Riscrive base.utoc e base.ucas in partizioni. Restituisce quante sono."""
    utoc, ucas = base.with_name(base.name + ".utoc"), percorso(base, 0)
    toc = bytearray(utoc.read_bytes())
    if toc[:16] != b"-==--==--==--==-" or toc[16] != 8:
        raise SystemExit(f"{utoc.name}: formato Unreal non previsto")
    testata, voci, blocchi = struct.unpack_from("<3I", toc, 20)
    partizioni, = struct.unpack_from("<I", toc, 52)
    semi, _, senza_hash = struct.unpack_from("<IQI", toc, 84)
    if toc[80] & FIRMATO:
        raise SystemExit(f"{utoc.name}: contenitore firmato, non si può dividere")
    if partizioni > 1 or ucas.stat().st_size <= parte:
        return partizioni

    tabella = testata + voci * 22 + (semi + senza_hash) * 4
    nuovi, spostamento = [], 0
    for i in range(blocchi):
        pos = tabella + i * 12
        vecchio = int.from_bytes(toc[pos:pos + 5], "little")
        # Unreal legge ogni blocco arrotondato a 16 byte.
        lungo = (int.from_bytes(toc[pos + 5:pos + 8], "little") + 15) & ~15
        nuovo = vecchio + spostamento
        if nuovo // parte != (nuovo + lungo - 1) // parte:
            inizio = (nuovo // parte + 1) * parte
            spostamento = inizio + vecchio % ALLINEAMENTO - vecchio
            nuovo = vecchio + spostamento
        toc[pos:pos + 5] = nuovo.to_bytes(5, "little")
        nuovi.append((vecchio, nuovo, lungo))

    totale = nuovi[-1][1] // parte + 1
    struct.pack_into("<I", toc, 52, totale)
    struct.pack_into("<Q", toc, 88, parte)

    provvisori = [percorso(base, n).with_suffix(".tmp") for n in range(totale)]
    with ucas.open("rb") as origine:
        uscite = [p.open("w+b") for p in provvisori]
        try:
            for vecchio, nuovo, lungo in nuovi:
                origine.seek(vecchio)
                uscite[nuovo // parte].seek(nuovo % parte)
                uscite[nuovo // parte].write(origine.read(lungo))
            for vecchio, nuovo, lungo in nuovi:
                origine.seek(vecchio)
                uscite[nuovo // parte].seek(nuovo % parte)
                letto = uscite[nuovo // parte].read(lungo)
                if len(letto) != lungo or letto != origine.read(lungo):
                    raise SystemExit(f"{ucas.name}: copia diversa dall'originale, niente è stato sostituito")
        finally:
            for uscita in uscite:
                uscita.close()

    for vecchia in base.parent.glob(f"{base.name}_s*.ucas"):
        vecchia.unlink()
    for n, provvisorio in enumerate(provvisori):
        provvisorio.replace(percorso(base, n))
    utoc.write_bytes(toc)
    return totale


if __name__ == "__main__":
    trovati = sorted(PAKS.glob("*.utoc"))
    if not trovati:
        sys.exit(f"Nessun dato del gioco in {PAKS}")
    for utoc in trovati:
        print(f"{utoc.stem}: {dividi(utoc.with_suffix(''))} file")
