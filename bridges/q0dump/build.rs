// Copy q0s-format's integration tests into OUT_DIR without their inner doc
// comments so q0samplegen can include! their project builders.
use std::path::PathBuf;

fn main() {
    let tests = std::env::var("Q0_TESTS").unwrap_or_else(|_| {
        let manifest = PathBuf::from(std::env::var("CARGO_MANIFEST_DIR").unwrap());
        manifest.join("../../../q0-ref/q0s-format/tests").to_string_lossy().into_owned()
    });
    let out = PathBuf::from(std::env::var("OUT_DIR").unwrap());
    for name in ["v2_roundtrip.rs", "raster_layers.rs", "three_d.rs", "shape_tween.rs", "camera_track.rs", "editor_shadow.rs"] {
        let src = PathBuf::from(&tests).join(name);
        println!("cargo:rerun-if-changed={}", src.display());
        let text = std::fs::read_to_string(&src).unwrap_or_default();
        let cleaned: String = text.lines().filter(|l| !l.trim_start().starts_with("//!")).map(|l| format!("{l}\n")).collect();
        std::fs::write(out.join(name), cleaned).unwrap();
    }
    println!("cargo:rerun-if-env-changed=Q0_TESTS");
}
