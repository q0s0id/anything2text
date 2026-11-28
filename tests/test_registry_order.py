"""Converter order (sniff tie-breaks) must not depend on import order."""
import subprocess
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CODE = r"""
import sys, io, zipfile
sys.path.insert(0, %r)
import a2t.formats.firmware, a2t.formats.containers  # registers zip before office
from a2t.registry import all_converters, convert_bytes, FORMAT_MODULES
ids = [c.id for c in all_converters()]
assert ids.index("docx") < ids.index("zip") if "docx" in ids else True
mods = [type(c).__module__ for c in all_converters()]
rank = {m: i for i, m in enumerate(FORMAT_MODULES)}
assert [rank[m] for m in mods] == sorted(rank[m] for m in mods), mods
b = io.BytesIO(); z = zipfile.ZipFile(b, "w"); z.writestr("a.txt", "hi"); z.close()
r = convert_bytes(b.getvalue(), "fake.docx")
assert any("no Word" in w for w in r.warnings), (r.format_id, r.warnings)
print("ok")
"""


def test_order_independent_of_import_order():
    p = subprocess.run([sys.executable, "-c", CODE % os.path.join(ROOT, "src")], capture_output=True, text=True)
    assert p.returncode == 0 and "ok" in p.stdout, p.stderr[-2000:]
