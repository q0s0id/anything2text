"""PSP ``.BIN`` pieces (stdlib only): standalone ``UMD_DATA.BIN``, savedata files (``DATA.BIN``, ``SECURE.BIN`` and any
file listed in a sibling PARAM.SFO's SAVEDATA_FILE_LIST) reported as encrypted with the PARAM.SFO pairing, and the
firmware-updater ``PSAR`` container header.  ``~PSP`` EBOOT.BIN / PRX headers live in ``psp.py`` (psp-prx) and plain
ELF EBOOT.BIN files get their ``sceModuleInfo`` from the ELF converter.
"""
from __future__ import annotations

import os
import re
import struct

from ..core import Blob, Report, partial_convert as _partial
from ..registry import register
from .psp import parse_sfo, parse_umd_data, sfo_summary

_UMD_RE = re.compile(rb"^[A-Z]{4}-\d{5}\|[0-9A-Fa-f]{16}\|\d{4}\|[A-Z]")


@register
class UmdDataBinConverter:
    id = "psp_umd_data"
    name = "PSP UMD_DATA.BIN"
    extensions = ()
    description = "UMD disc header text: product code (decoded), disc key/hash field, disc number, content type."

    def sniff(self, head, path):
        if _UMD_RE.match(head[:40]):
            return 0.9
        return 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        d = parse_umd_data(data)
        rep.data = d
        rep.summary = {k: d.get(k) for k in ("disc_id", "disc_number", "content_type")}
        dd = d.get("disc_id_decoded") or {}
        if dd:
            rep.summary["region"] = dd.get("region")


def _sibling_sfo(path):
    try:
        d = os.path.dirname(os.path.abspath(path))
        for n in os.listdir(d):
            if n.upper() == "PARAM.SFO":
                p = os.path.join(d, n)
                if os.path.getsize(p) <= 1 << 20:
                    return p, open(p, "rb").read()
    except (OSError, ValueError, TypeError):
        pass
    return None, None


def parse_file_list(b):
    """SAVEDATA_FILE_LIST: 0x20-byte entries (13-byte file name, 3 bytes padding, 16-byte hash)."""
    out = []
    for i in range(0, len(b) - 31, 32):
        e = b[i:i + 32]
        name = e[:13].split(b"\0")[0]
        if not name:
            continue
        out.append({"index": i // 32, "name": name.decode("latin-1"), "padding": e[13:16].hex(), "hash": e[16:32].hex()})
    return out


def _savedata_context(path):
    sp, sb = _sibling_sfo(path)
    if not sb:
        return None
    try:
        s = parse_sfo(sb)
    except Exception:  # noqa: BLE001
        return None
    vals = s.get("values", {})
    if vals.get("CATEGORY") != "MS":
        return None
    fl = vals.get("SAVEDATA_FILE_LIST")
    files = parse_file_list(fl.data if isinstance(fl, Blob) else fl if isinstance(fl, bytes) else b"")
    return {"param_sfo": os.path.basename(sp), "values": vals, "files": files, "summary": sfo_summary(vals)}


@register
class PspSavedataFileConverter:
    id = "psp_savedata_file"
    name = "PSP savedata file (encrypted)"
    extensions = ()
    description = "DATA.BIN / SECURE.BIN etc. next to a savedata PARAM.SFO: pairing, file-list hash, entropy; payload raw."

    def sniff(self, head, path):
        base = os.path.basename(path).upper()
        if not base.endswith(".BIN") and base not in ("DATA", "SECURE"):
            return 0.0
        ctx = _savedata_context(path)
        if not ctx:
            return 0.0
        if base in (f["name"].upper() for f in ctx["files"]) or base in ("DATA.BIN", "SECURE.BIN"):
            return 0.85
        return 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        from .generic import analyse_binary
        ctx = _savedata_context(path) or {}
        base = os.path.basename(path)
        analyse_binary(rep, data, path, opts, carve_children=False)
        ent = None
        try:
            import math
            from collections import Counter
            c = Counter(data[:1 << 20])
            n = sum(c.values()) or 1
            ent = round(-sum(v / n * math.log2(v / n) for v in c.values()), 4)
        except Exception:  # noqa: BLE001
            pass
        entry = next((f for f in ctx.get("files", []) if f["name"].upper() == base.upper()), None)
        info = {"file": base, "size": len(data), "entropy_bits_per_byte": ent,
                "encrypted": ent is not None and ent > 7.5 and len(data) >= 256,
                "note": "PSP savedata is encrypted per game (sceChnnlsv / KIRK with the game's secure-file id); "
                        "not decrypted here - payload kept raw",
                "param_sfo": ctx.get("param_sfo"), "file_list_entry": entry,
                "savedata": {k: v for k, v in (ctx.get("summary") or {}).items()}}
        if ctx.get("values"):
            sp = ctx["values"].get("SAVEDATA_PARAMS")
            if isinstance(sp, Blob):
                info["savedata_params"] = {"raw": sp.data.hex(), "byte0": sp.data[:1].hex(),
                                           "note": "byte 0 = save/encryption mode flags; the rest holds hashes the firmware uses to verify the save (not checked)"}
        if len(data) % 16 == 0 and len(data) >= 16:
            info["block_aligned_16"] = True
        rep.data["psp_savedata"] = info
        if not rep.unparsed:
            rep.unparsed.append(Blob(data, 0, f"{base} (savedata payload)"))
        rep.summary = {"file": base, "encrypted": info["encrypted"], "paired_param_sfo": bool(ctx), "title": (ctx.get("values") or {}).get("TITLE"),
                       "savedata_directory": (ctx.get("values") or {}).get("SAVEDATA_DIRECTORY"), "size": len(data)}
        if not info["encrypted"]:
            rep.warn("low entropy: this savedata file may be stored unencrypted (see strings/entropy map)")


@register
class PspUpdatePsarConverter:
    id = "psp_update_psar"
    name = "PSP firmware update PSAR"
    extensions = (".psar",)
    description = "Firmware-updater DATA.PSAR ('PSAR' magic): header fields; encrypted body kept raw."

    def sniff(self, head, path):
        return 0.8 if head[:4] == b"PSAR" and len(head) >= 16 else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        ver, size1, size2, unk = struct.unpack_from("<4I", data, 4)
        rep.data = {"header": {"magic": "PSAR", "version": ver, "field_08": size1, "field_0c": size2, "field_10": unk,
                               "raw": data[:0x20].hex()}, "body": Blob(data[0x10:], 0x10, "encrypted PSAR body")}
        rep.summary = {"kind": "PSP firmware update archive (PSAR)", "version": ver, "size": len(data)}
        rep.warn("PSAR entries are encrypted (pspdecrypt keys needed); header only")
