#!/usr/bin/env python3
"""Generate PSP .BIN piece samples (dev tool; deterministic) -> tests/samples/pspbin/

* UMD_DATA.BIN                         disc header text ULUS-10041|...|0001|G + zero padding
* SAVEDATA/ULUS12345SAVE00/PARAM.SFO   savedata SFO (CATEGORY MS) whose SAVEDATA_FILE_LIST names DATA.BIN + SECURE.BIN
  .../DATA.BIN, SECURE.BIN             high-entropy (encrypted-looking) payloads ; PLAIN.BIN low-entropy listed file
* game/EBOOT.BIN                       plain ELF32 MIPS PSP module with .rodata.sceModuleInfo
* enc/EBOOT.BIN                        ~PSP encrypted module header
* DATA.PSAR                            firmware updater PSAR header + random body
"""
import os
import random
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "pspbin")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_psp_samples as P  # noqa: E402


def file_list(names):
    out = b""
    for i, n in enumerate(names):
        out += n.encode().ljust(13, b"\0") + bytes(3) + bytes(range(16 * i, 16 * i + 16))
    return out


def savedata_sfo():
    return P.build_sfo([("CATEGORY", "utf8", "MS", 4), ("PARENTAL_LEVEL", "int32", 1, None),
                        ("SAVEDATA_DETAIL", "utf8", "Boss rush\r\n99%", 1024), ("SAVEDATA_DIRECTORY", "utf8", "ULUS12345SAVE00", 64),
                        ("SAVEDATA_FILE_LIST", "utf8-S", file_list(["DATA.BIN", "SECURE.BIN", "PLAIN.BIN"]), 3168),
                        ("SAVEDATA_PARAMS", "utf8-S", bytes([0x41] + [0] * 3 + list(range(0x80, 0x9c))), 128),
                        ("SAVEDATA_TITLE", "utf8", "Slot 2", 128), ("TITLE", "utf8", "A2T Save Game", 128)])


def files():
    r = random.Random(42)
    return {"UMD_DATA.BIN": b"ULUS-10041|0123456789ABCDEF|0001|G" + bytes(30),
            "SAVEDATA/ULUS12345SAVE00/PARAM.SFO": savedata_sfo(),
            "SAVEDATA/ULUS12345SAVE00/DATA.BIN": r.randbytes(8192),
            "SAVEDATA/ULUS12345SAVE00/SECURE.BIN": r.randbytes(1024),
            "SAVEDATA/ULUS12345SAVE00/PLAIN.BIN": b"PLAYER=Q0S\nLEVEL=12\n" * 20,
            "game/EBOOT.BIN": P.mips_elf(b"a2t_eboot"),
            "enc/EBOOT.BIN": P.psp_module(b"A2TEboot", 2048, 9),
            "DATA.PSAR": b"PSAR" + struct.pack("<4I", 1, 0x1000, 0x2000, 0) + r.randbytes(4096)}


def main():
    for n, b in files().items():
        p = os.path.join(OUT, n)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b)
    print("wrote", len(files()))


if __name__ == "__main__":
    main()
