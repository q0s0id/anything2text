"""Excel Binary Workbook (.xlsb, BIFF12) converter: synthetic feature sample (tools/gen_xlsb_samples.py, cross-checked with
pyxlsb + LibreOffice via tools/crosscheck_xlsb.py), real POI/calamine files, encrypted .xlsb, formula decompiler units,
damaged input."""
import io
import json
import os
import struct
import sys
import zipfile

import pytest

from conftest import ROOT, SAMPLES
from a2t.core import Options
from a2t.formats import xlsb as X
from a2t.markdown import render
from a2t.registry import convert_bytes, convert_file

sys.path.insert(0, os.path.join(ROOT, "tools"))
FEAT = os.path.join(SAMPLES, "office", "features.xlsb")
REAL = os.path.join(SAMPLES, "real")


def cells(rep, sheet=0):
    return {c["ref"]: c for c in rep.data["document"]["sheets"][sheet]["cells"]}


@pytest.fixture(scope="module")
def feat():
    return convert_file(FEAT, Options())


def test_feature_cells_every_record_type(feat):
    assert feat.format_id == "xlsb" and feat.summary["kind"] == "xlsb"
    c = cells(feat)
    assert (c["A1"]["type"], c["A1"]["value"]) == ("s", "Name") and c["B1"]["value"] == "Value"  # isst + short isst
    assert c["C1"]["type"] == "inlineStr" and c["D1"]["value"] == "rich cell" and c["D1"]["rich"]
    assert c["A2"]["value"] == 42 and c["B2"]["value"] == 0.01 and c["C2"]["display"] == "3.14" and c["D2"]["value"] == -1.5e-7
    assert c["A3"]["value"] is True and c["B3"]["value"] is False and c["C3"]["value"] == "#DIV/0!" and c["D3"]["value"] == "#N/A"
    assert c["E3"]["type"] == "blank" and c["F3"]["type"] == "blank" and c["G3"]["value"] == "short st"
    assert c["A4"]["display"] == "2023-03-15 12:00:00" and c["B4"]["display"] == "2023-03-15" and c["C4"]["display"] == "25%"


def test_feature_formulas(feat):
    c = cells(feat)
    exp = {"A5": "A2+B2*2", "B5": 'A1&" x"', "C5": "A3=TRUE", "D5": "1/0", "E5": "SUM(A2:D2)", "F5": 'IF(A2>1,"big","small")',
           "G5": "Data!B2", "H5": "SUM(Data!$A$1:$A$3)", "I5": "myName*2", "J5": "IFERROR(1/0,-1)", "K5": "SUM(A:A)",
           "L5": "ROUND(C2,2)", "M5": "SUM({1,2;3,4})", "N5": "SUM(Table1[Qty])", "O5": "$A$2+A$2+$A2", "P5": "#REF!",
           "Q5": "CONCAT(A1,C1)", "A7": "B7*2", "A8": "B8*2", "A9": "B9*2", "B7": "C7:C8*10"}
    assert {k: c[k].get("formula") for k in exp} == exp
    assert c["B5"]["value"] == "Name x" and c["C5"]["value"] is True and c["D5"]["value"] == "#DIV/0!" and c["F5"]["type"] == "str"
    assert c["A8"]["formula_shared_from"] == "A7" and "formula_shared_from" not in c["A7"]
    assert c["B7"]["formula_kind"] == "array" and c["B7"]["formula_range"] == "B7:B8" and c["B8"]["array_from"] == "B7"
    assert "formula" not in c["B8"] and "formulas_not_decompiled" not in feat.data["document"]


def test_feature_sheet_and_workbook_structure(feat):
    d = feat.data["document"]
    s1, s2, s3 = d["sheets"]
    assert [s["name"] for s in d["sheets"]] == ["Sheet1", "Data", "Hidden"] and s3["state"] == "hidden"
    assert s1["merged"] == ["A11:C11"] and s1["hidden_rows"] == ["9"] and s1["hidden_cols"] == ["8-8"] and s1["dimension"] == "A1:Q11"
    assert s1["hyperlinks"] == [{"ref": "A1", "url": "https://example.com/a2t?x=1", "display": "Name", "tooltip": "example site"},
                                {"ref": "C1", "url": "#Data!A1", "display": "inline text"}]
    assert s1["comments"] == [{"ref": "A2", "author": "Matt", "text": "number cell note"},
                              {"ref": "F5", "author": "Reviewer", "text": "IF formula\nsecond line"}]
    assert s1["code_name"] == "Sheet1" and s2["tables"] == ["Table1"]
    assert d["tables"][0] | {} == {"id": 1, "name": "Table1", "ref": "D1:E3", "header_rows": 1, "totals_rows": 0, "source": "worksheet",
                                   "part": "xl/tables/table1.bin", "columns": ["Item", "Qty"]}
    names = {n["name"]: n for n in d["defined_names"]}
    assert names["myName"]["value"] == "Data!$A$1" and names["myName"]["comment"] == "the first data value"
    assert names["_xlnm.Print_Area"] | {} == {"name": "_xlnm.Print_Area", "value": "Sheet1!$A$1:$D$5", "local_sheet": "0", "hidden": False, "builtin": True}
    assert names["_xlfn.CONCAT"]["future_function"] and names["_xlfn.CONCAT"]["hidden"]
    assert d["file_version"]["app"] == "xl" and d["calc"]["full_precision"] and d["calc"]["calc_mode"] == "auto"
    assert d["records"]["xl/worksheets/sheet1.bin"]["BrtShortRk"] == 1 and d["records"]["xl/workbook.bin"]["BrtName"] == 3
    assert feat.summary["title"] == "XLSB feature sample" and feat.summary["cells"] == 56 and feat.summary["formulas"] == 21
    roles = {p["name"]: p.get("role") for p in feat.data["parts"]}
    assert roles["xl/worksheets/sheet1.bin"] == "worksheet" and roles["xl/comments1.bin"] == "comments" and roles["xl/tables/table1.bin"] == "table"
    assert not feat.warnings and not feat.errors


def test_feature_markdown(feat):
    md = render(feat, Options())
    assert "### Sheet: Sheet1" in md and "| 5 | 42.02 `=A2+B2*2`" in md and "### Sheet: Hidden _(hidden)_" in md
    assert "Merged: A11:C11" in md and "comment F5 (Reviewer)" in md and "Data!$A$1" in md and "SUM(Table1[Qty])" in md


def test_encrypted_xlsb_sample_msoffcrypto():
    path = os.path.join(SAMPLES, "office_encrypted", "agile_features.xlsb")
    locked = convert_file(path, Options())
    assert locked.format_id == "ooxml-encrypted" and locked.summary["kind"] == "xlsb"
    rep = convert_file(path, Options(passwords=("wrong", "xlsb-пароль")))
    plain = convert_file(FEAT, Options())
    assert rep.format_id == "xlsb" and rep.data["encryption"]["status"] == "decrypted"
    assert rep.data["document"] == plain.data["document"]
    assert "пароль" not in json.dumps(rep.to_json(Options()), ensure_ascii=False)


def test_encrypted_xlsb_round_trip_standard():
    import encrypt_ooxml as enc
    data = open(FEAT, "rb").read()
    blob = enc.encrypt_standard(data, "pw", 128)
    rep = convert_bytes(blob, "x.xlsb", Options(passwords=("pw",)))
    assert rep.format_id == "xlsb" and cells(rep)["J5"]["formula"] == "IFERROR(1/0,-1)"


def test_real_poi_62815_rk_and_formulas():
    rep = convert_file(os.path.join(REAL, "poi-62815.xlsb"), Options())
    c = cells(rep)
    assert c["A2"]["value"] == 1200455 and c["A3"]["value"] == 0.01 and c["A4"]["value"] == 12004.55 and c["A11"]["value"] == -1071427521
    assert c["A12"]["formula"] == "A10*255" and c["A12"]["value"] == 273214017855 and c["A282"]["formula"] == "A281/300000"
    assert rep.summary["formulas"] == 270 and len(c) == 282  # the BrtCellBlank inside the trailing FRT block is not a cell


def test_real_poi_test_various():
    rep = convert_file(os.path.join(REAL, "poi-testVarious.xlsb"), Options())
    sh = rep.data["document"]["sheets"][0]
    c = cells(rep)
    assert c["B5"]["display"] == "20%" and c["B10"]["display"] == "2017-03-09" and c["B9"]["display"] == "1/4"
    assert c["B13"]["formula"] == "C13*2" and c["B14"]["formula"] == "COS(NA)" and c["B14"]["value"] == "#NAME?"
    assert sh["hyperlinks"] == [{"ref": "B12", "url": "http://tika.apache.org/", "display": None}]
    assert len(sh["comments"]) == 10 and sh["comments"][1] == {"ref": "B11", "author": "Allison, Timothy B.", "text": "Allison, Timothy B.:\ntest comment\n"}


def test_real_calamine_formula_references_match_expected_text():
    rep = convert_file(os.path.join(REAL, "calamine-formula_references.xlsb"), Options())
    c = cells(rep)
    pairs = [(c[f"C{r}"]["value"], "=" + c[f"D{r}"]["formula"]) for r in range(1, 15)]
    assert all(a == b for a, b in pairs) and len(pairs) == 14


def test_real_poi_encrypted_passtika():
    rep = convert_file(os.path.join(REAL, "poi-protected_passtika.xlsb"), Options(passwords=("tika",)))
    assert rep.format_id == "xlsb" and rep.data["encryption"]["method"].startswith("ECMA-376")
    assert cells(rep)["A1"]["value"]


# ---------------------------------------------------------------- decompiler units

def _dec(rgce, rgcb=b"", row=0, col=0, ctx=None):
    return X.decompile(rgce, rgcb, row, col, ctx or X.FormulaContext())


def test_decompile_relative_n_forms_and_whole_rows():
    refn = b"\x2c" + struct.pack("<iH", -1, 0xC000 | (0x3FFF & -2))
    assert _dec(refn, row=5, col=5) == "D5"
    whole_rows = b"\x25" + struct.pack("<IIHH", 2, 4, 0, 0x3FFF)
    assert _dec(whole_rows) == "$3:$5"
    arean = b"\x2d" + struct.pack("<iiHH", 0, 1, 0xC000, 0xC001)
    assert _dec(arean, row=9, col=2) == "C10:D11"


def test_decompile_structured_refs_and_array_constants():
    ctx = X.FormulaContext()
    ctx.tables[3] = {"name": "Sales", "columns": ["Region", "Q1", "Q#2"]}

    def lst(flags, c1, c2):
        return b"\x18\x19" + struct.pack("<HHIHH", 0, flags, 3, c1, c2)
    assert _dec(lst(1 << 2, 0, 0), ctx=ctx) == "Sales[#All]"
    assert _dec(lst(1 | (0x10 << 2), 1, 1), ctx=ctx) == "Sales[@Q1]"
    assert _dec(lst(2 | (0x02 << 2), 0, 1), ctx=ctx) == "Sales[[#Headers],[Region]:[Q1]]"
    assert _dec(lst(1, 2, 2), ctx=ctx) == "Sales[Q'#2]"
    assert _dec(lst(0, 0, 0), ctx=ctx) == "Sales[]"
    arr = struct.pack("<II", 1, 3) + b"\x01" + struct.pack("<H", 2) + "ab".encode("utf-16-le") + b"\x02\x01" + b"\x04\x2a\0\0\0"
    assert _dec(b"\x40" + b"\0" * 14, arr) == '{"ab",TRUE,#N/A}'


def test_decompile_errors_are_reported_with_raw_tokens():
    assert X.formula_text(b"\x03", b"", 0, 0, X.FormulaContext())[1]
    assert X.formula_text(b"\xff", b"", 0, 0, X.FormulaContext())[1] == "ptg 0xFF not supported"
    assert X.formula_text(b"\x24\x00", b"", 0, 0, X.FormulaContext())[1] == "formula truncated"


def test_record_varints():
    big = X.records(b"\xab\x03\x81\x01" + b"x" * 129)
    t, d, off = next(big)
    assert t == 427 and len(d) == 129
    with pytest.raises(X.XlsbError):
        list(X.records(b"\x01\x05ab"))


# ---------------------------------------------------------------- damaged input

def _rezip(mutate):
    src = zipfile.ZipFile(FEAT)
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w") as z:
        for i in src.infolist():
            z.writestr(i.filename, mutate(i.filename, src.read(i.filename)))
    return bio.getvalue()


@pytest.mark.parametrize("part", ["xl/workbook.bin", "xl/worksheets/sheet1.bin", "xl/sharedStrings.bin", "xl/styles.bin", "xl/comments1.bin",
                                  "xl/tables/table1.bin"])
def test_truncated_and_garbled_parts_keep_going(part):
    import random
    rnd = random.Random(part)
    for k in range(25):
        def mut(name, b):
            if name != part:
                return b
            if k % 2:
                return b[:rnd.randrange(len(b))]
            bb = bytearray(b)
            for _ in range(8):
                bb[rnd.randrange(len(bb))] = rnd.randrange(256)
            return bytes(bb)
        rep = convert_bytes(_rezip(mut), "m.xlsb", Options())
        assert rep.format_id == "xlsb"
        render(rep, Options())
        json.dumps(rep.to_json(Options()), default=str)


def test_crosscheck_tool_against_pyxlsb():
    pytest.importorskip("pyxlsb")
    import crosscheck_xlsb as C
    assert C.main(["--no-soffice", FEAT, os.path.join(REAL, "poi-62815.xlsb"), os.path.join(REAL, "calamine-formula_references.xlsb")]) == 0
