"""Generate tests/samples/zstd/*.zst + expected.json with the zstandard module (dev venv only, never a runtime
dependency):  /workspace/a2t-devvenv/bin/python tools/gen_zstd_samples.py"""
import hashlib, json, os, random, struct
import zstandard as zs

OUT = os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "zstd")
os.makedirs(OUT, exist_ok=True)
random.seed(8878)
text = b"".join(b"line %d: the quick brown fox jumps over the lazy dog %d\n" % (i, i * i % 97) for i in range(3000))
rnd = bytes(random.getrandbits(8) for _ in range(40000))
skew = bytes(random.choice(b"aaaaaaaabbbbccd\x00\x01") for _ in range(150000))
cases = {
    "text_l1.zst": zs.ZstdCompressor(level=1).compress(text),
    "text_l19_ck.zst": zs.ZstdCompressor(level=19, write_checksum=True).compress(text),
    "random_raw.zst": zs.ZstdCompressor(level=3).compress(rnd),
    "rle.zst": zs.ZstdCompressor(level=3, write_checksum=True).compress(b"\x07" * 300000),
    "skew_huf_4streams.zst": zs.ZstdCompressor(level=9, write_checksum=True).compress(skew),
    "empty.zst": zs.ZstdCompressor().compress(b""),
}
# Blender-style: 3 frames + seekable-format seek table in a skippable frame (0x184D2A5E)
chunks = [text[:60000], skew[:70000], rnd[:5000]]
frs = [zs.ZstdCompressor(level=3).compress(c) for c in chunks]
body = b"".join(struct.pack("<II", len(f), len(c)) for f, c in zip(frs, chunks)) + struct.pack("<IBI", 3, 0, 0x8F92EAB1)
cases["blender_seekable.zst"] = b"".join(frs) + struct.pack("<II", 0x184D2A5E, len(body)) + body
exp = {}
for name, blob in cases.items():
    open(os.path.join(OUT, name), "wb").write(blob)
    plain = b"".join(zs.ZstdDecompressor().decompressobj().decompress(f) for f in (frs if name.startswith("blender") else [blob]))
    exp[name] = {"size": len(plain), "sha256": hashlib.sha256(plain).hexdigest()}
json.dump(exp, open(os.path.join(OUT, "expected.json"), "w"), indent=1, sort_keys=True)
print(exp)
