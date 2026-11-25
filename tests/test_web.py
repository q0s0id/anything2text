import json
import os
import urllib.error
import urllib.request

from conftest import SAMPLES

from a2t.web import serve_in_thread

MID = os.path.join(SAMPLES, "midi", "format0_scale.mid")


def _post(base, q, data):
    req = urllib.request.Request(base + "/convert?" + q, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read())


def test_web_server_roundtrip():
    srv, t = serve_in_thread(port=0, max_bytes=100_000)
    try:
        base = "http://127.0.0.1:%d" % srv.server_address[1]
        with urllib.request.urlopen(base + "/", timeout=10) as r:
            page = r.read().decode()
        assert "drop" in page.lower() and "https://" not in page and "100000" in page
        data = open(MID, "rb").read()
        for fmt in ("md", "json", "html"):
            st, j = _post(base, f"name=format0_scale.mid&format={fmt}", data)
            assert st == 200 and j["format_id"] == "midi" and j["output_format"] == fmt
            assert j["filename"] == f"format0_scale.mid.{fmt}"
            assert "/tmp" not in j["output"] and "a2t-web-" not in j["output"]
        assert json.loads(_post(base, "name=x.mid&format=json&summary_only=1", data)[1]["output"])["data"] == {}
        for q, body, code in (("name=a&format=pdf", data, 400), ("name=a&format=md", b"x" * 100_001, 413)):
            try:
                _post(base, q, body)
                assert False
            except urllib.error.HTTPError as e:
                assert e.code == code
    finally:
        srv.shutdown()
        srv.server_close()
