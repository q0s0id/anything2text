"""TNEF (winmail.dat / application/ms-tnef): synthetic sample (tools/gen_tnef_samples.py), real POI files (cross-checked with
tnefparse via tools/crosscheck_tnef.py), EML hook, damaged input."""
import json
import os
import struct
import sys

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

sys.path.insert(0, os.path.join(ROOT, "tools"))
WIN = os.path.join(SAMPLES, "mail", "winmail.dat")
REAL = os.path.join(SAMPLES, "real")


@pytest.fixture(scope="module")
def win():
    return convert_file(WIN, Options())


def test_message_envelope_and_attributes(win):
    assert win.format_id == "tnef"
    m = win.data["message"]
    env = m["envelope"]
    assert env["subject"] == "Отчёт за ноябрь" and env["from"] == ["Matt Q0 <matt@example.com>"] and env["date"] == "2026-11-26T09:30:15"
    assert env["to"] == ["Alice Example <alice@example.com>"] and env["cc"] == ["Боб <bob@example.org>"] and env["priority"] == "high"
    assert env["message_class"] == "IPM.Note" and env["message_id"] == "00000000A2T0TNEF0SAMPLE00000001"
    assert win.data["codepage"] == "cp1251" and win.data["legacy_key"] == "0x0A1B"
    names = [a["name"] for a in win.data["attributes"]]
    assert names[:4] == ["attTnefVersion", "attOemCodepage", "attMessageClass", "attFrom"] and len(names) == 23
    assert not any(a.get("checksum_ok") is False for a in win.data["attributes"]) and not win.warnings


def test_mapi_properties_named_and_multi(win):
    props = win.data["message"]["properties"]
    assert props["8000101F PS_PUBLIC_STRINGS:Keywords"]["value"] == ["Work", "Reports"]
    assert props["8001001F PSETID_Common:0x8580"]["value"] == "IPM.Note"
    assert props["0070001E"]["value"] == "Отчёт" and props["0E1B000B"]["value"] is True and props["3A4E101F"]["multi"]
    assert win.data["message"]["named_properties"]["PS_PUBLIC_STRINGS:Keywords"] == ["Work", "Reports"]
    r = win.data["message"]["recipients"]
    assert [(x["type"], x["name"], x["email"]) for x in r] == [("to", "Alice Example", "alice@example.com"), ("cc", "Боб", "bob@example.org")]


def test_bodies_attachments_embedded(win):
    m = win.data["message"]
    assert [b["path"] for b in m["bodies"]] == ["attBody", "PR_HTML", "PR_RTF_COMPRESSED"]
    assert m["rtf_compressed"]["type"] == "LZFu" and m["rtf_compressed"]["crc_ok"]
    a1, a2 = m["attachments"]
    assert a1["filename"] == "report november.csv" and a1["title"] == "REPORT~1.CSV" and a1["mime_type"] == "text/csv" and a1["detected"] == "csv"
    assert a1["content_id"] == "report@a2t" and a1["created"] == "2026-11-25T18:00:00" and a1["metafile"]["bytes"] == 18
    assert win.children[a1["child"]].source["size"] == 18
    emb = a2["embedded_message"]
    assert a2["method"] == "embedded_message" and emb["envelope"]["subject"] == "Inner forwarded note"
    assert emb["attachments"][0]["filename"] == "inner.txt" and emb["bodies"][0]["path"] == "PR_BODY"
    md = render(win, Options())
    assert "Plain attBody text (cp1251: привет)." in md and "> **Attached message (Inner forwarded note)**" in md
    assert "**Rich** body of the TNEF message." in md and "HTML **body** of the TNEF message." in md


def test_eml_hook_surfaces_tnef():
    rep = convert_file(os.path.join(SAMPLES, "mail", "tnef-wrapped.eml"), Options())
    att = rep.data["attachments"][0]
    assert att["detected"] == "tnef" and att["tnef"]["subject"] == "Отчёт за ноябрь"
    assert [x["filename"] for x in att["tnef"]["attachments"]] == ["report november.csv", "Inner forwarded note"]
    titles = [t for t, _ in rep.markdown_sections]
    assert "Outlook TNEF (winmail.dat, child #0)" in titles
    assert "Plain attBody text" in dict(rep.markdown_sections)["Outlook TNEF (winmail.dat, child #0)"]


def test_real_poi_simple_html_body():
    rep = convert_file(os.path.join(REAL, "poi-bug52400-winmail-simple.dat"), Options())
    assert rep.summary["subject"] == "Testing TNEF Message" and rep.summary["bodies"] == ["PR_HTML"]
    assert "This is the message body." in render(rep, Options()) and rep.summary["properties"] == 57


def test_real_poi_quick_rtf_five_attachments():
    rep = convert_file(os.path.join(REAL, "poi-quick-winmail.dat"), Options())
    atts = rep.data["message"]["attachments"]
    assert [a["filename"] for a in atts] == ["quick.doc", "quick.html", "quick.pdf", "quick.txt", "quick.xml"]
    assert [a["detected"] for a in atts][:3] == ["doc", "html", "pdf"] and atts[1]["title"] == "QUICK~1.HTM"
    md = render(rep, Options())
    assert "**These are five files.**" in md and "\\0" not in md.split("## Attachments")[0]


def test_crosscheck_tool_against_tnefparse():
    pytest.importorskip("tnefparse")
    import crosscheck_tnef as C
    assert C.main([WIN, os.path.join(REAL, "poi-quick-winmail.dat"), os.path.join(REAL, "poi-bug52400-winmail-simple.dat")]) == 0


def test_damaged_tnef_never_crashes():
    import random
    data = open(WIN, "rb").read()
    rnd = random.Random(7)
    for k in range(300):
        b = bytearray(data)
        if k % 3 == 0:
            b = b[:rnd.randrange(6, len(b))]
        else:
            for _ in range(rnd.randrange(1, 12)):
                b[rnd.randrange(6, len(b))] = rnd.randrange(256)
        rep = convert_bytes(bytes(b), "winmail.dat", Options())
        render(rep, Options())
        json.dumps(rep.to_json(Options()), default=str)
    bad = data[:13] + struct.pack("<I", 0x7FFFFFFF) + data[17:]
    rep = convert_bytes(bad, "winmail.dat", Options())
    assert rep.format_id == "tnef" and rep.errors and rep.errors[0]["error"] == "truncated attribute"
    assert convert_bytes(data[:4] + b"\0\0", "w.dat", Options()).format_id == "tnef"
