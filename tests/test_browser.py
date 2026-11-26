"""Browser profile/cache binaries: mozLz4, Chromium blockfile index/data_N, Simple Cache entries, Firefox cache2,
Chrome JSON profile files without extension; lz4 (python-lz4) cross-check when the dev venv is present."""
import glob
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from a2t.markdown import render  # noqa: E402
from a2t.registry import convert_bytes, convert_file  # noqa: E402
import gen_browser_samples as G  # noqa: E402

S = os.path.join(ROOT, "tests", "samples", "browser")
DEVPY = os.environ.get("A2T_DEVVENV_PYTHON", "/workspace/a2t-devvenv/bin/python")


def conv(name):
    return convert_file(os.path.join(S, name))


def test_samples_reproducible():
    for n, b in G.files().items():
        assert open(os.path.join(S, n), "rb").read() == b, n


def test_mozlz4_with_matches_and_literals():
    r = conv("sessionstore.jsonlz4")
    assert r.format_id == "mozlz4" and not r.errors and not r.unparsed
    ch = r.children[0]
    assert ch.format_id == "json" and ch.source["path"].endswith("sessionstore.json")
    assert json.loads(G.session()[1])["windows"][0]["tabs"][1]["url"] == "https://q0id.com/editor"
    s = conv("search.json.mozlz4")
    assert s.children[0].source["path"].endswith("!/search.json") and s.summary["json_top_keys"] == ["version", "engines", "metaData"]
    bad = convert_bytes(b"mozLz40\0" + b"\xff\xff\xff\x7f" + b"\x00" * 8, "x.jsonlz4")
    assert bad.format_id == "mozlz4" and bad.errors


def test_chrome_json_profile_files():
    assert conv("Local State").format_id == "json" and conv("Preferences").format_id == "json"


def test_chromium_index_and_block_files():
    r = conv("chromium_cache/index")
    assert r.format_id == "chromium_blockfile" and not r.errors
    assert r.summary["used_buckets"] == 2 and r.data["used_buckets"][0]["bucket"] == 17
    assert r.data["used_buckets"][0]["file"] == "data_1" and r.data["header"]["lru"]["heads"][0]["file_type"] == "rankings"
    d = conv("chromium_cache/data_1")
    e = d.data["entries"]
    assert [x["key"] for x in e] == ["1/0/_dk_https://q0id.com https://q0id.com https://q0id.com/logo.png", "https://q0id.com/app.js"]
    assert e[0]["data_size"][:2] == [310, 1500] and e[0]["data_addr"][1]["file"] == "f_000005"
    assert e[1]["creation_time"] == "2024-01-17T21:21:00Z"
    assert "https://q0id.com/app.js" in render(d)
    z = conv("chromium_cache/data_0")
    assert z.summary["used_blocks"] == 2 and z.data["header"]["entry_size"] == 36


def test_simple_cache_entry():
    r = conv("simple_cache/0123456789abcdef_0")
    assert r.format_id == "chromium_simple_cache" and not r.errors and not r.unparsed
    assert r.data["key"].endswith("/style.css") and [s["size"] for s in r.data["streams"]] == [24, 40]
    assert r.data["eof_records"][0]["has_key_sha256"] and r.data["eof_records"][0]["key_sha256"]
    assert "#ff8800" in json.dumps(r.children[0].to_json())


def test_firefox_cache2_entry():
    p = glob.glob(os.path.join(S, "cache2", "entries", "*"))[0]
    r = convert_file(p)
    assert r.format_id == "firefox_cache2" and not r.errors
    assert r.data["key"] == "a,:https://q0id.com/index.html" and r.data["fetch_count"] == 4 and r.data["version"] == 3
    assert dict(r.data["elements"])["net-response-time-onstart"] == "120"
    assert r.children[0].format_id == "compressed" and "Content-Encoding: gzip" in render(r)


def test_lz4_crosscheck_with_python_lz4():
    if not os.path.exists(DEVPY) or subprocess.run([DEVPY, "-c", "import lz4.block"], capture_output=True).returncode:
        pytest.skip("python-lz4 not available in the dev venv")
    code = ("import lz4.block, json, random, struct, sys\n"
            "r = random.Random(5); out = []\n"
            "for i in range(40):\n"
            "  js = json.dumps({'tabs': [{'url': 'https://q0id.com/%d' % r.randrange(50), 'title': 'x' * r.randrange(300)} for _ in range(r.randrange(1, 60))]}).encode()\n"
            "  out.append((b'mozLz40\\0' + struct.pack('<I', len(js)) + lz4.block.compress(js, store_size=False, mode=r.choice(['default', 'high_compression']))).hex())\n"
            "print(json.dumps(out))\n")
    blobs = json.loads(subprocess.run([DEVPY, "-c", code], capture_output=True, text=True, check=True).stdout)
    for h in blobs:
        r = convert_bytes(bytes.fromhex(h), "sessionstore.jsonlz4")
        assert not r.errors and r.children[0].format_id == "json" and r.children[0].summary["valid"]
