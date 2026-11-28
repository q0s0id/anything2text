"""Transform samples (tests/samples/msi/): written with tools/msi_transform_encode.py against sample.msi and verified
by applying them with Wine's msi.dll (tools/crosscheck_msi_transform.py does the same for random transforms).

* sample.mst       — standalone transform: Property update / insert / delete, Registry + Feature updates, a
                     CustomAction row replaced, a Binary row added with its stream data (PNG), a new table Q0Notes
                     (_Tables + _Columns records) with two rows, summary information (product codes / versions,
                     languages, validation + error flags).
* sample_lang.msi  — sample.msi rebuilt with an embedded language transform as sub-storage "1031"."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "src"))
from cfbwrite import build_cfb  # noqa: E402
from msi_transform_encode import _clsid, build_transform  # noqa: E402
from a2t.cfb import open_cfb  # noqa: E402
from a2t.formats import msi as M  # noqa: E402

OUT = os.path.join(HERE, "..", "tests", "samples", "msi")


def _png_1x1():
    import struct
    import zlib

    def chunk(t, b):
        return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\x10\x20\x30\xff")) + chunk(b"IEND", b""))


PNG = _png_1x1()
PC = "{11111111-2222-3333-4444-555555555555}"
base = open(os.path.join(OUT, "sample.msi"), "rb").read()
cf = open_cfb(base)
schema = M.parse_database(cf)["schema"]
S, K, N, L = M.T_VALID | M.T_STRING, M.T_KEY, M.T_NULLABLE, M.T_LOCALIZABLE
records = [
    ("Property", "update", {"Property": "ProductVersion", "Value": "2.0.0"}),
    ("Property", "insert", {"Property": "Q0Channel", "Value": "beta"}),
    ("Property", "delete", {"Property": "Greeting"}),
    ("Registry", "update", {"Registry": "RegVer", "Value": "[ProductVersion]-beta"}),
    ("Feature", "update", {"Feature": "Complete", "Level": 3, "Title": "q0s Sample (beta)"}),
    ("CustomAction", "insert", {"Action": "RunHelper", "Type": 3074, "Source": "config.ini", "Target": "--install -q --beta"}),
    ("Binary", "insert", {"Name": "Splash", "Data": 1}),
    ("Q0Notes", "insert", {"Note": "n1", "Priority": 1, "Text": "first transform note"}),
    ("Q0Notes", "insert", {"Note": "n2", "Priority": None, "Text": "applies to 1.2.3 only"}),
]
cols = [("Q0Notes", 1, "Note", S | K | 72), ("Q0Notes", 2, "Priority", M.T_VALID | N | 2), ("Q0Notes", 3, "Text", S | N | L | 255)]
summary = {1: 1252, 2: "Transform", 4: "q0s", 7: "Intel;1049", 8: "Intel;1049",
           9: f"{PC}1.2.3;{PC}2.0.0;{{66666666-7777-8888-9999-000000000000}}", 16: (0x0922 << 16) | 0x0013}
mst = build_transform(schema, records, tables_added=["Q0Notes"], columns_added=cols, streams={"Binary.Splash": PNG},
                      summary=summary)
open(os.path.join(OUT, "sample.mst"), "wb").write(mst)

lang = build_transform(schema, [("Property", "update", {"Property": "ProductLanguage", "Value": "1031"}),
                                ("Property", "update", {"Property": "ProductName", "Value": "q0s Beispielprodukt"})],
                       summary={7: "Intel;1049", 8: "Intel;1031", 16: 0x00010001 << 0}, as_tree=True)
tree = {}
for e in cf.walk():
    if e.type == 2:
        tree[e.path[-1]] = cf.read(e)
tree["1031"] = lang
open(os.path.join(OUT, "sample_lang.msi"), "wb").write(build_cfb(tree, root_clsid=_clsid(cf.entries[0].clsid.strip("{}"))))
print(len(mst), os.path.getsize(os.path.join(OUT, "sample_lang.msi")))
