"""Password-protected Office 2007+ documents (.docx/.xlsx/.pptx and macro/template variants).

Such a file is not a ZIP but an OLE compound file with EncryptionInfo + EncryptedPackage (+ \\x06DataSpaces
bookkeeping) — [MS-OFFCRYPTO] 2.3.4. The package is decrypted (ECMA-376 Standard AES-ECB or Agile AES-CBC with
SHA-1…SHA-512, a2t.msocrypt + a2t.aes; pure Python, `cryptography` used for speed when installed) with the
passwords given by ``--password`` / the web UI plus the Office defaults ("VelvetSweatshop" = "encrypted but no
password asked", and ""), then the decrypted ZIP goes through the normal Office converter. The report keeps the
encryption parameters (never the password) and every non-package container stream raw. Without a working
password the report says "password required" and keeps every stream (including the encrypted package) raw.
"""
from __future__ import annotations

import hashlib

from .. import msocrypt
from ..core import Blob, Report
from ..markdown import esc, table
from ..registry import register
from .legacy_common import has_stream

KINDS = {"d": "docx", "x": "xlsx", "p": "pptx"}


def is_encrypted_ooxml(root_names) -> bool:
    low = {n.lower() for n in root_names}
    return "encryptioninfo" in low and "encryptedpackage" in low


def _kind_from_path(path: str) -> str | None:
    ext = path.lower().rsplit(".", 1)[-1] if "." in path else ""
    if ext == "xlsb":
        return "xlsb"
    return KINDS.get(ext[:1]) if ext[:3] in ("doc", "dot", "xls", "xlt", "ppt", "pot", "pps") and len(ext) == 4 else None


def convert_encrypted(data: bytes, path: str, opts, cf=None) -> Report:
    from ..cfb import open_cfb
    if cf is None:
        cf = open_cfb(data)
    streams = {}
    for e in cf.walk():
        if e.type == 2:
            streams["/".join(e.path)] = cf.read(e)
    root = {k.lower(): k for k in streams if "/" not in k}
    info_raw = streams[root["encryptioninfo"]]
    pkg = streams[root["encryptedpackage"]]
    warns = [f"compound file: {w}" for w in cf.warnings]
    enc: dict = {}
    cipher = None
    zip_bytes = None
    try:
        cipher = msocrypt.parse_ooxml_encryption_info(info_raw)
    except msocrypt.CryptoError as ex:
        enc = {"status": f"unsupported: {ex}"}
    if cipher is not None:
        enc = cipher.describe()
        if cipher.unlock(msocrypt.password_list(opts)):
            try:
                zip_bytes, w = cipher.decrypt_package(pkg)
                warns += w
                enc = {**cipher.describe(), "status": "decrypted", "password": msocrypt.password_label(cipher.password)}
            except (msocrypt.CryptoError, ValueError) as ex:
                enc = {**cipher.describe(), "status": f"decryption failed: {ex}"}
        else:
            enc = {**enc, "status": "password required (supply with --password)"}
    enc["encryption_info_version"] = f"{int.from_bytes(info_raw[0:2], 'little')}.{int.from_bytes(info_raw[2:4], 'little')}" if len(info_raw) >= 4 else None

    container = []
    for name, b in streams.items():
        s = {"path": name, "size": len(b)}
        if name == root["encryptedpackage"]:
            s["sha256"] = hashlib.sha256(b).hexdigest()
            s["declared_plain_size"] = int.from_bytes(b[:8], "little") if len(b) >= 8 else None
            if zip_bytes is None:
                s["raw"] = Blob(b, None, name, "encrypted package (not decrypted)")
            else:
                s["note"] = "decrypted; contents are the document below"
        elif name == root["encryptioninfo"]:
            s["raw"] = Blob(b, None, name, "EncryptionInfo")
            if b[:4] == b"\x04\x00\x04\x00":
                s["xml"] = b[8:].decode("utf-8", "replace")
        else:
            s["raw"] = Blob(b, None, name)
            if name.startswith("\x06DataSpaces"):
                s["text"] = "".join(ch for ch in b.decode("utf-16-le", "replace") if ch.isprintable()).strip() or None
        container.append(s)

    if zip_bytes is not None:
        from ..registry import get
        rep = get("office").convert(zip_bytes, path, opts)
        if not isinstance(rep.data, dict):
            rep.data = {"document": rep.data}
        rep.data = {"encryption": enc, "container": container, **rep.data}
        rep.summary = {**rep.summary, "decrypted": enc["method"]}
        rep.source["encrypted_container"] = True
        rep.warnings[:0] = [f"document was encrypted ({enc['method']}); decrypted with {enc['password']} password"] + warns
        rep.markdown_sections.insert(0, ("Encryption", _enc_md(enc, container, opts)))
        return rep

    rep = Report("ooxml-encrypted", "Encrypted Office document (OOXML)")
    kind = _kind_from_path(path) or "unknown"
    rep.warnings += warns
    rep.warn(f"encrypted Office document not decrypted: {enc['status']}")
    rep.data = {"encryption": enc, "container": container}
    rep.summary = {"kind": kind, "encrypted": True, "status": enc["status"], "method": enc.get("method")}
    rep.markdown_sections.append(("Encryption", _enc_md(enc, container, opts)))
    rep._md_skip_full = True
    return rep


def _enc_md(enc, container, opts) -> str:
    lines = [f"- **status**: {esc(str(enc.get('status')))}"]
    for k in ("method", "key_bits", "hash", "spin_count", "csp_name", "data_integrity", "password"):
        if enc.get(k) not in (None, ""):
            lines.append(f"- {k}: {esc(str(enc[k]))}")
    if str(enc.get("status", "")).startswith("password required"):
        lines.append("\nThe document content is encrypted. Run again with `--password PW` (or the web UI password field) to convert it.")
    lines.append("\n" + table([{"stream": esc(s["path"]), "size": s["size"]} for s in container], opts))
    return "\n".join(lines)


@register
class EncryptedOoxmlConverter:
    id = "ooxml-encrypted"
    name = "Encrypted Office document (OOXML in OLE: EncryptionInfo + EncryptedPackage)"
    extensions = ()
    description = ("Password-protected .docx/.xlsx/.pptx: ECMA-376 Standard (AES-ECB) / Agile (AES-CBC, SHA-1..SHA-512) "
                   "decryption with --password or Office defaults, then the normal Office converter; locked files keep every stream raw.")

    def sniff(self, head, path):
        return 0.97 if has_stream(head, "EncryptionInfo") and has_stream(head, "EncryptedPackage") else 0.0

    def convert(self, data, path, opts) -> Report:
        from ..cfb import CFBError, open_cfb
        try:
            cf = open_cfb(data)
        except CFBError as ex:
            from .legacy_common import generic_fallback
            return generic_fallback(data, path, opts, f"damaged compound file: {ex}")
        if not is_encrypted_ooxml(e.name for e in cf.walk() if len(e.path) == 1):
            from .legacy_common import cfb_fallback
            return cfb_fallback(data, path, opts, "no EncryptionInfo/EncryptedPackage at the root")
        return convert_encrypted(data, path, opts, cf)
