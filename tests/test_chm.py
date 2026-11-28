"""Microsoft Compiled HTML Help (a2t.formats.chm). Samples from tools/gen_chm_samples.py (in-repo LZX test encoder);
reference cross-check: tools/crosscheck_chm.py (chmlib extract_chmLib; also run on real CHMs — Python 3.10 docs
(HHA 4.74), PuTTY (halibut), 7-Zip — all files byte-identical)."""
import os
import random
import shutil
import struct
import subprocess
import sys

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import chm as C
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(SAMPLES, "chm")
sys.path.insert(0, os.path.join(ROOT, "tools"))


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_sample_chm():
    r = conv("sample.chm")
    assert r.format_id == "chm" and not r.warnings and not r.errors
    s = r.summary
    assert s["title"] == "q0s Sample Help" and s["default_topic"] == "index.html"
    assert s["pages"] == 3 and s["toc_entries"] == 3 and s["index_entries"] == 2 and s["compressed_section_ok"]
    d = r.data
    assert d["header"]["version"] == 3 and d["header"]["language_id"] == "0x0409"
    assert d["directory"]["listing_chunks_read"] == 2 and d["directory"]["index_chunks"] == 1
    cs = d["compressed_section"]
    assert cs["window_size"] == 65536 and cs["frames_per_reset"] == 2 and cs["damaged_spans"] == 0
    assert cs["decoded_bytes"] == cs["uncompressed_length"]
    assert d["system"]["compiler"] == "a2t gen_chm_samples 1.0" and d["system"]["contents_file"] == "toc.hhc"
    assert d["dataspace"]["sections"] == ["Uncompressed", "MSCompressed"]
    toc = d["toc"]
    assert toc[0]["name"] == "Welcome" and toc[0]["children"][0]["local"] == "sub/page3.htm"
    assert toc[1]["local"] == "page2.html#top"
    assert d["contents_properties"] == {"window styles": "0x800025"}
    assert d["index"][1]["name"] == "welcome" and d["index"][1]["name_2"] == "Welcome"
    assert [t["title"] for t in d["topics"]] == ["Welcome to q0s Help", "Long Page", "Unicode \u00e9t\u00e9"]
    assert d["topics"][2]["local"] == "sub/page3.htm"
    assert d["strings"] == ["Welcome to q0s Help", "Long Page", "Unicode \u00e9t\u00e9"]


def test_children_in_toc_order_with_text():
    r = conv("sample.chm")
    paths = [c.source.get("path", "") for c in r.children]
    order = [p.split("!")[-1] for p in paths]
    assert order[:3] == ["/index.html", "/sub/page3.htm", "/page2.html"]
    assert set(order[3:]) == {"/index.hhk", "/style.css", "/toc.hhc"}
    md = render(r, Options())
    assert "Caf\u00e9 \u2014 \u043f\u0440\u0438\u0432\u0435\u0442" in md
    assert "page 2, line 899" in md
    assert "- Welcome (`index.html`)\n  - Third page (`sub/page3.htm`)" in md
    # decoded internal tables are not repeated as raw blobs
    labels = [b.label for b in r.unparsed]
    assert not any("#SYSTEM" in x or "ResetTable" in x or "ControlData" in x for x in labels)


def test_v2_header_and_reset_interval_fallback():
    r = conv("sample_v2.chm")
    assert r.format_id == "chm" and not r.warnings and not r.errors
    assert r.data["header"]["version"] == 2
    cs = r.data["compressed_section"]
    # interval 128 KiB with a 128 KiB window: the stream resets every 2 frames (chmlib's reading)
    assert cs["reset_interval"] == 131072 and cs["window_size"] == 131072 and cs["frames_per_reset"] == 2
    assert r.summary["pages"] == 3


def _content_span(d):
    h = C.itsf_header(d)
    _, ents = C.directory(d, h, lambda m: None)
    e = next(x for x in ents if x["name"].endswith("MSCompressed/Content"))
    return h["content_offset"] + e["offset"], e["length"]


def test_damaged_span_is_isolated():
    d = bytearray(open(os.path.join(D, "sample.chm"), "rb").read())
    a, n = _content_span(bytes(d))
    # reset table of sample.chm: spans start at frames 0, 2, 4; damage the start of the second span
    h = C.itsf_header(bytes(d))
    _, ents = C.directory(bytes(d), h, lambda m: None)
    rt = next(x for x in ents if x["name"].endswith("ResetTable"))
    rto = h["content_offset"] + rt["offset"]
    off2 = struct.unpack_from("<Q", d, rto + 0x28 + 16)[0]
    for i in range(8):
        d[a + off2 + 4 + i] ^= 0xA5
    r = convert_bytes(bytes(d), "x.chm")
    assert r.format_id == "chm" and r.data["compressed_section"]["damaged_spans"] == 1
    assert any("LZX span at uncompressed 65536" in w for w in r.warnings)
    files = {f["name"]: f for f in r.data["files"]}
    assert files["/page2.html"].get("problem") == "inside a damaged LZX span (zero-filled)"
    assert "problem" not in files["/index.html"] and "problem" not in files["/toc.hhc"]
    assert r.summary["compressed_section_ok"] is False
    assert r.data["toc"][0]["name"] == "Welcome"  # toc.hhc sits in the intact last span


def test_truncated_and_garbage():
    d = open(os.path.join(D, "sample.chm"), "rb").read()
    for cut in (8, 0x40, 0x70, 300, 1000, 1800, len(d) - 500, len(d) - 3):
        r = convert_bytes(d[:cut], "t.chm")
        assert r.format_id in ("chm", "generic", "binary", "text")
    r = convert_bytes(b"ITSF\x03\0\0\0" + bytes(200), "z.chm")
    assert r.errors or r.warnings


def test_fuzz_no_crash():
    d = open(os.path.join(D, "sample.chm"), "rb").read()
    rnd = random.Random(21)
    for _ in range(120):
        b = bytearray(d)
        for _ in range(rnd.randrange(1, 8)):
            b[rnd.randrange(len(b))] = rnd.getrandbits(8)
        r = convert_bytes(bytes(b), "f.chm")
        assert r is not None


def test_sniff_without_extension():
    d = open(os.path.join(D, "sample.chm"), "rb").read()
    assert convert_bytes(d, "noext").format_id == "chm"


def test_encint():
    assert C._encint(b"\x81\x00", 0, 2) == (128, 2)
    assert C._encint(b"\x7f", 0, 1) == (127, 1)
    with pytest.raises(C.ChmError):
        C._encint(b"\x81", 0, 1)


def test_sitemap_parser():
    toc, props = C.parse_sitemap(b'<OBJECT type="text/site properties"><param name="ImageType" value="Folder"></OBJECT>'
                                 b'<UL><LI><OBJECT type="text/sitemap"><param name="Name" value="A &amp; B">'
                                 b'<param name="Local" value="a.htm"></OBJECT><UL><LI><OBJECT type="text/sitemap">'
                                 b'<param name="Name" value="A1"></OBJECT></UL></UL>')
    assert props == {"imagetype": "Folder"}
    assert toc == [{"name": "A & B", "local": "a.htm", "children": [{"name": "A1"}]}]
    assert C._norm("ms-its:other.chm::/Dir\\Page.HTM#x") == "/dir/page.htm"


@pytest.mark.skipif(not shutil.which(os.environ.get("EXTRACT_CHMLIB", "extract_chmLib")), reason="chmlib not installed")
def test_crosscheck_chmlib():
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "crosscheck_chm.py"),
                        os.path.join(D, "sample.chm"), os.path.join(D, "sample_v2.chm")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-2000:]


def test_carving_finds_chm():
    d = open(os.path.join(D, "sample.chm"), "rb").read()
    rnd = random.Random(9)
    blob = rnd.randbytes(333) + d + rnd.randbytes(211)
    r = convert_bytes(blob, "dump.bin")
    c = [e for e in r.data["carved"] if e["kind"] == "Compiled HTML Help (CHM)"]
    assert [(e["offset"], e["length"], e["detected"]) for e in c] == [(333, len(d), "chm")]
    assert r.children[c[0]["child"]].summary["title"] == "q0s Sample Help"
