"""iOS: IPA packages and provisioning profiles (embedded.mobileprovision).

IPA = ZIP with Payload/<Name>.app/. Every entry becomes a child report through the registry
(Info.plist -> plist, executables -> Mach-O, CodeResources -> plist, images, strings, ...),
and the package report adds:
- Info.plist summary (bundle id, names, versions, minimum OS, device family, URL schemes,
  queried schemes, privacy usage strings, background modes, SDK/Xcode, ATS, extension point);
- main executable (and every nested bundle executable: frameworks, app extensions) re-run
  with the bundle's Info.plist and _CodeSignature/CodeResources so the CodeDirectory special
  slots -1 / -3 are verified too;
- embedded.mobileprovision decoded (team, app id, entitlements, dates, devices, type,
  certificates);
- CodeResources: files/files2 counts, rules, and every files2 hash checked against the
  archive entries;
- consistency checks (profile app id vs bundle id, team ids, entitlements);
- iTunesMetadata.plist, FairPlay SC_Info presence.
Provisioning profiles / PKCS#7: CMS SignedData walk (BER indefinite lengths ok), embedded
plist decoded, certificates (subject/issuer/serial/validity + DER), signer infos, TLV tree.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re

from ..asn1 import Asn1Error, parse_cms, tree
from ..core import Blob, Report
from ..markdown import table
from ..registry import register
from .plist import PlistError, loads, to_json

DEVICE_FAMILY = {1: "iPhone/iPod touch", 2: "iPad", 3: "Apple TV", 4: "Apple Watch", 6: "Mac (Catalyst)", 7: "Apple Vision"}
BUNDLE_EXT = (".app", ".appex", ".framework", ".bundle", ".xctest", ".dext", ".xpc")
SIGNED_DATA_OID = bytes.fromhex("06092a864886f70d010702")


# ------------------------------------------------------------------ provisioning profile
def _list(x) -> list:
    return x if isinstance(x, list) else []


def _dict(x) -> dict:
    return x if isinstance(x, dict) else {}


def _s(v):
    return v.isoformat() + "Z" if isinstance(v, _dt.datetime) else v


def provision_summary(v: dict) -> dict:
    if not isinstance(v, dict):
        return {}
    ent = v.get("Entitlements") if isinstance(v.get("Entitlements"), dict) else {}
    appid = ent.get("application-identifier")
    prefix = (v.get("ApplicationIdentifierPrefix") or [None])[0] if isinstance(v.get("ApplicationIdentifierPrefix"), list) else None
    devices = v.get("ProvisionedDevices") if isinstance(v.get("ProvisionedDevices"), list) else None
    if v.get("ProvisionsAllDevices"):
        kind = "enterprise (in-house, all devices)"
    elif devices:
        kind = "development" if ent.get("get-task-allow") else "ad-hoc"
    else:
        kind = "app store / distribution"
    s = {"name": v.get("Name"), "uuid": v.get("UUID"), "type": kind, "app_id_name": v.get("AppIDName"),
         "team_name": v.get("TeamName"), "team_ids": v.get("TeamIdentifier"), "app_id_prefix": prefix,
         "application_identifier": appid,
         "bundle_id": appid.split(".", 1)[1] if isinstance(appid, str) and "." in appid else None,
         "platforms": v.get("Platform"), "creation_date": _s(v.get("CreationDate")), "expiration_date": _s(v.get("ExpirationDate")),
         "time_to_live_days": v.get("TimeToLive"), "xcode_managed": v.get("IsXcodeManaged"),
         "devices": len(devices) if devices is not None else 0, "get_task_allow": ent.get("get-task-allow"),
         "aps_environment": ent.get("aps-environment"), "entitlements": to_json(ent)}
    cd, ed = v.get("CreationDate"), v.get("ExpirationDate")
    if isinstance(cd, _dt.datetime) and isinstance(ed, _dt.datetime):
        s["valid_days"] = (ed - cd).days
        s["expired_at_conversion"] = ed < _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None)
    certs = []
    from .android import parse_cert
    for c in _list(v.get("DeveloperCertificates")):
        if isinstance(c, (bytes, bytearray)):
            info = parse_cert(bytes(c))
            certs.append({k: info.get(k) for k in ("subject", "issuer", "serial", "not_before", "not_after", "sha256", "parse_error") if k in info})
    s["developer_certificates"] = certs
    if devices:
        s["device_ids"] = devices[:200]
    return {k: x for k, x in s.items() if x is not None}


def cms_report(rep: Report, data: bytes, opts, base: int = 0) -> dict | None:
    try:
        c = parse_cms(data, base)
    except (Asn1Error, IndexError) as e:
        rep.errors.append({"converter": "mobileprovision", "error": f"CMS: {e}"})
        rep.data = {"raw": Blob(data, base, "not decodable as CMS")}
        return None
    content = c.pop("content", None)
    rep.summary = {"content_type": c["content_type"], "encap_content_type": c.get("encap_content_type"),
                   "ber_indefinite_lengths": c["ber_indefinite"], "detached": c.get("detached"),
                   "certificates": [x.get("subject") for x in c.get("certificates", [])],
                   "signers": len(c.get("signer_infos", []))}
    rep.data = {"cms": c}
    if c.get("trailing_bytes"):
        rep.warn(f"{c['trailing_bytes']} bytes after the CMS structure")
        rep.unparsed.append(Blob(data[c["length"]:], base + c["length"], "bytes after CMS"))
    try:
        rep.data["asn1_tree"] = tree(data, max_depth=7)
    except Asn1Error as e:
        rep.warn(f"ASN.1 tree: {e}")
    if content is not None:
        if content.lstrip()[:6] in (b"<?xml ", b"<plist", b"<!DOCT") or content.startswith(b"bplist"):
            try:
                pl = loads(content)
                for w in pl["warnings"]:
                    rep.warn(f"profile plist: {w}")
                v = pl["value"]
                ps = provision_summary(v)
                rep.summary = {**ps, "cms": rep.summary}
                rep.data["plist"] = to_json(v)
                rep.data["plist_text"] = content.decode("utf-8", "replace") if pl["format"] == "xml" else None
                if pl["format"] == "binary":
                    rep.data["plist_bytes"] = Blob(content, c.get("encap_content_offset"), "binary plist")
                rows = [{"key": k, "value": ps[k]} for k in ("name", "type", "team_name", "application_identifier", "expiration_date", "devices") if k in ps]
                rep.markdown_sections.append(("Provisioning profile", table(rows, opts)))
                return {"cms": c, "plist": v, "summary": ps}
            except PlistError as e:
                rep.warn(f"embedded plist: {e}")
        rep.data["content"] = Blob(content, c.get("encap_content_offset"), "encapsulated content")
    return {"cms": c, "plist": None, "summary": {}}


@register
class MobileProvisionConverter:
    id = "mobileprovision"
    name = "Apple provisioning profile / CMS SignedData"
    extensions = (".mobileprovision", ".provisionprofile", ".p7s", ".p7b", ".p7m", ".p7c")
    description = "CMS/PKCS#7 SignedData (DER or BER): certificates, signer infos, signed attributes; embedded profile plist decoded (team, app id, entitlements, expiry, devices, developer certificates)."

    def sniff(self, head, path):
        if not head[:1] == b"\x30":
            return 0.0
        if SIGNED_DATA_OID not in head[:32]:
            # damaged / truncated profile: only with the extension hint (+0.25)
            return 0.2 if os.path.splitext(path)[1].lower() in self.extensions else 0.0
        return 0.95 if (b"<plist" in head or b"bplist00" in head) else 0.6

    def convert(self, data, path, opts) -> Report:
        rep = Report(self.id, self.name)
        cms_report(rep, data, opts)
        return rep


# ------------------------------------------------------------------ Info.plist
def info_summary(v: dict) -> dict:
    if not isinstance(v, dict):
        return {}
    g = v.get
    g = lambda k: (lambda x: x if isinstance(x, (str, int, float, bool, list, dict)) or x is None else to_json(x))(v.get(k))  # noqa: E731
    s = {"bundle_id": g("CFBundleIdentifier"), "name": g("CFBundleName"), "display_name": g("CFBundleDisplayName"),
         "executable": g("CFBundleExecutable"), "version": g("CFBundleShortVersionString"), "build": g("CFBundleVersion"),
         "package_type": g("CFBundlePackageType"), "minimum_os": g("MinimumOSVersion") or g("LSMinimumSystemVersion"),
         "supported_platforms": g("CFBundleSupportedPlatforms"), "platform": g("DTPlatformName"), "sdk": g("DTSDKName"),
         "xcode": g("DTXcode"), "required_capabilities": g("UIRequiredDeviceCapabilities")}
    fam = g("UIDeviceFamily")
    if isinstance(fam, list):
        s["device_family"] = [DEVICE_FAMILY.get(x, x) for x in fam]
    schemes = []
    for t in _list(g("CFBundleURLTypes")):
        if isinstance(t, dict):
            schemes += [x for x in _list(t.get("CFBundleURLSchemes")) if isinstance(x, str)]
    if schemes:
        s["url_schemes"] = schemes
    if g("LSApplicationQueriesSchemes"):
        s["queried_schemes"] = to_json(g("LSApplicationQueriesSchemes"))
    perms = {k: x for k, x in v.items() if isinstance(k, str) and re.match(r"^NS\w+UsageDescription$", k)}
    if perms:
        s["permissions"] = perms
    for k, n in (("UIBackgroundModes", "background_modes"), ("UISupportedInterfaceOrientations", "orientations"),
                 ("NSAppTransportSecurity", "app_transport_security"), ("CFBundleDocumentTypes", "document_types"),
                 ("UTExportedTypeDeclarations", "exported_types"), ("NSUserActivityTypes", "user_activity_types")):
        if g(k) is not None:
            s[n] = to_json(g(k))
    ext = g("NSExtension")
    if isinstance(ext, dict):
        s["extension_point"] = ext.get("NSExtensionPointIdentifier")
    icons = []
    ic = g("CFBundleIcons")
    if isinstance(ic, dict):
        for sub in ic.values():
            if isinstance(sub, dict):
                icons += [x for x in _list(sub.get("CFBundleIconFiles")) if isinstance(x, str)]
    if icons:
        s["icons"] = icons
    return {k: x for k, x in s.items() if x is not None}


def _bundle_of(name: str):
    """Innermost bundle directory (ending in .app/.appex/.framework/...) containing ``name``."""
    parts = name.split("/")
    for i in range(len(parts) - 1, 0, -1):
        if parts[i - 1].endswith(BUNDLE_EXT):
            return "/".join(parts[:i]) + "/"
    return None


def is_ipa(head: bytes) -> bool:
    return head[:4] == b"PK\x03\x04" and re.search(rb"Payload/[^/\x00]{1,200}\.app/", head[:65536]) is not None


@register
class IpaConverter:
    id = "ipa"
    name = "iOS app package (IPA)"
    extensions = (".ipa",)
    description = ("ZIP entries as children + Info.plist summary, main/nested Mach-O executables with code signature "
                   "(incl. Info.plist/CodeResources slots), embedded.mobileprovision, CodeResources hash check, consistency checks.")

    def sniff(self, head, path):
        if head[:4] != b"PK\x03\x04":
            return 0.0
        if is_ipa(head):
            return 0.97
        return 0.75 if os.path.splitext(path)[1].lower() in self.extensions else 0.0

    def convert(self, data, path, opts) -> Report:
        from .containers import ZipConverter
        rep = ZipConverter().convert(data, path, opts)
        rep.format_id, rep.format_name = self.id, self.name
        try:
            self._ios(rep, data, path, opts)
        except Exception as e:  # noqa: BLE001 - the ZIP children are already complete; never lose them
            import traceback
            rep.errors.append({"converter": "ipa", "error": f"{type(e).__name__}: {e}", "traceback": traceback.format_exc(limit=6)})
            rep.warn("IPA summary failed; ZIP entries and child reports are still complete")
        return rep

    def _ios(self, rep, data, path, opts):
        from ..zipread import ZipArchive
        from .macho import convert_macho
        z = ZipArchive(data)
        names = {e.name: e for e in z.entries if not e.is_dir}
        entry_child = {e["name"]: e.get("child") for e in rep.data["entries"] if e.get("child") is not None}

        def read(n):
            e = names.get(n)
            return z.read(e) if e is not None else None

        apps = sorted({m.group(0) for n in names for m in [re.match(r"Payload/[^/]+\.app/", n)] if m})
        summ: dict = {"kind": "iOS app (IPA)" if apps else "IPA without Payload/*.app"}
        if not apps:
            rep.warn("no Payload/<name>.app/ directory found")
        if len(apps) > 1:
            rep.warn(f"{len(apps)} app bundles in Payload/: {apps}")
        # bundles: Info.plist + CodeResources per bundle dir
        bundles: dict = {}
        for n in names:
            b = _bundle_of(n)
            if b is not None and b not in bundles:
                bundles[b] = None
        binfo = {}
        for b in sorted(bundles):
            ib = read(b + "Info.plist") or read(b + "Contents/Info.plist")
            info = None
            if ib:
                try:
                    pl = loads(ib)
                    info = pl["value"] if isinstance(pl["value"], dict) else None
                except PlistError as e:
                    rep.warn(f"{b}Info.plist: {e}")
            cr = read(b + "_CodeSignature/CodeResources")
            binfo[b] = {"info_bytes": ib, "info": info, "cr_bytes": cr}
        # re-convert bundle executables with external slot data
        exes = {}
        for b, bi in binfo.items():
            exe_name = (bi["info"] or {}).get("CFBundleExecutable")
            if not isinstance(exe_name, str):
                continue
            n = b + exe_name
            body = read(n)
            if body is None:
                rep.warn(f"{b}: CFBundleExecutable {exe_name!r} not found")
                continue
            ext = {}
            if bi["info_bytes"]:
                ext["Info.plist"] = bi["info_bytes"]
            if bi["cr_bytes"]:
                ext["CodeResources"] = bi["cr_bytes"]
            from .macho import sniff_macho
            if sniff_macho(body[:64]) <= 0.3:
                rep.warn(f"{n}: executable is not Mach-O")
                continue
            ch = convert_macho(body, f"{path}!/{n}", opts, external=ext)
            ch.source = {**rep.children[entry_child[n]].source} if n in entry_child else ch.source
            ch.stats["converter"] = "macho"
            if n in entry_child:
                rep.children[entry_child[n]] = ch
            exes[b] = (n, ch)
        if apps:
            app = apps[0]
            bi = binfo.get(app, {})
            info = bi.get("info")
            summ["app_bundle"] = app.rstrip("/")
            if info:
                summ["info"] = info_summary(info)
            else:
                rep.warn(f"{app}Info.plist missing or unreadable")
            if app in exes:
                summ["executable"] = _exe_summary(*exes[app])
            mp = read(app + "embedded.mobileprovision")
            prof = None
            if mp is not None:
                tmp = Report("mobileprovision", "")
                r = cms_report(tmp, mp, opts)
                if r and r.get("summary"):
                    prof = r["summary"]
                    summ["provisioning"] = {k: prof.get(k) for k in ("name", "type", "team_name", "team_ids", "application_identifier",
                                                                      "creation_date", "expiration_date", "devices", "get_task_allow",
                                                                      "aps_environment", "uuid") if k in prof}
                    summ["provisioning"]["certificates"] = [c.get("subject") for c in prof.get("developer_certificates", [])]
                for w in tmp.warnings + [e.get("error") for e in tmp.errors]:
                    rep.warn(f"embedded.mobileprovision: {w}")
            else:
                summ["provisioning"] = None
            if bi.get("cr_bytes"):
                summ["code_resources"] = _code_resources(bi["cr_bytes"], app, read, rep)
            summ["consistency"] = _consistency(summ, prof, exes.get(app))
            fw = []
            for b in sorted(binfo):
                if b == app or not b.startswith(app):
                    continue
                inf = binfo[b]["info"] or {}
                item = {"bundle": b[len(app):].rstrip("/"), "bundle_id": to_json(inf.get("CFBundleIdentifier")),
                        "version": to_json(inf.get("CFBundleShortVersionString"))}
                if isinstance(inf.get("NSExtension"), dict):
                    item["extension_point"] = inf["NSExtension"].get("NSExtensionPointIdentifier")
                if b in exes:
                    es = _exe_summary(*exes[b])
                    item.update({k: es.get(k) for k in ("archs", "filetype", "install_name", "signing_identifier", "team_id", "adhoc", "code_hashes_ok", "special_slots_ok") if k in es})
                fw.append(item)
            loose = sorted(n[len(app):] for n in names if n.startswith(app) and n.endswith(".dylib") and _bundle_of(n) == app)
            summ["nested_bundles"] = fw
            if loose:
                summ["dylibs"] = loose
        meta = read("iTunesMetadata.plist")
        if meta:
            try:
                mv = loads(meta)["value"]
                if isinstance(mv, dict):
                    summ["itunes_metadata"] = {k: to_json(mv[k]) for k in ("itemName", "softwareVersionBundleId", "bundleShortVersionString",
                                                                           "artistName", "genre", "itemId", "releaseDate") if k in mv}
            except PlistError as e:
                rep.warn(f"iTunesMetadata.plist: {e}")
        sinf = [n for n in names if "/SC_Info/" in n]
        if sinf:
            summ["fairplay_sc_info"] = sorted(sinf)
        rep.summary = {**summ, **{k: rep.summary[k] for k in ("entries", "files", "uncompressed_bytes", "compressed_bytes")}}
        if summ.get("info"):
            rows = [{"key": k, "value": v} for k, v in summ["info"].items()]
            rep.markdown_sections.insert(0, ("Info.plist", table(rows, opts)))


def _exe_summary(name: str, ch: Report) -> dict:
    s = ch.summary
    out = {"path": name, "format": s.get("kind", "thin")}
    if "slices" in s:
        out["archs"] = s["archs"]
        slices = [c.summary for c in ch.children]
    else:
        out["archs"] = [s.get("arch")]
        slices = [s]
    out["platform"] = next((x.get("platform") for x in slices if x.get("platform")), None)
    out["minos"] = sorted({x.get("minos") for x in slices if x.get("minos")}, key=lambda v: [int(p) if p.isdigit() else 0 for p in v.split(".")])
    out["filetype"] = next((x.get("filetype") for x in slices if x.get("filetype")), None)
    if any(x.get("install_name") for x in slices):
        out["install_name"] = next(x["install_name"] for x in slices if x.get("install_name"))
    out["encrypted"] = any(x.get("encrypted") for x in slices)
    out["dylibs"] = sorted({d for x in slices for d in x.get("dylibs", [])})
    sigs = [x.get("code_signature") for x in slices if x.get("code_signature")]
    out["signed_slices"] = f"{len(sigs)}/{len(slices)}"
    if sigs:
        s0 = sigs[0]
        out["signing_identifier"] = s0.get("identifier")
        out["team_id"] = s0.get("team_id")
        out["adhoc"] = s0.get("adhoc")
        out["code_hashes_ok"] = all(x.get("code_hashes_ok") for x in sigs)
        checks: dict = {}
        for x in sigs:
            for k, v in (x.get("special_slots_ok") or {}).items():
                checks[k] = checks.get(k, True) and v
        out["special_slots_ok"] = checks
        if s0.get("entitlements") is not None:
            out["entitlements"] = s0["entitlements"]
        if s0.get("requirements"):
            out["requirements"] = s0["requirements"]
        if s0.get("cms_signers"):
            out["signer"] = s0["cms_signers"][0]
    warn = ch.warnings + [w for c in ch.children for w in c.warnings]
    if warn:
        out["warnings"] = warn
    return out


def _code_resources(cr: bytes, app: str, read, rep: Report) -> dict:
    try:
        v = loads(cr)["value"]
    except PlistError as e:
        rep.warn(f"CodeResources: {e}")
        return {"error": str(e)}
    if not isinstance(v, dict):
        return {"error": "CodeResources root is not a dict"}
    f1 = v.get("files") if isinstance(v.get("files"), dict) else {}
    f2 = v.get("files2") if isinstance(v.get("files2"), dict) else {}
    ok, bad, missing, skipped = 0, [], [], 0
    for rel, h in f2.items():
        if not isinstance(h, dict):
            skipped += 1  # symlink / unusual entry
            continue
        if "symlink" in h:
            skipped += 1
            continue
        body = read(app + rel)
        if body is None:
            if not h.get("optional"):
                missing.append(rel)
            continue
        good = True
        if isinstance(h.get("hash2"), (bytes, bytearray)):
            good = hashlib.sha256(body).digest() == h["hash2"]
        elif isinstance(h.get("hash"), (bytes, bytearray)):
            good = hashlib.sha1(body).digest() == h["hash"]
        if good:
            ok += 1
        else:
            bad.append(rel)
    out = {"files": len(f1), "files2": len(f2), "rules": list((v.get("rules") or {}).keys()) if isinstance(v.get("rules"), dict) else None,
           "rules2": list((v.get("rules2") or {}).keys()) if isinstance(v.get("rules2"), dict) else None,
           "files2_hash_ok": ok, "files2_hash_mismatch": bad, "files2_missing": missing}
    if skipped:
        out["files2_skipped"] = skipped
    for x in bad:
        rep.warn(f"CodeResources: hash mismatch for {x}")
    for x in missing:
        rep.warn(f"CodeResources: {x} listed but not in the archive")
    return out


def _consistency(summ: dict, prof: dict | None, exe) -> list:
    out = []
    info = summ.get("info") or {}
    bid = info.get("bundle_id")
    if prof:
        appid = prof.get("application_identifier")
        if isinstance(appid, str) and bid:
            pat = appid.split(".", 1)[1] if "." in appid else appid
            ok = pat == bid or (pat.endswith("*") and bid.startswith(pat[:-1]))
            out.append({"check": "profile application-identifier matches bundle id", "ok": ok, "detail": f"{appid} vs {bid}"})
    es = summ.get("executable") or {}
    if es.get("signing_identifier") and bid:
        out.append({"check": "code signature identifier == bundle id", "ok": es["signing_identifier"] == bid,
                    "detail": f"{es['signing_identifier']} vs {bid}"})
    if prof and es.get("team_id"):
        out.append({"check": "code signature team id in profile TeamIdentifier", "ok": es["team_id"] in (prof.get("team_ids") or []),
                    "detail": f"{es['team_id']} vs {prof.get('team_ids')}"})
    ents = es.get("entitlements")
    if prof and isinstance(ents, dict):
        pent = prof.get("entitlements") or {}
        extra = sorted(k for k in ents if k not in pent)
        out.append({"check": "executable entitlements are allowed by the profile", "ok": not extra,
                    "detail": f"not in profile: {extra}" if extra else "all keys present in profile"})
    if es.get("special_slots_ok"):
        for k in ("Info.plist", "CodeResources"):
            if k in es["special_slots_ok"]:
                out.append({"check": f"CodeDirectory {k} hash", "ok": es["special_slots_ok"][k]})
    if es and "code_hashes_ok" in es:
        out.append({"check": "code page hashes", "ok": es["code_hashes_ok"]})
    return out
