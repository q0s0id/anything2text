r"""Pascal Script (IFPS) samples for tests/test_ifps.py: one Inno Setup script with a [Code] section exercising
records, sets, Int64 / Extended globals, dynamic arrays, var parameters, try / except, while / repeat / case, class
property writes and wizard pages, compiled by ISCC under Wine; the CompiledCode.bin is cut out of the setup with a2t.

    python3 tools/gen_ifps_samples.py ~/.wine-inno/drive_c [WORKDIR]

* inno_643_code.ifps - Inno Setup 6.4.3 (Unicode, Pascal Script build 23), ISCC in C:\is643
* inno_553_ansi_code.ifps - Inno Setup 5.5.3 (ANSI, build 22), ISCC in C:\is553 (that release has no Int64 / Dec:
  the script uses Integer and Counter := Counter - 1 there)
"""
from __future__ import annotations

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
OUT = os.path.join(HERE, "..", "tests", "samples", "ifps")

SETUP = """[Setup]
AppName=A2T IFPS Sample
AppVersion=1.0
DefaultDirName={pf}\\A2TIfps
OutputDir=out
OutputBaseFilename=NAME
PrivilegesRequired=lowest
Uninstallable=no

[Files]
Source: "NAME.iss"; DestDir: "{app}"

"""
CODE = "[Code]\ntype\n  TPoint2 = record\n    X, Y: Integer;\n  end;\n  TColor3 = (cRed, cGreen, cBlue);\n  TColorSet = set of TColor3;\n\nconst\n  Greeting = 'Hello from q0s';\n\nvar\n  Counter: Integer;\n  Names: TArrayOfString;\n  Pt: TPoint2;\n  Big: Int64;\n  Ratio: Extended;\n  Colors: TColorSet;\n\nfunction Twice(const A: Integer; var B: Integer): Integer;\nbegin\n  B := A * 2;\n  Result := B + 1;\nend;\n\nprocedure Fill;\nvar\n  I: Integer;\nbegin\n  SetArrayLength(Names, 3);\n  for I := 0 to GetArrayLength(Names) - 1 do\n    Names[I] := 'name' + IntToStr(I);\n  Pt.X := 10; Pt.Y := -20;\n  Big := 1234567890123;\n  Ratio := 2.5;\n  Colors := [cRed, cBlue];\nend;\n\nfunction InitializeSetup(): Boolean;\nvar\n  S: String;\n  N: Integer;\nbegin\n  Fill;\n  N := 0;\n  if Twice(21, N) <> 43 then\n    MsgBox('math broke', mbError, MB_OK);\n  try\n    S := Greeting + ' ' + Names[1];\n    if (Pos('q0s', S) > 0) and not (cGreen in Colors) then\n      Log(S)\n    else\n      RaiseException('unexpected');\n  except\n    Log('caught: ' + GetExceptionMessage);\n  end;\n  while Counter < 5 do\n  begin\n    Counter := Counter + 1;\n    case Counter of\n      1: Log('one');\n      2, 3: Log('two or three');\n    else\n      Log('many');\n    end;\n  end;\n  repeat\n    Dec(Counter);\n  until Counter <= 0;\n  Result := RegKeyExists(HKCU, 'Software\\q0s') or (Pt.X = 10);\nend;\n\nprocedure CurStepChanged(CurStep: TSetupStep);\nbegin\n  if CurStep = ssPostInstall then\n    SaveStringToFile(ExpandConstant('{app}\\done.txt'), 'ok' + #13#10, False);\nend;\n\nprocedure InitializeWizard;\nvar\n  Page: TInputQueryWizardPage;\nbegin\n  Page := CreateInputQueryPage(wpWelcome, 'Title', 'Sub', 'Enter:');\n  Page.Add('Name:', False);\n  Page.Values[0] := 'q0s';\n  WizardForm.Caption := 'A2T ' + Format('%d', [Counter]);\nend;\n"


def compiled_code(exe: str) -> bytes:
    from a2t.core import Options
    from a2t.formats import containers
    from a2t.registry import convert_bytes
    got = {}
    orig = containers.convert_child

    def grab(b, p, o, *a, **k):
        if p.endswith("CompiledCode.bin"):
            got["cc"] = bytes(b)
        return orig(b, p, o, *a, **k)
    containers.convert_child = grab
    try:
        convert_bytes(open(exe, "rb").read(), os.path.basename(exe), Options())
    finally:
        containers.convert_child = orig
    return got["cc"]


def main(argv):
    drive_c = argv[0]
    work = argv[1] if len(argv) > 1 else "/tmp/a2t-ifps"
    os.makedirs(work, exist_ok=True)
    env = dict(os.environ, WINEARCH="win32", WINEDEBUG="-all")
    env.setdefault("WINEPREFIX", os.path.dirname(os.path.abspath(drive_c)))
    for folder, sample in (("is643", "inno_643_code.ifps"), ("is553", "inno_553_ansi_code.ifps")):
        name = f"ifps_{folder}"
        code = CODE
        if folder == "is553":
            code = code.replace("Int64", "Integer").replace("1234567890123", "123456789").replace(
                "Dec(Counter);", "Counter := Counter - 1;")
        with open(os.path.join(work, name + ".iss"), "w", encoding="cp1252", newline="\r\n") as f:
            f.write(SETUP.replace("NAME", name) + code)
        subprocess.run(["wine", f"C:\\{folder}\\ISCC.exe", "/Q", name + ".iss"], cwd=work, env=env, check=True,
                       capture_output=True, timeout=600)
        cc = compiled_code(os.path.join(work, "out", name + ".exe"))
        with open(os.path.join(OUT, sample), "wb") as f:
            f.write(cc)
        print(sample, len(cc))


if __name__ == "__main__":
    main(sys.argv[1:])
