"""Structured text converters: JSON, JSONL, XML, CSV/TSV, INI, TOML, YAML."""
import json
import os

import pytest

from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick
from conftest import SAMPLES

D = os.path.join(SAMPLES, "structured")


def conv(name):
    r = convert_file(os.path.join(D, name))
    json.dumps(r.to_json())
    return r, render(r)


def raw(name):
    return open(os.path.join(D, name), "rb").read()


def test_json_values_schema_and_dup_keys():
    r, md = conv("config.json")
    assert r.format_id == "json" and r.summary["valid"] and not r.errors
    v = r.data["value"]
    assert v["big"] == 12345678901234567890123 and v["dup"] == 2
    assert any("duplicate" in w and "dup" in w for w in r.warnings)
    from a2t.formats.structured import schema
    paths = {row["path"] for row in schema(json.loads(raw("config.json")))}
    assert "$.authors[].name" in paths and "$.authors[].extra" in paths
    assert r.data["text"] == raw("config.json").decode()  # lossless
    assert "Structure (key paths)" in md and "$.authors[].id" in md


def test_json_malformed_position_and_raw_text():
    r, md = conv("broken.json")
    assert r.format_id == "json" and r.summary["valid"] is False
    e = r.errors[0]
    assert e["line"] == 3 and e["column"] == 14 and e["offset"] == raw("broken.json").index(b",,") + 1
    assert r.data["text"] == raw("broken.json").decode()
    assert "## Errors" in md and "line 3" in md and '"b": [1, 2,,]' in md


def test_jsonl_records_and_bad_lines():
    r, _ = conv("events.jsonl")
    assert r.format_id == "jsonl" and r.summary["records"] == 3 and not r.errors
    assert [x["line"] for x in r.data["records"]] == [1, 2, 4]
    r2, _ = conv("bad.ndjson")
    assert r2.format_id == "jsonl" and r2.summary["invalid_records"] == 1 and r2.errors[0]["line"] == 2
    assert r2.data["records"][1]["raw"] == '{"t": 2'


def test_jsonl_content_sniff_without_extension():
    assert pick(raw("events.jsonl"), "noext").id == "jsonl"
    assert pick(raw("config.json"), "noext").id == "json"


def test_xml_tree_namespaces_comments_pis():
    r, md = conv("feed.xml")
    assert r.format_id == "xml" and r.summary["well_formed"] and r.summary["root"] == "rss"
    assert r.summary["elements"] == 8
    assert {"prefix": "dc", "uri": "http://purl.org/dc/elements/1.1/"} in r.summary["namespaces"]
    ch = r.data["root"]["children"][0]
    item2 = [c for c in ch["children"] if c.get("tag") == "item"][1]
    assert item2["children"][0]["text"] == "B & C" and item2["children"][1]["pi"] == "pi data"
    assert "/rss/channel/item" in md and r.data["text"].startswith("<?xml")


def test_xml_encodings_latin1_and_utf16():
    r, _ = conv("latin1.xml")
    assert r.summary["well_formed"] and r.data["root"]["attrib"]["a"] == "café" and r.data["root"]["text"] == "naïve"
    r2, _ = conv("utf16.xml")
    assert r2.format_id == "xml" and r2.summary["bom"] == "utf-16-le"
    assert r2.data["root"]["children"][0]["text"] == "Привет"


def test_xml_malformed_position():
    r, md = conv("broken.xml")
    assert r.format_id == "xml" and r.summary["well_formed"] is False
    assert r.errors[0]["line"] == 2 and "mismatched tag" in r.errors[0]["error"]
    assert "</c>" in md


def test_xml_does_not_steal_xfl_or_binary():
    xfl = b'<?xml version="1.0"?>\n<DOMDocument xmlns="http://ns.adobe.com/xfl/2008/" width="550"/>'
    assert pick(xfl, "DOMDocument.xml").id != "xml"
    assert pick(b'<DOMDocument xmlns="http://ns.adobe.com/xfl/2008/"/>', "x.xml").id == "fla"
    for magic in (b"Q0V\0", b"Q0S\0", b"Q1S\0"):
        assert pick(magic + b"\x01" * 100, "a.json").id not in ("json", "xml", "csv", "ini", "toml", "yaml", "jsonl")


def test_csv_quoting_header_types_all_rows():
    r, md = conv("people.csv")
    assert r.format_id == "csv" and not r.errors
    assert r.summary["has_header"] and r.summary["rows"] == 3 and r.summary["columns"] == 5
    assert r.data["rows"][0][4] == 'says "hi", ok' and r.data["rows"][2][4] == "multi\nline"
    cols = {c["column"]: c for c in r.data["columns"]}
    assert cols["age"]["type"] == "int" and cols["age"]["min"] == 25 and cols["age"]["max"] == 40
    assert cols["score"]["type"] == "float" and cols["joined"]["type"] == "date"
    assert cols["note"]["empty"] == 1
    assert "## Columns" in md and "Ann" in md


def test_tsv_and_semicolon_bom():
    r, _ = conv("data.tsv")
    assert r.summary["dialect"]["delimiter"] == "\t" and r.summary["rows"] == 3
    cols = {c["column"]: c for c in r.data["columns"]}
    assert cols["value"]["type"] == "float" and cols["flag"]["type"] == "bool"
    r2, _ = conv("semi.csv")
    assert r2.summary["dialect"]["delimiter"] == ";" and r2.summary["bom"] == "utf-8"
    assert r2.data["header"] == ["city", "pop"] and r2.data["rows"][1] == ["München", "1488000"]


def test_ini_sections_root_keys_and_duplicates():
    r, md = conv("settings.ini")
    assert r.format_id == "ini" and not r.errors
    secs = {s["section"]: {i["key"]: i["value"] for i in s["keys"]} for s in r.data["sections"]}
    assert secs["(no section)"] == {"root_key": "1"}
    assert secs["General"]["Theme"] == "dark" and secs["General"]["Path"] == "C:\\q0\\%APPDATA%"
    assert secs["Export"]["empty"] is None
    r2, _ = conv("dup.ini")
    assert r2.errors and r2.errors[0]["line"] == 3 and "Duplicate" in r2.errors[0]["error"]
    assert {s["section"] for s in r2.data["sections"]} == {"a", "b"}


def test_toml_typed_values_and_error():
    r, md = conv("Cargo.toml")
    assert r.format_id == "toml" and r.summary["valid"]
    v = r.data["value"]
    assert v["package"]["released"] == {"$type": "datetime", "value": "2026-11-01T10:00:00+00:00"}
    assert [b["name"] for b in v["bin"]] == ["q0e", "q0dump"]
    assert "$.dependencies.serde.features[]" in md
    r2, _ = conv("broken.toml")
    assert r2.summary["valid"] is False and r2.errors[0]["line"] == 2


def test_yaml_outline_or_parse():
    r, md = conv("ci.yml")
    assert r.format_id == "yaml" and r.data["text"] == raw("ci.yml").decode()
    assert r.summary["documents"] == 2
    if "outline" in r.data:
        paths = [k["path"] for k in r.data["outline"]["keys"]]
        assert "jobs.build.runs-on" in paths and "jobs.build.steps.name" in paths


def test_binary_and_plain_text_not_stolen():
    assert pick(b"just some notes\nline two\n", "notes.txt").id == "generic"
    assert pick(b"a,b\n1,2\n", "noext").id == "generic"  # CSV needs an extension
    assert pick(b"\x00\x01\x02binary" * 10, "x.csv").id == "generic"
    r = convert_bytes("{\"k\": \"\u00e9\"}".encode("utf-16"), "u16.json")
    assert r.format_id == "json" and r.data["value"] == {"k": "é"}
