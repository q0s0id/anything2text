"""Host-side check of packaging/android/app/src/main/python/a2t_android.py (the Android app's server glue).

Runs in a subprocess because a2t_android.start() monkey-patches a2t.web (page + handler) for the whole process."""
import os
import subprocess
import sys
import textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GLUE = os.path.join(ROOT, "packaging", "android", "app", "src", "main", "python")

SCRIPT = textwrap.dedent(r"""
    import json, tempfile, urllib.request, urllib.error
    import a2t_android
    d = tempfile.mkdtemp()
    port = a2t_android.start(d, d, "tok123", 0)
    base = "http://127.0.0.1:%d" % port
    info = json.load(urllib.request.urlopen(base + "/_android/info"))
    assert info["formats"] >= 100 and info["version"], info
    page = urllib.request.urlopen(base + "/").read().decode()
    assert 'name="viewport"' in page and "A2TAndroid" in page and "__MAX__" not in page
    def code(req):
        try:
            return urllib.request.urlopen(req).status
        except urllib.error.HTTPError as e:
            return e.code
    assert code(base + "/_android/shared?t=bad&name=x") == 403
    assert code(urllib.request.Request(base + "/_android/export?t=bad&name=x", data=b"abc", method="POST")) == 403
    r = json.load(urllib.request.urlopen(urllib.request.Request(base + "/_android/export?t=tok123&name=x.md", data=b"hello", method="POST")))
    assert open(d + "/exports/" + r["id"], "rb").read() == b"hello"
    open(d + "/shared/a.bin", "wb").write(b"\x00\x01")
    assert urllib.request.urlopen(base + "/_android/shared?t=tok123&name=a.bin").read() == b"\x00\x01"
    assert code(base + "/_android/shared?t=tok123&name=../../etc/passwd") == 403
    j = json.load(urllib.request.urlopen(urllib.request.Request(base + "/convert?name=a.txt&format=md", data=b"hi there", method="POST")))
    assert j["format_id"] and j["output"]
    print("OK")
""")


def test_android_glue_server():
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([os.path.join(ROOT, "src"), GLUE]))
    p = subprocess.run([sys.executable, "-c", SCRIPT], env=env, capture_output=True, text=True, timeout=120)
    assert p.returncode == 0 and p.stdout.strip() == "OK", p.stdout + p.stderr
