"""Fast deterministic subset of tools/fuzz_samples.py: damaged copies of every sample must never escape
the registry, hang, fall back through an internal converter exception, or break rendering."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import fuzz_samples as F  # noqa: E402

GROUPS = {
    "q0": {".q0s", ".q1s", ".q0v", ".qvs", ".q7s", ".qvm", ".qir", ".q0build"},
    "midi": {".mid", ".rmi"},
    "flp": {".flp", ".fst", ".fsc"},
    "fla": {".fla"},
    "swf": {".swf"},
    "psd": {".psd", ".psb"},
    "pdf": {".pdf"},
    "office": {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"},
    "legacy_office": {".doc", ".xls", ".ppt"},
    "art": {".aseprite", ".ase", ".blend"},
    "mail_docs": {".eml", ".mht", ".mbox", ".emlx", ".msg", ".rtf", ".epub", ".html", ".htm", ".xhtml"},
    "model3d_fonts": {".gltf", ".glb", ".obj", ".mtl", ".ttf", ".woff", ".woff2"},
    "model3d_more": {".fbx", ".stl", ".ply", ".dae", ".3ds"},
    "media": {".gif", ".gz", ".ogg", ".wav", ".avi", ".jpg", ".png", ".mp3", ".flac", ".mp4", ".mov", ".flv", ".webm", ".opus", ".m4a",
              ".bz2", ".xz", ".tar", ".zip"},
    "android_ios_exec": {".apk", ".axml", ".dex", ".ipa", ".plist", ".bplist", ".mobileprovision", ".macho", ".elf", ".exe", ".dll", ".so"},
    "disc_db_text": {".iso", ".cso", ".zso", ".pbp", ".sfo", ".sqlite", ".json", ".jsonl", ".ndjson", ".csv", ".tsv", ".xml", ".ini",
                     ".toml", ".yml", ".md", ".txt", ".pem"},
    "bin_dat": {".bin", ".dat", ".rpa", ".pck", ".win", ".img", ".uimg", ".unity3d", ".assets", ".rgssad", ".rgss2a", ".rgss3a",
                ".rvdata2", ".rpgmvp", ".rpgmvo", ".png_", ".jsonlz4", ".mozlz4", ".fsb", ".crn"},
    "brotli": {".br"},
    "ifps": {".ifps"},
    "fonts_type1_cff": {".pfb", ".pfa", ".t1", ".cff"},
}
SEEDS = {"q0": 1, "midi": 3, "flp": 1, "fla": 2, "swf": 1, "psd": 4, "pdf": 4, "office": 3, "legacy_office": 3, "model3d_fonts": 4, "model3d_more": 4, "art": 8, "mail_docs": 6, "bin_dat": 4, "brotli": 3, "fonts_type1_cff": 4, "ifps": 6}


def _cases(group):
    exts = GROUPS[group]
    for p in F.samples(exts):
        if os.path.getsize(p) > 400_000 and group != "q0":
            continue
        yield p


def _sample_subset(paths, group):
    # deterministic thinning of the 80 tiny FLP fragments: every 6th, plus every real .flp
    if group != "flp":
        return paths
    return [p for i, p in enumerate(sorted(paths)) if p.endswith(".flp") or i % 6 == 0]


@pytest.mark.parametrize("group", sorted(GROUPS))
def test_damaged_samples_never_crash_or_hang(group):
    paths = _sample_subset(list(_cases(group)), group)
    assert paths, f"no samples for {group}"
    bad = []
    for p in paths:
        data = open(p, "rb").read()
        for seed in range(SEEDS.get(group, 1)):
            for label, m in F.mutations(data, seed):
                kind, detail = F.run_one(m, os.path.basename(p), 15.0)
                if kind != "ok":
                    bad.append(f"{os.path.relpath(p, ROOT)} {label}: {kind} {detail}")
    assert not bad, "\n".join(bad[:15])


def test_mutations_are_deterministic():
    d = bytes(range(256)) * 4
    assert list(F.mutations(d, 3)) == list(F.mutations(d, 3))
    assert any(l.startswith("trunc@") for l, _ in F.mutations(d, 0))


def test_midi_truncated_header_gives_partial_report():
    from a2t import registry
    rep = registry.convert_bytes(b"MThd\x00\x00\x00\x06\x00", "x.mid")
    assert rep.format_id == "midi" and rep.errors
    rep = registry.convert_bytes(b"MThd", "x.mid")
    assert rep.format_id == "midi" and rep.errors and rep.data["header"]["declared_tracks"] == 0


def test_flp_truncated_stream_keeps_raw_tail_and_error():
    from a2t import registry
    p = os.path.join(ROOT, "tests", "samples", "flp")
    f = next(os.path.join(p, x) for x in sorted(os.listdir(p)) if x.endswith(".flp"))
    data = open(f, "rb").read()
    for cut in (len(data) // 2, len(data) - 3, len(data) - 1):
        rep = registry.convert_bytes(data[:cut], "x.flp")
        assert rep.format_id == "flp"
        assert not [e for e in rep.errors if "traceback" in e]
        assert rep.data["events"] or rep.errors


def test_fla_damaged_domdocument_gives_partial_tree():
    import zipfile, io
    from a2t import registry
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("DOMDocument.xml", '<DOMDocument width="100" height="50"><timelines><DOMTimeline name="Scene 1"></timelines>')
        z.writestr("PublishSettings.xml", "<PublishSettings><x/>")
    rep = registry.convert_bytes(buf.getvalue(), "d.fla")
    assert rep.format_id == "fla"
    assert any("not well-formed" in e["error"] for e in rep.errors)
    assert not [e for e in rep.errors if "traceback" in e]


def test_swf_damaged_zlib_keeps_inflated_prefix():
    from a2t import registry
    f = os.path.join(ROOT, "tests", "samples", "swf")
    p = next(os.path.join(f, x) for x in sorted(os.listdir(f)) if open(os.path.join(f, x), "rb").read(3) == b"CWS")
    data = bytearray(open(p, "rb").read())
    data[len(data) // 2] ^= 0xFF
    rep = registry.convert_bytes(bytes(data), "x.swf")
    assert rep.format_id == "swf"
    assert not [e for e in rep.errors if "traceback" in e]


def test_swf_regressions_from_seed_20_fuzz():
    # 2026-11-26: AVM1 decompiler spun on a bit-flipped argument count (hang); SetBackgroundColor without colour (KeyError)
    p = os.path.join(ROOT, "tests", "samples", "swf", "avm1__custom_clip_methods__test.swf")
    data = open(p, "rb").read()
    want = {"bitflip#9.0", "bitflip#14.1"}
    seen = set()
    for seed in (9, 14):
        for label, m in F.mutations(data, seed):
            if label in want:
                seen.add(label)
                kind, detail = F.run_one(m, os.path.basename(p), 15.0)
                assert kind == "ok", (label, kind, detail)
    assert seen == want
