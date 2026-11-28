"""tests/samples/exe/nsis_*.exe — real NSIS installers built with makensis (apt install nsis; 3.11 used here).

    python3 tools/gen_nsis_samples.py [--all OUTDIR]

Default: writes the committed samples (one script, three builds):
  nsis_lzma_solid.exe   Unicode, SetCompressor /SOLID lzma (the makensis default family; most real installers)
  nsis_zlib_ansi.exe    ANSI (Unicode false), non-solid zlib -> codepage strings, NSIS 3 ANSI codes
  nsis_bzip2.exe        Unicode, non-solid bzip2 (NSIS's header-less, CRC-less bzip2)
--all OUTDIR: every compressor x solid x stub (x86-ansi, x86-unicode, amd64-unicode) for tools/crosscheck_nsis.py,
with a larger payload (multi-block bzip2, >1 MiB LZMA stream).

The script covers: two languages (English + Russian LangStrings, Cyrillic in ANSI = cp1251), license / components /
directory / instfiles pages, install types, a read-only section, File into nested SetOutPath folders, registry
(WriteRegStr / DWORD / Bin, InstallDirRegKey), shortcuts, user variables, StrCmp / IntOp / MessageBox jumps, a
function + .onInit, a plug-in call (System::Call -> $PLUGINSDIR\\System.dll), WriteUninstaller + an uninstall
section. File times are pinned (SOURCE_DATE_EPOCH-like) so rebuilds are byte-stable apart from makensis itself."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "tests", "samples", "exe")
T = 1767225600  # 2026-01-01T00:00:00Z

SCRIPT = r'''Unicode {unicode}
SetCompressor {solid}{method}
Name "q0s Sample App"
OutFile "{out}"
InstallDir "$PROGRAMFILES\q0s Sample"
InstallDirRegKey HKLM "Software\q0s\Sample" "InstallDir"
RequestExecutionLevel user
LicenseData "payload\readme.txt"
Page license
Page components
Page directory
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles
LoadLanguageFile "${{NSISDIR}}\Contrib\Language files\English.nlf"
LoadLanguageFile "${{NSISDIR}}\Contrib\Language files\Russian.nlf"
LangString MSG_HELLO 1033 "Hello from q0s"
LangString MSG_HELLO 1049 "Привет от q0s"
Var Greeting
InstType "Full"
InstType "Minimal"
Section "Core files" SecCore
  SectionIn 1 2 RO
  SetOutPath "$INSTDIR"
  File "payload\readme.txt"
  File "payload\config.json"
  SetOutPath "$INSTDIR\docs"
  File "payload\docs\notes.md"
  {big}
  WriteRegStr HKLM "Software\q0s\Sample" "InstallDir" "$INSTDIR"
  WriteRegDWORD HKCU "Software\q0s\Sample" "Runs" 5
  WriteRegBin HKCU "Software\q0s\Sample" "Blob" 0A0B0C0D
  WriteUninstaller "$INSTDIR\uninstall.exe"
SectionEnd
Section "Data" SecData
  SectionIn 1
  SetOutPath "$INSTDIR\data"
  File "payload\data.csv"
  CreateDirectory "$SMPROGRAMS\q0s"
  CreateShortCut "$SMPROGRAMS\q0s\Readme.lnk" "$INSTDIR\readme.txt"
  StrCpy $Greeting "$(MSG_HELLO) $\"quoted$\" 100%"
  DetailPrint "$Greeting"
  IntOp $0 $0 + 1
  StrCmp $0 "1" +2
  MessageBox MB_OK "not one"
  System::Call 'kernel32::GetTickCount()i.r1'
  Call ReadDir
SectionEnd
Function ReadDir
  Push $R0
  ReadRegStr $R0 HKLM "Software\q0s\Sample" "InstallDir"
  Pop $R0
FunctionEnd
Function .onInit
  StrCpy $1 "$APPDATA\q0s"
FunctionEnd
Section "Uninstall"
  Delete "$INSTDIR\readme.txt"
  Delete "$INSTDIR\uninstall.exe"
  RMDir /r "$INSTDIR"
  DeleteRegKey HKLM "Software\q0s\Sample"
SectionEnd
'''


def payload(d: str, big: bool) -> None:
    import json
    import random
    os.makedirs(os.path.join(d, "payload", "docs"), exist_ok=True)
    files = {
        "readme.txt": b"q0s sample readme\r\nline 2\r\n",
        "config.json": json.dumps({"name": "q0editor", "beta": 6, "themes": ["dark", "light"]}, indent=1).encode(),
        "docs/notes.md": b"# Notes\n\nq0lang uses shouting commands like do! and gorun!\n" * 3,
        "data.csv": b"item,price\nq0editor,0\nq0player,0\n",
    }
    if big:
        rnd = random.Random(7)
        words = [b"q0editor", b"stroke", b"frame", b"layer", b"tween", b"q0player", b"gorun!", b"do!"]
        files["docs/big.txt"] = b" ".join(rnd.choice(words) for _ in range(260000))  # ~2 MB text -> 3 bzip2 blocks
        files["docs/noise.bin"] = bytes(rnd.getrandbits(8) for _ in range(300000))  # incompressible
    for n, b in files.items():
        p = os.path.join(d, "payload", *n.split("/"))
        with open(p, "wb") as f:
            f.write(b)
        os.utime(p, (T, T))


def build(d: str, out: str, method: str, solid: bool, unicode: bool, big: bool, stub_cpu: str = "x86") -> str:
    nsi = SCRIPT.format(unicode="true" if unicode else "false", solid="/SOLID " if solid else "", method=method,
                        out=out, big='File "payload\\docs\\big.txt"\n  File "payload\\docs\\noise.bin"' if big else "")
    if stub_cpu == "amd64":
        nsi = "Target amd64-unicode\n" + nsi
    with open(os.path.join(d, "s.nsi"), "w", encoding="utf-8-sig") as f:
        f.write(nsi)
    subprocess.run(["makensis", "-V1", "-INPUTCHARSET", "UTF8", "s.nsi"], cwd=d, check=True)
    return os.path.join(d, out)


def main() -> None:
    if not shutil.which("makensis"):
        sys.exit("makensis not found (apt install nsis)")
    if len(sys.argv) >= 3 and sys.argv[1] == "--all":
        dst = sys.argv[2]
        os.makedirs(dst, exist_ok=True)
        with tempfile.TemporaryDirectory() as d:
            payload(d, True)
            for method in ("zlib", "bzip2", "lzma"):
                for solid in (False, True):
                    for cpu, uni in (("x86", False), ("x86", True), ("amd64", True)):
                        name = f"{method}{'_solid' if solid else ''}_{cpu}_{'unicode' if uni else 'ansi'}.exe"
                        shutil.copy(build(d, name, method, solid, uni, True, cpu), os.path.join(dst, name))
                        print(name)
        return
    with tempfile.TemporaryDirectory() as d:
        payload(d, False)
        for name, method, solid, uni in (("nsis_lzma_solid.exe", "lzma", True, True), ("nsis_zlib_ansi.exe", "zlib", False, False),
                                         ("nsis_bzip2.exe", "bzip2", False, True)):
            shutil.copy(build(d, name, method, solid, uni, False), os.path.join(OUT, name))
            print(name, os.path.getsize(os.path.join(OUT, name)))


if __name__ == "__main__":
    main()
