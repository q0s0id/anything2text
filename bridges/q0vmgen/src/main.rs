//! q0vmgen gen <outdir>   : compile q0lang programs with the crate's compiler and write
//!                          <name>.qvm (Chunk::encode) + <name>.qvm.json (decoded by Chunk::decode),
//!                          and QIR bundles (Bundle::encode) + .json
//! q0vmgen check <file>   : print {"ok":..,"error":..} from Chunk::decode / Bundle::decode
use q0s_format::q0lang::{compiler, parser};
use q0vm::{Chunk, Value};
use serde_json::{json, Value as J};
use std::path::Path;

const PROGRAMS: &[(&str, &str)] = &[
    ("hello", "x = 1 + 2 * 3\ny = \"hi\"\nz = true\nw = null\n"),
    ("loops", "total = 0\nfor i in range(1, 6, 2) {\n  total = total + i\n}\n"),
    ("funcs", "pb func add a b {\n  return a + b\n}\npr func neg x {\n  return -x\n}\nr = add(2, 3)\nif r > 4 {\n  r = neg(r)\n} else {\n  r = 0\n}\nwhile r < 3 {\n  r = r + 1\n}\ns = sqrt(16)\n"),
    ("host", "import q0.layer\npb func onclick {\n  gostop! 1\n}\nlisten time.tick onclick\ngorun! 12\nq0layer.move! \"hero\" 1 2\nt = q0layer.touches(\"a\", \"b\")\nk = 7 % 3\nm = 2 ^ 3\nb = 1 <= 2\nc = 1 != 2\nn = not true\n"),
];

fn val(v: &Value) -> J {
    match v {
        Value::Number(n) => json!({"kind":"number","value":n,"bits":format!("{:016x}", n.to_bits())}),
        Value::String(s) => json!({"kind":"string","value":s}),
        Value::Ident(s) => json!({"kind":"ident","value":s}),
        Value::Raw(s) => json!({"kind":"raw","value":s}),
        Value::Bool(b) => json!({"kind":"bool","value":b}),
        Value::Null => json!({"kind":"null"}),
    }
}

fn chunk_json(c: &Chunk) -> J {
    json!({
        "constants": c.constants.iter().map(val).collect::<Vec<_>>(),
        "code_hex": c.code.iter().map(|b| format!("{b:02x}")).collect::<String>(),
        "lines": c.lines.iter().map(|l| [l.offset, l.line]).collect::<Vec<_>>(),
    })
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    match args.get(1).map(String::as_str) {
        Some("gen") => {
            let out = Path::new(&args[2]);
            std::fs::create_dir_all(out).unwrap();
            for (name, src) in PROGRAMS {
                let program = parser::parse(src);
                let compiled = compiler::compile(&program);
                let bytes = compiled.chunk.encode().unwrap();
                let decoded = Chunk::decode(&bytes).unwrap();
                assert_eq!(decoded, compiled.chunk);
                std::fs::write(out.join(format!("{name}.qvm")), &bytes).unwrap();
                let diags: Vec<String> = program.diagnostics.iter().map(|d| format!("{d:?}")).chain(compiled.diagnostics.iter().map(|d| format!("{d:?}"))).collect();
                let mut j = chunk_json(&decoded);
                j["source"] = json!(src);
                j["diagnostics"] = json!(diags);
                std::fs::write(out.join(format!("{name}.qvm.json")), serde_json::to_string_pretty(&j).unwrap()).unwrap();
            }
            // QIR: movie is a tiny q0s-like payload; icon a 1x1 PNG.
            let png: Vec<u8> = vec![0x89,b'P',b'N',b'G',0x0d,0x0a,0x1a,0x0a,0,0,0,13,b'I',b'H',b'D',b'R',0,0,0,1,0,0,0,1,8,6,0,0,0,0x1f,0x15,0xc4,0x89,0,0,0,13,b'I',b'D',b'A',b'T',0x78,0x9c,0x63,0xf8,0xcf,0xc0,0xf0,0x1f,0,0x05,0x00,0x01,0xff,0x56,0x1b,0x0b,0x4e,0,0,0,0,b'I',b'E',b'N',b'D',0xae,0x42,0x60,0x82];
            let movie = std::env::var("Q0VMGEN_MOVIE").ok().and_then(|p| std::fs::read(p).ok()).unwrap_or_else(|| b"Q0S\0movie-bytes".to_vec());
            let mut manifest = q0qir::Manifest::default();
            manifest.app.name = "Bullet Box".into();
            manifest.app.id = "com.q0s.bulletbox".into();
            for (name, icon, prefix) in [("app", Some(png.clone()), &b""[..]), ("noicon", None, &b""[..]), ("exe", Some(png), &b"MZ pretend program"[..])] {
                let bundle = q0qir::Bundle { manifest: manifest.clone(), icon_png: icon, movie: movie.clone() };
                let mut bytes = prefix.to_vec();
                bytes.extend(bundle.encode());
                std::fs::write(out.join(format!("{name}.qir")), &bytes).unwrap();
                let back = q0qir::Bundle::decode(&bytes, true).unwrap();
                let j = json!({
                    "manifest": serde_json::to_value(&back.manifest).unwrap(),
                    "icon_len": back.icon_png.as_ref().map(|v| v.len()),
                    "movie_len": back.movie.len(),
                    "bundle_len": q0qir::bundle_len(&bytes),
                    "checksum": format!("{:016x}", q0qir::checksum(&bytes[prefix.len()..bytes.len()-40])),
                    "problems": back.manifest.problems(),
                });
                std::fs::write(out.join(format!("{name}.qir.json")), serde_json::to_string_pretty(&j).unwrap()).unwrap();
            }
        }
        Some("check") => {
            let bytes = std::fs::read(&args[2]).unwrap();
            let r = if bytes.starts_with(b"QVM\0") {
                match Chunk::decode(&bytes) { Ok(c) => json!({"ok":true,"chunk":chunk_json(&c)}), Err(e) => json!({"ok":false,"error":e.to_string()}) }
            } else {
                match q0qir::Bundle::decode(&bytes, true) { Ok(b) => json!({"ok":true,"movie_len":b.movie.len()}), Err(e) => json!({"ok":false,"error":e.to_string()}) }
            };
            println!("{r}");
        }
        _ => { eprintln!("usage: q0vmgen gen <outdir> | check <file>"); std::process::exit(2) }
    }
}
