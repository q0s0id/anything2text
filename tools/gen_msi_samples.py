"""MSI test samples (tests/samples/msi/) built with msitools' msibuild (libmsi) from IDT tables + an embedded LZX
cabinet made by tools/lzx_encode.py. Cross-checked with msidump by tools/crosscheck_msi.py.

  MSIBUILD=/path/to/msibuild python tools/gen_msi_samples.py"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lzx_encode as E  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tests", "samples", "msi")
TOOL = os.environ.get("MSIBUILD", "msibuild")

README = b"".join(f"q0s sample product readme, line {i}: anything2text converts installers too.\n".encode() for i in range(400))
CONFIG = b"[settings]\nmode=lossless\nlang=ru\n"
PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cf00000301010018dd8db00000000049454e44ae426082")

TABLES = {
    "Property": "Property\tValue\r\ns72\tl0\r\nProperty\tProperty\r\n"
                "ProductName\tq0s Sample Product\r\nProductVersion\t1.2.3\r\nManufacturer\tq0s\r\n"
                "ProductCode\t{11111111-2222-3333-4444-555555555555}\r\nUpgradeCode\t{66666666-7777-8888-9999-000000000000}\r\n"
                "ProductLanguage\t1049\r\nGreeting\tHello, world\r\n",  # libmsi's IDT import mangles non-ASCII text
    "Directory": "Directory\tDirectory_Parent\tDefaultDir\r\ns72\tS72\tl255\r\nDirectory\tDirectory\r\n"
                 "TARGETDIR\t\tSourceDir\r\nProgramFilesFolder\tTARGETDIR\t.\r\nINSTALLDIR\tProgramFilesFolder\tQ0SAMP~1|q0s Sample\r\n"
                 "DocDir\tINSTALLDIR\tdocs\r\n",
    "Component": "Component\tComponentId\tDirectory_\tAttributes\tCondition\tKeyPath\r\ns72\tS38\ts72\ti2\tS255\tS72\r\n"
                 "Component\tComponent\r\nMain\t{AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE}\tINSTALLDIR\t0\t\tconfig.ini\r\n"
                 "Docs\t{AAAAAAAA-BBBB-CCCC-DDDD-FFFFFFFFFFFF}\tDocDir\t0\t\treadme.txt\r\n",
    "File": "File\tComponent_\tFileName\tFileSize\tVersion\tLanguage\tAttributes\tSequence\r\n"
            "s72\ts72\tl255\ti4\tS72\tS20\tI2\ti4\r\nFile\tFile\r\n"
            f"config.ini\tMain\tconfig.ini\t{len(CONFIG)}\t\t\t512\t1\r\n"
            f"readme.txt\tDocs\tREADME~1.TXT|readme.txt\t{len(README)}\t\t\t512\t2\r\n",
    "Media": "DiskId\tLastSequence\tDiskPrompt\tCabinet\tVolumeLabel\tSource\r\ni2\ti4\tL64\tS255\tS32\tS72\r\nMedia\tDiskId\r\n"
             "1\t2\t\t#data.cab\t\t\r\n",
    "Feature": "Feature\tFeature_Parent\tTitle\tDescription\tDisplay\tLevel\tDirectory_\tAttributes\r\n"
               "s38\tS38\tL64\tL255\tI2\ti2\tS72\ti2\r\nFeature\tFeature\r\nComplete\t\tq0s Sample\tEverything\t1\t1\tINSTALLDIR\t0\r\n",
    "FeatureComponents": "Feature_\tComponent_\r\ns38\ts72\r\nFeatureComponents\tFeature_\tComponent_\r\nComplete\tMain\r\nComplete\tDocs\r\n",
    "CustomAction": "Action\tType\tSource\tTarget\r\ns72\ti2\tS72\tS255\r\nCustomAction\tAction\r\n"
                    "SetGreeting\t51\tGreeting\t[ProductName] installed\r\nRunHelper\t3074\tconfig.ini\t--install -q\r\n",
    "Registry": "Registry\tRoot\tKey\tName\tValue\tComponent_\r\ns72\ti2\tl255\tL255\tL0\ts72\r\nRegistry\tRegistry\r\n"
                "RegVer\t2\tSoftware\\q0s\\Sample\tVersion\t[ProductVersion]\tMain\r\n",
    "Binary": "Name\tData\r\ns72\tv0\r\nBinary\tName\r\nLogo\tLogo.ibd\r\n",
}


def main():
    os.makedirs(OUT, exist_ok=True)
    out = os.path.join(OUT, "sample.msi")
    if os.path.exists(out):
        os.remove(out)
    with tempfile.TemporaryDirectory() as td:
        os.makedirs(os.path.join(td, "Binary"), exist_ok=True)
        open(os.path.join(td, "Binary", "Logo.ibd"), "wb").write(PNG)
        subprocess.run([TOOL, out, "-s", "q0s Sample Product", "q0s", "Intel;1049",
                        "{11111111-2222-3333-4444-555555555555}"], check=True, cwd=td)
        for name, body in TABLES.items():
            p = os.path.join(td, name + ".idt")
            open(p, "wb").write(body.encode("utf-8"))  # libmsi reads IDT as UTF-8
            subprocess.run([TOOL, out, "-i", p], check=True, cwd=td)
        cab = E.cab([("config.ini", CONFIG), ("readme.txt", README)], window_bits=16, kinds=("verbatim", "aligned"))
        cp = os.path.join(td, "data.cab")
        open(cp, "wb").write(cab)
        subprocess.run([TOOL, out, "-a", "data.cab", cp], check=True, cwd=td)
    print(out, os.path.getsize(out))


if __name__ == "__main__":
    main()
