"""Hostile inputs (TODO #8): budgets, recursion limits and structure-aware fuzz findings.

Everything is generated in-test (tools/gen_hostile.py generators or small builders here); the big
bombs run with budgets shrunk by monkeypatch so the suite stays fast. Each test checks that the
conversion finishes, renders, keeps no traceback, and says what was cut (budget note / warning)."""
import bz2
import io
import json
import lzma
import os
import struct
import sys
import zipfile
import zlib

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "src"), os.path.join(ROOT, "tools")]

from a2t import budget, markdown, registry  # noqa: E402
import gen_hostile as G  # noqa: E402
import structfuzz as SF  # noqa: E402


def walk(rep):
    yield rep
    for c in rep.children:
        yield from walk(c)


def convert(data, name):
    rep = registry.convert_bytes(data, name)
    markdown.render(rep)
    json.dumps(rep.to_json(), default=str)
    tbs = [e for r in walk(rep) for e in r.errors if "traceback" in e]
    assert not tbs, tbs[0]
    return rep


def budget_notes(rep):
    return [b for r in walk(rep) for b in r.stats.get("budget_exceeded", [])]


def all_text(rep):
    return " ".join(str(w) for r in walk(rep) for w in list(r.warnings) + [e.get("error", "") for e in r.errors])


# ------------------------------------------------------------------ generated hostile files (cheap ones)
# case -> expected budget note "what" substring (None: a warning/error is enough)
CHEAP = {
    "asn1_deep_nesting": None, "avi_deep_lists": "RIFF", "bplist_cycle": None, "bplist_huge_count": None,
    "bplist_deep": None, "cso_huge_header": None, "fla_cfb_dir_loop": None, "fla_cfb_fat_loop": None,
    "flp_huge_lengths": None, "flv_amf_deep": "AMF0", "iso_directory_loop": None, "json_deep_nesting": "nesting",
    "midi_huge_lengths": None, "mkv_deep_nesting": "EBML", "mkv_unknown_size_nesting": "EBML", "mp4_deep_nesting": "MP4",
    "mp4_huge_table_counts": None, "pe_resource_loop": None, "png_huge_dims_tiny_idat": "pixels", "q0v_huge_index": None,
    "sqlite_btree_cycle": None, "sqlite_overflow_cycle": None, "swf_avm1_huge_counts": None, "swf_nested_sprites": None,
    "toml_deep_arrays": "nesting", "wav_huge_data_chunk": None, "xml_plist_deep": None, "xml_deep_nesting": "nesting",
    "xml_billion_laughs": None, "q0v_frame_bigger_than_budget": "pixels", "q0v_audio_block_bomb": None, "iso_deep_chain": None,
}


@pytest.mark.parametrize("case", sorted(CHEAP))
def test_generated_hostile_case(case):
    name, data = G.CASES[case]()
    rep = convert(data, name)
    assert rep.format_id != "generic", "hostile file fell back to the generic converter"
    assert all_text(rep).strip(), "hostile file converted without any warning or error"
    want = CHEAP[case]
    if want:
        notes = budget_notes(rep)
        assert any(want.lower() in n["what"].lower() for n in notes), notes
        assert "budget exceeded" in all_text(rep)


def test_hostile_cases_registered():
    assert set(CHEAP) <= set(G.CASES)
    assert len(G.CASES) >= 60


# ------------------------------------------------------------------ budget helpers

def test_inflate_matches_zlib_and_flags_truncation():
    raw = os.urandom(1000) + bytes(50000)
    z = zlib.compress(raw)
    out = budget.inflate(z)
    assert out == raw and out.eof and not out.truncated
    cut = budget.inflate(z, max_out=100)
    assert len(cut) == 100 and cut.truncated and not cut.budget_hit  # caller's cap, not the budget
    with pytest.raises(zlib.error):
        budget.inflate(z[:-10], strict=True)
    assert budget.inflate(z[:-10]) == zlib.decompressobj().decompress(z[:-10])
    with pytest.raises(zlib.error):
        budget.inflate(b"not zlib at all")


def test_inflate_stream_cap_is_budget_hit(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 4096)
    out = budget.inflate(zlib.compress(bytes(100000)))
    assert len(out) == 4096 and out.truncated and out.budget_hit
    # floor lifts the stream cap up to MAX_INFLATE_EXPECTED only
    monkeypatch.setattr(budget, "MAX_INFLATE_EXPECTED", 8192)
    assert len(budget.inflate(zlib.compress(bytes(100000)), floor=50000)) == 8192


def test_total_budget_shared_by_scope(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_TOTAL", 10000)
    z = zlib.compress(bytes(6000))
    with budget.scope():
        assert len(budget.inflate(z)) == 6000
        second = budget.inflate(z)
        assert len(second) == 4000 and second.budget_hit
        assert budget.inflate_cap() == 0
    with budget.scope():  # a new top-level conversion starts fresh
        assert len(budget.inflate(z)) == 6000


def test_inflate_at_concatenated_members():
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    one = c.compress(b"hello") + c.flush()
    buf = b"XX" + one * 3 + b"tail"
    pos, outs = 2, []
    for _ in range(3):
        r, pos = budget.inflate_at(buf, pos)
        outs.append(bytes(r))
        assert r.eof
    assert outs == [b"hello"] * 3 and buf[pos:] == b"tail"


def test_bz2_lzma_multistream_and_cap():
    one = bz2.compress(b"a" * 1000)
    assert budget.decompress_bz2(one * 3) == bz2.decompress(one * 3)
    r = budget.decompress_bz2(one * 3, max_out=1500)
    assert len(r) == 1500 and r.truncated
    x = lzma.compress(b"b" * 1000)
    assert budget.decompress_lzma(x * 2) == lzma.decompress(x * 2)
    r = budget.decompress_lzma(x * 2, max_out=10)
    assert len(r) == 10 and r.truncated


def test_note_is_capped():
    from a2t.core import Report
    rep = Report("x", "x")
    for i in range(budget.MAX_NOTES + 7):
        budget.note(rep, f"thing {i}", 1)
    assert len(rep.stats["budget_exceeded"]) == budget.MAX_NOTES
    assert rep.stats["budget_exceeded_more"] == 7
    budget.note(Report("y", "y"), "same", 1)


# ------------------------------------------------------------------ bombs with shrunken budgets

def test_gzip_bomb_partial_with_note(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    rep = convert(G.deflate_zeros(8 << 20, "gzip"), "bomb.gz")
    notes = budget_notes(rep)
    assert notes and "budget exceeded" in all_text(rep)


def test_gzip_many_members_is_linear():
    import time
    m = G.deflate_zeros(0, "gzip")
    t = time.time()
    rep = convert(m * 20000, "members.gz")
    assert time.time() - t < 20
    assert rep.format_id == "compressed"
    assert "20000" in json.dumps(rep.summary) or "20000" in json.dumps(rep.to_json(), default=str)


def test_bz2_and_xz_bombs(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    for name, data in (("b.bz2", bz2.compress(bytes(4 << 20))), ("b.xz", lzma.compress(bytes(4 << 20)))):
        rep = convert(data, name)
        assert budget_notes(rep), name


def test_zip_member_bomb_kept_raw(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    body = G.deflate_zeros(4 << 20)
    data = G.zip_store([("zeros.bin", 8, 0, len(body), 4 << 20, body), ("ok.txt", 0, zlib.crc32(b"hi"), 2, 2, b"hi")])
    rep = convert(data, "bomb.zip")
    assert budget_notes(rep)
    assert "hi" in json.dumps(rep.to_json(), default=str)  # the valid member is still converted


def test_zip_overlapping_entries_read_once():
    body = G.deflate_zeros(1 << 20)
    nb = b"a.bin"
    local = struct.pack("<4sHHHHHIIIHH", b"PK\x03\x04", 20, 0, 8, 0, 0x21, 0, len(body), 1 << 20, len(nb), 0) + nb + body
    cd = bytearray()
    n = 300
    for i in range(n):
        name = f"f{i}.bin".encode()
        cd += struct.pack("<4sHHHHHHIIIHHHHHII", b"PK\x01\x02", 20, 20, 0, 8, 0, 0x21, 0, len(body), 1 << 20, len(name), 0, 0, 0, 0, 0, 0) + name
    data = local + bytes(cd) + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, n, n, len(cd), len(local), 0)
    rep = convert(data, "overlap.zip")
    js = json.dumps(rep.to_json(), default=str)
    assert len(js) < 2_000_000
    assert "same_data_as_entry" in js and "overlap" in all_text(rep)


def test_zip_nested_total_budget(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_TOTAL", 3 << 20)
    leaf = G.deflate_zeros(1 << 20)
    level = G.zip_store([(f"leaf{i}.bin", 8, 0, len(leaf), 1 << 20, leaf) for i in range(4)])
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    z = c.compress(level) + c.flush()
    top = G.zip_store([(f"l{i}.zip", 8, zlib.crc32(level), len(z), len(level), z) for i in range(4)])
    rep = convert(top, "nested.zip")
    assert budget_notes(rep)


def test_child_report_budget(monkeypatch):
    monkeypatch.setattr(budget, "MAX_CHILD_REPORTS", 5)
    data = G.zip_store([(f"f{i}.txt", 0, zlib.crc32(b"x"), 1, 1, b"x") for i in range(20)])
    rep = convert(data, "many.zip")
    assert any("child" in n["what"].lower() or "report" in n["what"].lower() for n in budget_notes(rep)), budget_notes(rep)


@pytest.mark.parametrize("ext,ver", [("q1s", 900), ("q0s", 42)])
def test_q0_packed_bomb(monkeypatch, ext, ver):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    data = b"Q1S\0" if ext == "q1s" else b"Q0S\0"
    data += struct.pack("<HHI", ver, 42 if ext == "q0s" else 7, 0xFFFFFFFF) + G.deflate_zeros(8 << 20)
    rep = convert(data, "bomb." + ext)
    assert rep.format_id == ext
    assert budget_notes(rep) or "too large" in all_text(rep)


def test_png_idat_and_text_bombs(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    rep = convert(G.png(64, 64, G.deflate_zeros(4 << 20, "zlib")), "idat.png")
    assert budget_notes(rep)
    ztxt = G.png_chunk(b"zTXt", b"k\0\0" + G.deflate_zeros(2 << 20, "zlib"))
    rep = convert(G.png(1, 1, zlib.compress(b"\0\0\0\0\0"), extra=ztxt), "ztxt.png")
    assert budget_notes(rep)


def test_swf_zlib_bomb(monkeypatch):
    monkeypatch.setattr(budget, "MAX_INFLATE_STREAM", 1 << 20)
    body = G.deflate_zeros(4 << 20, "zlib")
    data = b"CWS\x0a" + struct.pack("<I", 0xFFFFFFF0) + body
    rep = convert(data, "bomb.swf")
    assert rep.format_id == "swf" and budget_notes(rep)


def test_midi_event_budget_keeps_raw_tail(monkeypatch):
    monkeypatch.setattr(budget, "MAX_EVENTS", 1000)
    ev = b"\x00\x90\x3c\x40" + b"\x00\x3c\x00" * 5000 + b"\x00\xff\x2f\x00"
    data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(ev)) + ev
    rep = convert(data, "flood.mid")
    assert any("event" in n["what"].lower() for n in budget_notes(rep))
    assert "budget_exceeded" in json.dumps(rep.data, default=str)


def test_midi_under_budget_is_complete():
    ev = b"\x00\x90\x3c\x40" + b"\x00\x3c\x00" * 3000 + b"\x00\xff\x2f\x00"
    data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(ev)) + ev
    rep = convert(data, "ok.mid")
    assert not budget_notes(rep)
    assert "3002" in json.dumps(rep.to_json(), default=str) or "3001" in json.dumps(rep.to_json(), default=str)


def test_flp_event_budget_keeps_raw_tail(monkeypatch):
    monkeypatch.setattr(budget, "MAX_EVENTS", 1000)
    hdr = b"FLhd" + struct.pack("<IhHH", 6, 0, 1, 96)
    ev = bytes([199]) + G.leb(7) + b"20.8.4\0" + (bytes([64]) + b"\x00\x00") * 5000
    rep = convert(hdr + b"FLdt" + struct.pack("<I", len(ev)) + ev, "flood.flp")
    assert any("event" in n["what"].lower() for n in budget_notes(rep))
    assert "UndecodedTail" in json.dumps(rep.to_json(), default=str)


def test_q0v_frame_pixel_precheck(monkeypatch):
    monkeypatch.setattr(budget, "MAX_DECODE_PIXELS", 100)
    png = G.png(20, 20, zlib.compress(bytes((20 * 4 + 1) * 20)))
    rep = convert(G._q0v(20, 20, [png]), "big.q0v")
    assert any("pixel" in n["what"].lower() for n in budget_notes(rep))


def test_plist_dag_and_deep():
    rep = convert(*reversed(G.bplist_dag_bomb()))
    assert any("plist" in n["what"].lower() for n in budget_notes(rep))
    rep = convert(*reversed(G.bplist_deep()))
    assert "nesting deeper" in all_text(rep)


def test_json_deep_but_valid_nesting_still_parsed():
    rep = convert(b"[" * 150 + b"1" + b"]" * 150, "ok.json")
    assert not budget_notes(rep)
    rep = convert(b"[" * 250 + b"1" + b"]" * 250, "deep.json")
    assert budget_notes(rep)


def test_mp4_huge_tables_bounded():
    rep = convert(*reversed(G.mp4_huge_table_counts()))
    assert "2147483647" in all_text(rep)


# ------------------------------------------------------------------ structure-aware fuzz regressions

def _xfl(files: dict) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items():
            z.writestr(n, d)
    return out.getvalue()


DOC = (b'<DOMDocument xmlns="http://ns.adobe.com/xfl/2008/" width="550" height="400"><timelines><DOMTimeline name="Scene 1">'
       b'<layers><DOMLayer name="L"><frames>%s</frames></DOMLayer></layers></DOMTimeline></timelines></DOMDocument>')


@pytest.mark.parametrize("attrs", [b'index="abc" duration=""', b'index="NaN" duration="inf"', b'index="1e308" duration="-1"'])
def test_xfl_non_numeric_frame_attributes(attrs):
    doc = DOC % (b"<DOMFrame %s><elements/></DOMFrame>" % attrs)
    rep = convert(_xfl({"DOMDocument.xml": doc, "PublishSettings.xml": b"<x/>"}), "t.fla")
    assert rep.format_id == "fla"


def test_xfl_deep_element_nesting_kept_as_raw_xml():
    deep = b"<DOMGroup><members>" * 400 + b"<DOMShape/>" + b"</members></DOMGroup>" * 400
    doc = DOC % (b'<DOMFrame index="0"><elements>' + deep + b"</elements></DOMFrame>")
    rep = convert(_xfl({"DOMDocument.xml": doc}), "deep.fla")
    assert rep.format_id == "fla"
    assert any("nesting" in n["what"] for n in budget_notes(rep))
    assert "raw_xml" in json.dumps(rep.to_json(), default=str)


def test_xfl_duplicate_symbol_includes_parsed_once(monkeypatch):
    """structfuzz fla.xfl_xml.DOMDocument.xml#0.6: 100k copies of one <Include> re-parsed the symbol each time (>10 GB RAM)."""
    from a2t.formats import fla
    monkeypatch.setattr(fla, "MAX_XFL_SYMBOLS", 500)
    calls = []
    real = fla.parse_xml
    monkeypatch.setattr(fla, "parse_xml", lambda raw, *a, **k: calls.append(1) or real(raw, *a, **k))
    sym = (b'<DOMSymbolItem xmlns="http://ns.adobe.com/xfl/2008/" name="S" symbolType="graphic"><timeline>'
           b'<DOMTimeline name="S"><layers><DOMLayer name="L"><frames><DOMFrame index="0"><elements/></DOMFrame>'
           b'</frames></DOMLayer></layers></DOMTimeline></timeline></DOMSymbolItem>')
    inc = b'<Include href="S.xml" itemID="1"/>'
    doc = (b'<DOMDocument xmlns="http://ns.adobe.com/xfl/2008/"><symbols>' + inc * 2000 + b"</symbols></DOMDocument>")
    rep = convert(_xfl({"DOMDocument.xml": doc, "LIBRARY/S.xml": sym}), "dup.fla")
    syms = rep.data["library"]["symbols"]
    assert len(syms) == 500 and syms[0]["name"] == "S" and all(s["duplicate_of"] == 0 for s in syms[1:])
    assert len(calls) <= 3  # DOMDocument + the one symbol file (+ settings), not once per include
    assert rep.summary["library_symbols"] == {"graphic": 1}
    assert any("symbol includes" in n["what"] for n in budget_notes(rep))
    assert any("duplicate" in w for w in rep.warnings)


def test_midi_short_smpte_offset():
    trk = b"\x00\xff\x54\x02\x01\x02\x00\xff\x2f\x00"
    data = b"MThd" + struct.pack(">IHHH", 6, 0, 1, 480) + b"MTrk" + struct.pack(">I", len(trk)) + trk
    convert(data, "smpte.mid")


SMOKE = ["midi/format1_full.mid", "flp/FL 20.8.4.flp", "q0v/audio_deflate.qvs", "q0v/video_pcm.q0v",
         "q0/hello_packed.q1s", "q0/hello_v42.q0s", "q0/movie_v3.q0s", "fla/avm2__bevel_filter__test.fla",
         "fla/swf__tests__swfs__DefineButton-MX.fla"]


@pytest.mark.parametrize("rel", SMOKE)
def test_structured_mutations_smoke(rel):
    p = os.path.join(ROOT, "tests", "samples", rel)
    data = open(p, "rb").read()
    ext = os.path.splitext(p)[1].lower()
    muts = [(lab, m) for lab, m in SF.structured_mutations(data, ext, 0) if len(m) < 1_000_000][::2]
    assert muts
    for lab, m in muts:
        rep = registry.convert_bytes(m, os.path.basename(p))
        markdown.render(rep)
        json.dumps(rep.to_json(), default=str)
        tbs = [e for r in walk(rep) for e in r.errors if "traceback" in e]
        assert not tbs, (lab, tbs[0]["error"])


def test_structured_mutations_deterministic():
    data = open(os.path.join(ROOT, "tests", "samples", "midi", "format1_full.mid"), "rb").read()
    a = [(l, m) for l, m in SF.structured_mutations(data, ".mid", 1)]
    b = [(l, m) for l, m in SF.structured_mutations(data, ".mid", 1)]
    assert a == b and len(a) > 10
