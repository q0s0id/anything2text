import hashlib
import os
import random
import struct
import sys

from conftest import ROOT, SAMPLES
from a2t.core import Blob, Options
from a2t.formats import psp
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

sys.path.insert(0, os.path.join(ROOT, "tools"))
import gen_psp_samples as gen  # noqa: E402  (builder functions only; pycdlib is imported lazily)

D = os.path.join(SAMPLES, "psp")


def load(n, d=D):
    with open(os.path.join(d, n), "rb") as f:
        return f.read()


def no_crash(rep):
    assert not any("traceback" in e for e in rep.errors), rep.errors
    rep.to_json(Options(blob_mode="summary"))


def entries(rep):
    return {e["key"]: e for e in rep.data["entries"]}


# ------------------------------------------------------------------------------ PARAM.SFO
def test_sfo_every_field():
    d = gen.game_sfo()
    assert pick(d, "PARAM.SFO").id == "sfo"
    rep = convert_bytes(d, "PARAM.SFO")
    assert rep.format_id == "sfo" and not rep.errors and not rep.warnings and not rep.unparsed
    h = rep.data["header"]
    assert h["version"] == "1.01" and h["entries"] == 12 and h["key_table_start"] == 20 + 16 * 12 and h["data_table_start"] % 4 == 0
    e = entries(rep)
    assert list(e) == sorted(e)
    exp = {"ATTRIBUTE": ("int32", 4, 4, 3), "BOOTABLE": ("int32", 4, 4, 1), "CATEGORY": ("utf8", 3, 4, "UG"),
           "DISC_ID": ("utf8", 10, 16, "ULUS99999"), "DISC_NUMBER": ("int32", 4, 4, 1), "DISC_TOTAL": ("int32", 4, 4, 1),
           "DISC_VERSION": ("utf8", 5, 8, "1.02"), "PARENTAL_LEVEL": ("int32", 4, 4, 5), "PSP_SYSTEM_VER": ("utf8", 5, 8, "3.50"),
           "REGION": ("int32", 4, 4, 0x8000), "TITLE": ("utf8", 14, 128, "A2T Test Game"), "TITLE_0": ("utf8", 19, 128, "テストゲーム")}
    for k, (fmt, ln, mx, val) in exp.items():
        x = e[k]
        assert (x["fmt_name"], x["len"], x["max_len"], x["value"]) == (fmt, ln, mx, val), k
        assert x.get("padding_zero_bytes", 0) == mx - ln
        assert x["fmt"] == {"utf8": "0x0204", "int32": "0x0404"}[fmt]
    assert e["CATEGORY"]["meaning"] == "UMD game"
    assert e["DISC_ID"]["meaning"] == {"code": "ULUS-99999", "media": "PSP UMD", "licensing": "licensed to Sony (third party)",
                                       "region": "USA", "kind": "retail", "number": "99999"}
    assert e["REGION"]["meaning"].startswith("0x8000") and e["TITLE_0"]["meaning"] == "localized title: Japanese"
    assert e["ATTRIBUTE"]["meaning"]["bits_ps3_meaning"] == ["PSP Remote Play (v1)", "PSP Export"]
    assert "firmware" in e["PSP_SYSTEM_VER"]["meaning"] and e["BOOTABLE"]["meaning"] == "bootable"
    s = rep.summary
    assert (s["title"], s["disc_id"], s["firmware_required"], s["category_name"], s["region"], s["parental_level"]) == (
        "A2T Test Game", "ULUS99999", "3.50", "UMD game", "0x8000", 5)
    # every byte accounted for: header + index + keys + key padding + data incl. padding
    assert rep.stats["coverage_bytes"] == f"{len(d)}/{len(d)}"
    md = render(rep, Options())
    assert "PARAM.SFO entries" in md and "ULUS99999" in md


def test_sfo_savedata_utf8s_binary():
    d = load("savedata.sfo")
    rep = convert_bytes(d, "PARAM.SFO")
    assert rep.format_id == "sfo" and not rep.errors and not rep.warnings and not rep.unparsed
    e = entries(rep)
    fl = e["SAVEDATA_FILE_LIST"]
    assert fl["fmt_name"] == "utf8-S" and fl["fmt"] == "0x0004" and fl["max_len"] == 3168 and isinstance(fl["value"], Blob)
    assert fl["value"].data.startswith(b"DATA.BIN\0") and fl["value"].offset == fl["data_abs_offset"]
    assert isinstance(e["SAVEDATA_PARAMS"]["value"], Blob) and e["SAVEDATA_PARAMS"]["len"] == 32
    assert e["SAVEDATA_DETAIL"]["value"] == "Chapter 3\r\nLevel 12" and e["CATEGORY"]["meaning"] == "Memory Stick save data"
    assert rep.summary["savedata_directory"] == "ULUS99999SAVE00"


def test_sfo_damaged_variants():
    d = bytearray(gen.game_sfo())
    e = {x["key"]: x for x in psp.parse_sfo(bytes(d))["entries"]}
    # non-zero padding is kept as a blob with its offset
    t = e["TITLE"]
    p = t["data_abs_offset"] + t["len"]
    b = bytearray(d)
    b[p + 3] = 0x5A
    rep = convert_bytes(bytes(b), "PARAM.SFO")
    pad = entries(rep)["TITLE"]["padding"]
    assert isinstance(pad, Blob) and pad.offset == p and pad.data[3] == 0x5A
    # truncated inside the data table
    cut = t["data_abs_offset"] + 4
    rep = convert_bytes(bytes(d[:cut]), "PARAM.SFO")
    assert rep.format_id == "sfo" and any(x["offset"] == t["data_abs_offset"] and "past the end" in x["error"] for x in rep.errors)
    # truncated index table
    rep = convert_bytes(bytes(d[:60]), "PARAM.SFO")
    assert any(x["offset"] == 20 and "index table" in x["error"] for x in rep.errors) and len(rep.data["entries"]) == 2
    # header only / too short
    rep = convert_bytes(bytes(d[:12]), "PARAM.SFO")
    assert rep.errors and rep.errors[0]["offset"] == 0
    # len > max_len, bad key offset, unknown format, unsorted keys
    b = bytearray(d)
    struct.pack_into("<I", b, 20 + 4, 999)  # entry 0 len
    struct.pack_into("<H", b, 20 + 16, 0xFFF0)  # entry 1 key offset
    struct.pack_into("<H", b, 20 + 32 + 2, 0x0104)  # entry 2 fmt
    rep = convert_bytes(bytes(b), "PARAM.SFO")
    errs = [x["error"] for x in rep.errors]
    assert any("len 999 > max_len" in x for x in errs) and any("outside the key table" in x for x in errs)
    assert any("unknown data format 0x0104" in w for w in rep.warnings)
    unsorted = gen.build_sfo([("TITLE", "utf8", "x", None)])
    assert not convert_bytes(unsorted, "a.sfo").warnings
    rnd = random.Random(11)
    for _ in range(150):
        b = bytearray(d)
        for _ in range(rnd.randint(1, 8)):
            b[rnd.randrange(len(b))] = rnd.randrange(256)
        b[:4] = b"\0PSF"
        rep = convert_bytes(bytes(b[:rnd.randint(4, len(b))]), "PARAM.SFO")
        assert rep.format_id == "sfo"
        no_crash(rep)


# ------------------------------------------------------------------------------- UMD ISO
def test_psp_umd_iso_detection_and_summary():
    iso = load("game.iso")
    rep = convert_bytes(iso, "game.iso")
    assert rep.format_id == "iso9660" and not rep.errors and not rep.warnings
    s = rep.summary["psp"]
    assert s == {"platform": "Sony PSP (UMD game)", "title": "A2T Test Game", "disc_id": "ULUS99999", "disc_version": "1.02",
                 "category": "UG", "region": "0x8000", "firmware_required": "3.50", "parental_level": 5,
                 "umd_content_type": "G", "disc_number": "0001", "disc_id_region": "USA"}
    p = rep.data["psp"]
    assert p["detected_by"] == ["system_id 'PSP GAME'", "UMD_DATA.BIN", "PSP_GAME/"] and p["disc_id_match"] is True and p["checks"] == []
    u = p["umd_data"]
    assert (u["disc_id"], u["disc_key_or_hash"], u["disc_number"], u["content_type"], u["content_type_meaning"]) == (
        "ULUS-99999", "0123456789ABCDEF", "0001", "G", "game")
    assert u["fields"] == ["ULUS-99999", "0123456789ABCDEF", "0001", "G", ""]
    lay = {x["path"]: x for x in p["layout"]}
    assert lay["/PSP_GAME/SYSDIR/BOOT.BIN"]["zero_filled"] and lay["/PSP_GAME/SYSDIR/EBOOT.BIN"]["detected"] == "psp-prx"
    assert lay["/PSP_GAME/PARAM.SFO"]["detected"] == "sfo" and lay["/PSP_GAME/ICON0.PNG"]["detected"] == "png"
    assert lay["/PSP_GAME/USRDIR"]["files"] == 1
    fm = {f["path"]: f for f in rep.data["files"]}
    eb = rep.children[fm["/PSP_GAME/SYSDIR/EBOOT.BIN"]["child"]]
    assert eb.summary["modname"] == "A2TGame" and eb.summary["encrypted"]
    md = render(rep, Options())
    assert "PSP disc" in md and "A2T Test Game" in md
    # not a PSP disc -> no PSP section
    plain = convert_bytes(load("plain.iso", os.path.join(SAMPLES, "iso")), "plain.iso")
    assert "psp" not in plain.summary and "psp" not in plain.data
    # mismatching ids are reported
    b = bytearray(iso)
    i = b.find(b"ULUS-99999|")
    b[i:i + 10] = b"ULES-12345"
    r = convert_bytes(bytes(b), "game.iso")
    assert r.data["psp"]["disc_id_match"] is False and any("differs from UMD_DATA.BIN" in w for w in r.warnings)


# -------------------------------------------------------------------------------- CSO / ZSO
def test_cso_zso_decompress_to_original_iso():
    iso = load("game.iso")
    sha = hashlib.sha256(iso).hexdigest()
    seen = {}
    for name, fmt in (("game.cso", "CSO v1 (deflate)"), ("game_a2.cso", "CSO v1 (deflate)"), ("game_v2.cso", "CSO v2 (deflate + LZ4)"),
                      ("game.zso", "ZSO (LZ4)")):
        d = load(name)
        assert pick(d, "noext").id == "cso"
        out, info = psp.decompress_ciso(d)
        assert out == iso, name
        rep = convert_bytes(d, name)
        assert rep.format_id == "cso" and not rep.errors and not rep.warnings and not rep.unparsed, name
        s = rep.summary
        assert s["format"] == fmt and s["uncompressed_size"] == len(iso) and s["blocks"] == len(iso) // 2048 and s["index_consistent"]
        assert s["decompressed_sha256"] == sha and s["decompressed_in"] == "memory" and s["image_detected"] == "iso9660"
        assert s["psp"]["title"] == "A2T Test Game" and s["psp"]["disc_id"] == "ULUS99999"
        child = rep.children[0]
        assert child.source["sha256"] == sha and child.source["path"].endswith(".iso")
        assert rep.stats["coverage_bytes"] == f"{len(d)}/{len(d)}"
        assert rep.data["index"].offset == 24 and len(rep.data["index"]) == 4 * (s["blocks"] + 1)
        seen[name] = rep.data["block_stats"]
    assert seen["game.cso"]["plain"] > 0 and seen["game.cso"]["deflate"] > 0 and seen["game.cso"]["padding_bytes"] == 0
    assert seen["game_a2.cso"]["padding_bytes"] > 0 and seen["game_a2.cso"]["nonzero_padding_blocks"] == 0
    assert seen["game_v2.cso"]["lz4"] > 0 and seen["game_v2.cso"]["deflate"] > 0
    assert seen["game.zso"]["lz4"] > 0 and seen["game.zso"]["plain"] > 0
    first = convert_bytes(load("game.cso"), "g.cso").data["index_first_entries"][0]
    assert first["offset"] == 24 + 4 * 55 and first["flag"] is False


def test_cso_header_size_zero_is_accepted():
    """Some CISO tools (including a real 403 MiB PSP UMD CSO) write header_size 0, not 0x18."""
    d = bytearray(load("game.cso"))
    assert struct.unpack_from("<I", d, 4)[0] == 0x18
    struct.pack_into("<I", d, 4, 0)
    iso = load("game.iso")
    sha = hashlib.sha256(iso).hexdigest()
    rep = convert_bytes(bytes(d), "game.cso")
    assert rep.format_id == "cso" and not rep.errors and not rep.warnings
    assert rep.data["header"]["header_size"] == 0
    assert rep.summary["decompressed_sha256"] == sha and rep.summary["index_consistent"]
    assert rep.summary["psp"]["title"] == "A2T Test Game"


def test_zso_with_alignment_and_pure_lz4(monkeypatch):
    monkeypatch.setattr(psp, "_lz4block", None)
    iso = load("game.iso")
    z = gen.write_ciso(iso, b"ZISO", 1, shift=3)
    out, info = psp.decompress_ciso(z)
    assert out == iso and info["lz4_decoder"] == ["pure-python"] and info["stats"]["padding_bytes"] > 0
    rnd = random.Random(2)
    for src in (b"", b"a", b"abcabcabcabcabcabcabcabcabc" * 50, rnd.randbytes(3000), bytes(5000),
                b"".join(rnd.choice([b"xy", b"hello ", b"\0" * 20, rnd.randbytes(3)]) for _ in range(800))):
        comp = gen.lz4_compress(src)
        assert psp.lz4_block_decompress(comp, len(src))[0] == src
    for bad in (b"\x1f" + b"a" + b"\x05\x00", b"\xf0", b"\x40ab"):
        try:
            psp.lz4_block_decompress(bad, 100)
        except psp.Lz4Error:
            pass
        else:
            raise AssertionError(bad)


def test_cso_large_image_goes_through_temp_file(monkeypatch):
    monkeypatch.setattr(psp, "IN_MEMORY_LIMIT", 1024)
    rep = convert_bytes(load("game.zso"), "game.zso")
    assert rep.summary["decompressed_in"] == "temp file (mmap)" and not rep.errors
    assert rep.summary["decompressed_sha256"] == hashlib.sha256(load("game.iso")).hexdigest()
    assert rep.children[0].summary["psp"]["title"] == "A2T Test Game"
    monkeypatch.setattr(psp, "MAX_IMAGE_BYTES", 1024)
    rep = convert_bytes(load("game.cso"), "game.cso")
    assert not rep.children and any("MAX_IMAGE_BYTES" in w for w in rep.warnings) and rep.summary["index_consistent"]


def test_cso_damaged_variants():
    d = load("game.cso")
    n = 54
    # truncated index
    rep = convert_bytes(d[:100], "g.cso")
    assert rep.format_id == "cso" and rep.errors[0]["offset"] == 24 and "truncated" in rep.errors[0]["error"] and not rep.children
    # truncated data: last blocks missing -> errors with block offsets, image still produced (zero-filled)
    cut = len(d) - 3000
    rep = convert_bytes(d[:cut], "g.cso")
    assert any("past the end" in e["error"] and e["offset"] == 24 + 4 * n for e in rep.errors)
    bad = [b for b in rep.data["blocks_with_errors"]]
    assert bad and all(b["data_offset"] + b["stored_length"] > cut for b in bad)
    assert rep.children and rep.children[0].source["size"] == 110592
    # corrupt one deflate block
    idx = struct.unpack_from(f"<{n + 1}I", d, 24)
    k = next(i for i in range(n) if not idx[i] & 0x80000000 and (idx[i + 1] & 0x7FFFFFFF) - idx[i] > 20 and i > 16)
    b = bytearray(d)
    b[idx[k]:idx[k] + 8] = b"\xff" * 8
    rep = convert_bytes(bytes(b), "g.cso")
    assert [x["block"] for x in rep.data["blocks_with_errors"]] == [k] and rep.errors[0]["offset"] == idx[k]
    assert rep.data["block_stats"]["failed"] == 1 and rep.children[0].format_id == "iso9660"
    # decreasing index
    b = bytearray(d)
    struct.pack_into("<I", b, 24 + 4 * 10, idx[12] & 0x7FFFFFFF)
    rep = convert_bytes(bytes(b), "g.cso")
    assert any("offsets must increase" in x["error"] for x in rep.data["blocks_with_errors"])
    # v2 rules
    v2 = bytearray(load("game_v2.cso"))
    v2[22] = 1
    struct.pack_into("<I", v2, 24 + 4 * n, struct.unpack_from("<I", v2, 24 + 4 * n)[0] | 0x80000000)
    rep = convert_bytes(bytes(v2), "g.cso")
    errs = [(e["offset"], e["error"]) for e in rep.errors]
    assert any(o == 22 for o, _ in errs) and any(o == 24 + 4 * n and "high bit" in m for o, m in errs)
    # bad block size, not a CSO
    b = bytearray(d)
    struct.pack_into("<I", b, 16, 1000)
    rep = convert_bytes(bytes(b), "g.cso")
    assert rep.errors[0]["offset"] == 16 and not rep.children
    assert pick(b"CISO" + bytes(4), "x.bin").id != "cso"
    rnd = random.Random(4)
    for name in ("game.cso", "game.zso", "game_v2.cso"):
        src = load(name)
        for _ in range(25):
            b = bytearray(src)
            for _ in range(rnd.randint(1, 10)):
                b[rnd.randrange(4, len(b))] = rnd.randrange(256)
            struct.pack_into("<Q", b, 8, min(struct.unpack_from("<Q", b, 8)[0], 1 << 22))
            rep = convert_bytes(bytes(b), name)
            assert rep.format_id == "cso"
            no_crash(rep)


# ------------------------------------------------------------------------------------- PBP
def test_pbp_homebrew_sections():
    d = load("homebrew.pbp")
    assert pick(d, "EBOOT.PBP").id == "pbp"
    rep = convert_bytes(d, "EBOOT.PBP")
    assert rep.format_id == "pbp" and not rep.errors and not rep.warnings and not rep.unparsed
    secs = {s["name"]: s for s in rep.data["sections"]}
    assert list(secs) == list(psp.PBP_SECTIONS) and rep.data["header"]["version"] == "1.0"
    assert secs["PARAM.SFO"]["offset"] == 0x28
    det = {n: s.get("detected") for n, s in secs.items()}
    assert det == {"PARAM.SFO": "sfo", "ICON0.PNG": "png", "ICON1.PMF": None, "PIC0.PNG": None, "PIC1.PNG": "png", "SND0.AT3": None,
                   "DATA.PSP": "elf", "DATA.PSAR": None}
    assert secs["ICON1.PMF"]["present"] is False and secs["DATA.PSAR"]["size"] == 0
    assert sum(s["size"] for s in secs.values()) + 0x28 == len(d)
    mi = secs["DATA.PSP"]["psp_elf"]
    assert mi["kind"] == "static executable" and mi["machine"] == "MIPS (Allegrex)" and mi["e_flags"] == "0x10a23001"
    assert mi["module_info"]["name"] == "a2t_homebrew" and mi["module_info"]["version"] == "1.1" and mi["module_info"]["gp"] == "0x08810000"
    s = rep.summary
    assert (s["title"], s["category"], s["disc_id"], s["data_psp"], s["data_psar"]) == (
        "A2T Homebrew", "MG", "UCJS10041", "plain ELF (unencrypted homebrew)", "absent")
    icon = rep.children[secs["ICON0.PNG"]["child"]]
    assert icon.summary["size"] == "144×80" and icon.source["path"] == "EBOOT.PBP!/ICON0.PNG"
    assert "PBP sections" in render(rep, Options())


def test_pbp_encrypted_module_and_npumdimg():
    rep = convert_bytes(load("npumd.pbp"), "EBOOT.PBP")
    assert rep.format_id == "pbp" and not rep.errors
    secs = {s["name"]: s for s in rep.data["sections"]}
    assert secs["DATA.PSP"]["kind"] == "~PSP encrypted module" and secs["DATA.PSAR"]["kind"] == "NPUMDIMG"
    m = rep.children[secs["DATA.PSP"]["child"]]
    assert m.format_id == "psp-prx" and not m.errors and not m.unparsed
    h = m.data["header"]
    assert (h["modname"], h["psp_size"], h["elf_size"], h["decrypt_mode"], h["tag"], h["nsegments"]) == ("A2TPsn", 0x150 + 1024, 0x5000, 3, "0xd91609f0", 2)
    assert h["seg_address"][:2] == ["0x08804000", "0x08808000"] and h["seg_size"][:2] == [0x3000, 0x800] and h["devkit_version"] == "0x05000010"
    assert h["boot_entry"] == "0x0000008c" and h["comp_size"] == 1024 and h["comp_offset"] == 0x150
    assert m.data["payload"].offset == 0x150 and len(m.data["payload"]) == 1024
    ps = rep.children[secs["DATA.PSAR"]["child"]]
    assert ps.format_id == "psar" and ps.data["kind"].startswith("NPUMDIMG")
    assert any("NPUH10001" in x["text"] for x in ps.data["header_strings"])
    assert rep.summary["category_name"] == "PSN PSP game (eboot)"
    # truncated ~PSP header / payload
    raw = gen.psp_module()
    r = convert_bytes(raw[:0x100], "EBOOT.BIN")
    assert r.format_id == "psp-prx" and r.errors[0]["offset"] == 0 and "truncated ~PSP header" in r.errors[0]["error"]
    r = convert_bytes(raw[:2000], "EBOOT.BIN")
    assert r.errors[0]["offset"] == 0x2C and "truncated" in r.errors[0]["error"] and len(r.data["payload"]) == 2000 - 0x150


def test_ps1_classic_pbp_psisoimg():
    cooked = load("plain.iso", os.path.join(SAMPLES, "iso"))
    d = gen.ps1_pbp(cooked)
    rep = convert_bytes(d, "EBOOT.PBP")
    assert rep.format_id == "pbp" and not rep.errors and rep.summary["category"] == "ME" and rep.summary["data_psar"] == "PSISOIMG"
    secs = {s["name"]: s for s in rep.data["sections"]}
    ps = rep.children[secs["DATA.PSAR"]["child"]]
    assert ps.format_id == "psar" and not ps.errors and not ps.warnings
    info = ps.data
    assert info["disc_id"] == "_SLUS_99999" and info["disc_id_decoded"]["code"] == "SLUS-99999"
    assert info["index"]["entries"] == 2 and info["index"]["stored_blocks"] == 1 and info["index"]["deflate_blocks"] == 1
    assert info["image_raw_sync"] and info["blocks_failed"] == 0 and {"offset": 0xE2C, "text": "A2T PS1 TEST"} in info["header_strings"]
    disc = ps.children[info["child"]]
    assert disc.format_id == "iso9660" and disc.summary["raw_sector_mode"] == 2 and disc.summary["volume_id"] == "A2T_PLAIN"
    assert info["startdat"]["png_offset"] > 0x100000 and ps.children[info["startdat"]["png_child"]].format_id == "png"
    # multi-disc container wrapping the same section twice
    sec = gen.build_psisoimg(gen.raw_mode2(cooked))
    hdr = bytearray(0x400)
    hdr[:16] = b"PSTITLEIMG000000"
    struct.pack_into("<2I", hdr, 0x200, 0x400, 0x400 + len(sec))
    hdr[0x264:0x270] = b"_SLUS_99999\0"
    multi = bytes(hdr) + sec + sec
    r = convert_bytes(multi, "DATA.PSAR")
    assert r.format_id == "psar" and not r.errors and r.summary["discs"] == 2 and r.data["game_id"] == "_SLUS_99999"
    assert [x["offset"] for x in r.data["discs"]] == [0x400, 0x400 + len(sec)]
    # damaged: a corrupt deflate block and a truncated PSAR are reported with offsets
    b = bytearray(d)
    psar = secs["DATA.PSAR"]["offset"]
    off0 = struct.unpack_from("<I", b, psar + 0x4000)[0]
    b[psar + 0x100000 + off0:psar + 0x100000 + off0 + 16] = b"\xff" * 16
    r = convert_bytes(bytes(b), "EBOOT.PBP")
    pr = r.children[secs["DATA.PSAR"]["child"]]
    assert pr.errors and pr.errors[0]["offset"] == 0x100000 + off0 and "inflate failed" in pr.errors[0]["error"]
    r = convert_bytes(d[:psar + 0x100000 + 100], "EBOOT.PBP")
    pr = r.children[-1]
    assert pr.format_id == "psar" and any("past the end" in e["error"] for e in pr.errors)


def test_pbp_damaged_variants():
    d = load("homebrew.pbp")
    # truncated inside DATA.PSP
    secs = psp.PBP_SECTIONS
    rep = convert_bytes(d[:len(d) - 100], "EBOOT.PBP")
    assert rep.format_id == "pbp" and rep.summary["data_psp"] == "plain ELF (unencrypted homebrew)"
    rep = convert_bytes(d[:0x30], "EBOOT.PBP")
    assert any(e["offset"] == 12 and "past the end" in e["error"] for e in rep.errors)
    # decreasing offsets
    b = bytearray(d)
    struct.pack_into("<I", b, 8 + 4 * 2, 0x10)
    rep = convert_bytes(bytes(b), "EBOOT.PBP")
    errs = {(e["offset"], e["error"].split(":")[0].split(" ")[0]) for e in rep.errors}
    assert {(16, "ICON1.PMF"), (16, secs[1])} <= errs  # both point at the offending ICON1.PMF offset field
    rep = convert_bytes(d[:20], "EBOOT.PBP")
    assert rep.format_id == "pbp" and rep.errors[0]["offset"] == 0
    rnd = random.Random(8)
    for name in ("homebrew.pbp", "npumd.pbp"):
        src = load(name)
        for _ in range(40):
            b = bytearray(src)
            for _ in range(rnd.randint(1, 10)):
                b[rnd.randrange(4, len(b))] = rnd.randrange(256)
            rep = convert_bytes(bytes(b[:rnd.randint(30, len(b))]), name)
            assert rep.format_id == "pbp"
            no_crash(rep)


def test_detection_does_not_steal_other_formats():
    assert pick(load("game.iso"), "game.iso").id == "iso9660"
    assert pick(load("savedata.sfo"), "noext").id == "sfo"
    assert pick(gen.psp_module(), "EBOOT.BIN").id == "psp-prx"
    assert pick(b"PSF\x01" + bytes(100), "x.psf").id != "sfo"
    assert pick(b"\0PBP" + bytes(10), "x.bin").id == "pbp" and convert_bytes(b"\0PBP" + bytes(10), "x").errors
    for d in ("iso", "exe"):
        for n in os.listdir(os.path.join(SAMPLES, d)):
            assert pick(load(n, os.path.join(SAMPLES, d)), n).id not in ("sfo", "pbp", "cso", "psp-prx", "psar")
