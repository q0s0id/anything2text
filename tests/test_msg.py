import os
import struct
import subprocess
import sys
import zlib

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.formats.mail import RtfCompressedError, decompress_rtf
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick

D = os.path.join(SAMPLES, "msg")
DEVPY = "/workspace/a2t-devvenv/bin/python"
sys.path.insert(0, os.path.join(ROOT, "tools"))
from gen_msg_samples import lzfu_compress  # noqa: E402


def conv(name):
    return convert_file(os.path.join(D, name), Options())


def test_msg_note_envelope_bodies_recipients_named():
    rep = conv("note.msg")
    assert rep.format_id == "msg" and not rep.errors and not rep.warnings
    s = rep.summary
    assert s["kind"] == "mail" and s["subject"] == "q0editor beta.6 — привет"
    assert s["from"] == ["Артем <q0s@q0id.com>"] and s["to"] == ["Goji <goji@example.org>"] and s["cc"] == ["Bob B <bob@example.org>"]
    assert s["date"] == "2026-11-26T04:00:00Z" and s["bodies"] == ["PR_BODY", "PR_HTML", "PR_RTF_COMPRESSED (HTML)"]
    msg = rep.data["message"]
    env = msg["envelope"]
    assert env["message_id"] == "<beta6.msg@q0id.com>" and env["importance"] == 2 and env["categories"] == ["q0", "release"]
    assert msg["named_properties"] == {"PS_PUBLIC_STRINGS:Keywords": ["q0", "release"], "PSETID_Common:0x8580": 7}
    assert [h["name"] for h in msg["transport_headers"]] == ["Received", "Message-ID", "Subject", "X-Mailer"]
    assert msg["transport_headers"][2]["decoded"] == "q0editor beta.6"
    assert msg["rtf_compressed"]["crc_ok"] is True
    md = dict(rep.markdown_sections)["Message"]
    assert "The Linux port lands in beta.6." in md and "> **Attached message (Original question)**" in md and "> Does q0player embed in any site?" in md
    assert all(st["decoded"] for st in rep.data["streams"]), [st["path"] for st in rep.data["streams"] if not st["decoded"]]
    render(rep, Options())


def test_msg_attachments_embedded_and_ole():
    rep = conv("note.msg")
    atts = rep.data["message"]["attachments"]
    assert [a["method"] for a in atts] == ["by_value", "embedded_message", "ole"]
    png = rep.children[atts[0]["child"]]
    assert png.format_id == "png" and atts[0]["bytes"] == 70 and atts[0]["mime_type"] == "image/png" and atts[0]["content_id"] == "logo@q0id"
    emb = atts[1]["embedded_message"]
    assert emb["envelope"]["subject"] == "Original question" and emb["recipients"][0]["email"] == "q0s@q0id.com"
    inner = rep.children[emb["attachments"][0]["child"]]
    assert inner.source["path"].endswith("__attach_version1.0_#00000001/__substg1.0_3701000D/__attach_version1.0_#00000000/notes.txt")
    ole = atts[2]
    pk = ole["ole_streams"][0]["package"]
    assert pk["label"] == "hello.txt" and rep.children[ole["child"]].data["text"] == "hello from an OLE attachment\n"
    html_rtf = next(c for c in rep.children if c.source["path"].endswith("!/body.rtf"))
    assert html_rtf.format_id == "rtf" and "Hello from the **RTF** body." in dict(html_rtf.markdown_sections)["Document (de-encapsulated HTML)"]


def test_msg_ansi_codepage_and_uncompressed_rtf():
    rep = conv("ansi.msg")
    assert rep.format_id == "msg" and not rep.warnings
    assert rep.summary["subject"] == "Отчёт за неделю" and rep.summary["from"] == ["Иван <ivan@example.ru>"]
    assert rep.data["message"]["rtf_compressed"]["type"] == "MELA"
    assert "Привет **RTF**." in dict(rep.markdown_sections)["Message"]


def test_non_message_cfb_and_cfb_dispatch():
    rep = conv("notmsg.msg")
    assert rep.format_id == "cfb" and any("not an Outlook message" in w for w in rep.warnings)
    data = open(os.path.join(D, "note.msg"), "rb").read()
    assert pick(data, "x.bin").id == "msg"
    assert convert_bytes(data, "x.bin", forced="cfb").format_id == "msg"  # the CFB view hands real messages to the msg converter


def test_lzfu_roundtrip_and_corruption():
    for raw in (b"", b"{\\rtf1\\ansi\\ansicpg1252\\pard hello\\par}", b"a" * 5000, bytes(range(256)) * 20):
        comp = lzfu_compress(raw)
        out, info = decompress_rtf(comp)
        assert out == raw and info["crc_ok"] is True
    comp = bytearray(lzfu_compress(b"{\\rtf1 hello hello hello}"))
    comp[-3] ^= 0xFF
    out, info = decompress_rtf(bytes(comp))
    assert info["crc_ok"] is False
    for bad in (b"", b"\x00" * 8, struct.pack("<IIII", 12, 10, 0x12345678, 0)):
        with pytest.raises(RtfCompressedError):
            decompress_rtf(bad)
    # oversized raw size claim: output bounded by the stream, never by the header
    body = b"\x00" + b"abcdefgh"
    hdr = struct.pack("<IIII", len(body) + 12, 0x7FFFFFFF, 0x75465A4C, zlib.crc32(body, 0xFFFFFFFF) ^ 0xFFFFFFFF)
    out, info = decompress_rtf(hdr + body)
    assert out.startswith(b"abcdefgh") and len(out) < 100


def test_msg_truncated_and_garbage_never_crash():
    data = open(os.path.join(D, "note.msg"), "rb").read()
    for cut in (512, 1536, 4096, 9000, len(data) - 100):
        rep = convert_bytes(data[:cut], "t.msg")
        render(rep, Options())
    junk = bytearray(data)
    for i in range(1200, len(junk), 97):
        junk[i] ^= 0x5A
    render(convert_bytes(bytes(junk), "j.msg"), Options())


@pytest.mark.skipif(not os.path.exists(DEVPY), reason="dev venv not present")
def test_crosscheck_against_extract_msg_compressed_rtf():
    r = subprocess.run([DEVPY, os.path.join(ROOT, "tools", "crosscheck_msg.py"), "--generate", "20"], capture_output=True, text=True, timeout=180)
    if "No module named" in r.stderr:
        pytest.skip("extract_msg/compressed_rtf not installed in the dev venv")
    assert r.returncode == 0 and "mismatches: 0" in r.stdout, r.stdout + r.stderr
