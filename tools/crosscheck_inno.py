"""Cross-check the Inno Setup decoder (a2t.formats.innosetup, via the PE converter) against innoextract.

    python3 tools/crosscheck_inno.py [--fields] [--innoextract BIN] [--password PW] FILE.exe ...   (default: tests/samples/exe/inno_*.exe)

Reference (only *called*): innoextract (1.9 from Debian handles setup data up to 6.1.0; a 1.10-dev build from
git master handles 6.3 / 6.4.0.1; neither knows 6.4.2+. The unmerged PR #210 branch (dscho) reads 6.4.2 – 7.0.0.3,
the crazy-max fork up to 7.0.0.3; nothing reads 7.1.1 / 7.2.0). Checks, per installer:

* the [Files] destinations: ``innoextract -l`` lists every file entry with a data location; ours must list the
  same multiset of paths (normalised the innoextract way: ``{app}\\x`` -> ``app/x``);
* the bytes: ``innoextract -e --collisions=rename-all`` extracts every such entry; the multiset of their SHA-256
  must equal the multiset over our [Files] entries of their location child's SHA-256;
* every stored file checksum (SHA-256 / SHA-1 / MD5) verified, setup.e32 CRC verified, no warnings except the
  documented 5.5.7/5.6.0 ID ambiguity note.

* with ``--fields`` and an innoextract built with ``-DDEBUG=ON`` (its ``--debug -i`` prints every parsed record):
  record by record, the identifying strings and the option flags of [Types], [Components], [Tasks], [Dirs],
  [Files], [Icons], [INI], [Registry], [InstallDelete], [UninstallDelete], [Run], [UninstallRun], the header
  option set, language IDs / font sizes and the file locations (chunk offset / size, offset in chunk, flags).

When innoextract cannot read the installer (newer data version) only the self-checks run. Encrypted installers:
Encryption=full only needs setup.e32 verified; Encryption=yes (files) compares the paths / fields, not the bytes —
unless ``--password PW`` (repeatable; passed to a2t, the first one to innoextract) decrypts them: then ARC4 setups
(4.2 - 6.3) are byte-compared too, and 6.5+ XChaCha20 ones (which innoextract cannot decrypt) by stored checksums.
Exit status 1 on any mismatch."""
from __future__ import annotations

import collections
import glob
import hashlib
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

from a2t.core import Options  # noqa: E402
from a2t.registry import convert_bytes  # noqa: E402

OK_WARN = re.compile(r"known ambiguity of this ID")
ENC_WARN = re.compile(r"Encryption=(yes|full)|encrypted chunks")


def norm(p: str) -> str:
    p = p.replace("\\", "/")
    p = re.sub(r"\{([^{}:]+)\}", r"\1", p)
    return p


PASSWORDS: tuple = ()


def ours(path):
    data = open(path, "rb").read()
    rep = convert_bytes(data, path, Options(passwords=PASSWORDS))  # full path: DiskSpanning slices are found next to it
    ino = rep.data.get("inno_setup") if isinstance(rep.data, dict) else None
    if ino and (ino.get("encryption_header") or {}).get("use") == "full" and "files" not in ino:
        return (ino, None, None), rep
    if not ino or "files" not in ino:
        return None, rep
    paths, shas = collections.Counter(), collections.Counter()
    for f in ino["files"]:
        if f["location"] < 0 or f.get("file_type", "user_file") != "user_file":  # innoextract lists user files only
            continue
        paths[norm(f["destination"])] += 1
        if "data_child" in f:
            shas[rep.children[f["data_child"]].source.get("sha256")] += 1
    return (ino, paths, shas), rep


def reference(path, exe, extract=True):
    r = subprocess.run([exe, "-l", "-q", "--color=0", path], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    paths = collections.Counter()
    for line in r.stdout.splitlines():
        if not re.match(r'\s*- "', line):
            continue
        for q in re.findall(r'"((?:[^"\\]|\\.)*)"', line):  # one line per location, all its destinations
            if not q.endswith("/"):  # [Dirs] entries
                paths[q] += 1
    shas = collections.Counter()
    if not extract:
        return paths, shas
    with tempfile.TemporaryDirectory() as d:
        pw = [a for p in PASSWORDS[:1] for a in ("--password", p)]
        x = subprocess.run([exe, "-e", "-q", "--collisions=rename-all", *pw, "-d", d, path], capture_output=True)
        if x.returncode != 0:  # e.g. innoextract cannot decrypt 6.5+ XChaCha20 setups
            return paths, None
        for root, _dirs, files in os.walk(d):
            for n in files:
                shas[hashlib.sha256(open(os.path.join(root, n), "rb").read()).hexdigest()] += 1
    return paths, shas


def _n(x: str) -> str:
    x = re.sub(r"[^a-z0-9]", "", x.lower())
    return ALIAS.get(x, x)


# innoextract's flag wording -> a2t's (both normalised to lower-case alphanumerics)
ALIAS = {"uninstalldeletekeyifempty": "uninsdeleteentirekeyifempty", "uninstalldeletevalue": "uninsdeletevalue",
         "uninstallclearvalue": "uninsclearvalue", "uninstallrestartdelete": "uninsrestartdelete", "encrypted": "encryptionused", "onlyifdestinationexists": "onlyifdestfileexists",
         "customdestinationname": "customdestname", "neveruninstall": "uninsneveruninstall", "alwaysuninstall": "uninsalwaysuninstall",
         "uninstalldeletekey": "uninsdeleteentirekey", "recursesubdirectoriesexternal": "recursesubdirsexternal",
         "createalldirs": "createallsubdirs", "64bit": "64bit", "32bit": "32bit"}


def _quoted(line):  # innoextract prints strings in plain double quotes (no escaping)
    return re.findall(r'"([^"]*)"', line)


def ref_fields(path, exe):
    """innoextract --debug -i -> {section: [(identity tuple, frozenset(options))]} or None."""
    r = subprocess.run([exe, "--debug", "-i", "--color=0", path], capture_output=True, text=True, errors="replace")
    if r.returncode != 0 or "\nFiles:" not in r.stdout and "\nData entries:" not in r.stdout:
        return None
    out, sec, cur = collections.defaultdict(list), None, None
    hdr_opts = None
    for line in r.stdout.splitlines():
        if re.match(r"^[A-Z][A-Za-z ]+:$", line):
            sec, cur = line[:-1], None
            if sec in out:  # the closing "Languages:" summary
                sec = "_" + sec
            continue
        if sec is None and line.startswith("Options: "):
            hdr_opts = frozenset(_n(x) for x in line[9:].split(", "))
        if sec and line.startswith(" - "):
            cur = {"head": line[3:], "props": {}, "q": _quoted(line[3:])}
            out[sec].append(cur)
        elif sec and cur is not None and line.startswith("  "):
            k, _, v = line[2:].partition(": ")
            if line.startswith('  "'):
                cur["props"]["_value_name"] = _quoted(line)[0]
            else:
                cur["props"][k] = v
    res = {"header options": [((), hdr_opts or frozenset())]}
    opt = lambda e: frozenset(_n(x) for x in e["props"].get("Options", "").split(", ") if x)
    for sec, ents in out.items():
        lst = []
        for e in ents:
            q = e["q"]
            if sec == "Registry entries":
                ident = (e["head"].split("\\", 1)[0], q[0] if q else "", e["props"].get("_value_name", ""))
            elif sec == "Data entries":
                m = re.search(r"offset 0x([0-9a-f]+) size 0x([0-9a-f]+)", e["props"].get("Chunk", ""))
                fo = int(e["props"].get("File offset", "0x0"), 16)
                ident = (int(m.group(1), 16), int(m.group(2), 16), fo) if m else ()
            elif sec == "Languages":
                ident = (q[0] if q else "", int(e["props"].get("Language id", "0"), 16),
                         int(e["props"].get("Dialog font size", 0)), int(e["props"].get("Welcome font size", 0)))
            elif sec == "Files" and not q:
                ident = ("",)
            elif sec in ("Messages", "Permissions") or sec.startswith("_"):
                continue
            else:
                ident = tuple(q)
            lst.append((ident, opt(e)))
        res[sec] = lst
    return res


def our_fields(ino):
    def o(e, k="options"):  # 7.0+: innoextract folds the Bitness field back into its 32bit / 64bit flags
        return frozenset([_n(x) for x in e.get(k, [])] + ([e["bitness"]] if e.get("bitness") in ("32bit", "64bit") else []))
    res = {"header options": [((), o(ino["header"]) | o(ino["header"], "implied_options"))]}  # implied: set, not stored
    res["Types"] = [((t["name"],), frozenset(["customsetuptype"] if "CustomSetupType" in t["options"] else [])) for t in ino["types"]]
    res["Components"] = [((c["name"],), o(c)) for c in ino["components"]]
    res["Tasks"] = [((t["name"],), o(t)) for t in ino["tasks"]]
    res["Directories"] = [((d["name"],), o(d)) for d in ino["directories"]]
    res["Files"] = [((f["destination"],), o(f)) for f in ino["files"]]
    res["Icons"] = [((i["name"], i["filename"]), o(i)) for i in ino["icons"]]
    res["INI entries"] = [((i["filename"], i["section"], i["key"], i["value"]), o(i)) for i in ino["ini_entries"]]
    res["Registry entries"] = [((r["root"], r["subkey"], r["value_name"]), o(r)) for r in ino["registry_entries"]]
    res["Delete entries"] = [((d["name"],), frozenset()) for d in ino["install_delete_entries"]]
    res["Uninstall delete entries"] = [((d["name"],), frozenset()) for d in ino["uninstall_delete_entries"]]
    res["Run entries"] = [((r["filename"],), o(r)) for r in ino["run_entries"]]
    res["Uninstall run entries"] = [((r["filename"],), o(r)) for r in ino["uninstall_run_entries"]]
    res["Data entries"] = [((d["chunk_offset"], d["chunk_compressed_size"], d["offset_in_chunk"]),
                            frozenset(_n(x) for x in d["flags"] if x != "VersionInfoNotValid")) for d in ino["data_entries"]]
    res["Languages"] = [((x["name"], x["language_id"], x["dialog_font_size"], x["welcome_font_size"]), frozenset())
                        for x in ino["languages"]]
    return res


# options innoextract does not print (or prints elsewhere) for a section
IGNORE = {"Types": True, "Delete entries": True, "Uninstall delete entries": True, "Languages": True}


def compare_fields(ino, ref):
    ours_ = our_fields(ino)
    probs, n = [], 0
    for sec, rl in ref.items():
        ol = ours_.get(sec)
        if ol is None:
            continue
        if len(ol) != len(rl):
            probs.append(f"{sec}: {len(ol)} entries vs {len(rl)}")
            continue
        for (oi, oo), (ri, ro) in zip(ol, rl):
            n += 1
            if tuple(oi) != tuple(ri):
                probs.append(f"{sec}: {oi} vs {ri}")
            elif not IGNORE.get(sec) and oo != ro:
                probs.append(f"{sec} {oi}: options only ours {sorted(oo - ro)}, only innoextract {sorted(ro - oo)}")
    return probs, n


def main(argv):
    exe = "innoextract"
    fields = False
    if argv[:1] == ["--fields"]:
        fields, argv = True, argv[1:]
    if argv[:1] == ["--innoextract"]:
        exe, argv = argv[1], argv[2:]
    global PASSWORDS
    while argv[:1] == ["--password"]:
        PASSWORDS, argv = PASSWORDS + (argv[1],), argv[2:]
    files = []
    for a in argv or [os.path.join(HERE, "..", "tests", "samples", "exe")]:
        files += sorted(glob.glob(os.path.join(a, "inno_*.exe"))) if os.path.isdir(a) else [a]
    bad = 0
    for p in files:
        got, rep = ours(p)
        name = os.path.basename(p)
        if got is None:
            print(f"FAIL {name}: not decoded as Inno Setup ({rep.warnings[:3]})")
            bad += 1
            continue
        ino, paths, shas = got
        probs = []
        locs = ino.get("data_entries", [])
        enc = (ino.get("encryption_header") or {}).get("use")
        w = [x for x in rep.warnings if "Inno" in x and not OK_WARN.search(x) and not (enc and ENC_WARN.search(x))]
        if enc == "full" and "files" not in ino:  # Encryption=full: nothing past the block headers is readable without the password
            if ino.get("setup_e32") and not ino["setup_e32"].get("crc_ok"):
                w.append("setup.e32 CRC not verified")
            print(("FAIL" if w else "ok  ") + f" {name} ({ino['setup_data_version_id']}): Encryption=full, "
                  f"{len(ino.get('blocks', []))} encrypted blocks walked, setup.e32 verified {w[:3] if w else ''}")
            bad += bool(w)
            continue
        if enc == "files":  # records are plain, chunk contents encrypted: no checksums / contents to compare
            if not all(e.get("decrypted") for e in locs if e.get("encrypted")):
                locs = [e for e in locs if not e.get("encrypted")]
                shas = None
        if any(e.get("checksum_ok") is not True for e in locs):
            probs.append(f"{sum(e.get('checksum_ok') is not True for e in locs)} file checksum(s) not verified")
        if ino.get("setup_e32") and not ino["setup_e32"].get("crc_ok"):
            probs.append("setup.e32 CRC not verified")
        if w:
            probs.append(f"warnings: {w[:3]}")
        ref = reference(p, exe, extract=shas is not None)
        if ref is None:
            note = "innoextract cannot read it: self-checks only"
        else:
            rp, rs = ref
            # innoextract keys locations by (chunk, offset, size, checksum): distinct locations with identical keys
            # (e.g. two empty files of one solid chunk, Git for Windows) are listed / extracted once. Tolerated
            # when every extra path of ours is such a twin.
            keys = collections.Counter((e.get("chunk_offset"), e.get("offset_in_chunk"), e.get("size"),
                                        e.get("sha256") or e.get("sha1") or e.get("md5")) for e in locs)
            twin_locs = {e["index"] for e in locs if keys[(e.get("chunk_offset"), e.get("offset_in_chunk"), e.get("size"),
                                                           e.get("sha256") or e.get("sha1") or e.get("md5"))] > 1}
            twin_paths = {norm(f["destination"]) for f in ino["files"] if f["location"] in twin_locs}
            extra = paths - rp
            if extra and not rp - paths and set(extra) <= twin_paths:
                note_twins = f"; {sum(extra.values())} twin location(s) innoextract lists once"
                rp = paths
                if shas is not None and rs is not None and rs != shas and not rs - shas and sum((shas - rs).values()) <= sum(extra.values()):
                    rs = shas
            else:
                note_twins = ""
            if rp != paths:
                probs.append(f"paths differ: only ours {list((paths - rp).items())[:5]}, only innoextract {list((rp - paths).items())[:5]}")
            if rs is None and shas is not None:
                note_twins += "; innoextract could not extract (decrypt) it: contents by stored checksums only"
                shas = None
            if shas is not None and rs != shas:
                probs.append(f"contents differ: {sum((shas - rs).values())} only ours, {sum((rs - shas).values())} only innoextract")
            note = f"{sum(rp.values())} files identical to innoextract" if shas is not None else \
                f"{sum(rp.values())} paths identical to innoextract"
            note += note_twins
            if fields:
                fr = ref_fields(p, exe)
                if fr is None:
                    note += "; no --debug record dump (innoextract built without DEBUG)"
                else:
                    fp, nrec = compare_fields(ino, fr)
                    probs += fp[:8]
                    note += f"; {nrec} records field-compared"
        if probs:
            bad += 1
            print(f"FAIL {name} ({ino['setup_data_version_id']}): " + "; ".join(probs))
        else:
            print(f"ok   {name} ({ino['setup_data_version_id']}): {len(locs)} locations, checksums verified; {note}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
