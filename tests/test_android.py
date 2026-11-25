import io
import os
import struct
import zipfile

from conftest import SAMPLES
from a2t.core import Options
from a2t.formats import android
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

D = os.path.join(SAMPLES, "android")


def load(n):
    with open(os.path.join(D, n), "rb") as f:
        return f.read()


def apk():
    return convert_bytes(load("hello.apk"), "hello.apk", Options())


def test_apk_manifest_summary_and_refs():
    r = apk()
    assert r.format_id == "apk" and not r.warnings and not r.errors
    m = r.summary["manifest"]
    assert m["package"] == "com.example.hello" and m["versionCode"] == 42 and m["versionName"] == "1.2.3"
    assert (m["minSdkVersion"], m["targetSdkVersion"], m["compileSdkVersion"]) == (21, 34, 34)
    assert m["permissions"] == ["android.permission.INTERNET", "android.permission.CAMERA"]
    assert m["application"]["label"] == "Hello A2T" and m["application"]["label_ref"] == "@0x7f020000"
    assert m["application"]["icon"] == "res/drawable/icon.png"
    kinds = {c["kind"]: c for c in m["components"]}
    assert set(kinds) == {"activity", "service", "receiver", "provider"}
    assert kinds["activity"]["launcher"] and kinds["activity"]["exported"] is True
    assert kinds["receiver"]["intent_filters"][0]["actions"] == ["android.intent.action.BOOT_COMPLETED"]
    assert kinds["provider"]["authorities"] == "com.example.hello.data"
    assert r.summary["native_abis"] == ["x86_64"]
    md = render(r, Options())
    assert 'android:versionName="1.2.3"' in md and "Components" in md


def test_apk_children_through_registry():
    r = apk()
    det = {c.source.get("path", "").split("!/")[1]: c.format_id for c in r.children}
    assert det["AndroidManifest.xml"] == "axml" and det["classes.dex"] == "dex" and det["resources.arsc"] == "arsc"
    assert det["res/layout/main.xml"] == "axml" and det["res/drawable/icon.png"] == "png"
    assert det["lib/x86_64/liba2t.so"] == "elf"


def test_axml_utf8_typed_values():
    r = convert_bytes(load("main_layout.axml"), "main.xml", Options())
    assert r.format_id == "axml" and not r.warnings
    x = r.data["xml"]
    assert 'android:textSize="16sp"' in x and 'android:textColor="#ff336699"' in x
    assert 'android:text="@0x7f020000"' in x and 'android:enabled="false"' in x
    tv = r.data["tree"]["children"][0]
    assert tv["tag"] == "TextView" and tv["attrs"][0]["type"] == "dimension"


def test_format_value_units():
    assert android.format_value(0x05, (16 << 8) | 1) == "16dp"
    assert android.format_value(0x05, 3 << 8) == "3px"
    assert android.format_value(0x06, (1 << 30) | 0x30) == "50%"
    assert android.format_value(0x12, 0xFFFFFFFF) == "true"
    assert android.format_value(0x10, 0xFFFFFFFF) == "-1"
    assert android.format_value(0x1d, 0x00FF00) == "#00ff00"
    assert android.format_value(0x01, 0) == "@null"


def test_arsc_table():
    r = convert_bytes(load("hello.apk"), "hello.apk", Options())
    ar = next(c for c in r.children if c.format_id == "arsc")
    assert ar.summary["entries"] == 3
    vals = {(e["name"], e["config"]): e["value"] for p in ar.data["packages"] for e in p["entries"]}
    assert vals[("string/app_name", "ru")] == "Привет A2T"
    assert vals[("string/app_name", "default")] == "Hello A2T"


def test_dex_header_and_classes():
    r = convert_bytes(load("hello.dex"), "classes.dex", Options())
    assert r.format_id == "dex" and not r.warnings
    assert r.summary["checksum_ok"] and r.summary["signature_ok"] and r.summary["classes"] == 2
    cl = {c["java"]: c for c in r.data["classes"]}
    ma = cl["com.example.hello.MainActivity"]
    assert ma["superclass"] == "Landroid/app/Activity;" and ma["source_file"] == "MainActivity.java"
    assert [m["signature"] for m in ma["virtual_methods"]] == ["onCreate(Landroid/os/Bundle;)V"]
    u = cl["com.example.hello.Util"]
    assert "add(II)I" in [m["signature"] for m in u["direct_methods"]] and u["instance_fields"][0]["name"] == "counter"
    assert "Landroid/app/Activity;->onCreate(Landroid/os/Bundle;)V" in r.data["method_refs"]


def test_dex_cap_and_damage():
    d = load("hello.dex")
    x = android.parse_dex(d, max_classes=1)
    assert x["counts"]["classes"] == 2 and len(x["classes"]) == 1 and any("capped" in w for w in x["warnings"])
    bad = bytearray(d); bad[200] ^= 0xFF
    r = convert_bytes(bytes(bad), "classes.dex", Options())
    assert r.format_id == "dex" and not r.summary["checksum_ok"] and not r.summary["signature_ok"]
    r = convert_bytes(d[:150], "classes.dex", Options())
    assert r.format_id == "dex" and any("truncated" in w or "overruns" in w for w in r.warnings)
    r = convert_bytes(d[:40], "classes.dex", Options())
    assert r.errors


def test_truncated_axml():
    z = zipfile.ZipFile(io.BytesIO(load("hello.apk")))
    m = z.read("AndroidManifest.xml")
    for cut in (len(m) // 2, 300, 20):
        r = convert_bytes(m[:cut], "AndroidManifest.xml", Options())
        assert r.format_id == "axml"
        assert r.warnings or r.errors
    ax = android.parse_axml(m[:len(m) - 30])
    assert ax["root"]["tag"] == "manifest" and any("not closed" in w or "bad size" in w for w in ax["warnings"])
    try:
        android.parse_axml(b"\x03\x00\x08\x00")
        assert False
    except android.AxmlError:
        pass


def test_signatures_v1_and_block():
    r = apk()
    s = r.summary["signature_schemes"]
    assert s == ["v1 (JAR)", "APK Signature Scheme v2", "APK Signature Scheme v3"]
    sb = r.data["signing"]["signing_block"]
    ids = [p["id"] for p in sb["pairs"]]
    assert ids == ["0x7109871a", "0xf05368c0", "0x42726577"]
    v3 = sb["pairs"][1]["signers"][0]
    assert v3["min_sdk"] == 24 and v3["digests"][0]["algorithm"] == "0x0103"
    assert v3["certificates"][0]["subject"].endswith("CN=A2T Test Signer")
    v1 = r.data["signing"]["v1"]
    assert v1["signature_blocks"][0]["certificates"][0]["serial"] == "012345"
    assert v1["signature_files"][0]["main"]["X-Android-APK-Signed"] == "2, 3"
    assert r.summary["signer_cert_sha256"] == [v3["certificates"][0]["sha256"]]


def _zip(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return b.getvalue()


def test_detection_does_not_steal_zip_formats():
    jar = _zip({"META-INF/MANIFEST.MF": "Manifest-Version: 1.0\n", "a/B.class": b"\xca\xfe\xba\xbe"})
    assert pick(jar, "x.jar").id == "zip"
    assert pick(_zip({"a.txt": "hi"}), "a.zip").id == "zip"
    assert pick(_zip({"DOMDocument.xml": "<DOMDocument/>"}), "x.fla").id != "apk"
    assert pick(load("hello.apk"), "noext").id == "apk"
    # .apk hint without a manifest in the head still gets the APK converter
    assert pick(jar, "weird.apk").id == "apk"
    # APK set: inner APK becomes an apk child
    apks = _zip({"toc.pb": b"x", "splits/base-master.apk": load("hello.apk")})
    r = convert_bytes(apks, "app.apks", Options())
    assert r.format_id == "apk" and r.summary["kind"].startswith("APK set")
    assert any(c.format_id == "apk" for c in r.children)


def test_text_and_other_magic_not_axml():
    assert pick(b"\x03\x00\x08\x00garbage", "x.bin").id != "axml"
    assert pick(b"dex\nhello world, not dex", "x.txt").id != "dex"
