import os
import shutil
import struct

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

P = os.path.join(SAMPLES, "sqlite", "shop.sqlite")


def load():
    with open(P, "rb") as f:
        return f.read()


def test_header_and_page_walk():
    data = load()
    rep = convert_bytes(data, P, Options())
    assert rep.format_id == "sqlite"
    h = rep.data["header"]
    assert h["page_size"] == 1024 and h["user_version"] == 7 and h["application_id"] == 0x51305331
    assert h["text_encoding"] == "UTF-8" and h["schema_format"] == 4 and h["size_in_header_valid"]
    pw = rep.data["page_walk"]
    assert pw["page_count_walked"] == len(data) // 1024 == h["database_size_pages"]
    assert pw["freelist_pages_found"] == h["freelist_page_count"] > 0
    assert pw["type_counts"]["leaf table b-tree"] >= 4
    assert rep.stats["coverage_bytes"] == f"{len(data)}/{len(data)}" and not rep.unparsed
    assert not rep.warnings
    # cross-check against sqlite's own pragmas
    pr = rep.data["database"]["pragmas"]
    assert pr["page_count"] == h["database_size_pages"] and pr["freelist_count"] == h["freelist_page_count"]


def test_schema_rows_blobs():
    rep = convert_bytes(load(), P, Options())
    db = rep.data["database"]
    t = {x["name"]: x for x in db["tables"]}
    assert set(t) == {"customer", "order", "kv", "media", "junk"}
    assert t["customer"]["row_count"] == 60 == len(t["customer"]["rows"])
    assert [c["name"] for c in t["customer"]["columns"]] == ["id", "name", "email", "score"]
    assert t["customer"]["columns"][1]["notnull"] and t["customer"]["columns"][0]["pk"] == 1
    assert t["order"]["row_count"] == 200 and t["order"]["foreign_keys"][0]["table"] == "customer"
    assert t["kv"]["without_rowid"] and {r["k"]: r["v"] for r in t["kv"]["rows"]}["pi"] == 3.14159
    assert t["junk"]["row_count"] == 0
    media = t["media"]["rows"]
    assert media[0]["data"]["child_format"] == "png" and rep.children[media[0]["data"]["$blob_child"]].format_id == "png"
    assert media[1]["data"].data == b"\x01\x02\x03"
    assert [i["name"] for i in db["indexes"]] == ["sqlite_autoindex_customer_1", "order_by_customer"]
    assert db["views"][0]["name"] == "big_orders" and db["triggers"][0]["table"] == "order"
    assert db["integrity_check"] == ["ok"]
    md = render(rep, Options())
    assert "CREATE TABLE customer" in md and "user59" in md


def test_row_cap():
    rep = convert_bytes(load(), P, Options(max_table_rows=10))
    t = {x["name"]: x for x in rep.data["database"]["tables"]}
    assert len(t["order"]["rows"]) == 10 and t["order"]["rows_truncated"] and t["order"]["row_count"] == 200
    assert any("only the first 10" in w for w in rep.warnings)


def test_truncated_falls_back_to_page_walk():
    data = load()
    cut = data[:10 * 1024 + 100]
    rep = convert_bytes(cut, "cut.sqlite", Options())
    assert rep.format_id == "sqlite"
    assert any("truncated" in w for w in rep.warnings)
    assert rep.data["page_walk"]["page_count_walked"] == 10
    assert rep.unparsed and rep.unparsed[-1].offset == 10 * 1024
    rep = convert_bytes(data[:60], "tiny.sqlite", Options())
    assert rep.format_id == "sqlite" and rep.summary["valid"] is False


def test_damaged_header_and_garbage():
    data = bytearray(load())
    data[16:18] = struct.pack(">H", 1000)  # invalid page size
    rep = convert_bytes(bytes(data), "bad.sqlite", Options())
    assert rep.format_id == "sqlite"
    assert any("invalid page size" in w for w in rep.warnings)
    assert rep.data["header"]["page_size_valid"] is False
    bad = load()[:100] + b"\xab" * 4096  # header ok, pages garbage
    rep = convert_bytes(bad, "garbage.sqlite", Options())
    assert rep.format_id == "sqlite" and rep.summary["sql_readable"] is False
    assert any("fallback" in w for w in rep.warnings)


def test_wal_side_file_noted(tmp_path):
    p = tmp_path / "w.sqlite"
    shutil.copy(P, p)
    (tmp_path / "w.sqlite-wal").write_bytes(b"\0" * 64)
    rep = convert_bytes(p.read_bytes(), str(p), Options())
    assert rep.data["header"]["side_files"] == {"-wal": 64}
    assert any("WAL file" in w for w in rep.warnings)


def test_page_size_65536_encoding():
    from a2t.formats.sqlite import parse_header
    h = bytearray(load()[:100])
    h[16:18] = b"\x00\x01"
    assert parse_header(bytes(h))["page_size"] == 65536


def test_detection_only_on_magic():
    assert pick(b"SQLite format 2\0" + b"\0" * 200, "x.db").id != "sqlite"
    assert pick(b'{"a": 1}', "x.db").id != "sqlite"
