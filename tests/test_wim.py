"""WIM converter (a2t.formats.wim) + clean-room XPRESS Huffman decoder (a2t.xpress) + the WIM variant of a2t.lzx.
Samples from tools/gen_wim_samples.py (wimlib-imagex 1.14; NTFS sample via mkntfs + ntfscp); reference cross-check:
tools/crosscheck_wim.py (wimlib-imagex info / dir --detailed, random WIMs)."""
import hashlib
import json
import os
import random
import shutil
import struct
import sys

import pytest

from conftest import SAMPLES
from a2t import xpress
from a2t.core import Options, jsonable
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

D = os.path.join(SAMPLES, "wim")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
README = b"q0s WIM sample: anything2text lossless conversion test.\n" * 20
DECODABLE = ["sample_none.wim", "sample_xpress.wim", "sample_lzx.wim", "lzx_chunk64k.wim", "solid_lzx.wim",
             "solid_xpress.wim", "solid_append_lzx.wim", "two_images_check.wim", "ntfs_ads_xpress.wim"]
PATHS = {"/", "/code.bin", "/docs", "/docs/big.dat", "/docs/deep", "/docs/deep/copy_of_readme.txt", "/docs/notes.md",
         "/docs/Привет мир.txt", "/empty.bin", "/link_to_readme", "/readme.txt"}


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def files(r, img=0):
    return {f["path"]: f for f in r.data["images"][img]["files"]}


def child_bytes(r, f, stream=""):
    st = next(s for s in f["streams"] if s["name"] == stream)
    raw = r.children[st["child"]].data["raw"]
    return raw.data if hasattr(raw, "data") else None


@pytest.mark.parametrize("name", DECODABLE)
def test_decodable_samples(name):
    r = conv(name)
    assert r.format_id == "wim"
    assert not r.errors and not r.warnings, (r.errors, r.warnings)
    s = r.summary
    assert s["blobs_sha1_mismatched"] == 0 and s["blobs_not_decoded"] == 0
    assert s["blobs_sha1_verified"] == s["blobs"] - len(r.data["solid_resources"])
    assert set(files(r)) == PATHS
    f = files(r)
    assert f["/docs/big.dat"]["size"] == 70000 and f["/empty.bin"]["size"] == 0
    assert f["/link_to_readme"]["reparse"]["tag"] == "SYMLINK"
    assert f["/link_to_readme"]["reparse"]["print_name"] == "readme.txt"
    assert f["/link_to_readme"]["reparse"]["relative"] is True
    assert "DIRECTORY" in f["/docs/deep"]["attribute_names"]
    # one child per unique blob; the duplicate points at the same child
    a = next(x for x in f["/readme.txt"]["streams"] if x["name"] == "")
    b = next(x for x in f["/docs/deep/copy_of_readme.txt"]["streams"] if x["name"] == "")
    assert a["child"] == b["child"] and a["sha1"] == b["sha1"] == hashlib.sha1(README).hexdigest()
    paths = [c.source.get("path", "") for c in r.children]
    assert len(paths) == len(set(paths))
    md = render(r, Options())
    assert "## Files" in md and "Привет мир.txt" in md
    json.dumps(jsonable(r.to_json(Options()), Options()), default=str)


def test_children_carry_file_bytes():
    r = conv("sample_xpress.wim")
    big = next(c for c in r.children if c.source["path"].endswith("!/docs/big.dat"))
    assert big.source["size"] == 70000
    txt = next(c for c in r.children if c.source["path"].endswith("Привет мир.txt"))
    assert txt.source["size"] == len("Unicode file name (UTF-16 in the WIM dentry).\n".encode())
    blob = {e["sha1"]: e for e in r.data["blob_table"]}
    code = files(r)["/code.bin"]["streams"][0]
    assert blob[code["sha1"]]["flag_names"] == ["COMPRESSED"] and blob[code["sha1"]]["sha1_ok"]


def test_header_and_xml():
    r = conv("two_images_check.wim")
    h = r.data["header"]
    assert h["version"] == "0x10d00" and h["compression"] == "LZX" and h["chunk_size"] == 32768
    assert {"COMPRESSION", "COMPRESS_LZX", "RP_FIX"} <= set(h["flag_names"])
    assert len(h["guid"]) == 32 and h["image_count"] == 2
    assert r.summary["image_names"] == ["First", "Second"]
    assert r.summary["integrity_ok"] is True and r.data["integrity"]["entries"] == 1
    x = r.data["images"][0]["xml"]
    assert x["@INDEX"] == "1" and x["DIRCOUNT"] == "3" and x["CREATIONTIME"].startswith("20")
    assert "<WIM>" in r.data["xml"]
    f2 = files(r, 1)
    assert set(f2) == {"/", "/readme.txt", "/second.txt"}
    assert any(c.source["path"].endswith("!/2/second.txt") for c in r.children)


def test_solid():
    r = conv("solid_lzx.wim")
    assert r.data["header"]["solid_capable"]
    (sr,) = r.data["solid_resources"]
    assert sr["compression"] == "LZX" and sr["chunk_size"] == 65536 and sr["chunks"] == 2
    r = conv("solid_append_lzx.wim")
    assert len(r.data["solid_resources"]) == 2
    assert r.summary["image_names"] == ["solid first", "solid second"]
    assert any(c.source["path"].endswith("!/2/second.txt") for c in r.children)


def test_ntfs_security_and_named_stream():
    r = conv("ntfs_ads_xpress.wim")
    img = r.data["images"][0]
    sds = img["security_descriptors"]
    assert len(sds) == 2
    # root: SYSTEM-owned, 8 ACEs (mkntfs default); files: BUILTIN\Administrators, 1 ACE (libntfs-3g default)
    assert [(sd["owner"], sd["group"], sd["dacl_aces"]) for sd in sds] == [("S-1-5-18", "S-1-5-18", 8),
                                                                          ("S-1-5-32-544", "S-1-5-32-544", 1)]
    assert sds[0]["control"] == ["DACL_PRESENT", "SELF_RELATIVE"] and sds[0]["size"] == len(sds[0]["hex"]) // 2
    f = files(r)
    assert all(0 <= x["security_id"] < 2 for x in f.values())
    zone = next(s for s in f["/readme.txt"]["streams"] if s["name"] == "Zone.Identifier")
    assert zone["size"] == 24
    ch = r.children[zone["child"]]
    assert ch.source["path"].endswith("!/readme.txt:Zone.Identifier")
    assert img["counts"]["named_streams"] == 1


def test_lzms_listed_not_decoded():
    r = conv("sample_lzms.wim")
    assert r.format_id == "wim" and r.data["header"]["compression"] == "LZMS"
    assert r.summary["blobs_not_decoded"] >= 1
    assert any("LZMS" in w for w in r.warnings)
    assert "problem" in r.data["images"][0]
    assert r.unparsed


def test_corruption_detected():
    d = bytearray(open(os.path.join(D, "two_images_check.wim"), "rb").read())
    r0 = conv("two_images_check.wim")
    e = next(b for b in r0.data["blob_table"] if b["original_size"] == 57)  # notes.md, stored
    d[e["offset"] + 3] ^= 0x20
    r = convert_bytes(bytes(d), "x.wim", Options())
    assert r.summary["blobs_sha1_mismatched"] == 1
    assert r.summary["integrity_ok"] is False
    assert any("SHA-1 mismatch" in w for w in r.warnings)


def test_not_wim_and_bad_header():
    r = convert_bytes(b"MSWIM\0\0\0" + bytes(50), "x.wim", Options())
    assert r.format_id == "wim" and r.errors
    r = convert_bytes(b"MSWIM\0\0\0" + struct.pack("<I", 7) + bytes(300), "x.wim", Options())
    assert r.errors


def test_fuzz_no_crash():
    rnd = random.Random(5)
    for name in ("sample_lzx.wim", "sample_xpress.wim", "solid_lzx.wim"):
        base = open(os.path.join(D, name), "rb").read()
        for _ in range(25):
            d = bytearray(base)
            for _ in range(rnd.randint(1, 8)):
                d[rnd.randrange(len(d))] = rnd.randrange(256)
            if rnd.random() < 0.3:
                d = d[:rnd.randrange(208, len(d))]
            r = convert_bytes(bytes(d), "f.wim", Options())
            json.dumps(jsonable(r.to_json(Options()), Options()), default=str)


# ------------------------------------------------------------------ XPRESS Huffman decoder
def _xp_literals(text: bytes) -> bytes:
    """Encode bytes as literals only: 256 literal symbols with 8-bit codes (symbol == code)."""
    table = bytes([0x88] * 128) + bytes(128)
    bits = "".join(f"{b:08b}" for b in text)
    bits += "0" * (-len(bits) % 16) + "0" * 32
    words = b"".join(struct.pack("<H", int(bits[i:i + 16], 2)) for i in range(0, len(bits), 16))
    return table + words


def test_xpress_literals():
    t = b"hello XPRESS"
    assert xpress.decompress(_xp_literals(t), len(t)) == t


def test_xpress_match_and_errors():
    # literals 0..255 with 9-bit codes, match symbols 256..511 with 9-bit codes; 'ab' then sym 256+(1<<4|1):
    # offset bits 1 -> offset 2 + bit, length 1+3 = 4 -> 'abab' + 'ab'
    table = bytes([0x99] * 256)
    def code(sym):
        return f"{sym:09b}"
    bits = code(ord("a")) + code(ord("b")) + code(256 + (1 << 4 | 1)) + "0"
    bits += "0" * (-len(bits) % 16) + "0" * 32
    src = table + b"".join(struct.pack("<H", int(bits[i:i + 16], 2)) for i in range(0, len(bits), 16))
    assert xpress.decompress(src, 6) == b"ababab"
    with pytest.raises(xpress.XpressError):
        xpress.decompress(src[:100], 6)
    with pytest.raises(xpress.XpressError):
        xpress.decompress(bytes([0x11] * 256) + bytes(8), 4)  # 512 one-bit codes: over-subscribed
    bad = table + struct.pack("<H", int(code(256 + (5 << 4)) + "0" * 7, 2)) + bytes(6)
    with pytest.raises(xpress.XpressError):
        xpress.decompress(bad, 10)  # match before any output


@pytest.mark.skipif(not shutil.which("wimlib-imagex"), reason="wimlib-imagex (wimtools) not installed")
def test_crosscheck_wimlib():
    import crosscheck_wim
    for name in sorted(os.listdir(D)):
        assert crosscheck_wim.compare(os.path.join(D, name)) == [], name
    assert crosscheck_wim.random_wims(6, 11, False) == 0
