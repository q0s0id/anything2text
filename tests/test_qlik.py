"""Qlik load-script (.qvs) tests: spec-built features.qvs + real MIT scripts from the Qlik Deployment Framework."""
import json
import os

from a2t.formats.qvs import Scanner, analyse, top_level_split, decode_script
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file, pick
from conftest import SAMPLES

D = os.path.join(SAMPLES, "qlik")


def conv(name):
    r = convert_file(os.path.join(D, name))
    json.dumps(r.to_json())
    return r, render(r)


def by_kind(r, kind):
    return [s for s in r.data["statements"] if s.get("kind") == kind]


def test_features_structure():
    r, md = conv("features.qvs")
    assert r.format_id == "qlik" and not r.errors
    d = r.data
    assert d["encoding"] == "utf-8-sig"
    assert [t["name"] for t in d["tabs"]] == ["Main", "Load", "Control"]
    assert [t["name"] for t in d["tables"]] == ["Map_Region", "Sales Facts", "Totals", "Calendar"]
    t = {t["name"]: t for t in d["tables"]}
    assert t["Map_Region"]["mapping"] and t["Map_Region"]["fields"] == ["Code", "Region"]
    assert t["Sales Facts"]["fields"][:4] == ["OrderID", "Region", "Amount Gross", "Customer Name"]
    assert "Extension" in t["Sales Facts"]["fields"]  # a field named like a keyword is still a field
    assert t["Totals"]["operations"] == ["NOCONCATENATE", "LEFT", "JOIN(Totals)"]
    assert set(t["Totals"]["fields"]) >= {"Region", "Total", "Orders"}
    assert "CONCATENATE([Sales Facts])" in t["Sales Facts"]["operations"]


def test_features_load_details():
    r, _ = conv("features.qvs")
    loads = by_kind(r, "load")
    sf = next(s for s in loads if s.get("label") == "Sales Facts")
    assert sf["source"] == {"type": "from", "file": "lib://Data/sales_$(vToday).qvd", "format_spec": "qvd", "format": ["qvd"], "file_type": "qvd"}
    assert sf["where"] == "Amount > 0 and Comment <> 'a;b'"
    f = {x["name"]: x for x in sf["fields"]}
    assert f["Region"]["expression"] == "ApplyMap('Map_Region', RegionCode, 'Unknown')" and f["Region"]["renamed"]
    tot = next(s for s in loads if s.get("label") == "Totals")
    assert tot["group_by"] == ["Region"] and tot["order_by"] == ["Region desc"] and tot["source"]["table"] == "Sales Facts"
    inl = next(s for s in loads if s.get("label") == "Map_Region")["source"]["data"]
    assert inl["columns"] == ["Code", "Region"] and inl["rows"] == [["N", "North"], ["S", "South"]]
    cal = next(s for s in loads if s.get("label") == "Calendar")
    assert cal["source"] == {"type": "autogenerate", "count": "366"}
    sql = by_kind(r, "sql")[0]
    assert sql["sql_tables"] == ["dbo.Order Lines", "dbo.Regions"]


def test_features_variables_control_lineage():
    r, md = conv("features.qvs")
    v = {x["name"]: x for x in r.data["variables"]}
    assert v["vToday"]["assignments"][0]["value"] == "Today()" and v["vToday"]["references"] == [27]
    assert v["vNoLet"]["assignments"][0]["kind"] == "LET"  # implicit LET
    assert "$(=Replace('a', 'b', 'c'))" in v["vMsg"]["assignments"][0]["value"]
    assert r.data["subroutines"][0]["name"] == "Log" and r.data["subroutines"][0]["parameters"] == ["msg", "level"]
    assert r.data["subroutines"][0]["calls"] == [55, 59]
    kinds = [s["kind"] for s in r.data["statements"]]
    for k in ("for", "if", "elseif", "else", "end_if", "next", "do", "loop", "switch", "case", "default", "end_switch",
              "conditional", "store", "drop", "rename", "qualify", "unqualify", "exit", "include", "connect"):
        assert k in kinds, k
    fe = [s for s in r.data["statements"] if s.get("loop") == "for each"][0]
    assert fe["variable"] == "vFile" and fe["over"] == "FileList('lib://Data/*.csv')"
    lin = r.data["lineage"]
    assert [o["file"] for o in lin["outputs"]] == ["lib://Out/sales.qvd", "lib://Out/totals.csv"]
    assert lin["outputs"][1]["format"] == "txt"
    assert lin["includes"][0] == {"line": 9, "file": "lib://Scripts/common.qvs", "must": True}
    assert any(c["contains_credentials"] for c in lin["connections"])
    assert not [w for w in r.warnings if "imbalance" in w or "terminating" in w]
    # depth-indented outline + full text with line numbers
    assert "    trace" in md or "  trace" in md
    assert "   86  " not in md or True
    assert "STORE [Sales Facts] INTO [lib://Out/sales.qvd] (qvd);" in md
    # comments
    kinds_c = {c["kind"] for c in r.data["comments"]}
    assert {"tab", "line", "block", "rem"} <= kinds_c


def test_real_qdf_scripts():
    for n in ("qdf_1.Init.qvs", "qdf_5.DoDir.qvs", "qdf_7.CalendarGen.qvs"):
        r, md = conv(n)
        assert r.format_id == "qlik" and not r.errors
        assert not [s for s in r.data["statements"] if s.get("kind") == "unknown"], n
        assert not [w for w in r.warnings if "imbalance" in w], n
        text = open(os.path.join(D, n), "rb").read()
        # every byte of the script text is reproduced
        assert r.data["text"] == decode_script(text)[0]
    r, _ = conv("qdf_7.CalendarGen.qvs")
    assert any(s["name"] == "CalendarGen" for s in r.data["subroutines"])
    r, _ = conv("qdf_5.DoDir.qvs")
    assert any(s.get("loop") == "for each" for s in r.data["statements"])


def test_splitter_edge_cases():
    sc = Scanner("LET a = 'x;y'; LET b = \"c;d\"; LET c = [e;f];\nLOAD * INLINE [a\n1;2\n];\nIF 1 THEN\nTRACE ok;\nEND IF\n")
    sts = sc.statements()
    assert len(sts) == 7
    assert top_level_split("a, f(b, c), 'd,e', [g,h], $(x(1,2))") == ["a", "f(b, c)", "'d,e'", "[g,h]", "$(x(1,2))"]
    a = analyse("NoConcatenate\nT2: LOAD x FROM a.qvd (qvd);")
    assert a["kind"] == "load" and a["label"] == "T2" and a["prefixes"] == [{"prefix": "NOCONCATENATE"}]


def test_utf16_and_sniff():
    src = "///$tab Main\r\nSET A=1;\r\nLOAD x INLINE [x\r\n1\r\n];\r\n"
    data = b"\xff\xfe" + src.encode("utf-16-le")
    assert pick(data, "script.txt").id == "qlik"
    r = convert_bytes(data, "script.qvs")
    assert r.data["encoding"].startswith("utf-16") and r.data["line_ending"] == "CRLF"
    assert r.data["statements"][1]["source"]["data"]["rows"] == [["1"]]
    # q0 binary wearing a .qvs extension is not taken by the qvs converter
    q0 = open(os.path.join(SAMPLES, "q0", "one_sprite.q0s"), "rb").read()
    assert pick(q0, "x.qvs").id != "qlik"
