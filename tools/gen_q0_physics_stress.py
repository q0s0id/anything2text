"""Build tests/samples/q0/gen/physics_stress.* from timeline_stress.source.json via `bin/q0dump from-json`:
runtime.physics with scenes (incl. duplicate + swapped/out-of-range values that read-side sanitize fixes),
bodies of every kind/shape/momentum with bounds, outlines (incl. a dropped <3-point part), liquids and links
(incl. ones sanitize drops). Extended by later stages for particles/lighting/3D/parents/rigs."""
import copy, json, subprocess
G = "tests/samples/q0/gen/"
src = json.load(open(G + "timeline_stress.source.json"))
P = src["decoded"]["project"]; qid = P["q0rgs"][0]["q0rg_id"]
rgba = lambda r, g, b, a: {"r": r, "g": g, "b": b, "a": a}
scene = {"q0rg_id": qid, "start_frame": 30, "end_frame": 5, "gravity": [10.5, 2e6], "air_drag": 150.0, "substeps": 0,
         "time_scale": 9.5, "walls": 0xFF, "wall_bounce": 0.25, "wall_friction": 7.0, "live": True}
scene2 = dict(scene, q0rg_id=qid + 1, start_frame=0, end_frame=10, substeps=40, time_scale=0.01, walls=3, live=False)
dup = dict(scene, start_frame=1)
def body(iid, kind, shape, **k):
    b = {"q0rg_id": qid, "instance_id": iid, "kind": kind, "shape": shape, "shape_scale": 1.25, "size": [1.0, 1.0],
         "offset": [0.0, 0.0], "turn": 0.0, "follow_art": False, "outline": [], "mass": 2.0, "bounce": 0.3,
         "friction": 0.5, "linear_damping": 0.1, "angular_damping": 0.05, "gravity_scale": 1.0, "fixed_rotation": False,
         "group": 1, "momentum": "FromMotion", "bounds": None}
    b.update(k); return b
bodies = [body(100, "Dynamic", "Box", bounds=[0.0, 0.0, 10.0, 12.5]),
          body(101, "Static", "Circle", momentum={"Manual": {"velocity": [3e6, -4.5], "spin": 2e5}}, group=99, mass=0.0),
          body(102, "Animated", "Capsule", size=[0.01, 30.0], offset=[2e5, -3.5], turn=40000.0, bounds=[5.0, 0.0, 1.0, 1.0]),
          body(103, "Dynamic", "Hull", follow_art=True, outline=[[[0.0, 0.0], [1.0, 0.0], [0.5, 1.0]], [[0.0, 0.0], [1.0, 1.0]]],
               bounce=3.0, friction=-1.0, linear_damping=500.0, angular_damping=-2.0, gravity_scale=-50.0, fixed_rotation=True),
          body(104, "Dynamic", "Outline", outline=[[[0.0, 0.0], [2.0, 0.0], [2.0, 2.0], [0.0, 2.0]]], shape_scale=100.0),
          body(0, "Dynamic", "Box"), body(100, "Static", "Box")]
liq = {"q0rg_id": qid, "liquid_id": 1, "name": "w" * 70 + "é", "source": "Stream", "region": [1.0, 2.0, 0.5, 300.0],
       "stream_velocity": [0.0, 200.0], "stream_rate": 20000.0, "max_particles": 0, "spacing": 0.5, "color": rgba(60, 140, 230, 220),
       "viscosity": 0.1, "stiffness": 0.01, "cohesion": 9.0, "gravity_scale": 1.0, "buoyancy": 0.5, "group": 40, "smoothness": 0.1,
       "layer_id": 7}
liq2 = dict(liq, liquid_id=2, name="pool", source="Block", max_particles=30000, layer_id=None, region=[-2e5, 0.0, 50.0, 50.0])
def link(lid, kind, fr, to, **k):
    l = {"q0rg_id": qid, "link_id": lid, "name": f"{kind.lower()}{lid}", "kind": kind, "from": fr, "to": to,
         "from_anchor": [1.0, -2.0], "to_anchor": [0.5, 0.25], "length": 100.0, "stiffness": 0.4, "damping": 0.15,
         "stretch": 0.0, "segments": 10, "mass": 0.2, "swing_limit": 0.0, "break_force": 0.0, "collide": False, "group": 0,
         "look": "Line", "color": rgba(90, 70, 50, 255), "width": 3.0, "layer_id": None}
    l.update(k); return l
links = [link(1, "Rope", 0, 100, segments=200, length=0.5, collide=True, group=50, look="Chain", width=0.01, layer_id=9),
         link(2, "Spring", 100, 101, stiffness=2.0, damping=-1.0, stretch=5.0, mass=0.0, look="Coil", name="s" * 80),
         link(3, "Hinge", 101, 102, swing_limit=270.0, break_force=2e9, look="Hidden", width=900.0),
         link(4, "Weld", 102, 103), link(5, "Rope", 100, 0), link(6, "Rope", 101, 101), link(4, "Spring", 100, 104)]
P["runtime"]["physics"] = {"scenes": [scene, scene2, dup], "bodies": bodies, "liquids": [liq, liq2, dict(liq2)], "links": links}
V = lambda v, var=0.0: {"value": v, "variance": var}
def emitter(eid, **k):
    e = {"q0rg_id": qid, "emitter_id": eid, "name": f"emitter{eid}", "start_frame": 0, "end_frame": 47, "shape": "Point",
         "position": [0.0, 0.0], "size": [80.0, 40.0], "angle": 0.0, "follow": None, "space": "Free", "rate": 60.0, "burst": 0,
         "max_particles": 400, "emit_seconds": 0.0, "quick_start": False, "lifetime": V(1.0, 0.3), "motion": "Gravity",
         "direction": V(270.0, 30.0), "speed": V(160.0, 50.0), "gravity": [0.0, -60.0], "radial_accel": V(0.0),
         "tangential_accel": V(0.0), "drag": V(0.4), "start_radius": V(100.0), "end_radius": V(0.0), "orbit": V(180.0, 30.0),
         "face_motion": False, "look": "Glow", "additive": True, "size_start": V(26.0, 8.0), "size_end": V(6.0, 2.0),
         "size_end_same": False, "spin_start": V(0.0), "spin_end": V(0.0), "spin_end_same": False,
         "color_start": rgba(255, 190, 70, 255), "color_start_variance": rgba(0, 40, 30, 0), "color_end": rgba(230, 50, 30, 0),
         "color_end_variance": rgba(0, 0, 0, 0), "color_sync": False, "fade_in": V(0.05), "fade_out": V(0.2), "stretch": 0.0,
         "newest_on_top": True, "edge_bounce": 0.0, "seed": 12345, "live": False, "layer_id": None}
    e.update(k); return e
looks = ["Circle", "Glow", "Square", "Star", "Spark", "Ring", {"Item": {"Asset": 50}}, {"Item": {"Q0rg": qid}}]
shapes = ["Point", "Line", "Box", "Circle", "Ring"]
ems = [emitter(i + 1, look=lk, shape=shapes[i % 5], follow=(100 if i % 2 else None), space=("Free", "Relative")[i % 2],
               motion=("Gravity", "Radius")[i % 2], layer_id=(i if i % 3 == 0 else None), live=bool(i % 2),
               quick_start=bool(i % 2), face_motion=bool(i % 2), additive=not i % 2, size_end_same=bool(i % 2),
               spin_end_same=bool(i % 2), color_sync=bool(i % 2), newest_on_top=not i % 2, seed=i * 977)
       for i, lk in enumerate(looks)]
ems[0].update(name="e" * 90, start_frame=40, end_frame=3, position=[2e5, -2e5], size=[-5.0, 3e5], angle=5e4, rate=9000.0,
              max_particles=0, emit_seconds=5000.0, lifetime=V(0.001, 1000.0), direction=V(5e4, 500.0), speed=V(-2e5, 1e6),
              drag=V(200.0, 3.0), start_radius=V(-1.0, 2e5), size_start=V(2e4, 2e4), fade_in=V(700.0, 1.0), stretch=30.0,
              edge_bounce=2.0, burst=500)
ems[1].update(max_particles=30000, direction=V(10.0, 250.0), orbit=V(2e5, 0.5), spin_end=V(-3e5, 7.25), fade_out=V(-1.0, 0.0))
ems.append(dict(ems[2], name="dup dropped"))
P["runtime"]["particles"] = {"emitters": ems}
def light(lid, **k):
    l = {"light_id": lid, "name": f"light{lid}", "kind": "Point", "enabled": True, "position": [10.0, 20.0], "follow": None,
         "color": rgba(255, 214, 150, 255), "intensity": 1.0, "radius": 180.0, "softness": 0.8, "direction": 90.0, "cone": 50.0,
         "cone_softness": 0.4, "glow": 0.15, "flicker": 0.0, "flicker_speed": 8.0, "keys": []}
    l.update(k); return l
key = lambda f, **k: dict({"frame": f, "position": [1.0, 2.0], "color": rgba(1, 2, 3, 4), "intensity": 1.0, "radius": 50.0,
                           "direction": 0.0}, **k)
lights = [light(1, kind="Spot", follow=100, name="L" * 70, intensity=9.0, radius=-1.0, softness=2.0, direction=4e4, cone=0.5,
                cone_softness=-1.0, glow=5.0, flicker=0.5, flicker_speed=90.0, position=[3e5, -1.5],
                keys=[key(5, intensity=10.0), key(1, radius=2e5), key(5, direction=1.0), key(3, position=[-3e5, 0.0])]),
          light(2, enabled=False), light(1)] + [light(10 + i) for i in range(32)]
P["runtime"]["lighting"] = {"setups": [{"q0rg_id": qid, "enabled": False, "layer_id": 78, "darkness": 1.5, "ambient": rgba(1, 2, 3, 255),
                                        "lights": lights},
                                       {"q0rg_id": qid + 1, "enabled": True, "layer_id": None, "darkness": 0.5, "ambient": rgba(20, 26, 52, 255), "lights": []},
                                       {"q0rg_id": qid, "enabled": True, "layer_id": None, "darkness": 0.5, "ambient": rgba(0, 0, 0, 0), "lights": []}]}
json.dump(src, open(G + "physics_stress.source.json", "w"))
for out in ["physics_stress.q1s", "physics_stress.q0s"]:
    r = subprocess.run(["bin/q0dump", "from-json", G + "physics_stress.source.json", G + out], capture_output=True, text=True)
    print(out, r.returncode, r.stderr[:400])
