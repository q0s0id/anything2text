import datetime
import hashlib
import io
import os
import plistlib
import struct
import zipfile

import pytest

from conftest import SAMPLES
from a2t.core import Blob, Options
from a2t.formats import macho, plist
from a2t.markdown import render
from a2t.registry import convert_bytes, pick

D = os.path.join(SAMPLES, "ios")


def load(n):
    with open(os.path.join(D, n), "rb") as f:
        return f.read()


def ipa_files():
    z = zipfile.ZipFile(os.path.join(D, "hello.ipa"))
    return {n: z.read(n) for n in z.namelist()}


def rezip(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items():
            z.writestr(n, d)
    return b.getvalue()


APP = "Payload/Hello.app/"

# ----------------------------------------------------------------------------- plists
SAMPLE_VALUES = [
    {"a": 1, "b": [1.5, True, False, b"\x00\x01" * 40, "ü€", "x" * 300], "d": datetime.datetime(2020, 5, 6, 7, 8, 9),
     "big": 2 ** 63 - 1, "neg": -5, "u64": 2 ** 64 - 1, "n": {"k": list(range(40))}, "empty": {}, "ea": [], "es": ""},
    [{"x": [{"y": [{"z": "deep"}]}]}, -1.0e300, 0, 255, 256, 65535, 65536, "日本語テキスト", b""],
    "just a string",
]


@pytest.mark.parametrize("v", SAMPLE_VALUES)
def test_bplist_and_xml_roundtrip_vs_plistlib(v):
    for fmt in (plistlib.FMT_BINARY, plistlib.FMT_XML):
        vv = v if fmt == plistlib.FMT_BINARY or not isinstance(v, dict) else {k: x for k, x in v.items() if k != "u64"}
        b = plistlib.dumps(vv, fmt=fmt)
        r = plist.loads(b)
        assert r["value"] == plistlib.loads(b) and not r["warnings"]
        rep = convert_bytes(b, "x.plist")
        assert rep.format_id == "plist" and not rep.errors and not rep.unparsed
        if fmt == plistlib.FMT_BINARY:
            assert rep.stats["coverage_bytes"] == f"{len(b)}/{len(b)}"
            assert rep.data["trailer"]["num_objects"] == len(r["offsets"])


def test_bplist_uid_and_keyed_archive():
    v = {"$archiver": "NSKeyedArchiver", "$version": 100000, "$top": {"root": plistlib.UID(1)},
         "$objects": ["$null", {"$class": plistlib.UID(2), "name": plistlib.UID(3)}, {"$classname": "Person", "$classes": ["Person", "NSObject"]}, "Ann"]}
    b = plistlib.dumps(v, fmt=plistlib.FMT_BINARY)
    assert plist.loads(b)["value"] == plistlib.loads(b)
    rep = convert_bytes(b, "x.plist")
    assert rep.summary["keyed_archive"]["class_instances"] == {"Person": 1}
    assert rep.data["value"]["$top"]["root"] == {"$uid": 1}


def test_bplist_all_types_handwritten():
    b = load("all_types.bplist")
    rep = convert_bytes(b, "all_types.bplist")
    assert rep.format_id == "plist" and not rep.errors
    v = plist.loads(b)["value"]
    assert v["null"] is None and v["fill"] is plist.FILL and v["true"] is True and v["false"] is False
    assert (v["int8"], v["int16"], v["int32"], v["int64_neg"], v["int128"]) == (200, 40000, 3000000000, -42, 1 << 100)
    assert v["real32"] == 1.5 and v["real64"] == -2.25
    assert v["date"].raw == 813124800.0 and v["date"] == datetime.datetime(2026, 10, 8, 4, 0)
    assert v["data"] == bytes(range(20)) and v["utf16"] == "Привет ✓" and v["ascii"] == "hello"
    assert v["uid"] == plistlib.UID(300) and v["array16"] == list(range(16))
    assert isinstance(v["set"], plist.PSet) and not v["set"].ordered and v["set"] == ["x", "y"]
    assert v["ordset"].ordered and v["ordset"] == ["y", "x"]
    j = rep.data["value"]
    assert j["set"] == {"$set": ["x", "y"]} and j["ordset"] == {"$ordered_set": ["y", "x"]} and j["fill"] == {"$fill": True}
    assert j["date"]["$date"] == "2026-10-08T04:00:00Z" and j["uid"] == {"$uid": 300}
    assert rep.data["unreachable_objects"] == {str(len(plist.loads(b)["offsets"]) - 1): "orphan object"}
    assert any("not reachable" in w for w in rep.warnings)
    assert rep.data["object_kinds"]["utf16"] == 1 and rep.data["object_kinds"]["set"] == 1
    assert not rep.unparsed


def _bplist(objs, top=0, osz=1, rsz=1, extra=b""):
    body, offs = b"bplist00", []
    for o in objs:
        offs.append(len(body)); body += o
    body += extra
    ot = len(body)
    body += b"".join(x.to_bytes(osz, "big") for x in offs)
    return body + bytes(6) + bytes([osz, rsz]) + struct.pack(">QQQ", len(objs), top, ot)


def test_bplist_damage_cases():
    # self-referencing array (cycle), bad ref, unknown marker, gap bytes
    b = _bplist([b"\xa3\x00\x05\x01", b"\x7f"], extra=b"JUNK")
    r = plist.loads(b)
    assert any("cycle" in w for w in r["warnings"]) and any(">= object count" in w for w in r["warnings"])
    rep = convert_bytes(b, "x.plist")
    assert rep.format_id == "plist" and any(u.data == b"JUNK" for u in rep.unparsed)
    # broken trailer -> error, raw bytes kept
    bad = b[:-8] + struct.pack(">Q", 10 ** 6)
    rep = convert_bytes(bad, "x.plist")
    assert rep.format_id == "plist" and rep.errors and isinstance(rep.data["raw"], Blob) and rep.data["raw"].data == bad
    # truncations never crash
    good = plistlib.dumps(SAMPLE_VALUES[0], fmt=plistlib.FMT_BINARY)
    for cut in range(0, len(good), 37):
        rep = convert_bytes(good[:cut], "x.plist")
        assert rep.format_id in ("plist", "generic")
        if rep.format_id == "plist":
            assert rep.errors or rep.warnings or rep.data.get("raw") is not None


def test_xml_plist_details_and_text_plist():
    x = b"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict><key>i</key><integer>0x10</integer><key>d</key><date>2024-02-03T04:05:06Z</date>
<key>data</key><data>AAEC
AwQ=</data><key>dup</key><string>1</string><key>dup</key><string>2</string><key>odd</key><foo/></dict></plist>"""
    rep = convert_bytes(x, "noext")
    assert rep.format_id == "plist" and rep.summary["plist_format"] == "xml"
    v = rep.data["value"]
    assert v["i"] == 16 and v["d"]["$date"] == "2024-02-03T04:05:06Z" and v["data"].data == b"\0\1\2\3\4"
    assert any("duplicate key" in w for w in rep.warnings) and any("unknown plist element" in w for w in rep.warnings)
    assert rep.data["text"].startswith("<?xml")
    # generic XML is not stolen
    assert pick(b"<?xml version='1.0'?><root/>", "a.xml").id == "xml"
    s = '/* c */\n"hello" = "Hel\\"lo\\n";\nbye = "Bye";\n"k" = ( a, "b c", <0aff> );\n'.encode("utf-16")
    rep = convert_bytes(s, "Localizable.strings")
    assert rep.format_id == "plist" and rep.summary["plist_format"] == "text"
    assert rep.data["value"]["hello"] == 'Hel"lo\n' and rep.data["value"]["bye"] == "Bye"
    assert rep.data["value"]["k"][:2] == ["a", "b c"] and rep.data["value"]["k"][2].data == b"\x0a\xff"
    assert pick(s, "notes.txt").id != "plist"


# ----------------------------------------------------------------------------- provisioning
def test_mobileprovision_der_from_ipa():
    mp = ipa_files()[APP + "embedded.mobileprovision"]
    rep = convert_bytes(mp, "embedded.mobileprovision")
    assert rep.format_id == "mobileprovision" and not rep.errors and not rep.warnings
    s = rep.summary
    assert s["name"] == "A2T Hello Development" and s["type"] == "development" and s["team_ids"] == ["ABCDE12345"]
    assert s["application_identifier"] == "ABCDE12345.com.example.hello" and s["bundle_id"] == "com.example.hello"
    assert s["devices"] == 3 and s["get_task_allow"] is True and s["aps_environment"] == "development"
    assert s["expiration_date"] == "2027-11-25T12:00:00Z" and s["valid_days"] == 365
    assert s["developer_certificates"][0]["subject"].startswith("UID=ABCDE12345.dev, CN=Apple Development: A2T Tester")
    assert s["entitlements"]["keychain-access-groups"] == ["ABCDE12345.*"]
    cms = rep.data["cms"]
    assert cms["digest_algorithms"] == ["sha256"] and not cms["detached"] and len(cms["certificates"]) == 2
    attrs = {a["name"]: a for a in cms["signer_infos"][0]["signed_attributes"]}
    assert attrs["contentType"]["value"] == "data" and len(attrs["messageDigest"]["value"]) == 64
    assert rep.data["plist_text"].startswith("<?xml") and rep.data["asn1_tree"]["tag"] == "SEQUENCE"
    assert "Provisioning profile" in render(rep, Options())


def test_mobileprovision_ber_indefinite_and_damage():
    b = load("embedded_ber.mobileprovision")
    assert b[1] == 0x80  # indefinite length
    rep = convert_bytes(b, "x.mobileprovision")
    assert rep.format_id == "mobileprovision" and rep.summary["cms"]["ber_indefinite_lengths"] is True
    assert rep.summary["team_name"] == "A2T Test Team" and rep.summary["devices"] == 3
    for cut in (10, 100, len(b) // 2, len(b) - 3):
        r = convert_bytes(b[:cut], "x.mobileprovision")
        assert r.format_id == "mobileprovision" and r.errors and r.data["raw"].data == b[:cut]


# ----------------------------------------------------------------------------- Mach-O
def _slices(rep):
    return {c.summary["arch"]: c for c in rep.children}


def test_macho_fat_thin_load_commands():
    rep = convert_bytes(load("Hello.macho"), "Hello")
    assert rep.format_id == "macho" and rep.summary["kind"] == "fat (universal)" and rep.summary["archs"] == ["armv7", "arm64"]
    assert [s["offset"] for s in rep.summary["slices"]] == [16384, 32768]
    sl = _slices(rep)
    a = sl["arm64"]
    assert not a.errors and not a.warnings
    s = a.summary
    assert (s["platform"], s["minos"], s["sdk"], s["filetype"]) == ("iOS", "15.0.0", "17.0.0", "EXECUTE")
    assert s["entryoff"] == 1264 and "PIE" in s["flags"] and s["rpaths"] == ["@executable_path/Frameworks"]
    assert s["dylibs"][2:] == ["@rpath/A2TKit.framework/A2TKit", "/System/Library/Frameworks/UIKit.framework/UIKit"]
    lcs = {lc["cmd"]: lc for lc in a.data["load_commands"]}
    assert {"SEGMENT_64", "DYLD_CHAINED_FIXUPS", "DYLD_EXPORTS_TRIE", "SYMTAB", "DYSYMTAB", "LOAD_DYLINKER", "UUID", "BUILD_VERSION",
            "SOURCE_VERSION", "MAIN", "ENCRYPTION_INFO_64", "LOAD_DYLIB", "LOAD_WEAK_DYLIB", "RPATH", "FUNCTION_STARTS",
            "DATA_IN_CODE", "CODE_SIGNATURE"} <= set(lcs)
    assert lcs["BUILD_VERSION"]["tools"] == [{"tool": "ld", "version": "956.0.0"}]
    assert [i["name"] for i in lcs["DYLD_CHAINED_FIXUPS"]["decoded"]["imports"]] == ["_printf", "_objc_msgSend"]
    assert lcs["DYLD_CHAINED_FIXUPS"]["decoded"]["segments"][2]["pointer_format"] == 6
    assert sorted(x["name"] for x in lcs["DYLD_EXPORTS_TRIE"]["exports"]["symbols"]) == ["__mh_execute_header", "_main"]
    assert lcs["FUNCTION_STARTS"]["function_starts"] == ["0x1000004f0", "0x100000500", "0x100000510"]
    syms = {x["name"]: x for x in a.data["symbols"]}
    assert syms["_printf"]["library"] == "/usr/lib/libSystem.B.dylib" and syms["_main"]["external"] and syms["_helper"]["type"] == "SECT"
    assert a.data["indirect_symbols"] == ["_printf", "_objc_msgSend"]
    cs = [x for seg in a.data["segments"] for x in seg["sections"] if x["sectname"] == "__cstring"][0]
    assert cs["strings"] == ["Hello, A2T!", "%s %d", "com.example.hello"]
    assert all(u.data.strip(b"\0") == b"" for u in a.unparsed)  # only padding left
    v7 = sl["armv7"]
    assert v7.summary["bits"] == 32 and v7.summary["entry_pc"] == "0x4420" and v7.summary["encrypted"] is True
    assert any("FairPlay-encrypted" in w for w in v7.warnings)
    di = [lc for lc in v7.data["load_commands"] if lc["cmd"] == "DYLD_INFO_ONLY"][0]["decoded"]
    assert di["bind"]["symbols"][0]["name"] == "_printf" and di["lazy_bind"]["symbols"][0]["library"] == "/usr/lib/libobjc.A.dylib"
    md = render(rep, Options())
    assert "Fat architectures" in md and "DYLD_CHAINED_FIXUPS" in md


def test_code_signature_superblob():
    rep = convert_bytes(load("Hello.macho"), "Hello")
    a = _slices(rep)["arm64"]
    cs = a.summary["code_signature"]
    assert cs["identifier"] == "com.example.hello" and cs["team_id"] == "ABCDE12345" and not cs["adhoc"]
    assert cs["hash_types"] == ["sha1", "sha256"] and cs["code_hashes_ok"]
    assert cs["special_slots_ok"] == {"Requirements": True, "Entitlements": True, "DER Entitlements": True}
    assert cs["requirements"]["designated"] == ('identifier "com.example.hello" and (anchor apple generic and (certificate leaf[subject.CN] = '
                                                '"Apple Development: A2T Tester (ABCDE12345)" and certificate 1[field.1.2.840.113635.100.6.2.1] /* exists */))')
    sig = [lc for lc in a.data["load_commands"] if lc["cmd"] == "CODE_SIGNATURE"][0]["signature"]
    blobs = {b["slot"]: b for b in sig["blobs"]}
    assert blobs["Entitlements"]["entitlements"] == blobs["DER Entitlements"]["entitlements"] == cs["entitlements"]
    cd1, cd2 = blobs["CodeDirectory"]["code_directory"], blobs["AlternateCodeDirectory #0"]["code_directory"]
    assert cd1["version"] == "0x20400" and cd1["page_size"] == 4096 and cd1["exec_seg_flags"] == ["main_binary"]
    assert cd1["special_slot_names"] == {"-1": "Info.plist", "-2": "Requirements", "-3": "CodeResources", "-5": "Entitlements", "-7": "DER Entitlements"}
    cms = blobs["CMS Signature"]["cms"]
    assert cms["detached"] and [c["subject"].split(", ")[1] for c in cms["certificates"]][0] == "CN=Apple Development: A2T Tester (ABCDE12345)"
    attrs = {x["name"].split(" ")[0]: x for x in cms["signer_infos"][0]["signed_attributes"]}
    hashes = [h.data.hex() for h in attrs["appleCodeSigningHashAgility"]["value"]["cdhashes"]]
    assert hashes == [cd1["cdhash"], cd2["cdhash"]]
    assert attrs["appleCodeSigningHashAgilityV2"]["value"][0]["algorithm"] == "sha256"
    # tamper with one code byte: page hash mismatch reported, nothing crashes
    d = bytearray(load("Hello.macho"))
    d[32768 + 1270] ^= 0xFF
    r2 = convert_bytes(bytes(d), "Hello")
    a2 = _slices(r2)["arm64"]
    assert a2.summary["code_signature"]["code_hashes_ok"] is False and r2.summary["code_hashes_ok"] is False
    assert any("code page hashes do not match" in w for w in a2.warnings)


def test_fat64_ppc_and_adhoc():
    rep = convert_bytes(load("hello_fat64.macho"), "x")
    assert rep.format_id == "macho" and rep.summary["kind"].startswith("fat64") and rep.summary["archs"] == ["x86_64", "arm64"]
    sl = _slices(rep)
    assert "code_signature" not in sl["x86_64"].summary and sl["arm64"].summary["code_signature"]["adhoc"] is True
    assert sl["arm64"].summary["code_signature"]["cms_signers"] == []
    p = convert_bytes(load("hello_ppc.macho"), "x")
    assert p.summary["arch"] == "ppc" and p.summary["endian"] == "big" and p.summary["entry_pc"] == "0x4430"
    assert [s["name"] for s in p.data["symbols"]][:3] == ["_helper", "__mh_execute_header", "_main"]


def test_macho_truncation_and_corruption_keep_bytes():
    fat = load("Hello.macho")
    thin = fat[32768:32768 + 14000]
    for cut in (4, 20, 31, 100, 600, 1500, 5000, 9000, 12000, len(thin) - 100):
        r = convert_bytes(thin[:cut], "x.dylib")
        assert r.format_id == "macho"
        if r.errors:
            assert r.data["raw"].data == thin[:cut]
        else:
            assert r.warnings  # something reported as out of range / truncated
    for cut in (8, 30, 20000, 40000):
        r = convert_bytes(fat[:cut], "x")
        assert r.format_id == "macho" and (r.warnings or r.errors)
    bad = bytearray(thin)
    struct.pack_into("<I", bad, 32 + 4, 3)  # first load command: cmdsize 3
    r = convert_bytes(bytes(bad), "x")
    assert r.format_id == "macho" and any("bad cmdsize" in w for w in r.warnings)


def test_java_class_is_not_macho():
    cls = b"\xca\xfe\xba\xbe\x00\x00\x00\x34" + b"\x00\x10" + bytes(60)
    assert macho.sniff_macho(cls) == 0.0
    assert pick(cls, "A.class").id != "macho"
    assert pick(load("Hello.macho")[:64] + bytes(100), "noext").id == "macho"


# ----------------------------------------------------------------------------- IPA
def test_ipa_end_to_end():
    rep = convert_bytes(load("hello.ipa"), "hello.ipa")
    assert rep.format_id == "ipa" and not rep.errors and not rep.warnings
    s = rep.summary
    i = s["info"]
    assert (i["bundle_id"], i["display_name"], i["version"], i["build"], i["minimum_os"]) == ("com.example.hello", "Hello A2T", "1.2.3", "45", "15.0")
    assert i["device_family"] == ["iPhone/iPod touch", "iPad"] and i["url_schemes"] == ["hello", "a2t"]
    assert i["permissions"]["NSCameraUsageDescription"] == "Scan QR codes" and i["queried_schemes"] == ["fb", "twitter"]
    e = s["executable"]
    assert e["archs"] == ["armv7", "arm64"] and e["encrypted"] and e["signed_slices"] == "2/2"
    assert e["special_slots_ok"] == {"Requirements": True, "Entitlements": True, "DER Entitlements": True, "Info.plist": True, "CodeResources": True}
    assert s["provisioning"]["type"] == "development" and s["provisioning"]["devices"] == 3
    assert s["code_resources"]["files2_hash_ok"] == 7 and not s["code_resources"]["files2_hash_mismatch"]
    assert all(c["ok"] for c in s["consistency"]) and len(s["consistency"]) == 7
    nb = {b["bundle"]: b for b in s["nested_bundles"]}
    assert nb["Frameworks/A2TKit.framework"]["install_name"] == "@rpath/A2TKit.framework/A2TKit" and nb["Frameworks/A2TKit.framework"]["adhoc"]
    assert nb["PlugIns/Widget.appex"]["extension_point"] == "com.apple.widgetkit-extension"
    assert s["itunes_metadata"]["itemName"] == "Hello A2T"
    det = {c.source["path"].split("!/")[1]: c.format_id for c in rep.children}
    assert det[APP + "Info.plist"] == "plist" and det[APP + "Hello"] == "macho" and det[APP + "embedded.mobileprovision"] == "mobileprovision"
    assert det[APP + "_CodeSignature/CodeResources"] == "plist" and det[APP + "en.lproj/Localizable.strings"] == "plist"
    assert det["iTunesArtwork"] == "png" and det[APP + "PlugIns/Widget.appex/Widget"] == "macho"
    md = render(rep, Options())
    assert "Info.plist" in md and "com.apple.widgetkit-extension" in md
    rep.to_json(Options(blob_mode="summary"))


def test_ipa_tampered_and_detection():
    f = ipa_files()
    info = plistlib.loads(f[APP + "Info.plist"])
    info["CFBundleIdentifier"] = "com.evil.hello"
    f[APP + "Info.plist"] = plistlib.dumps(info, fmt=plistlib.FMT_BINARY)
    f[APP + "AppIcon60x60@2x.png"] += b"x"
    rep = convert_bytes(rezip(f), "t.ipa")
    assert rep.format_id == "ipa"
    bad = {c["check"] for c in rep.summary["consistency"] if not c["ok"]}
    assert bad == {"profile application-identifier matches bundle id", "code signature identifier == bundle id", "CodeDirectory Info.plist hash"}
    assert rep.summary["code_resources"]["files2_hash_mismatch"] == ["AppIcon60x60@2x.png"]
    assert any("Info.plist hash mismatch" in w for w in rep.summary["executable"]["warnings"])
    # detection: IPA without .ipa extension, plain zip / apk unaffected
    assert pick(load("hello.ipa"), "noext").id == "ipa"
    assert pick(rezip({"a.txt": b"hi"}), "a.zip").id == "zip"
    assert pick(rezip({"Payload/": b""}), "weird.ipa").id == "ipa"
    r = convert_bytes(rezip({"Payload/readme.txt": b"hi"}), "weird.ipa")
    assert r.format_id == "ipa" and any("no Payload/<name>.app/" in w for w in r.warnings)
    # broken executable inside the IPA: package report still complete
    f = ipa_files()
    f[APP + "Hello"] = f[APP + "Hello"][:5000]
    r = convert_bytes(rezip(f), "t.ipa")
    assert r.format_id == "ipa" and not r.errors and len(r.children) == 12
    assert r.summary["executable"]["warnings"]
