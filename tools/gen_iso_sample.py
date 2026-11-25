#!/usr/bin/env python3
"""Build ISO 9660 samples with pycdlib (dev-only dependency; run with a venv that has it:
/workspace/a2t-devvenv/bin/python tools/gen_iso_sample.py).

tests/samples/iso/:
- plain.iso: ISO 9660 level 1 only (8.3 names), a few files in nested dirs.
- rich.iso: interchange level 3 + Joliet + Rock Ridge 1.09: long names, a symlink, POSIX modes/uids,
  deep directory tree (9 levels -> Rock Ridge relocation CL/PL/RE), El Torito no-emulation boot
  image + boot catalog, files that other converters understand (PNG, MIDI, ZIP with a text file,
  JSON) so children are converted recursively.
- udf_bridge.iso: ISO 9660 + UDF 2.60 bridge (UDF volume recognition sequence + descriptors).
"""
import io
import os
import struct
import zipfile
import zlib

import pycdlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "tests", "samples", "iso")


def png():
    chunk = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b) & 0xFFFFFFFF)  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(b"\0\x33\x66\x99")) + chunk(b"IEND", b"")


def midi():
    trk = b"\x00\x90\x3c\x40\x60\x80\x3c\x40\x00\xff\x2f\x00"
    return b"MThd" + struct.pack(">IHHH", 6, 0, 1, 96) + b"MTrk" + struct.pack(">I", len(trk)) + trk


def zipped():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("inner/readme.txt", "hello from inside a zip inside an ISO\n")
    return b.getvalue()


def add(iso, data, iso_path, rr=None, joliet=None):
    kw = {}
    if rr:
        kw["rr_name"] = rr
    if joliet:
        kw["joliet_path"] = joliet
    iso.add_fp(io.BytesIO(data), len(data), iso_path, **kw)


def main():
    os.makedirs(OUT, exist_ok=True)
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=1, vol_ident="A2T_PLAIN", sys_ident="LINUX", pub_ident_str="ANYTHING2TEXT", app_ident_str="GEN_ISO_SAMPLE")
    iso.add_directory("/DOCS")
    iso.add_directory("/DOCS/SUB")
    add(iso, b"Plain ISO readme\r\n", "/README.TXT;1")
    add(iso, b'{"a": 1, "b": [true, null]}\n', "/DOCS/DATA.JSO;1")
    add(iso, b"deep file\n", "/DOCS/SUB/DEEP.TXT;1")
    iso.write(os.path.join(OUT, "plain.iso"))
    iso.close()

    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, joliet=3, rock_ridge="1.09", vol_ident="A2T_RICH", sys_ident="LINUX", pub_ident_str="ANYTHING2TEXT",
            preparer_ident_str="A2T TEST", app_ident_str="GEN_ISO_SAMPLE")
    iso.add_directory("/MEDIA", rr_name="media", joliet_path="/media")
    add(iso, png(), "/MEDIA/ICON.PNG;1", "icon.png", "/media/icon.png")
    add(iso, midi(), "/MEDIA/TUNE.MID;1", "tune.mid", "/media/tune.mid")
    add(iso, zipped(), "/ARCHIVE.ZIP;1", "archive.zip", "/archive.zip")
    add(iso, b"This file has a long name that only Rock Ridge and Joliet can hold.\n", "/LONGNAME.TXT;1",
        "a very long file name for rock ridge.txt", "/a very long file name for joliet.txt")
    add(iso, b'{"title": "rich", "n": 3}\n', "/CONFIG.JSO;1", "config.json", "/config.json")
    iso.add_symlink("/LINK.TXT;1", "link.txt", "a very long file name for rock ridge.txt", joliet_path="/link.txt")
    # deep tree: 9 levels -> RR relocation (pycdlib creates RR_MOVED with CL/PL/RE)
    p, rp, jp = "", "", ""
    for i in range(1, 10):
        p += f"/D{i}"
        rp = f"level{i}"
        jp += f"/level{i}"
        iso.add_directory(p, rr_name=rp, joliet_path=jp)
    add(iso, b"bottom of the tree\n", p + "/BOTTOM.TXT;1", "bottom.txt", jp + "/bottom.txt")
    boot = b"\xfa\xeb\xfe" + bytes(2045)  # cli; jmp $  (2048 bytes)
    add(iso, boot, "/BOOT.IMG;1", "boot.img", "/boot.img")
    iso.add_eltorito("/BOOT.IMG;1", bootcatfile="/BOOT.CAT;1", rr_bootcatname="boot.cat", joliet_bootcatfile="/boot.cat", media_name="noemul",
                     boot_load_size=4)
    iso.write(os.path.join(OUT, "rich.iso"))
    iso.close()
    # UDF 2.60 bridge disc (ISO 9660 + UDF): only UDF detection is tested
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, udf="2.60", vol_ident="A2T_UDF")
    iso.add_fp(io.BytesIO(b"udf bridge file\n"), 16, "/HELLO.TXT;1", udf_path="/hello.txt")
    iso.write(os.path.join(OUT, "udf_bridge.iso"))
    iso.close()
    print("wrote", sorted(os.listdir(OUT)), [os.path.getsize(os.path.join(OUT, f)) for f in sorted(os.listdir(OUT))])


if __name__ == "__main__":
    main()
