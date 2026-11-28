import os, subprocess, sys
def test_registry_concurrent_cold_load():
    # fresh interpreter so the registry is cold; many threads race on first use
    code = '''
import threading
from a2t import registry
counts = []
def w():
    counts.append(len(registry.all_converters()))
ts = [threading.Thread(target=w) for _ in range(16)]
[t.start() for t in ts]; [t.join() for t in ts]
full = len(registry.all_converters())
assert full > 50, full
assert all(c == full for c in counts), (counts, full)
print("ok", full)
'''
    src = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
    env = dict(os.environ, PYTHONPATH=src + os.pathsep + os.environ.get("PYTHONPATH", ""))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=300, env=env)
    assert r.returncode == 0, r.stderr
    assert r.stdout.startswith("ok")
