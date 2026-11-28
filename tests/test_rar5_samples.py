"""RAR 5 samples made with RAR 7.12 (tools/gen_rar5_samples.py, tests/samples/rar5): LZ at -m1 / -m3 / -m5, the
DELTA and E8 filters, solid, a 128 KB dictionary with a 600 KB file, AES-256 members and headers, BLAKE2sp hashes,
recovery record + quick-open data. Every member must be identical to the original (expected.json = sha256); the
same archives were checked against unrar 7.12 x (tools/crosscheck_rar.py --unrar)."""
import json
import os

import pytest

from conftest import SAMPLES
from a2t.core import Options
from a2t.markdown import render
from a2t.registry import convert_file

D = os.path.join(SAMPLES, "rar5")
EXP = json.load(open(os.path.join(D, "expected.json")))
PW = "pw5test"
FILTERS = {"normal.rar": {"DELTA"}, "solid_best.rar": {"DELTA"}, "x86.rar": {"E8"}, "delta5.rar": {"DELTA"},
           "fastest.rar": set(), "dict128k.rar": set()}


@pytest.mark.parametrize("name", sorted(n for n in os.listdir(D) if n.endswith(".rar")))
def test_rar5_samples_identical_to_originals(name):
    rep = convert_file(os.path.join(D, name), Options(passwords=("nope", PW)))
    assert rep.summary["format"] == "RAR 5" and not rep.warnings and not rep.errors, (rep.warnings, rep.errors)
    files = [e for e in rep.data["entries"] if not e.get("service")]
    got = {e["name"]: rep.children[e["child"]].source["sha256"] for e in files if e.get("child") is not None}
    assert len(got) == len(files) and got == {n: EXP[n] for n in got}
    assert all(e.get("crc_ok") or e.get("hash_ok") for e in files)
    if name in FILTERS:
        used = set()
        for e in files:
            used |= set((e.get("decoder") or {}).get("filters") or {})
        assert used == FILTERS[name]
    if name.startswith("aes"):
        assert all(e["password"] == "ok" for e in files)
    if name == "aes_headers.rar":
        assert rep.summary["password"] == "ok"
    if name == "blake2_rr_qo.rar":
        assert {e["name"] for e in rep.data["entries"] if e.get("service")} == {"QO", "RR"}
        assert all(e["hash"]["type"] == "BLAKE2sp" for e in files)
    if name == "solid_best.rar":
        assert rep.summary["solid"]
    render(rep, Options())


def test_rar5_dictionary_smaller_than_file():
    rep = convert_file(os.path.join(D, "dict128k.rar"), Options())
    e = [e for e in rep.data["entries"] if e["name"] == "long.txt"][0]
    assert e["dictionary_size"] == 128 * 1024 and e["size"] > 4 * e["dictionary_size"] and e["crc_ok"]


def test_rar5_arm_filter_libarchive_fixture():
    """libarchive's rar5_arm.rar (an ARMv7 ELF `ls`, tests/samples/rar/NOTICE): the only sample whose stream uses the
    ARM filter (RAR 7.12 did not pick it for synthetic code); identical to unrar 7.12 x."""
    rep = convert_file(os.path.join(SAMPLES, "rar", "rar5_arm.rar"), Options())
    e = rep.data["entries"][0]
    assert e["name"] == "elf-Linux-ARMv7-ls" and e["crc_ok"] and e["decoder"]["filters"]["ARM"] == 4
    assert rep.children[e["child"]].source["sha256"] == "e68c62b49184ed764f324fb4722481d60e1bf321b722238d95247f391960605c"
