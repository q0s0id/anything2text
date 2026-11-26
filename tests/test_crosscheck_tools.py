"""tools/crosscheck_midi.py (mido) and tools/crosscheck_flp.py (PyFLP, separate interpreter) as tests."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))


def test_midi_matches_mido_on_samples_and_random_corpus():
    import crosscheck_midi as C
    bad = []
    n_events = 0
    sample_dir = os.path.join(ROOT, "tests", "samples", "midi")
    for fn in sorted(os.listdir(sample_dir)):
        r = C.compare_bytes(open(os.path.join(sample_dir, fn), "rb").read(), fn)
        n_events += r.get("events", 0)
        if r["mismatches"]:
            bad.append(r)
    for name, b in C.generate(150, 11):
        r = C.compare_bytes(b, name)
        n_events += r.get("events", 0)
        if r["mismatches"]:
            bad.append(r)
    assert not bad, bad[:2]
    assert n_events > 10000


def test_same_tick_tempo_changes_use_file_order():
    # regression: two set_tempo events at one tick -> the later one in the file must win (was: the larger value)
    import mido
    import io
    from a2t import convert_bytes
    m = mido.MidiFile(type=0, ticks_per_beat=480)
    t = mido.MidiTrack()
    m.tracks.append(t)
    t += [mido.MetaMessage("set_tempo", tempo=500000, time=0), mido.MetaMessage("set_tempo", tempo=1000000, time=480),
          mido.MetaMessage("set_tempo", tempo=250000, time=0), mido.Message("note_on", note=60, velocity=1, time=480),
          mido.MetaMessage("end_of_track", time=0)]
    b = io.BytesIO()
    m.save(file=b)
    rep = convert_bytes(b.getvalue(), "t.mid")
    assert [x["microseconds_per_quarter"] for x in rep.data["tempo_map"]] == [500000, 250000]
    assert rep.data["tracks"][0]["events"][3]["time_s"] == pytest.approx(0.5 + 0.25)


def _pyflp_python():
    import crosscheck_flp as F
    py = F.pyflp_python()
    if not py:
        return None
    r = subprocess.run([py, "-c", "import pyflp"], capture_output=True)
    return py if r.returncode == 0 else None


def test_flp_events_and_model_match_pyflp():
    import crosscheck_flp as F
    if not _pyflp_python():
        pytest.skip("no interpreter with PyFLP (set PYFLP_PYTHON)")
    files = F.collect([os.path.join(ROOT, "tests", "samples", "flp")])
    files = [f for f in files if f.endswith(".flp") or "plugins" in f or "inserts" in f][:40]
    refs = F.run_pyflp(files)
    bad = [r for r in (F.compare(ref, f) for ref, f in zip(refs, files)) if r["mismatches"]]
    assert not bad, bad[:2]
    assert any("model" in r for r in refs)
