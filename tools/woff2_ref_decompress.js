// google/woff2 reference decoder via wawoff2 (emscripten build of google/woff2), used by tools/crosscheck_woff2.py.
// Setup once: mkdir -p /workspace/a2t-woff2ref && cd /workspace/a2t-woff2ref && npm init -y && npm install wawoff2
// Usage: node tools/woff2_ref_decompress.js in.woff2 out.ttf   (WAWOFF2_DIR overrides the module folder)
const fs = require('fs');
const path = require('path');
const dir = process.env.WAWOFF2_DIR || '/workspace/a2t-woff2ref';
const w = require(path.join(dir, 'node_modules', 'wawoff2'));
w.decompress(fs.readFileSync(process.argv[2])).then(o => fs.writeFileSync(process.argv[3], Buffer.from(o)));
