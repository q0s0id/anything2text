#!/usr/bin/env python3
"""Cross-check the Ruby Marshal decoder against the `rubymarshal` package (dev venv only).

  /workspace/a2t-devvenv/bin/python tools/crosscheck_marshal.py  -> JSON {case: "ok" | diff}
Cases: the RPG Maker generator's compat variants (rubymarshal lacks '}' / Struct / regexp) + Scripts + random graphs.
Repeated objects are compared as "$link" (identity), _dump user types by class name.
"""
import json
import os
import random
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "tools"))


def theirs_norm(v, seen):
    from rubymarshal.classes import RubyObject, RubyString, Symbol, UserDef
    if isinstance(v, (list, dict, RubyObject, UserDef)) and not isinstance(v, RubyString):
        if id(v) in seen:
            return "$link"
        seen.add(id(v))
    if isinstance(v, UserDef):
        return "$userdef:" + v.ruby_class_name
    if isinstance(v, Symbol):
        return {"$sym": v.name}
    if isinstance(v, RubyString):
        return str(v.text)
    if isinstance(v, RubyObject):
        d = {"$class": v.ruby_class_name}
        d.update({k: theirs_norm(x, seen) for k, x in v.attributes.items()})
        return d
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).hex()
    if isinstance(v, list):
        return [theirs_norm(x, seen) for x in v]
    if isinstance(v, dict):
        return {"$hash": [[theirs_norm(k, seen), theirs_norm(x, seen)] for k, x in v.items()]}
    if isinstance(v, float):
        return repr(v)
    return v


def ours_norm(v):
    from a2t.core import Blob
    if isinstance(v, dict):
        if "$link" in v:
            return v["$value"] if "$value" in v else "$link"
        if v.get("$class") in ("Table", "Color", "Tone", "Rect") and "$dump" not in v or "$dump" in v:
            if "$ivars" not in v and ("$dump" in v or "dim" in v or "red" in v or "width" in v):
                return "$userdef:" + v["$class"]
        if "$binary" in v:
            return v["$binary"].data.hex()
        if "$hash" in v:
            return {"$hash": [[ours_norm(k), ours_norm(x)] for k, x in v["$hash"]]}
        return {k: ours_norm(x) for k, x in v.items()}
    if isinstance(v, Blob):
        return v.data.hex()
    if isinstance(v, list):
        return [ours_norm(x) for x in v]
    if isinstance(v, float):
        return repr(v)
    return v


def random_graph(rng, G, depth=0):
    k = rng.randrange(9 if depth < 4 else 5)
    if k == 0:
        return rng.choice([None, True, False])
    if k == 1:
        return rng.choice([0, 1, -1, 122, 123, -123, -124, 255, 256, -256, 65535, -65536, 1 << 29, -(1 << 29), 1 << 40, -(1 << 70)])
    if k == 2:
        return rng.choice(["", "ascii", "юникод", "日本語"])
    if k == 3:
        return G.Sym(rng.choice(["a", "b", "name", "id"]))
    if k == 4:
        return rng.choice([0.5, -2.25, 1e100, float("inf")])
    if k in (5, 6):
        return [random_graph(rng, G, depth + 1) for _ in range(rng.randrange(4))]
    if k == 7:
        return {rng.randrange(100) if rng.random() < .5 else G.Sym("k%d" % i): random_graph(rng, G, depth + 1) for i in range(rng.randrange(3))}
    return G.Obj("Game::Thing", **{"v%d" % i: random_graph(rng, G, depth + 1) for i in range(rng.randrange(3))})


def main():
    import gen_rpgmaker_samples as G
    from rubymarshal.reader import loads
    from a2t.formats.rpgmaker import marshal_load
    cases = {"actors": G.actors(True), "map001": G.map001(True), "scripts": G.scripts()}
    rng = random.Random(7)
    for i in range(150):
        g = random_graph(rng, G)
        shared = [g, "s"]
        cases[f"random{i}"] = G.dump([g, shared, shared])
    res = {}
    for name, b in cases.items():
        a = ours_norm(marshal_load(b)[0])
        t = theirs_norm(loads(b), set())
        res[name] = "ok" if json.dumps(a, sort_keys=True, default=str) == json.dumps(t, sort_keys=True, default=str) else {"ours": a, "theirs": t}
    print(json.dumps(res, default=str, ensure_ascii=False))


if __name__ == "__main__":
    main()
