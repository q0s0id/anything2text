"""WiX Burn bundles (setup .exe files built with the WiX toolset's Burn engine: Python, Visual C++ redistributables,
.NET runtimes, many app installers). Written from the documented ``.wixburn`` section layout:

* section ``.wixburn``: magic 0x00F14300, version, bundle GUID, stub size (= offset of the first container), the
  engine's original checksum + Authenticode signature (offset / size, kept between the UX container and the attached
  containers), container format (1 = cabinet), container count and the size of every container;
* container 0 is the UX container (cabinet: file ``0`` = the Burn manifest XML, ``u0``... = bootstrapper application
  payloads); containers 1.. are attached payload containers (cabinet members ``a0``, ``a1``... = the packages);
* the manifest maps every payload (Id, SourcePath inside the container, FilePath, size, SHA-1) and package (MSI /
  EXE / MSU / MSP: product code, version, install condition, payload references), plus registration / ARP data.

Containers are converted as cabinet children; members are tagged with their manifest file names."""
from __future__ import annotations

import struct
import xml.etree.ElementTree as ET

MAGIC = 0x00F14300
PACKAGE_TAGS = ("MsiPackage", "ExePackage", "MsuPackage", "MspPackage", "BundlePackage")


def _guid(b: bytes) -> str:
    d1, d2, d3 = struct.unpack_from("<IHH", b)
    return f"{{{d1:08X}-{d2:04X}-{d3:04X}-{b[8:10].hex().upper()}-{b[10:16].hex().upper()}}}"


def burn_header(sec: bytes):
    """-> dict or None."""
    if len(sec) < 52:
        return None
    magic, ver = struct.unpack_from("<II", sec)
    if magic != MAGIC:
        return None
    stub, cks, sigoff, sigsize, fmt, n = struct.unpack_from("<6I", sec, 24)
    if not 0 < n <= 1024 or 48 + 4 * n > len(sec):
        return None
    return {"version": ver, "bundle_id": _guid(sec[8:24]), "stub_size": stub, "original_checksum": cks,
            "original_signature": {"offset": sigoff, "size": sigsize} if sigsize else None,
            "container_format": {1: "cabinet"}.get(fmt, fmt), "container_sizes": list(struct.unpack_from(f"<{n}I", sec, 48))}


def container_layout(h: dict, size: int):
    """-> list of (index, offset, length) clipped to the file; the engine's original signature sits between the UX
    container and the first attached container."""
    out, pos = [], h["stub_size"]
    sig = h.get("original_signature")
    for i, n in enumerate(h["container_sizes"]):
        if i == 1 and sig and sig["offset"] >= pos:
            pos = sig["offset"] + sig["size"]
        if pos >= size:
            break
        out.append((i, pos, min(n, size - pos)))
        pos += n
    return out


def _local(tag):
    return tag.rsplit("}", 1)[-1]


def burn_manifest(xml: bytes) -> dict:
    root = ET.fromstring(xml.decode("utf-8-sig", "replace"))
    out = {"payloads": [], "packages": [], "containers": [], "variables": 0, "related_bundles": []}
    payload_pkg = {}
    for el in root.iter():
        t, a = _local(el.tag), el.attrib
        if t == "Registration":
            out["registration"] = {k: a.get(k) for k in ("Id", "ExecutableName", "PerMachine", "Version", "ProviderKey", "Tag") if a.get(k)}
        elif t == "Arp":
            out["arp"] = dict(a)
        elif t == "Variable":
            out["variables"] += 1
        elif t == "RelatedBundle":
            out["related_bundles"].append({"id": a.get("Id"), "action": a.get("Action")})
        elif t == "Container":
            out["containers"].append({k.lower(): v for k, v in a.items()})
        elif t == "Payload":
            out["payloads"].append({"id": a.get("Id"), "file_path": a.get("FilePath"), "size": int(a["FileSize"]) if a.get("FileSize", "").isdigit() else None,
                                    "sha1": a.get("Hash"), "packaging": a.get("Packaging"), "source_path": a.get("SourcePath"),
                                    "container": a.get("Container"), **({"download_url": a["DownloadUrl"]} if a.get("DownloadUrl") else {})})
        elif t in PACKAGE_TAGS:
            refs = [_local(c.tag) == "PayloadRef" and c.attrib.get("Id") for c in el]
            refs = [r for r in refs if r]
            pkg = {"type": t, "id": a.get("Id"), "payloads": refs,
                   **{k: a[v] for k, v in (("product_code", "ProductCode"), ("version", "Version"), ("language", "Language"),
                                           ("size", "Size"), ("install_size", "InstallSize"), ("per_machine", "PerMachine"),
                                           ("permanent", "Permanent"), ("vital", "Vital"), ("install_condition", "InstallCondition"),
                                           ("install_arguments", "InstallArguments"), ("detect_condition", "DetectCondition"))
                      if a.get(v) not in (None, "")}}
            out["packages"].append(pkg)
            for r in refs:
                payload_pkg.setdefault(r, []).append(a.get("Id"))
    for p in out["payloads"]:
        if p["id"] in payload_pkg:
            p["packages"] = payload_pkg[p["id"]]
    return out
