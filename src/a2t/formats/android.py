"""Android: APK/AAB/APKS packages, binary XML (AXML), resources.arsc, DEX.

APK = ZIP with AndroidManifest.xml. The package report keeps every ZIP entry as a child (same
as the ZIP converter: AXML/arsc/DEX/images/.so go through the registry), and adds:
- manifest summary (package, versionCode/Name, min/target/compile SDK, permissions, components
  with intent filters, application label/icon) with @0x7f... references resolved against
  resources.arsc where possible;
- v1 JAR signature (META-INF MANIFEST.MF / *.SF parsed, *.RSA/*.DSA/*.EC PKCS#7: certificate
  subject/issuer/serial via a minimal DER walker + sha256);
- APK Signing Block (magic "APK Sig Block 42" before the central directory): every ID-value pair,
  v2 / v3 / v3.1 signers (digest algorithm ids, certificate sha256 + subject, min/max SDK).
AXML: string pool (UTF-8/UTF-16), resource map, namespaces, elements, typed attributes
(rendered as XML text + structured tree). Attribute names missing from the pool are named
from the resource map (android:attr ids).
resources.arsc: global string pool, packages, type specs, types with configs, entries (simple
values and bags). Entry listing is capped (MAX_ARSC_ENTRIES, counts exact).
DEX: header (adler32 + sha1 verified), map list, string/type/proto/field/method ids, class defs
with superclass, interfaces, access flags, source file, fields and methods with signatures.
Listing caps: MAX_DEX_CLASSES classes / MAX_DEX_STRINGS strings in the output (counts always
exact); override with env A2T_DEX_MAX_CLASSES / A2T_DEX_MAX_STRINGS. No bytecode disassembly.
"""
from __future__ import annotations

import hashlib
import os
import struct
import zlib

from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register

MAX_DEX_CLASSES = int(os.environ.get("A2T_DEX_MAX_CLASSES", "2000"))
MAX_DEX_STRINGS = int(os.environ.get("A2T_DEX_MAX_STRINGS", "5000"))
MAX_ARSC_ENTRIES = int(os.environ.get("A2T_ARSC_MAX_ENTRIES", "5000"))
MAX_AXML_NODES = 200000

ANDROID_NS = "http://schemas.android.com/apk/res/android"
# android:attr resource ids (public.xml), used when a stripped manifest has empty attribute names
ANDROID_ATTRS = {
    0x01010000: "theme", 0x01010001: "label", 0x01010002: "icon", 0x01010003: "name", 0x01010006: "permission",
    0x0101000e: "enabled", 0x0101000f: "debuggable", 0x01010010: "exported", 0x01010011: "process",
    0x01010012: "taskAffinity", 0x01010018: "authorities", 0x0101001d: "launchMode", 0x0101001e: "screenOrientation",
    0x0101001f: "configChanges", 0x01010020: "description", 0x01010024: "value", 0x01010025: "resource",
    0x01010026: "mimeType", 0x01010027: "scheme", 0x01010028: "host", 0x01010029: "port", 0x0101002a: "path",
    0x0101002b: "pathPrefix", 0x0101002c: "pathPattern", 0x01010095: "textSize", 0x01010098: "textColor",
    0x010100af: "gravity", 0x010100b3: "layout_gravity", 0x010100c4: "orientation", 0x010100d0: "id",
    0x010100d4: "background", 0x010100f4: "layout_width", 0x010100f5: "layout_height", 0x0101014f: "text",
    0x0101020c: "minSdkVersion", 0x0101021b: "versionCode", 0x0101021c: "versionName", 0x01010270: "targetSdkVersion",
    0x01010271: "maxSdkVersion", 0x01010280: "allowBackup", 0x0101028e: "required", 0x010102b7: "installLocation",
    0x010102d3: "hardwareAccelerated", 0x010103af: "supportsRtl", 0x010104ea: "extractNativeLibs",
    0x010104eb: "fullBackupContent", 0x010104ec: "usesCleartextTraffic", 0x0101052c: "roundIcon",
    0x01010572: "compileSdkVersion", 0x01010573: "compileSdkVersionCodename", 0x0101057a: "appComponentFactory",
}

RES_TYPES = {0x0000: "NULL", 0x0001: "STRING_POOL", 0x0002: "TABLE", 0x0003: "XML", 0x0100: "XML_START_NAMESPACE",
             0x0101: "XML_END_NAMESPACE", 0x0102: "XML_START_ELEMENT", 0x0103: "XML_END_ELEMENT", 0x0104: "XML_CDATA",
             0x0180: "XML_RESOURCE_MAP", 0x0200: "TABLE_PACKAGE", 0x0201: "TABLE_TYPE", 0x0202: "TABLE_TYPE_SPEC",
             0x0203: "TABLE_LIBRARY", 0x0204: "TABLE_OVERLAYABLE", 0x0205: "TABLE_OVERLAYABLE_POLICY", 0x0206: "TABLE_STAGED_ALIAS"}
VAL_TYPES = {0x00: "null", 0x01: "reference", 0x02: "attribute", 0x03: "string", 0x04: "float", 0x05: "dimension",
             0x06: "fraction", 0x07: "dynamic_reference", 0x08: "dynamic_attribute", 0x10: "int_dec", 0x11: "int_hex",
             0x12: "boolean", 0x1c: "color_argb8", 0x1d: "color_rgb8", 0x1e: "color_argb4", 0x1f: "color_rgb4"}
DIM_UNITS = ["px", "dp", "sp", "pt", "in", "mm"]
FRAC_UNITS = ["%", "%p"]
RADIX = [1.0 / 256, 1.0 / 32768, 1.0 / 8388608, 1.0 / 2147483648]


class AxmlError(ValueError):
    pass


# ---------------------------------------------------------------------------------- string pool
def parse_string_pool(d: bytes, off: int) -> dict:
    typ, hsz, size = struct.unpack_from("<HHI", d, off)
    if typ != 0x0001:
        raise AxmlError(f"expected string pool at {off}, got chunk 0x{typ:04x}")
    if off + size > len(d) or size < 28:
        raise AxmlError(f"string pool at {off} overruns data (size {size})")
    count, scount, flags, sstart, ystart = struct.unpack_from("<IIIII", d, off + 8)
    utf8 = bool(flags & 0x100)
    end = off + size
    if off + hsz + 4 * (count + scount) > end:
        raise AxmlError("string pool offset table overruns chunk")
    offs = struct.unpack_from(f"<{count}I", d, off + hsz)
    base = off + sstart
    strings, bad = [], 0
    for o in offs:
        p = base + o
        try:
            if utf8:
                n = d[p]; p += 1
                if n & 0x80:
                    p += 1
                n = d[p]; p += 1
                if n & 0x80:
                    n = ((n & 0x7F) << 8) | d[p]; p += 1
                if p + n > end:
                    raise IndexError
                strings.append(d[p:p + n].decode("utf-8", "replace"))
            else:
                n = struct.unpack_from("<H", d, p)[0]; p += 2
                if n & 0x8000:
                    n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", d, p)[0]; p += 2
                if p + 2 * n > end:
                    raise IndexError
                strings.append(d[p:p + 2 * n].decode("utf-16-le", "replace"))
        except (IndexError, struct.error):
            strings.append(None); bad += 1
    return {"offset": off, "size": size, "count": count, "style_count": scount, "utf8": utf8,
            "sorted": bool(flags & 1), "strings": strings, "bad_strings": bad}


def _s(pool, i):
    if i == 0xFFFFFFFF or pool is None or i >= len(pool):
        return None
    return pool[i]


def format_value(dtype: int, data: int, pool=None) -> str:
    sd = data - (1 << 32) if data & 0x80000000 else data
    if dtype == 0x03:
        s = _s(pool, data)
        return s if s is not None else f"<string #{data}>"
    if dtype == 0x01:
        return "@null" if data == 0 else f"@0x{data:08x}"
    if dtype == 0x07:
        return f"@dyn/0x{data:08x}"
    if dtype in (0x02, 0x08):
        return f"?0x{data:08x}"
    if dtype == 0x12:
        return "true" if data else "false"
    if dtype == 0x10:
        return str(sd)
    if dtype == 0x11:
        return f"0x{data:x}"
    if dtype == 0x04:
        return repr(struct.unpack("<f", struct.pack("<I", data))[0])
    if dtype in (0x05, 0x06):
        v = (sd & ~0xFF) * RADIX[(data >> 4) & 3]
        v = round(v, 6)
        txt = f"{v:g}"
        if dtype == 0x05:
            u = data & 0xF
            return txt + (DIM_UNITS[u] if u < len(DIM_UNITS) else f"(unit{u})")
        u = data & 0xF
        return f"{round(v * 100, 4):g}" + (FRAC_UNITS[u] if u < 2 else f"(unit{u})")
    if dtype in (0x1c, 0x1d):
        return f"#{data:08x}" if dtype == 0x1c else f"#{data & 0xFFFFFF:06x}"
    if dtype in (0x1e, 0x1f):
        return f"#{data:08x}"
    if dtype == 0x00:
        return "@empty" if data == 1 else "@undefined"
    return f"(type 0x{dtype:02x}) 0x{data:08x}"


def _xml_esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


# ---------------------------------------------------------------------------------- AXML
def parse_axml(d: bytes) -> dict:
    if len(d) < 8:
        raise AxmlError("too short for an AXML header")
    typ, hsz, size = struct.unpack_from("<HHI", d, 0)
    if typ != 0x0003:
        raise AxmlError(f"not binary XML (chunk type 0x{typ:04x})")
    warnings = []
    end = len(d)
    if size != len(d):
        warnings.append(f"header size {size} != data length {len(d)}")
        end = min(size, len(d)) if size >= 8 else len(d)
    pool, resmap, chunks = None, [], []
    root = {"children": []}
    stack = [root]
    nsmap = {}      # uri -> prefix
    pending_ns = []
    xml_lines = ['<?xml version="1.0" encoding="utf-8"?>']
    p = hsz
    nodes = 0
    while p + 8 <= end:
        ct, ch, cs = struct.unpack_from("<HHI", d, p)
        if cs < 8 or p + cs > end:
            warnings.append(f"chunk 0x{ct:04x} at {p} has bad size {cs} (data ends at {end}); stopped")
            break
        chunks.append({"offset": p, "type": RES_TYPES.get(ct, f"0x{ct:04x}"), "size": cs})
        try:
            if ct == 0x0001:
                sp = parse_string_pool(d, p)
                pool = sp["strings"]
                if sp["bad_strings"]:
                    warnings.append(f"{sp['bad_strings']} string(s) in pool could not be read")
            elif ct == 0x0180:
                resmap = list(struct.unpack_from(f"<{(cs - ch) // 4}I", d, p + ch))
            elif ct in (0x0100, 0x0101):
                line = struct.unpack_from("<I", d, p + 8)[0]
                pfx, uri = struct.unpack_from("<II", d, p + ch)
                if ct == 0x0100:
                    nsmap[_s(pool, uri)] = _s(pool, pfx)
                    pending_ns.append((_s(pool, pfx), _s(pool, uri)))
            elif ct == 0x0102:
                nodes += 1
                if nodes > MAX_AXML_NODES:
                    warnings.append("node limit reached"); break
                line = struct.unpack_from("<I", d, p + 8)[0]
                ns, name, astart, asize, acount, idi, cli, sti = struct.unpack_from("<IIHHHHHH", d, p + ch)
                tag = _s(pool, name) or f"#{name}"
                el = {"tag": tag, "line": line, "attrs": [], "children": []}
                if ns != 0xFFFFFFFF:
                    el["ns"] = _s(pool, ns)
                if pending_ns:
                    el["xmlns"] = {(k or ""): v for k, v in pending_ns}
                ab = p + ch + astart
                for i in range(acount):
                    q = ab + i * asize
                    if q + 20 > p + cs:
                        warnings.append(f"attribute {i} of <{tag}> overruns its chunk"); break
                    ans, an, araw, vsz, _r, vt, vd = struct.unpack_from("<IIIHBBI", d, q)
                    aname = _s(pool, an)
                    rid = resmap[an] if an < len(resmap) else None
                    if not aname and rid is not None:
                        aname = ANDROID_ATTRS.get(rid, f"attr_0x{rid:08x}")
                    a = {"name": aname or f"#{an}", "type": VAL_TYPES.get(vt, f"0x{vt:02x}"),
                         "data": vd, "value": format_value(vt, vd, pool)}
                    if ans != 0xFFFFFFFF:
                        a["ns"] = _s(pool, ans)
                    if rid is not None:
                        a["resource_id"] = f"0x{rid:08x}"
                    if araw != 0xFFFFFFFF:
                        a["raw"] = _s(pool, araw)
                        if vt != 0x03 and a["raw"] is not None:
                            a["value"] = a["raw"]
                    el["attrs"].append(a)
                stack[-1]["children"].append(el)
                stack.append(el)
                ind = "  " * (len(stack) - 2)
                parts = [_qual(tag, el.get("ns"), nsmap)]
                for k, v in pending_ns:
                    parts.append(f'xmlns{":" + k if k else ""}="{_xml_esc(v or "")}"')
                for a in el["attrs"]:
                    parts.append(f'{_qual(a["name"], a.get("ns"), nsmap)}="{_xml_esc(str(a["value"]))}"')
                pending_ns = []
                xml_lines.append(ind + "<" + " ".join(parts) + ">")
            elif ct == 0x0103:
                ns, name = struct.unpack_from("<II", d, p + ch)
                tag = _s(pool, name) or f"#{name}"
                if len(stack) > 1:
                    if stack[-1]["tag"] != tag:
                        warnings.append(f"end tag </{tag}> does not match <{stack[-1]['tag']}>")
                    el = stack.pop()
                    ind = "  " * (len(stack) - 1)
                    if xml_lines[-1].endswith(">") and xml_lines[-1].lstrip().startswith("<" + _qual(el["tag"], el.get("ns"), nsmap)) and not el["children"] and "text" not in el:
                        xml_lines[-1] = xml_lines[-1][:-1] + " />"
                    else:
                        xml_lines.append(ind + f"</{_qual(el['tag'], el.get('ns'), nsmap)}>")
                else:
                    warnings.append(f"unbalanced end tag </{tag}>")
            elif ct == 0x0104:
                di = struct.unpack_from("<I", d, p + ch)[0]
                txt = _s(pool, di) or ""
                stack[-1]["text"] = stack[-1].get("text", "") + txt
                xml_lines.append("  " * (len(stack) - 1) + _xml_esc(txt))
        except (struct.error, IndexError) as e:
            warnings.append(f"chunk 0x{ct:04x} at {p}: truncated ({e})")
            break
        p += cs
    if len(stack) > 1:
        warnings.append(f"{len(stack) - 1} element(s) not closed (truncated?)")
    if p < end and not any("stopped" in w or "truncated" in w for w in warnings):
        warnings.append(f"{end - p} trailing byte(s) after last chunk")
    if pool is None:
        warnings.append("no string pool")
    return {"strings": pool or [], "resource_map": [f"0x{x:08x}" for x in resmap], "chunks": chunks,
            "root": root["children"][0] if root["children"] else None, "xml": "\n".join(xml_lines),
            "warnings": warnings, "parsed_bytes": p}


def _qual(name, ns, nsmap):
    if ns:
        pfx = nsmap.get(ns)
        if pfx:
            return f"{pfx}:{name}"
    return name


def _attr(el, name, ns=ANDROID_NS):
    for a in el.get("attrs", []):
        if a["name"] == name and (a.get("ns") in (ns, None)):
            return a
    return None


def manifest_summary(root: dict, resolve=None) -> dict:
    if not root or root.get("tag") != "manifest":
        return {}
    def val(el, n):
        a = _attr(el, n)
        if a is None:
            a = next((x for x in el.get("attrs", []) if x["name"] == n), None)
        if a is None:
            return None
        if a["type"] in ("int_dec", "int_hex"):
            return a["data"]
        if a["type"] == "boolean":
            return bool(a["data"])
        return a["value"]
    def res(v):
        if resolve and isinstance(v, str) and v.startswith("@0x"):
            r = resolve(int(v[1:], 16))
            if r is not None:
                return r
        return v
    s = {"package": val(root, "package"), "versionCode": val(root, "versionCode"), "versionName": res(val(root, "versionName")),
         "compileSdkVersion": val(root, "compileSdkVersion"), "compileSdkVersionCodename": val(root, "compileSdkVersionCodename"),
         "platformBuildVersionCode": val(root, "platformBuildVersionCode")}
    perms, feats, comps = [], [], []
    for el in root["children"]:
        t = el["tag"]
        if t == "uses-sdk":
            for k in ("minSdkVersion", "targetSdkVersion", "maxSdkVersion"):
                v = val(el, k)
                if v is not None:
                    s[k] = v
        elif t in ("uses-permission", "uses-permission-sdk-23", "permission"):
            perms.append(val(el, "name") if t != "permission" else f"(declares) {val(el, 'name')}")
        elif t == "uses-feature":
            feats.append(val(el, "name"))
        elif t == "application":
            app = {k: res(val(el, k)) for k in ("label", "icon", "roundIcon", "theme", "name", "debuggable", "allowBackup") if val(el, k) is not None}
            for k in ("label", "icon"):
                raw = val(el, k)
                if raw is not None and res(raw) != raw:
                    app[k + "_ref"] = raw
            s["application"] = app
            for c in el["children"]:
                if c["tag"] in ("activity", "activity-alias", "service", "receiver", "provider"):
                    comp = {"kind": c["tag"], "name": val(c, "name")}
                    for k in ("exported", "enabled", "permission", "authorities", "process", "label"):
                        v = val(c, k)
                        if v is not None:
                            comp[k] = res(v)
                    filters = []
                    for f in c["children"]:
                        if f["tag"] == "intent-filter":
                            filters.append({"actions": [val(x, "name") for x in f["children"] if x["tag"] == "action"],
                                            "categories": [val(x, "name") for x in f["children"] if x["tag"] == "category"],
                                            "data": [{a["name"]: a["value"] for a in x["attrs"]} for x in f["children"] if x["tag"] == "data"]})
                    if filters:
                        comp["intent_filters"] = filters
                        if any("android.intent.action.MAIN" in f["actions"] and "android.intent.category.LAUNCHER" in f["categories"] for f in filters):
                            comp["launcher"] = True
                    comps.append(comp)
    s["permissions"] = perms
    if feats:
        s["features"] = feats
    s["components"] = comps
    return {k: v for k, v in s.items() if v is not None}


# ---------------------------------------------------------------------------------- resources.arsc
def parse_config(b: bytes) -> dict:
    c = {"size": len(b)}
    if len(b) >= 8:
        c["mcc"], c["mnc"] = struct.unpack_from("<HH", b, 4)
    if len(b) >= 12:
        lang, cty = b[8:10], b[10:12]
        c["language"] = lang.rstrip(b"\0").decode("latin-1")
        c["country"] = cty.rstrip(b"\0").decode("latin-1")
    if len(b) >= 16:
        c["orientation"], c["touchscreen"], c["density"] = b[12], b[13], struct.unpack_from("<H", b, 14)[0]
    if len(b) >= 28:
        c["sdkVersion"] = struct.unpack_from("<H", b, 24)[0]
    q = []
    if c.get("mcc"):
        q.append(f"mcc{c['mcc']}")
    if c.get("language"):
        q.append(c["language"] + (f"-r{c['country']}" if c.get("country") else ""))
    if c.get("orientation"):
        q.append({1: "port", 2: "land", 3: "square"}.get(c["orientation"], f"orient{c['orientation']}"))
    if c.get("density"):
        q.append({120: "ldpi", 160: "mdpi", 213: "tvdpi", 240: "hdpi", 320: "xhdpi", 480: "xxhdpi", 640: "xxxhdpi", 0xFFFE: "anydpi", 0xFFFF: "nodpi"}.get(c["density"], f"{c['density']}dpi"))
    if c.get("sdkVersion"):
        q.append(f"v{c['sdkVersion']}")
    nonzero = any(b[4:])
    c["name"] = "-".join(q) if q else ("default" if not nonzero else "other")
    if nonzero and not q:
        c["raw_hex"] = b.hex()
    return c


def parse_arsc(d: bytes, max_entries: int = None) -> dict:
    max_entries = MAX_ARSC_ENTRIES if max_entries is None else max_entries
    if len(d) < 12:
        raise AxmlError("too short for a resource table")
    typ, hsz, size, pkgc = struct.unpack_from("<HHII", d, 0)
    if typ != 0x0002:
        raise AxmlError(f"not a resource table (chunk 0x{typ:04x})")
    warnings = []
    if size != len(d):
        warnings.append(f"table size {size} != data length {len(d)}")
    end = min(len(d), size) if size >= 12 else len(d)
    gpool, packages = [], []
    values = {}   # resid -> list of (config, value str)
    names = {}    # resid -> "type/key"
    listed = 0
    p = hsz
    while p + 8 <= end:
        ct, ch, cs = struct.unpack_from("<HHI", d, p)
        if cs < 8 or p + cs > end:
            warnings.append(f"chunk 0x{ct:04x} at {p} has bad size {cs}; stopped"); break
        if ct == 0x0001:
            gpool = parse_string_pool(d, p)["strings"]
        elif ct == 0x0200:
            pid = struct.unpack_from("<I", d, p + 8)[0]
            pname = d[p + 12:p + 12 + 256].decode("utf-16-le", "replace").split("\0")[0]
            tso, _lpt, kso, _lpk = struct.unpack_from("<IIII", d, p + 268)
            pkg = {"offset": p, "id": f"0x{pid:02x}", "name": pname, "type_specs": [], "types": [], "entries": []}
            tstrings = parse_string_pool(d, p + tso)["strings"] if tso else []
            kstrings = parse_string_pool(d, p + kso)["strings"] if kso else []
            pkg["type_names"] = tstrings
            pkg["key_count"] = len(kstrings)
            q = p + ch
            pend = p + cs
            while q + 8 <= pend:
                t2, h2, s2 = struct.unpack_from("<HHI", d, q)
                if s2 < 8 or q + s2 > pend:
                    warnings.append(f"package chunk 0x{t2:04x} at {q} has bad size {s2}; stopped"); break
                if t2 == 0x0202:
                    tid, _r0, _r1, ec = struct.unpack_from("<BBHI", d, q + 8)
                    pkg["type_specs"].append({"id": tid, "type": _s(tstrings, tid - 1), "entry_count": ec})
                elif t2 == 0x0201:
                    tid, flags, _r, ec, estart = struct.unpack_from("<BBHII", d, q + 8)
                    csz = struct.unpack_from("<I", d, q + 20)[0]
                    cfg = parse_config(d[q + 20:q + 20 + min(csz, h2 - 20)])
                    tname = _s(tstrings, tid - 1) or f"type{tid}"
                    tinfo = {"id": tid, "type": tname, "config": cfg["name"], "entry_count": ec, "present": 0, "sparse": bool(flags & 1)}
                    offs = []
                    if flags & 1:
                        for i in range(ec):
                            idx, o = struct.unpack_from("<HH", d, q + h2 + 4 * i)
                            offs.append((idx, o * 4))
                    else:
                        for i in range(ec):
                            o = struct.unpack_from("<I", d, q + h2 + 4 * i)[0]
                            if o != 0xFFFFFFFF:
                                offs.append((i, o))
                    for idx, o in offs:
                        e = q + estart + o
                        try:
                            esz, eflags, key = struct.unpack_from("<HHI", d, e)
                        except struct.error:
                            warnings.append(f"entry {idx} of {tname} truncated"); continue
                        tinfo["present"] += 1
                        rid = (pid << 24) | (tid << 16) | idx
                        kname = _s(kstrings, key) or f"#{key}"
                        names[rid] = f"{tname}/{kname}"
                        ent = {"id": f"0x{rid:08x}", "name": f"{tname}/{kname}", "config": cfg["name"]}
                        if eflags & 1:
                            parent, cnt = struct.unpack_from("<II", d, e + 8)
                            items = []
                            for j in range(cnt):
                                nm, _vs, _z, vt, vd = struct.unpack_from("<IHBBI", d, e + esz + 12 * j)
                                items.append({"name": f"0x{nm:08x}", "value": format_value(vt, vd, gpool)})
                            ent["bag"] = items
                            if parent:
                                ent["parent"] = f"0x{parent:08x}"
                            vtxt = f"<bag {cnt}>"
                        else:
                            _vs, _z, vt, vd = struct.unpack_from("<HBBI", d, e + esz)
                            ent["type"] = VAL_TYPES.get(vt, f"0x{vt:02x}")
                            vtxt = format_value(vt, vd, gpool)
                            ent["value"] = vtxt
                            values.setdefault(rid, []).append((cfg["name"], vt, vtxt))
                        if listed < max_entries:
                            pkg["entries"].append(ent); listed += 1
                    pkg["types"].append(tinfo)
                elif t2 == 0x0001:
                    pass
                q += s2
            pkg["entry_total"] = sum(t["present"] for t in pkg["types"])
            packages.append(pkg)
        p += cs
    if pkgc != len(packages):
        warnings.append(f"header says {pkgc} package(s), found {len(packages)}")
    total = sum(pk["entry_total"] for pk in packages)
    if total > listed:
        warnings.append(f"entry listing capped at {max_entries} of {total} (A2T_ARSC_MAX_ENTRIES)")
    return {"package_count": pkgc, "global_strings": len(gpool), "packages": packages, "entry_total": total,
            "_values": values, "_names": names, "_gpool": gpool, "warnings": warnings}


def make_resolver(arsc: dict):
    vals, names = arsc["_values"], arsc["_names"]
    def resolve(rid, depth=0):
        vs = vals.get(rid)
        if not vs:
            return f"@{names[rid]}" if rid in names else None
        pick = next((v for v in vs if v[0] == "default"), vs[0])
        if pick[1] == 0x01 and depth < 5 and pick[2].startswith("@0x"):
            r = resolve(int(pick[2][1:], 16), depth + 1)
            return r if r is not None else pick[2]
        return pick[2]
    return resolve


# ---------------------------------------------------------------------------------- DEX
ACC = [(0x1, "public"), (0x2, "private"), (0x4, "protected"), (0x8, "static"), (0x10, "final"), (0x20, "synchronized"),
       (0x40, "volatile/bridge"), (0x80, "transient/varargs"), (0x100, "native"), (0x200, "interface"), (0x400, "abstract"),
       (0x800, "strict"), (0x1000, "synthetic"), (0x2000, "annotation"), (0x4000, "enum"), (0x10000, "constructor"),
       (0x20000, "declared_synchronized")]
MAP_TYPES = {0x0000: "header_item", 0x0001: "string_id_item", 0x0002: "type_id_item", 0x0003: "proto_id_item",
             0x0004: "field_id_item", 0x0005: "method_id_item", 0x0006: "class_def_item", 0x0007: "call_site_id_item",
             0x0008: "method_handle_item", 0x1000: "map_list", 0x1001: "type_list", 0x1002: "annotation_set_ref_list",
             0x1003: "annotation_set_item", 0x2000: "class_data_item", 0x2001: "code_item", 0x2002: "string_data_item",
             0x2003: "debug_info_item", 0x2004: "annotation_item", 0x2005: "encoded_array_item",
             0x2006: "annotations_directory_item", 0xF000: "hiddenapi_class_data_item"}
NO_INDEX = 0xFFFFFFFF


def _flags(v):
    return [n for b, n in ACC if v & b]


def _uleb(d, p):
    r = s = 0
    while True:
        b = d[p]; p += 1
        r |= (b & 0x7F) << s
        if b < 0x80:
            return r, p
        s += 7
        if s > 35:
            raise ValueError("bad uleb128")


def _mutf8(b: bytes) -> str:
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.replace(b"\xc0\x80", b"\0").decode("utf-8", "surrogateescape").encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def java_type(desc: str) -> str:
    dims = len(desc) - len(desc.lstrip("["))
    t = desc[dims:]
    prim = {"V": "void", "Z": "boolean", "B": "byte", "S": "short", "C": "char", "I": "int", "J": "long", "F": "float", "D": "double"}
    base = prim.get(t) or (t[1:-1].replace("/", ".") if t.startswith("L") and t.endswith(";") else t)
    return base + "[]" * dims


def parse_dex(d: bytes, max_classes: int = None, max_strings: int = None) -> dict:
    max_classes = MAX_DEX_CLASSES if max_classes is None else max_classes
    max_strings = MAX_DEX_STRINGS if max_strings is None else max_strings
    if len(d) < 0x70 or d[:4] != b"dex\n":
        raise AxmlError("not a DEX file or shorter than its 0x70-byte header")
    warnings = []
    names = ["file_size", "header_size", "endian_tag", "link_size", "link_off", "map_off", "string_ids_size", "string_ids_off",
             "type_ids_size", "type_ids_off", "proto_ids_size", "proto_ids_off", "field_ids_size", "field_ids_off",
             "method_ids_size", "method_ids_off", "class_defs_size", "class_defs_off", "data_size", "data_off"]
    h = dict(zip(names, struct.unpack_from("<20I", d, 32)))
    ver = d[4:7].decode("latin-1", "replace")
    csum = struct.unpack_from("<I", d, 8)[0]
    sig = d[12:32]
    calc_c = zlib.adler32(d[12:]) & 0xFFFFFFFF
    calc_s = hashlib.sha1(d[32:]).digest()
    hdr = {"magic": d[:8].hex(), "version": ver, "checksum": f"0x{csum:08x}", "checksum_ok": calc_c == csum,
           "signature": sig.hex(), "signature_ok": calc_s == sig, **h}
    if h["endian_tag"] != 0x12345678:
        warnings.append(f"endian tag 0x{h['endian_tag']:08x} (reverse-endian DEX not supported)")
    if h["file_size"] != len(d):
        warnings.append(f"header file_size {h['file_size']} != data length {len(d)} (truncated?)")
    if not hdr["checksum_ok"]:
        warnings.append(f"adler32 checksum mismatch (stored 0x{csum:08x}, computed 0x{calc_c:08x})")
    if not hdr["signature_ok"]:
        warnings.append("sha1 signature mismatch")
    out = {"header": hdr, "warnings": warnings}

    def table_ok(name, off, n, width):
        if n and (off + n * width > len(d)):
            warnings.append(f"{name} table ({n} x {width} at {off}) overruns data; skipped")
            return False
        return True

    strings = []
    if table_ok("string_ids", h["string_ids_off"], h["string_ids_size"], 4):
        for i in range(h["string_ids_size"]):
            o = struct.unpack_from("<I", d, h["string_ids_off"] + 4 * i)[0]
            try:
                _n, q = _uleb(d, o)
                e = d.index(b"\0", q)
                strings.append(_mutf8(d[q:e]))
            except (IndexError, ValueError):
                strings.append(None)
        bad = sum(1 for s in strings if s is None)
        if bad:
            warnings.append(f"{bad} string(s) unreadable")
    def S(i):
        return strings[i] if 0 <= i < len(strings) else None
    types = []
    if table_ok("type_ids", h["type_ids_off"], h["type_ids_size"], 4):
        types = [S(struct.unpack_from("<I", d, h["type_ids_off"] + 4 * i)[0]) for i in range(h["type_ids_size"])]
    def T(i):
        return types[i] if 0 <= i < len(types) and types[i] is not None else f"type#{i}"
    def type_list(off):
        if not off or off + 4 > len(d):
            return []
        n = struct.unpack_from("<I", d, off)[0]
        if off + 4 + 2 * n > len(d):
            return ["<truncated>"]
        return [T(x) for x in struct.unpack_from(f"<{n}H", d, off + 4)]
    protos = []
    if table_ok("proto_ids", h["proto_ids_off"], h["proto_ids_size"], 12):
        for i in range(h["proto_ids_size"]):
            sh, rt, po = struct.unpack_from("<III", d, h["proto_ids_off"] + 12 * i)
            protos.append({"shorty": S(sh), "return": T(rt), "params": type_list(po)})
    fields = []
    if table_ok("field_ids", h["field_ids_off"], h["field_ids_size"], 8):
        for i in range(h["field_ids_size"]):
            c, t, n = struct.unpack_from("<HHI", d, h["field_ids_off"] + 8 * i)
            fields.append((T(c), T(t), S(n)))
    methods = []
    if table_ok("method_ids", h["method_ids_off"], h["method_ids_size"], 8):
        for i in range(h["method_ids_size"]):
            c, pi, n = struct.unpack_from("<HHI", d, h["method_ids_off"] + 8 * i)
            pr = protos[pi] if pi < len(protos) else {"return": "?", "params": []}
            methods.append((T(c), S(n), pr))
    def msig(m):
        return f"{m[1]}({''.join(m[2]['params'])}){m[2]['return']}"
    classes = []
    nclass = h["class_defs_size"]
    if table_ok("class_defs", h["class_defs_off"], nclass, 32):
        for i in range(nclass):
            ci, af, sc, io, sf, ao, cdo, svo = struct.unpack_from("<8I", d, h["class_defs_off"] + 32 * i)
            if i >= max_classes:
                continue
            cl = {"class": T(ci), "java": java_type(T(ci)), "access": _flags(af),
                  "superclass": T(sc) if sc != NO_INDEX else None, "interfaces": type_list(io)}
            if sf != NO_INDEX:
                cl["source_file"] = S(sf)
            if cdo:
                try:
                    q = cdo
                    nsf, q = _uleb(d, q); nif, q = _uleb(d, q); ndm, q = _uleb(d, q); nvm, q = _uleb(d, q)
                    for key, cnt in (("static_fields", nsf), ("instance_fields", nif)):
                        idx, lst = 0, []
                        for _ in range(cnt):
                            diff, q = _uleb(d, q); acc, q = _uleb(d, q)
                            idx += diff
                            f = fields[idx] if idx < len(fields) else ("?", "?", f"field#{idx}")
                            lst.append({"name": f[2], "type": f[1], "access": _flags(acc)})
                        cl[key] = lst
                    for key, cnt in (("direct_methods", ndm), ("virtual_methods", nvm)):
                        idx, lst = 0, []
                        for _ in range(cnt):
                            diff, q = _uleb(d, q); acc, q = _uleb(d, q); code, q = _uleb(d, q)
                            idx += diff
                            m = methods[idx] if idx < len(methods) else ("?", f"method#{idx}", {"return": "?", "params": []})
                            ent = {"name": m[1], "signature": msig(m), "access": _flags(acc)}
                            if code:
                                ent["code_off"] = code
                                if code + 16 <= len(d):
                                    regs, ins, outs, tries, dbg, insns = struct.unpack_from("<HHHHII", d, code)
                                    ent["registers"], ent["insns_units"] = regs, insns
                            lst.append(ent)
                        cl[key] = lst
                except (IndexError, ValueError, struct.error):
                    warnings.append(f"class_data of {cl['class']} truncated/damaged")
            classes.append(cl)
    if nclass > max_classes:
        warnings.append(f"class listing capped at {max_classes} of {nclass} (A2T_DEX_MAX_CLASSES)")
    maplist = []
    mo = h["map_off"]
    if mo and mo + 4 <= len(d):
        n = struct.unpack_from("<I", d, mo)[0]
        if mo + 4 + 12 * n <= len(d):
            for i in range(n):
                t, _u, sz, off = struct.unpack_from("<HHII", d, mo + 4 + 12 * i)
                maplist.append({"type": MAP_TYPES.get(t, f"0x{t:04x}"), "size": sz, "offset": off})
        else:
            warnings.append("map_list overruns data")
    out.update({"map": maplist, "counts": {"strings": h["string_ids_size"], "types": h["type_ids_size"], "protos": h["proto_ids_size"],
                                           "fields": h["field_ids_size"], "methods": h["method_ids_size"], "classes": nclass},
                "strings": strings[:max_strings], "types": types, "classes": classes,
                "method_refs": [f"{m[0]}->{msig(m)}" for m in methods[:max_strings]],
                "field_refs": [f"{f[0]}->{f[2]}:{f[1]}" for f in fields[:max_strings]]})
    if len(strings) > max_strings:
        warnings.append(f"string/ref listing capped at {max_strings} (A2T_DEX_MAX_STRINGS)")
    return out


# ---------------------------------------------------------------------------------- DER / signatures
OID_NAMES = {"2.5.4.3": "CN", "2.5.4.6": "C", "2.5.4.7": "L", "2.5.4.8": "ST", "2.5.4.10": "O", "2.5.4.11": "OU",
             "1.2.840.113549.1.9.1": "emailAddress", "0.9.2342.19200300.100.1.1": "UID"}


def _der(b, p):
    tag = b[p]; ln = b[p + 1]; q = p + 2
    if ln & 0x80:
        n = ln & 0x7F
        if n == 0 or n > 4:
            raise ValueError("bad DER length")
        ln = int.from_bytes(b[q:q + n], "big"); q += n
    if q + ln > len(b):
        raise ValueError("DER overrun")
    return tag, q, q + ln


def _children(b, s, e):
    out = []
    while s < e:
        t, cs, ce = _der(b, s)
        out.append((t, cs, ce)); s = ce
    return out


def _oid(b):
    if not b:
        return ""
    parts = [b[0] // 40, b[0] % 40]
    v = 0
    for x in b[1:]:
        v = (v << 7) | (x & 0x7F)
        if x < 0x80:
            parts.append(v); v = 0
    return ".".join(map(str, parts))


def _name(b, s, e):
    out = []
    for _t, rs, re_ in _children(b, s, e):
        for _t2, as_, ae in _children(b, rs, re_):
            kids = _children(b, as_, ae)
            if len(kids) >= 2:
                oid = _oid(b[kids[0][1]:kids[0][2]])
                val = b[kids[1][1]:kids[1][2]]
                out.append(f"{OID_NAMES.get(oid, oid)}={val.decode('utf-8', 'replace')}")
    return ", ".join(out)


def parse_cert(der: bytes) -> dict:
    info = {"sha256": hashlib.sha256(der).hexdigest(), "size": len(der)}
    try:
        _t, s, e = _der(der, 0)
        tbs = _children(der, s, e)[0]
        k = _children(der, tbs[1], tbs[2])
        i = 1 if k[0][0] == 0xA0 else 0
        info["serial"] = der[k[i][1]:k[i][2]].hex()
        info["issuer"] = _name(der, k[i + 2][1], k[i + 2][2])
        val = _children(der, k[i + 3][1], k[i + 3][2])
        info["not_before"] = der[val[0][1]:val[0][2]].decode("ascii", "replace")
        info["not_after"] = der[val[1][1]:val[1][2]].decode("ascii", "replace")
        info["subject"] = _name(der, k[i + 4][1], k[i + 4][2])
    except (ValueError, IndexError) as ex:
        info["parse_error"] = str(ex) or "malformed certificate"
    return info


def pkcs7_certs(b: bytes) -> list:
    """Certificates of a PKCS#7 SignedData (META-INF/*.RSA|DSA|EC)."""
    _t, s, e = _der(b, 0)
    ci = _children(b, s, e)
    if _oid(b[ci[0][1]:ci[0][2]]) != "1.2.840.113549.1.7.2":
        raise ValueError("not PKCS#7 signedData")
    _t, s2, e2 = _der(b, ci[1][1])
    sd = _children(b, s2, e2)
    certs = []
    for t, cs, ce in sd:
        if t == 0xA0:
            q = cs
            while q < ce:
                _t4, xs, xe = _der(b, q)
                certs.append(parse_cert(b[q:xe])); q = xe
    return certs


def parse_mf(text: str) -> dict:
    sections, cur = [], {}
    lines = []
    for ln in text.replace("\r\n", "\n").split("\n"):
        if ln.startswith(" ") and lines:
            lines[-1] += ln[1:]
        else:
            lines.append(ln)
    for ln in lines:
        if not ln.strip():
            if cur:
                sections.append(cur); cur = {}
            continue
        k, _, v = ln.partition(":")
        cur[k.strip()] = v.strip()
    if cur:
        sections.append(cur)
    return {"main": sections[0] if sections else {}, "entries": sections[1:]}


SIG_IDS = {0x7109871A: "APK Signature Scheme v2", 0xF05368C0: "APK Signature Scheme v3", 0x1B93AD61: "APK Signature Scheme v3.1",
           0x42726577: "verity padding", 0x6DFF800D: "source stamp v1", 0x2B09189E: "source stamp v2",
           0x2146444E: "Google Play frosting", 0x504B4453: "dependency info (Play)", 0x71777777: "WalleChannel"}
SIG_ALGOS = {0x0101: "RSASSA-PSS SHA2-256", 0x0102: "RSASSA-PSS SHA2-512", 0x0103: "RSASSA-PKCS1-v1_5 SHA2-256",
             0x0104: "RSASSA-PKCS1-v1_5 SHA2-512", 0x0201: "ECDSA SHA2-256", 0x0202: "ECDSA SHA2-512", 0x0301: "DSA SHA2-256",
             0x0421: "RSASSA-PKCS1-v1_5 SHA2-256 (verity)", 0x0423: "ECDSA SHA2-256 (verity)", 0x0425: "DSA SHA2-256 (verity)"}


def _lp_seq(b):
    out, p = [], 0
    while p + 4 <= len(b):
        n = struct.unpack_from("<I", b, p)[0]
        if p + 4 + n > len(b):
            raise ValueError("length-prefixed item overruns")
        out.append(b[p + 4:p + 4 + n]); p += 4 + n
    if p != len(b):
        raise ValueError("trailing bytes in length-prefixed sequence")
    return out


def _lp(b, p):
    n = struct.unpack_from("<I", b, p)[0]
    if p + 4 + n > len(b):
        raise ValueError("length-prefixed field overruns")
    return b[p + 4:p + 4 + n], p + 4 + n


def parse_v2v3_signer(b: bytes, v3: bool) -> dict:
    sd, p = _lp(b, 0)
    s = {}
    if v3:
        s["min_sdk"], s["max_sdk"] = struct.unpack_from("<II", b, p); p += 8
    sigs, p = _lp(b, p)
    pk, p = _lp(b, p)
    digs, q = _lp(sd, 0)
    certs, q = _lp(sd, q)
    if v3:
        s["signed_min_sdk"], s["signed_max_sdk"] = struct.unpack_from("<II", sd, q); q += 8
    attrs, q = _lp(sd, q)
    s["digests"] = []
    for x in _lp_seq(digs):
        alg = struct.unpack_from("<I", x, 0)[0]
        dg, _ = _lp(x, 4)
        s["digests"].append({"algorithm": f"0x{alg:04x}", "algorithm_name": SIG_ALGOS.get(alg, "?"), "digest": dg.hex()})
    s["certificates"] = [parse_cert(c) for c in _lp_seq(certs)]
    s["additional_attributes"] = [{"id": f"0x{struct.unpack_from('<I', a, 0)[0]:08x}", "size": len(a) - 4} for a in _lp_seq(attrs)]
    s["signatures"] = []
    for x in _lp_seq(sigs):
        alg = struct.unpack_from("<I", x, 0)[0]
        sg, _ = _lp(x, 4)
        s["signatures"].append({"algorithm": f"0x{alg:04x}", "algorithm_name": SIG_ALGOS.get(alg, "?"), "size": len(sg)})
    s["public_key_sha256"] = hashlib.sha256(pk).hexdigest()
    return s


def parse_signing_block(d: bytes, cd_off: int) -> dict | None:
    if cd_off < 32 or cd_off > len(d) or d[cd_off - 16:cd_off] != b"APK Sig Block 42":
        return None
    sz2 = struct.unpack_from("<Q", d, cd_off - 24)[0]
    start = cd_off - sz2 - 8
    out = {"offset": start, "size": sz2 + 8, "pairs": [], "warnings": []}
    if start < 0 or struct.unpack_from("<Q", d, start)[0] != sz2:
        out["warnings"].append("signing block size fields disagree or block starts before file")
        return out
    p, end = start + 8, cd_off - 24
    while p + 12 <= end:
        ln, pid = struct.unpack_from("<QI", d, p)
        if ln < 4 or p + 8 + ln > end:
            out["warnings"].append(f"pair at {p} overruns block"); break
        val = d[p + 12:p + 8 + ln]
        pair = {"offset": p, "id": f"0x{pid:08x}", "name": SIG_IDS.get(pid, "unknown"), "size": len(val), "sha256": hashlib.sha256(val).hexdigest()}
        if pid in (0x7109871A, 0xF05368C0, 0x1B93AD61):
            try:
                signers = [parse_v2v3_signer(x, pid != 0x7109871A) for x in _lp_seq(_lp(val, 0)[0])]
                pair["signer_count"] = len(signers)
                pair["signers"] = signers
            except (ValueError, struct.error, IndexError) as ex:
                pair["parse_error"] = str(ex)
        elif pid == 0x42726577:
            pair["all_zero"] = not any(val)
        out["pairs"].append(pair)
        p += 8 + ln
    out["schemes"] = [x["name"] for x in out["pairs"] if x["id"] in ("0x7109871a", "0xf05368c0", "0x1b93ad61")]
    return out


def _cd_offset(d: bytes):
    i = d.rfind(b"PK\x05\x06", max(0, len(d) - 65557))
    if i < 0 or i + 22 > len(d):
        return None
    return struct.unpack_from("<I", d, i + 16)[0]


# ---------------------------------------------------------------------------------- converters
def _axml_report(rep: Report, ax: dict, opts) -> None:
    for w in ax["warnings"]:
        rep.warn(w)
    root = ax["root"]
    rep.summary = {"root": root["tag"] if root else None, "strings": len(ax["strings"]), "resource_map": len(ax["resource_map"]),
                   "chunks": len(ax["chunks"])}
    ms = manifest_summary(root) if root else {}
    if ms:
        rep.summary["manifest"] = ms
    rep.data = {"xml": ax["xml"], "tree": root, "strings": ax["strings"], "resource_map": ax["resource_map"], "chunks": ax["chunks"]}
    rep.markdown_sections.append(("XML", "```xml\n" + ax["xml"] + "\n```"))


@register
class AxmlConverter:
    id = "axml"
    name = "Android binary XML (AXML)"
    extensions = ()
    description = "AndroidManifest.xml / res/*.xml compiled XML: string pool, resource map, namespaces, elements, typed attributes as XML text + tree."

    def sniff(self, head, path):
        if head[:4] == b"\x03\x00\x08\x00" and len(head) >= 12 and head[8:10] in (b"\x01\x00", b"\x80\x01"):
            return 0.95
        return 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            ax = parse_axml(data)
        except (AxmlError, struct.error) as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"}); rep.data = {"raw": Blob(data, 0, path)}
            return rep
        _axml_report(rep, ax, opts)
        if ax["parsed_bytes"] < len(data):
            rep.unparsed.append(Blob(data[ax["parsed_bytes"]:], ax["parsed_bytes"], "bytes after last valid chunk"))
        return rep


@register
class ArscConverter:
    id = "arsc"
    name = "Android resource table (resources.arsc)"
    extensions = (".arsc",)
    description = "ResTable: global strings, packages, type specs, types per config, entries (values and bags; listing capped, counts exact)."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"\x02\x00\x0c\x00" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            a = parse_arsc(data)
        except (AxmlError, struct.error) as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"}); rep.data = {"raw": Blob(data, 0, path)}
            return rep
        for w in a["warnings"]:
            rep.warn(w)
        rep.summary = {"packages": [{"id": p["id"], "name": p["name"], "types": len(p["type_specs"]), "entries": p["entry_total"]} for p in a["packages"]],
                       "global_strings": a["global_strings"], "entries": a["entry_total"]}
        rep.data = {k: v for k, v in a.items() if not k.startswith("_")}
        rep.data["global_string_pool"] = a["_gpool"][:MAX_ARSC_ENTRIES]
        rows = [e for p in a["packages"] for e in p["entries"] if "value" in e]
        rep.markdown_sections.append(("Values", table([{k: e.get(k) for k in ("id", "name", "config", "type", "value")} for e in rows], opts)))
        return rep


@register
class DexConverter:
    id = "dex"
    name = "Dalvik executable (DEX)"
    extensions = (".dex",)
    description = "DEX header (adler32/sha1 verified), map, string/type/proto/field/method ids, classes with superclass, flags, fields and method signatures (no bytecode)."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"dex\n" and head[7:8] == b"\0" else 0.0

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        try:
            x = parse_dex(data)
        except (AxmlError, struct.error) as e:
            rep.errors.append({"converter": self.id, "error": f"{type(e).__name__}: {e}"}); rep.data = {"raw": Blob(data, 0, path)}
            return rep
        for w in x.pop("warnings"):
            rep.warn(w)
        h = x["header"]
        rep.summary = {"version": h["version"], "checksum_ok": h["checksum_ok"], "signature_ok": h["signature_ok"], **x["counts"],
                       "classes_listed": len(x["classes"])}
        rep.data = x
        rep.markdown_sections.append(("Classes", table([{"class": c["java"], "super": java_type(c["superclass"]) if c["superclass"] else "",
                                                          "access": " ".join(c["access"]),
                                                          "fields": len(c.get("static_fields", [])) + len(c.get("instance_fields", [])),
                                                          "methods": ", ".join(str(m.get("name")) for m in c.get("direct_methods", []) + c.get("virtual_methods", []))}
                                                         for c in x["classes"]], opts)))
        return rep


def is_apk_zip(head: bytes, path: str) -> bool:
    if head[:4] != b"PK\x03\x04":
        return False
    return b"AndroidManifest.xml" in head


@register
class ApkConverter:
    id = "apk"
    name = "Android package (APK/AAB/APKS)"
    extensions = (".apk", ".aab", ".apks", ".xapk", ".apkm")
    description = "ZIP entries as children + decoded manifest summary (refs resolved via resources.arsc), DEX overview, v1 JAR signature, APK Signing Block (v2/v3/v3.1)."

    def sniff(self, head, path):
        if head[:4] != b"PK\x03\x04":
            return 0.0
        if b"AndroidManifest.xml" in head:
            return 0.97
        ext = os.path.splitext(path)[1].lower()
        return 0.75 if ext in self.extensions else 0.0  # + 0.25 ext hint = 1.0 > plain zip 0.9

    def convert(self, data, path, opts) -> Report:
        from .containers import ZipConverter
        from ..zipread import ZipArchive
        rep = ZipConverter().convert(data, path, opts)
        rep.format_id, rep.format_name = self.id, self.name
        z = ZipArchive(data)
        names = {e.name: e for e in z.entries}
        summ = {"kind": "APK"}
        # AAB / split bundles
        man_name = "AndroidManifest.xml" if "AndroidManifest.xml" in names else ("base/manifest/AndroidManifest.xml" if "base/manifest/AndroidManifest.xml" in names else None)
        if man_name and man_name.startswith("base/"):
            summ["kind"] = "Android App Bundle (AAB; manifest is protobuf, not decoded)"
        inner_apks = [n for n in names if n.endswith(".apk")]
        if not man_name and inner_apks:
            summ["kind"] = "APK set (split APKs as children)"
            summ["split_apks"] = inner_apks
        resolve = None
        arsc = None
        if "resources.arsc" in names:
            b = z.read(names["resources.arsc"])
            try:
                arsc = parse_arsc(b or b"")
                resolve = make_resolver(arsc)
                summ["resources"] = {"packages": [p["name"] for p in arsc["packages"]], "entries": arsc["entry_total"],
                                     "global_strings": arsc["global_strings"]}
            except (AxmlError, struct.error) as e:
                rep.warn(f"resources.arsc: {e}")
        if man_name == "AndroidManifest.xml":
            b = z.read(names[man_name]) or b""
            try:
                ax = parse_axml(b)
                summ["manifest"] = manifest_summary(ax["root"], resolve)
                for w in ax["warnings"]:
                    rep.warn(f"AndroidManifest.xml: {w}")
                rep.markdown_sections.insert(0, ("AndroidManifest.xml", "```xml\n" + ax["xml"] + "\n```"))
            except (AxmlError, struct.error) as e:
                rep.warn(f"AndroidManifest.xml: {e}")
        dexes = sorted(n for n in names if n.startswith("classes") and n.endswith(".dex") and "/" not in n)
        if dexes:
            dx = []
            for n in dexes:
                try:
                    x = parse_dex(z.read(names[n]) or b"", max_classes=0, max_strings=0)
                    dx.append({"name": n, "version": x["header"]["version"], "checksum_ok": x["header"]["checksum_ok"],
                               "signature_ok": x["header"]["signature_ok"], **x["counts"]})
                except (AxmlError, struct.error) as e:
                    dx.append({"name": n, "error": str(e)})
            summ["dex"] = dx
        libs = sorted({n.split("/")[1] for n in names if n.startswith("lib/") and n.count("/") >= 2})
        if libs:
            summ["native_abis"] = libs
        # v1 signature
        v1 = {}
        mf = names.get("META-INF/MANIFEST.MF")
        if mf:
            m = parse_mf((z.read(mf) or b"").decode("utf-8", "replace"))
            v1["manifest_main"] = m["main"]; v1["manifest_entries"] = len(m["entries"])
        sfs = []
        for n, e in names.items():
            if n.startswith("META-INF/") and n.count("/") == 1:
                up = n.upper()
                if up.endswith(".SF"):
                    s = parse_mf((z.read(e) or b"").decode("utf-8", "replace"))
                    sfs.append({"name": n, "main": s["main"], "entries": len(s["entries"])})
                elif up.endswith((".RSA", ".DSA", ".EC")):
                    b = z.read(e) or b""
                    blk = {"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()}
                    try:
                        blk["certificates"] = pkcs7_certs(b)
                    except (ValueError, IndexError) as ex:
                        blk["parse_error"] = str(ex) or "malformed PKCS#7"
                    v1.setdefault("signature_blocks", []).append(blk)
        if sfs:
            v1["signature_files"] = sfs
        if sfs or v1.get("signature_blocks"):
            summ["v1_signed"] = True
        cd = _cd_offset(data)
        sb = parse_signing_block(data, cd) if cd is not None else None
        signing = {"v1": v1 if v1 else None}
        if sb:
            for w in sb["warnings"]:
                rep.warn(f"APK Signing Block: {w}")
            signing["signing_block"] = sb
            summ["signature_schemes"] = (["v1 (JAR)"] if summ.get("v1_signed") else []) + sb.get("schemes", [])
            certs = [c["sha256"] for pr in sb["pairs"] for s in pr.get("signers", []) for c in s["certificates"]]
            if certs:
                summ["signer_cert_sha256"] = sorted(set(certs))
        else:
            summ["signature_schemes"] = ["v1 (JAR)"] if summ.get("v1_signed") else []
        rep.summary = {**summ, **{k: rep.summary[k] for k in ("entries", "files", "uncompressed_bytes", "compressed_bytes")}}
        rep.data["signing"] = signing
        ms = summ.get("manifest") or {}
        if ms.get("components"):
            rep.markdown_sections.insert(1, ("Components", table([{"kind": c["kind"], "name": c["name"], "exported": c.get("exported"),
                                                                     "launcher": c.get("launcher", False),
                                                                     "actions": ", ".join(a for f in c.get("intent_filters", []) for a in f["actions"])}
                                                                    for c in ms["components"]], opts)))
        if sb:
            rep.markdown_sections.append(("APK Signing Block", table([{k: p.get(k) for k in ("offset", "id", "name", "size", "signer_count")} for p in sb["pairs"]], opts)))
        return rep
