//! q0dump: the exact decoder for q0idmation files, built on the real
//! `q0s-format` crate. anything2text calls it for complete semantic JSON.
//!
//! Usage:
//!   q0dump dump <file>                  -> JSON on stdout
//!   q0dump convert <in> <out.q1s|out.q0s> [--unpacked]  -> re-save with the real writers
use std::process::ExitCode;

use q0s_format::{model::Movie, v2::ProjectV2};
use serde_json::{json, Value};

fn movie_json(m: &Movie) -> Value {
    let mut ids: Vec<_> = m.bitmaps.keys().copied().collect();
    ids.sort();
    let bitmaps: Vec<Value> = ids
        .iter()
        .map(|id| {
            let b = &m.bitmaps[id];
            json!({"id": b.id, "width": b.width, "height": b.height,
                   "rgba_len": b.rgba.len(), "rgba_hex": hex(&b.rgba)})
        })
        .collect();
    let frames: Vec<Value> = m
        .placements_by_frame
        .iter()
        .enumerate()
        .map(|(i, ps)| {
            json!({"frame": i, "placements": ps.iter().map(|p| json!({
                "frame": p.frame, "bitmap_id": p.bitmap_id, "x": p.x, "y": p.y,
                "scale_x": p.scale_x, "scale_y": p.scale_y})).collect::<Vec<_>>()})
        })
        .collect();
    json!({"kind": "q0s_v1_movie",
           "header": {"version": m.header.version, "fps": m.header.fps, "frame_count": m.header.frame_count},
           "background": {"r": m.background.r, "g": m.background.g, "b": m.background.b, "a": m.background.a},
           "bitmaps": bitmaps, "frames": frames})
}

fn hex(b: &[u8]) -> String {
    const H: &[u8; 16] = b"0123456789abcdef";
    let mut s = String::with_capacity(b.len() * 2);
    for x in b {
        s.push(H[(x >> 4) as usize] as char);
        s.push(H[(x & 15) as usize] as char);
    }
    s
}

fn q1_json(p: &q0s_format::Q1Project) -> Value {
    json!({"kind": "q1s_v1_project",
        "meta": {"name": p.meta.name, "fps": p.meta.fps, "stage_width": p.meta.stage_width,
                 "stage_height": p.meta.stage_height, "entry_scene_id": p.meta.entry_scene_id},
        "assets": p.assets.iter().map(|a| json!({"asset_id": a.asset_id, "width": a.width,
                 "height": a.height, "rgba_len": a.rgba.len(), "rgba_hex": hex(&a.rgba)})).collect::<Vec<_>>(),
        "scenes": p.scenes.iter().map(|s| json!({"scene_id": s.scene_id, "name": s.name,
                 "frame_count": s.frame_count, "layers": s.layers.iter().map(|l| json!({
                    "layer_id": l.layer_id, "name": l.name,
                    "placements": l.placements.iter().map(|p| json!({"frame": p.frame, "asset_id": p.asset_id,
                       "x": p.x, "y": p.y, "scale_x": p.scale_x, "scale_y": p.scale_y})).collect::<Vec<_>>()
                 })).collect::<Vec<_>>()})).collect::<Vec<_>>()})
}

enum Parsed {
    Movie(Movie),
    Q1(q0s_format::Q1Project),
    V2(ProjectV2),
}

fn parse(bytes: &[u8]) -> Result<(String, u16, Parsed), String> {
    if bytes.len() < 6 {
        return Err("file shorter than 6 bytes".into());
    }
    let magic = &bytes[0..4];
    let version = u16::from_le_bytes([bytes[4], bytes[5]]);
    match magic {
        b"Q0S\0" => {
            if version == 1 {
                q0s_format::parse_q0s(bytes).map(|m| ("q0s".into(), version, Parsed::Movie(m))).map_err(|e| format!("{e:?}"))
            } else {
                q0s_format::parse_q0s_v2(bytes).map(|p| ("q0s".into(), version, Parsed::V2(p))).map_err(|e| format!("{e:?}"))
            }
        }
        b"Q1S\0" => {
            if version == 1 {
                q0s_format::parse_q1s(bytes).map(|p| ("q1s".into(), version, Parsed::Q1(p))).map_err(|e| format!("{e:?}"))
            } else {
                q0s_format::v2::parse(bytes).map(|p| ("q1s".into(), version, Parsed::V2(p))).map_err(|e| format!("{e:?}"))
            }
        }
        _ => Err(format!("unknown magic {:02x?}", magic)),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().collect();
    let cmd = args.get(1).map(String::as_str).unwrap_or("");
    match cmd {
        "dump" if args.len() >= 3 => {
            let bytes = match std::fs::read(&args[2]) {
                Ok(b) => b,
                Err(e) => { eprintln!("read error: {e}"); return ExitCode::from(2); }
            };
            match parse(&bytes) {
                Ok((container, version, parsed)) => {
                    let body = match &parsed {
                        Parsed::Movie(m) => movie_json(m),
                        Parsed::Q1(p) => q1_json(p),
                        Parsed::V2(p) => json!({"kind": "project_v2", "project": serde_json::to_value(p).unwrap()}),
                    };
                    let out = json!({"q0dump": env!("CARGO_PKG_VERSION"),
                        "q0s_format_crate": "q0s-format (q0idmation)",
                        "container": container, "header_version": version, "decoded": body});
                    println!("{}", serde_json::to_string(&out).unwrap());
                    ExitCode::SUCCESS
                }
                Err(e) => {
                    println!("{}", json!({"q0dump": env!("CARGO_PKG_VERSION"), "error": e}));
                    ExitCode::from(1)
                }
            }
        }
        "convert" if args.len() >= 4 => {
            let bytes = std::fs::read(&args[2]).expect("read input");
            let unpacked = args.iter().any(|a| a == "--unpacked");
            let project: ProjectV2 = match parse(&bytes) {
                Ok((_, _, Parsed::V2(p))) => p,
                Ok((_, _, Parsed::Q1(p))) => q0s_format::migrate_v1_to_v2(p).expect("migrate v1 to v2"),
                Ok((_, _, Parsed::Movie(_))) => { eprintln!("q0s v1 bitmap movies cannot be converted"); return ExitCode::from(2); }
                Err(e) => { eprintln!("{e}"); return ExitCode::from(1); }
            };
            let out = &args[3];
            let data = if out.ends_with(".q0s") {
                q0s_format::write_q0s_v2(&project)
            } else if unpacked {
                q0s_format::v2::write(&project)
            } else {
                q0s_format::v2::write_packed(&project)
            }
            .expect("write");
            std::fs::write(out, data).expect("write output");
            ExitCode::SUCCESS
        }
        "from-json" if args.len() >= 4 => {
            // Rebuild a file from the JSON `project` that `dump` printed.
            let text = std::fs::read_to_string(&args[2]).expect("read json");
            let v: Value = serde_json::from_str(&text).expect("json");
            let pv = v.pointer("/decoded/project").cloned().unwrap_or(v);
            let project: ProjectV2 = serde_json::from_value(pv).expect("ProjectV2 json");
            let out = &args[3];
            let data = if out.ends_with(".q0s") { q0s_format::write_q0s_v2(&project) } else { q0s_format::v2::write_packed(&project) }.expect("write");
            std::fs::write(out, data).expect("write output");
            ExitCode::SUCCESS
        }
        _ => {
            eprintln!("usage: q0dump dump <file> | q0dump convert <in> <out.q1s|out.q0s> [--unpacked] | q0dump from-json <dump.json> <out>");
            ExitCode::from(2)
        }
    }
}
