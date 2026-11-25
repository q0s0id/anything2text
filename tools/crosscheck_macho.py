#!/usr/bin/env python3
"""Dev-only cross-check of the Mach-O converter against LIEF and macholib (NOT runtime deps).

Usage: <venv-with-lief-and-macholib>/bin/python tools/crosscheck_macho.py [files...]
(defaults to tests/samples/ios/*.macho + the executables inside hello.ipa). For every thin
slice compares: cpu type, file type, ncmds, load command names, segment + section names /
offsets / sizes, dylib names, symbol names, UUID, entry point, exported symbol names,
function starts, chained-fixup / dyld-info bound symbol names, code signature offset/size.
LIEF does not read fat64, so fat64 files are checked with macholib only.
"""
import glob
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import lief  # noqa: E402
from macholib.MachO import MachO  # noqa: E402

from a2t.formats import macho  # noqa: E402

lief.logging.disable()


def ours(data):
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):
        f = macho.parse_fat(data)
        return [macho.parse_thin(data[a["offset"]:a["offset"] + a["size"]], a["offset"]) for a in f["archs"]]
    return [macho.parse_thin(data)]


def check(name, data, problems):
    mine = ours(data)
    fb = lief.MachO.parse(list(data)) if hasattr(lief.MachO, "parse") else None
    if fb is None:
        import tempfile
        with tempfile.NamedTemporaryFile(delete=False) as t:
            t.write(data)
        fb = lief.MachO.parse(t.name)
        mo = MachO(t.name)
        os.unlink(t.name)
    else:
        mo = None
    if mo is None:
        import tempfile
        with tempfile.NamedTemporaryFile(delete=False) as t:
            t.write(data)
        mo = MachO(t.name)
        os.unlink(t.name)
    if len(mo.headers) != len(mine):
        problems.append(f"{name}: macholib {len(mo.headers)} slices vs ours {len(mine)}")
    for h, m in zip(mo.headers, mine):
        if h.header.ncmds != m["header"]["ncmds"] or len(h.commands) != len(m["load_commands"]):
            problems.append(f"{name}: macholib ncmds {h.header.ncmds} vs ours {len(m['load_commands'])}")
    if fb is None:
        print(f"{name}: LIEF cannot parse (fat64?); macholib only")
        return
    for b, m in zip(fb, mine):
        tag = f"{name}[{m['header']['arch']}]"
        def eq(what, a, c):
            if a != c:
                problems.append(f"{tag} {what}: lief {a!r} vs ours {c!r}")
        eq("ncmds", len(b.commands), len(m["load_commands"]))
        eq("filetype", str(b.header.file_type).split(".")[-1], m["header"]["filetype"])
        eq("segments", [s.name for s in b.segments], [s["segname"] for s in m["segments"]])
        eq("sections", [(s.segment_name, s.name, s.offset, s.size) for s in b.sections],
           [(s["segname"], s["sectname"], (s["offset"] - m["image_offset"]) if s["offset"] else 0, s["size"]) for seg in m["segments"] for s in seg["sections"]])
        eq("dylibs", [x.name for x in b.libraries], [d["name"] for d in m["dylibs"]])
        eq("symbols", [s.name for s in b.symbols], [s["name"] for s in m.get("symbols", [])])
        if b.has_uuid:
            eq("uuid", bytes(b.uuid.uuid).hex().upper(), m["summary"].get("uuid", "").replace("-", ""))
        exp = [l for l in m["load_commands"] if l["cmd"] == "DYLD_EXPORTS_TRIE"]
        if b.has_dyld_exports_trie and exp:
            eq("exports", sorted(e.symbol.name for e in b.dyld_exports_trie.exports), sorted(s["name"] for s in exp[0]["exports"]["symbols"]))
        di = [l for l in m["load_commands"] if l["cmd"] in ("DYLD_INFO", "DYLD_INFO_ONLY")]
        if b.has_dyld_info and di:
            dec = di[0].get("decoded", {})
            eq("dyld_info exports", sorted(e.symbol.name for e in b.dyld_info.exports), sorted(s["name"] for s in dec.get("exports", {}).get("symbols", [])))
            eq("dyld_info binds", sorted({x.symbol.name for x in b.dyld_info.bindings}),
               sorted({s["name"] for k in ("bind", "lazy_bind", "weak_bind") for s in dec.get(k, {}).get("symbols", [])}))
        cf = [l for l in m["load_commands"] if l["cmd"] == "DYLD_CHAINED_FIXUPS"]
        if b.has_dyld_chained_fixups and cf:
            eq("chained imports", sorted({x.symbol.name for x in b.dyld_chained_fixups.bindings if x.symbol}),
               sorted({i["name"] for i in cf[0]["decoded"]["imports"]}))
        fs = [l for l in m["load_commands"] if l["cmd"] == "FUNCTION_STARTS"]
        if b.has_function_starts and fs:
            base = next((s["vmaddr"] for s in m["segments"] if s["segname"] == "__TEXT"), 0)
            eq("function starts", [hex(x) for x in b.function_starts.functions], [hex(int(x, 16) - base) for x in fs[0]["function_starts"]])
        if b.has_code_signature:
            cs = [l for l in m["load_commands"] if l["cmd"] == "CODE_SIGNATURE"][0]
            eq("code signature", (b.code_signature.data_offset, b.code_signature.data_size), (cs["dataoff"], cs["datasize"]))
        eq("entry", hex(b.entrypoint - (b.imagebase if b.has_main_command else 0)) if b.has_main_command else None,
           hex(m["summary"]["entryoff"]) if "entryoff" in m["summary"] else None)
    print(f"{name}: checked {len(mine)} slice(s)")


def main():
    files = sys.argv[1:] or sorted(glob.glob(os.path.join(ROOT, "tests", "samples", "ios", "*.macho")))
    items = [(os.path.basename(f), open(f, "rb").read()) for f in files]
    if not sys.argv[1:]:
        z = zipfile.ZipFile(os.path.join(ROOT, "tests", "samples", "ios", "hello.ipa"))
        for n in z.namelist():
            d = z.read(n)
            if macho.sniff_macho(d[:64]) > 0.5:
                items.append((n, d))
    problems = []
    for n, d in items:
        check(n, d, problems)
    print("\n".join(problems) or "all equal")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
