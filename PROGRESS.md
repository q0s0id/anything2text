# anything2text — progress log

Last updated: 2026-11-29 03:31 MSK (latest: **real camera DNGs checked vs LibRaw: uncompressed CFA, packed 10 / 12 / 14-bit samples, LinearizationTable**, before that **TIFF: 12-bit JPEG-in-TIFF + packed YCbCr decoded; huge-tile OOM fixed**, before that **12-bit DCT JPEGs decoded; progressive AC-refinement fix for cut files**, before that **arithmetic-coded JPEGs (SOF9 / SOF10) + lossless JPEG (SOF3, 2 – 16 bit) decoded; DNG lossless-JPEG raw tiles**, before that **incomplete progressive JPEGs: libjpeg block smoothing**, before that **ZIP method 98 (PPMd variant I) decoded**, before that **Release v0.3.0**, before that **JPEG Multi-Picture Format (MPO / phone gain maps / depth maps) + appended JPEGs as children**, before that **Exif thumbnails (child + fallback preview), complete Exif / GPS tag names, TIFF old-style JPEG thumbnail IFDs**, before that **Exif / TIFF Orientation applied to JPEG and TIFF previews**, before that **JPEG 1/8-scale DC preview for big photos**, before that **JPEG pixels decoded (pure-Python baseline + progressive, identical to libjpeg-turbo; also JPEG-in-TIFF)**, before that **TIFF fax pages (CCITT RLE / Group 3 / Group 4) + zstd decoded**, before that **TIFF deeper decoding (16/32-bit, float, planar, CMYK, predictor 3)**, before that **WebP real-world check (Google gallery, all identical) + VP8 speed-up + animation budget**, before that **split ZIP pieces: .z01 opens the whole set, later pieces point to it**, before that **WebP animations composited (blend / dispose, identical to libwebp)**, before that **lossy WebP decoded (pure-Python VP8 + ALPH alpha planes, pixel-exact with libwebp)**, before that **split ZIPs joined (.z01 + .zip sets, raw .zip.001 pieces)**, before that **RAR 5 samples from RAR 7.12, identical to unrar; 16 MB speed check**, before that **RAR 1.5 / 2.0 decompression + ciphers (pure-Python `rar15unpack` / `rar2unpack`, identical to unrar)**, before that **WebP (new `webp` converter, pure-Python VP8L lossless decode, pixel-exact vs Pillow)**, before that **Deflate64 decoded (ZIP method 9, 7z)**, before that **RAR archives (new `rar` converter: RAR 1.5 – 4.x + RAR 5 listing, pure-Python RAR 5 decompression, multi-volume sets)**, before that **password-protected ZIP entries (ZipCrypto, WinZip AES)**, before that **7-Zip archives (new `7z` converter)**, before that **Release v0.1.2**, before that **Inno Setup 4.2 – 5.4 setups decoded (pre-5.5 layouts; old CALL filter bug fixed)**, before that **Inno Setup DiskSpanning slices read**, before that **Inno Setup [Code] disassembled (new `ifps` Pascal Script bytecode converter)**, before that **Inno Setup password-protected installers decrypted (ARC4 4.2 – 6.3 and XChaCha20 6.4 – 7.2, `--password`)**, before that **Inno Setup solid chunks decoded incrementally (Git for Windows: >12 min -> 36 s; Git / KeePass / WinSCP identical to innoextract)**, before that **Inno Setup 6.5 – 7.2 setup data fully decoded (setup data 6.5.0, 6.5.2, 6.6.0, 6.6.1, 6.7.0, 7.0.0.1, 7.0.0.3, 7.1.1, 7.2.0: encryption header, ISSigKeys, per-entry Bitness, zstd; 9 ISCC releases under Wine, field-by-field identical to innoextract PR #210 for 6.5.0 – 7.0.0.3)**, then Inno Setup 5.5.0 – 6.4.x and NSIS installers; suite see the Inno 6.5+ entry)

## Done
- Real camera DNGs vs LibRaw; uncompressed CFA / packed samples / LinearizationTable (2026-11-29 03:21–03:31 MSK;
  suite 1657 passed, 15 skipped). Five public DNGs from raw.pixls.us (kept outside the repo): Leica M8 (8-bit
  uncompressed CFA + LinearizationTable), Pentax K10D (12-bit uncompressed, packed), DJI FC220 (16-bit
  uncompressed), iPhone 8 (16-bit lossless-JPEG tiles), Ricoh GR (12-bit lossless JPEG). Before: the three
  uncompressed raws were "photometric CFA not decoded" / "bits per sample [12] not decoded". Now `tiff`:
  - photometric CFA (32803) / LinearRaw (34892) decoded for every non-JPEG compression too (grey mosaic, not
    demosaiced, as the lossless path);
  - unsigned 9 – 15-bit samples (10 / 12 / 14-bit raws) unpacked MSB first, each row byte-aligned (8 samples per
    `bits` bytes, int.from_bytes), for any photometric;
  - DNG LinearizationTable (50712) applied to CFA / LinearRaw samples (codes past the end -> last entry), bits
    raised to the table's range, a `linearization` note.
  Result: all five raw images identical to LibRaw 0.22.2 (rawpy 0.28) raw_image, sample for sample. Full report
  times 12 – 34 s per file (lossless 16-bit iPhone tiles ~11 s of it, the rest PNG children / previews). Tests
  tests/test_tiff_raw_cfa.py (12: 8 – 16 bits in both byte orders with odd widths, table, LinearRaw RGB). Fuzz
  (3 generated 10 / 12 / 14-bit CFA DNGs, 25 seeds): 927 runs, 0 issues. Not yet checked: BlackLevel / WhiteLevel /
  ActiveArea (described as tags, not applied), CFA pattern names, NEF / CR2 / ARW proprietary compressions.

- TIFF: 12-bit JPEG-in-TIFF, packed YCbCr, huge-tile OOM fix (2026-11-29 02:58–03:25 MSK; suite 1645 passed,
  15 skipped). `tiff`:
  - Compression 7 with BitsPerSample 12 (DCT, Huffman or arithmetic, strips / tiles, JPEGTables or full streams):
    grey, YCbCr (-> RGB with libjpeg's 12-bit tables, as libtiff's JPEGCOLORMODE_RGB), RGB-JPEG and CMYK; the 12-bit
    samples are kept (`H` array, sample_range, preview >> 4). A stream whose precision is not 12, a component-count
    mismatch or a piece that does not decode is listed in problems (piece left blank). Verified against tifffile
    2026.11.26 + imagecodecs 2026.11.11 (libjpeg-turbo 3.2.1): `tools/crosscheck_tiff_jpeg12.py` 600 random files
    (all kinds, strips / tiles, quality 5 – 100, subsampling 1x1 / 2x1 / 2x2) identical; the djpeg-3.2-verified
    tests/samples/jpeg12 files wrapped as abbreviated strips + JPEGTables give the same sample hashes.
  - Photometric 6 without JPEG (none / LZW / Deflate / PackBits / zstd): libtiff's packed data units (sh x sv luma +
    Cb + Cr), YCbCrSubSampling 1x1 / 2x1 / 2x2 / 4x1 / 4x2 / 4x4, chroma replicated and converted with libtiff's
    TIFFYCbCrToRGBInit tables (float32 arithmetic emulated: YCbCrCoefficients, ReferenceBlackWhite and their
    defaults) -> RGB, as TIFFReadRGBAImage. `tools/crosscheck_tiff_ycbcr.py` (system libtiff 4.x via ctypes):
    1500 random files identical. Finding: libtiff itself misreads 4x4 — TIFFScanlineSize truncates (blocks x 18 / 4)
    for an odd number of blocks across, so each strip is read a few bytes short, and putcontig8bitYCbCr44tile
    adjusts fromskew with (4 * 2 + 2) instead of 18 at partial tiles; a2t decodes the units as stored (4x4 is
    outside the default crosscheck, `--with-4x4` shows the libtiff-only differences).
  - Bug found by fuzzing the new samples: a bit flip in TileLength (32 -> 134217760) made a piece buffer
    tile-sized (gigabytes; the box ran out of memory on a 30x29 image) — pre-existing for every uncompressed / LZW
    / Deflate tiled TIFF. Tiles over the pixel budget are now refused with a reason, and a piece buffer only covers
    the rows inside the image. Regression test (MemoryError under a 3 GB limit on the old code).
  - Samples tests/samples/tiff_jpeg12 (tools/gen_tiff_jpeg12_samples.py, tifffile-made, expected sample hashes) and
    tests/samples/tiff_ycbcr (tools/gen_tiff_ycbcr_samples.py, libtiff RGB hashes); tests test_tiff_jpeg12 (17),
    test_tiff_ycbcr (15). Fuzz (`--dir` tiff_jpeg12 / tiff_ycbcr / tiff, 25 seeds): 8034 runs, 0 escaped / internal
    / hang / render after the fix.
  - Not done: QM-decoder speed (profiled: 1024x768 arithmetic photo 1.24 s, `_Arith.bit` ~45 % — inlining it into
    _aac would be the next step); real camera DNGs still unchecked.

- 12-bit DCT JPEGs + AC-refinement fix for cut progressive files (2026-11-29 02:30–02:47 MSK; suite 1613 passed,
  15 skipped). `jpegdec`:
  - SOF1 / SOF2 / SOF9 / SOF10 at precision 12: 12-bit islow IDCT (PASS1_BITS 1, as libjpeg-turbo's 12-bit build),
    12-bit range limit, YCbCr / YCCK / Adobe conversion and fancy upsampling on 12-bit samples; full-precision
    samples kept (`image.precision`, `image.sample_range`), the preview / stats are scaled to 8 bits (v >> 4).
    1/8 DC preview works for 12-bit too. Verified vs libjpeg-turbo 3.2.0 (cjpeg -precision 12 / djpeg): 900 random
    files (sequential, progressive, arithmetic, optimized, restarts, all samplings) identical; 10828 cut points identical.
  - Bug found: Huffman AC refinement on cut / corrupt data — when the run of a newly non-zero coefficient passes Se
    (k = Se + 1, even 64), libjpeg still stores it through the padded natural-order table (index 63); a2t dropped it.
    Before the fix 381 (8-bit) / 235 (12-bit) of ~20000 djpeg-3.2 cut points differed, now 0. Regression test with
    a quality-100 progressive 4:2:0 file (fails on the old code).
  - New samples tests/samples/jpeg12/ (+ expected.json from djpeg 3.2), tests/test_jpeg12.py, tools
    gen_jpeg12_samples.py / crosscheck_jpeg12.py (--bits 8|12, --dc, --cuts). Fuzz: 2163 runs on the 12-bit
    samples, 0 issues.

- Arithmetic-coded + lossless JPEG, DNG lossless tiles (2026-11-29 02:00–02:29 MSK, commit 085994d; suite 1599
  passed, 15 skipped). `jpegdec`:
  - SOF9 / SOF10 (arithmetic sequential / progressive): T.81 Annex D QM decoder (Table D.2 as libjpeg's jaricom.c),
    DC / AC statistics bins per table reset at every scan start and restart, DAC conditioning (L / U / K) with
    T.81 defaults, all four progressive scan kinds, libjpeg's error state (bad code -> rest of the interval skipped,
    no check in DC refinement), 16-bit wrap of DC predictions. A marker or the end of the data reads as zero bytes,
    libjpeg decodes every MCU (no "insufficient data" stop), so block smoothing on a cut progressive arithmetic file
    uses the current status for every row. 1/8 DC preview: sequential arithmetic capped at 6 MP (the QM decoder
    walks every coefficient, ~1.4 s / MP); full decode ~2.5 s / MP (pure Python).
  - SOF3 (lossless, Huffman), as libjpeg-turbo 3 decodes it: 2 – 16-bit precision, predictors 1 – 7, the 1-D
    first-row predictor 2^(P-Pt-1) at scan start and every restart, category 16 = 32768, 16-bit wrap, point
    transform, restart intervals (must be whole MCU rows, as libjpeg requires), interleaved and per-component
    scans, any integral sampling with box upsampling (libjpeg does no fancy upsampling in lossless mode); a cut file
    gives zero differences with the predictors reset per MCU row (mid-grey), as libjpeg. `Decoder.full` keeps the
    native-precision samples; the 8-bit preview is v >> (P-8) (P > 8) or scaled to 0..255 (P < 8). Two-component
    (DNG LJ92) tiles become one grey raster with the components interleaved per column. Lossless YCbCr is
    converted with libjpeg's lossy-mode tables for the sample size (libjpeg-turbo itself refuses colour conversion
    in lossless mode: "Unsupported color conversion request"), with a note. SOF11 / hierarchical stay "not decoded".
  - jpeg converter: marker names for SOF5 – SOF15, DAC, DNL, DHP, EXP; DAC segments decoded (table, L / U / K);
    SOS segments decoded (components + tables, spectral selection / successive approximation, or predictor + point
    transform for lossless frames); lossless images get `image.precision` + per-channel `image.sample_range`.
  - tiff: compression 7 strips / tiles whose JPEG is SOF3 (DNG raws) decode at full precision (2 – 16 bit, any
    spp, CFA 32803 shown as a grey mosaic with an "not demosaiced" note, LinearRaw 34892 as grey / RGB), no colour
    conversion; damaged tiles are listed in problems.
  Verified against libjpeg-turbo built from source (3.2.0 = Pillow 13's version, `-DWITH_SIMD=0`, in
  /workspace/a2t-scratch/ljt32; Debian's djpeg 2.1.5 is no reference for cut progressive files — its block
  smoothing differs from 3.2's on Huffman files too): `tools/crosscheck_jpeg_arith.py` (random images from
  `tools/arithjpeg_enc.c` — gray / RGB / CMYK, sampling up to 4x2, quality 5 – 100, restarts, random DAC L / U / K —
  and `jpegtran -arithmetic` transcodes): over 2000 complete files identical to Pillow, 27972 cut points
  identical to djpeg 3.2; `tools/crosscheck_jpeg_lossless.py` (cjpeg 3.2 -lossless, 2 – 16 bit, all predictors,
  Pt, restarts, -sample 2x2 / 2x1 / 1x2): 1440 files + 31799 cut points identical to djpeg 3.2 at full precision.
  Finding: Pillow 13 cannot open an arithmetic JPEG longer than its read buffer (~64 KiB: "broken data stream" —
  its suspending source cannot feed libjpeg's jdarith), so a2t now previews files Pillow fails on. Samples:
  tests/samples/jpeg/*arith* (tools/gen_jpeg_arith_samples.py, jpegtran transcodes of the Huffman samples + a DAC
  file), tests/samples/jpeg_lossless (tools/gen_jpeg_lossless_samples.py, with djpeg 3.2 sample hashes in
  expected.json). Tests: test_jpeg_pixels +10, test_jpeg_lossless (22), test_tiff_lossless_jpeg (6: a reference
  LJ92 encoder round-trips every predictor / precision / 1 – 4 components; 12 / 14 / 16-bit CFA DNGs with 2- and
  4-component tiles; LinearRaw RGB; a cut tile). Fuzz (`tools/fuzz_samples.py --dir <the 14 new JPEGs> --seeds
  25`): 4326 runs, 0 escaped / internal / hang / render.

- Incomplete progressive JPEGs: block smoothing (2026-11-29 01:38–01:50 MSK, commit 84f00c0; suite 1551 passed, 15
  skipped): `jpegdec` now tracks libjpeg's progression status (Al per zigzag coefficient per component, and the status
  before each component's latest scan), the scan count and the last iMCU row the latest scan decoded with data left.
  When the file is progressive and some of the first 9 AC coefficients are not known exactly (a partial download or a
  cut file; also encoders whose scan script never finishes refining), the preview uses libjpeg-turbo 2.1+'s
  decompress_smooth_data: still-zero AC01 / AC10 / AC20 / AC11 / AC02 (and AC03 / AC12 / AC21 / AC30 + the DC itself when
  no AC data has arrived) estimated from the 5x5 neighbouring DC values, clamped to the coefficient's known bits; rows
  after the one where the data ran out use the previous status (-1 when only one scan was read). Stored coefficients
  stay as decoded; a note says so. Matching the truncation points needed two more libjpeg details: a lone 0xFF at the
  very end is a fill byte, and when the data ends right before a restart marker libjpeg decodes the next interval's
  first MCU from zero bits. A file cut inside a marker segment after a scan now gives the scans so far plus a note
  instead of an error. Verified against Pillow 13 / libjpeg-turbo 3.2: 2090 cut points inside the entropy data of 10
  progressive samples (gray / 4:4:4 / 4:2:2 / 4:2:0, odd sizes, restart intervals; with and without a trailing EOI)
  identical with JSIMD_FORCENONE=1, plus every scan boundary; with libjpeg-turbo's SIMD IDCT 16 of the 2090 differ only
  in the one garbage block decoded from zero bits (SIMD saturation on out-of-range coefficients, not reproduced).
  Baseline cut files: 264 cut points identical. tests/test_jpeg_pixels.py +2 (reference rendered in a JSIMD_FORCENONE
  subprocess). Cuts inside marker segments are not compared (Pillow's fake EOI lands inside the segment).
  Fuzz (`tools/fuzz_samples.py --dir <2 PPMd ZIPs + 3 cut progressive JPEGs> --seeds 30`, 01:50–01:54 MSK): 1845
  runs (738 .zip, 1107 .jpg), 0 escaped / internal / hang / render.

- ZIP method 98 / PPMd variant I (2026-11-29 01:19–01:37 MSK, commit c3cbc42; suite 1549 passed, 15 skipped): new
  pure-Python src/a2t/ppmd8.py — PPMd var.I rev.1 (7-Zip's "PPMd8") on an emulated 12-byte-unit heap with the exact
  sub-allocator (stamped free nodes, var.I block gluing, MoveUnitsUp, text-area expansion), both restore methods ZIP
  files use: RESTART and CUT_OFF (context tree pruned + Refresh); FREEZE (2) refused with a clear error, as 7-Zip
  does. Subbotin range coder shared with RAR 3 (`ppmd7.RangeDecRar`). `zipread` decodes method 98 entries (u16 order /
  memory MB / restore header) within the inflate budget; streamed entries without a size stop at the end mark.
  Verified: `tools/crosscheck_ppmd8.py` packs this repo's src/a2t/formats + /bin/ls with 7-Zip 25.01 at 5 settings
  (o3 / o8 a=1 / o12 a=1 / o16 / o6 16 MB) — 945 / 945 entries identical (size + CRC-32); samples
  (`tools/gen_ppmd8_samples.py`, tests/samples/ppmd8) checked by SHA-256 of the originals; the o16 1 MB samples
  hit memory exhaustion (restart path 2+ times; cut-off path with >1000 CutOff calls and text-area expansion).
  tests/test_ppmd8.py +8 (incl. 25 bit-flip corruptions, freeze / bad order / memory limit refusals). Speed ~0.3 MB/s
  (pure Python, ~0.1 MB/s with the suite running alongside); no WinZip-made sample (no WinZip on the box), so
  only 7-Zip's encoder is covered. Also: the 7z PPMd (variant H) item in the TODO was stale — done 2026-11-28 18:42
  MSK (7b01c02); per-format table corrected.

- **Release v0.3.0** (2026-11-29 00:52–01:14 MSK; built from dfe0361 "Release 0.3.0", tag v0.3.0,
  https://github.com/q0s0id/anything2text/releases/tag/v0.3.0, published 01:14 MSK): 117 converters. Suite on the release source:
  1541 passed, 15 skipped (dev tree); a fresh worktree gives 1442 passed, 114 skipped (the q0dump / q0vcheck bridge is
  not built there). Windows x64 zip: the box had been replaced at 00:32 MSK and lost Wine / Java / 7z; Debian's
  wine 10.0 fails PyInstaller's EndUpdateResourceW, so WineHQ wine-stable 11.0 was installed (i386 multiarch) with a
  fresh prefix /workspace/winbuild/prefix11 (the old /workspace/winbuild/prefix was left half-upgraded by a timed-out
  wine 11 first boot; do not use it with wine 11), RELEASING.md updated; smoke-tested under Wine 11 (`--version` 0.3.0,
  `formats` 117, MPO / progressive JPEG, G4 fax TIFFs, animated WebP converted). Android APK (openjdk 21, same keystore;
  apksigner cert SHA-256 fd5c70b1…852e = 0.2.0; aapt versionName 0.3.0 / versionCode 300 / minSdk 24) NOT emulator-tested
  (/dev/kvm not accessible to user box); app.imy extracted and run with Python 3.13 (0.3.0, 117 converters, MPO + fax
  TIFF ok). SHA256SUMS.txt re-checked against the downloaded release assets. Release files in /workspace/releases/0.3.0.

- JPEG Multi-Picture Format + appended JPEGs (2026-11-29 00:42–00:50 MSK, commit 7beab98; suite 1541 passed, 15 skipped): APP2 `MPF\0`
  segments are decoded (CIPA DC-007 index: version, image count, MP entries with type — large thumbnail VGA / full HD,
  panorama, stereo disparity, multi-angle, undefined (Ultra HDR gain maps, depth maps) — dependency flags, size,
  absolute file offset) into `data.mpf`. Everything after the primary image's EOI used to be one raw "bytes after EOI"
  blob; now MPF entries become `mpf_imageN.jpg` children and other JPEG streams appended after EOI (padding skipped)
  become `appendedN.jpg` children, listed in `data.after_eoi` and a Markdown "Images after the primary image" table; only
  the bytes that are not an image stay in `unparsed`. tests/test_jpeg_pixels.py +2 (Pillow MPO pair, three concatenated
  JPEGs with padding and a tail); fuzz 5427 runs on MPO / concatenated / Exif-thumbnail samples, 0 escaped / internal /
  hang / render.
- Exif thumbnails + tag names (2026-11-29 00:36–00:42 MSK, commits fed8cc5, dd61a2e): `parse_tiff_ifds` names every tag
  through the TIFF / Exif tables (Exif 2.32 completed: FileSource, SceneType, Contrast / Saturation / Sharpness,
  FocalPlane*, SubSecTime*, XP*, ... and GPS tags 0 – 31 from the GPS table instead of `0xNNNN`), decodes
  ExifVersion / FlashpixVersion as text, tolerates short values, and reads IFD1 separately (APP1 segment
  `decoded.ifd1`) so thumbnail tags no longer could overwrite IFD0 values. The Exif JPEG thumbnail becomes an
  `exif_thumbnail.jpg` child (`data.exif_thumbnail`: offset, length) and, when the main image is not decoded (over the
  16 MP DC budget, arithmetic / lossless / 12-bit), gives the preview instead (`image.preview_source`, upright per the
  main image's Orientation). The `tiff` converter decodes old-style JPEG (compression 6) / thumbnail IFDs whose
  JPEGInterchangeFormat points at a whole JPEG stream (Exif-style IFD1, NEF / CR2 / DNG previews; 1/8 DC scale over
  the 2.1 MP budget), also when ImageWidth is absent. Checked on 5 ianare/exif-samples camera JPEGs (Canon 40D, Nikon
  D70, Olympus C8080WZ, Sony HDR-HC3, Fujifilm E500: thumbnails found in 4, no unnamed tags left). tests +4.

- Exif / TIFF Orientation applied to previews (2026-11-29 00:04–00:45 MSK; begun by the previous session, reviewed and
  finished in this one; commit 1c70a0e; suite 1532 passed, 18 skipped — the 5 extra skips are 7z / Wine / tifffile, missing after the box was replaced at 00:32 MSK): new `imaging.apply_orientation` (orientations
  2 – 8 as row / column shuffles of 4-byte pixels) + `imaging.ORIENTATION` names. The `jpeg` converter turns the ASCII
  preview and colour stats upright per Exif Orientation (`image.orientation` note, "upright per Exif Orientation" in the
  Markdown preview line); the `tiff` converter does the same for tag 274 per IFD (`pixels.orientation`). Stored pixels
  and the PNG children keep the file's pixel order (lossless). Identical to Pillow's `ImageOps.exif_transpose` for 1 – 8:
  tests/test_jpeg_pixels.py::test_exif_orientation_applied_to_preview (8) and
  tests/test_tiff.py::test_orientation_applied_to_preview (8).

- JPEG 1/8-scale DC preview for big photos (2026-11-28 23:58–00:04 MSK, commit 7a2363e; suite 1521 passed, 13 skipped):
  JPEGs over the 2.1 MP full-decode budget (most camera / phone photos) used to get no preview. `jpegdec.Decoder(...,
  dc_only=True)` builds a 1/8-scale image from the DC coefficients (libjpeg's 1x1 IDCT: DESCALE(dc * q0, 3) + 128):
  sequential scans are still entropy-decoded (scratch block, only the DC kept, no coefficient lists), progressive AC
  scans are skipped entirely. The `jpeg` converter uses it up to 16 MP (sequential; a noisy 5 MB 12 MP q92 photo
  5.4 s) / 120 MP (progressive; 12 MP 0.5 s), with `image.scale` saying so and "scale 1/8" in the Markdown preview line.
  Identical to libjpeg's own 1/8 scaling (Pillow draft) without chroma subsampling; with 4:2:0 / 4:2:2 libjpeg uses a
  2x2 chroma IDCT where we box-upsample the chroma DC (colours differ slightly, structure identical). Scans now walk
  MCUs by index instead of materialising a unit list (memory on big images). tests/test_jpeg_pixels.py +5.
- JPEG pixels (2026-11-28 23:43–23:56 MSK, commit 4400c5e; suite 1516 passed, 13 skipped): new clean-room src/a2t/jpegdec.py decodes
  baseline / extended sequential (SOF0 / SOF1) and progressive (SOF2) Huffman JPEGs in pure Python: 8-bit, 1 / 3 / 4
  components, any sampling factors, restart intervals, DC / AC first and refinement scans with EOB runs. Output is
  libjpeg-turbo's default output bit for bit: islow integer IDCT, fancy (triangle) upsampling for 2x1 / 1x2 / 2x2,
  box replication for other factors, jdcolor's fixed-point YCbCr -> RGB, JFIF / Adobe transform / component-id colour
  space rules, Adobe-inverted CMYK and YCCK. The `jpeg` converter adds `image` (decoded_as, colour stats, ASCII
  preview, Markdown "Preview" section) to every JPEG — including JPEGs found inside PDFs, SWFs, PSDs, archives — up to
  2.1 MP (1920x1080, ~1 s / MP; larger ones get a note, no warning); damaged / truncated scans decode as far as the
  data goes with one warning (libjpeg's behaviour: finish the MCU, leave the rest of the interval). Arithmetic coding,
  lossless, hierarchical and 12-bit JPEGs get a "not decoded" note. TIFF compression 7 (new-style JPEG strips / tiles
  + JPEGTables, YCbCr -> RGB like libtiff's JPEGCOLORMODE_RGB, RGB / gray / CMYK) now decodes too; read_ifd keeps
  each value's bytes as a 4th tuple item (UNDEFINED values were only capped hex). Verified: tools/crosscheck_jpeg.py
  2300 random Pillow encodes (baseline / progressive, 4:4:4 / 4:2:2 / 4:2:0, gray / RGB / CMYK, q 5 – 100, optimize,
  restart markers) + imagecodecs 1x2 / 4x1 sampling and CMYK / YCCK + 38 LibreOffice gallery photos + 29 of Go's 30
  image/testdata JPEGs identical to Pillow; 230 random JPEG TIFFs (Pillow / tifffile, strips / tiles, YCbCr / RGB /
  gray) identical to Pillow. The one difference: Go's video-001.progressive.truncated.jpeg (a progressive file that
  stops after 4 scans), where libjpeg applies its block smoothing to the incomplete coefficients and we do not.
  New samples tests/samples/jpeg/ (tools/gen_jpeg_samples.py, 9 JPEGs + 2 JPEG TIFFs) and tests/test_jpeg_pixels.py
  (23); fuzz `--dir tests/samples/jpeg --seeds 30` 4059 runs, 0 escaped / internal / hang / render (a mutation loop
  first found an over-long DC category and short SOF / SOS bodies raising plain Python errors; fixed).
- TIFF fax / CCITT + zstd (2026-11-28 23:35–23:43 MSK, commit c120203; suite 1493 passed, 13 skipped): new clean-room
  src/a2t/ccitt.py decodes bilevel TIFF strips / tiles in CCITT RLE (compression 2, byte-aligned Modified Huffman rows),
  T.4 / Group 3 (3: 1-D and 2-D per T4Options bit 0, EOLs with or without byte-aligned fill) and T.6 / Group 4 (4),
  FillOrder 2 (LSB first); code tables from T.4, 2-D modes (pass / horizontal / vertical +-3). Bits come back the way
  libtiff returns them (1 = the code's black), the photometric decides the display. A damaged stream keeps the rows
  decoded so far (rest code-white) and gives one report warning + `decode_notes.problems` instead of no pixels; input
  capped at ~14 bits a pixel. zstd strips (50000) through a2t.zstd. Fax scans used to show "compression CCITT T.6 not
  decoded". tools/crosscheck_ccitt.py: 4800 random Pillow / libtiff images (CCITT RLE, G3 with T4Options 0 / 1 / 4 / 5, G4,
  random FillOrder / RowsPerStrip, widths up to 3000) identical to the source pixels; a 1728x2200 text page decodes in
  0.6 – 0.75 s. Side finding: Pillow 13.0 reads ~1 in 600 of the random CCITT RLE files differently from the image it
  wrote (libtiff side, not ours; tests/test_tiff_fax.py::test_ccitt_rle_rows_byte_aligned pins a 3x2 case by hand).
  New samples tests/samples/tiff_fax/ (tools/gen_tiff_fax_samples.py: the same page as RLE, G3 1-D, G3 2-D, G3 2-D
  aligned + LSB-first, G4, G4 in 10-row strips, a damaged G4, an RGB zstd file) and tests/test_tiff_fax.py (17);
  fuzz `--dir tests/samples/tiff_fax --seeds 30` 2952 runs, 0 escaped / internal / hang / render.
- TIFF deeper decoding (2026-11-28 ~23:00 + 23:17–23:35 MSK; begun by the previous session, finished in this one; commit b20dfd2; suite 1476 passed, 13 skipped under system python3 — the 10 extra skips are 8 tifffile tests + chmlib / cabextract / msitools / tnefparse / pyxlsb missing on this box; dev venv: tests/test_tiff_deep.py 21 passed): tiff.py `decode_samples` gives the
  samples at full precision (typed `array`, 1 – 8 bytes per sample) for 1 / 2 / 4 / 8 / 16 / 32-bit unsigned and signed
  integers and 32 / 64-bit floats (SampleFormat), planar configuration 2 (strips and tiles), CMYK (Separated, InkSet 1),
  predictor 2 at every integer depth and predictor 3 (floating point, libtiff's byte-plane shuffle); palette up to 16
  bits. `decode_image` maps them to the 8-bit preview: > 8-bit integers shifted (signed ones offset first), floats
  scaled linearly from their finite min / max, CMYK -> RGB with Pillow's formula (no ICC); `decode_notes`
  (display_mapping, sample_range, associated alpha) in the IFD's image info. New samples tests/samples/tiff_deep/ (8,
  tifffile, tools/gen_tiff_samples.py) and tests/test_tiff_deep.py (21: samples identical to tifffile, previews
  identical to Pillow for CMYK / planar / 2- and 4-bit); 1398 random tifffile layouts (8 dtypes x 1/3/4 samples x
  none/LZW/Deflate/PackBits x predictors x planar x tiles / strips x byte order) identical to tifffile; fuzz
  `--dir tests/samples/tiff_deep --seeds 40` 3912 runs, 0 escaped / internal / hang / render. 2000x2000 RGB LZW 2.1 ->
  0.7 s. tifffile / numpy live only in the dev venv, so these 8 tests skip under the system python3.
- WebP real-world check + speed (2026-11-28 22:50–22:58 MSK, commit 69a070e; suite 1465 passed, 3 skipped): the
  Google WebP gallery (5 lossy photos up to 1280x720, 5 lossy+alpha and 5 lossless images of gallery3, 2 animations
  from gstatic / the web; downloaded for the check only, not committed) converts with every still image and every
  composited animation frame (100 / 100 and 12 / 12) identical to Pillow. VP8 speed-up: lookup tables for the YUV ->
  RGB conversion and an early-out ordering of the loop-filter tests (1280x720 lossy decode 2.0 -> 1.4 s; random cwebp /
  Pillow / libvpx batteries rerun, still 0 differences). Animations: the fixed 64-frame decode cap became a budget
  (400 frames / 12 MP of summed frame rectangles) with one warning and `not_decoded` on the later frames
  (tests/test_webp.py::test_animation_decode_budget); the 100-frame gallery animation now decodes fully (20 s).
- Split ZIP pieces (2026-11-28 22:45–22:50 MSK, commit fa93a77; suite 1464 passed, 3 skipped): opening `name.z01`
  now reads the whole Info-ZIP set through `name.zip` (was: local-header scan of the first part with size / CRC errors);
  `opened_from_part` + parts table. Later pieces (`name.z02` .., `name.zip.002` ..), which have no signature and used to
  fall to the generic binary report, are claimed by `zip` (path-based sniff 0.7, only when the set's `.zip` / `.001`
  is next to them) and get a short "ZIP split part" report: part N of M, which file holds the whole archive, every
  entry whose header / data lie in this piece (offset and byte count in the piece, starts here or continues), the
  piece's bytes kept raw. So converting a directory with a split set gives one full report (two for Info-ZIP: .z01
  and .zip) plus pointers instead of entropy maps. 6 more tests in tests/test_zip_split.py.
- WebP animation compositing (2026-11-28 22:38–22:44 MSK, commit 4c43650; suite 1459 passed, 3 skipped): webp.py
  `_composite` renders every ANMF frame onto the canvas the way libwebp's WebPAnimDecoder does (transparent canvas,
  key-frame rule, dirty-rectangle clearing, dispose-to-background, alpha blend only outside a just-disposed rectangle,
  non-premultiplied blending in libwebp's fixed point) -> a `frameN_canvas.png` child per frame (`canvas_png_child`),
  next to the per-frame rectangle PNGs. Identical to Pillow's frames on 310 random Pillow animations (lossy / lossless /
  mixed, sub-rectangles, alpha, kmin / kmax) and on new sample tests/samples/webp/anim_composite.webp (lossy + alpha,
  ANMF flags rewritten in tools/gen_webp_lossy_samples.py: an alpha-blended frame disposed to background, then a blended
  frame overlapping it). tests/test_webp.py::test_animation_canvases_match_libwebp (3 files). Budget: canvas <= 4 MP.
- Lossy WebP decoded (2026-11-28 22:16–22:37 MSK, commit d21d7e2; suite 1456 passed, 3 skipped): new
  src/a2t/vp8.py, a pure-Python VP8 key-frame decoder (RFC 6386): boolean decoder in libwebp's representation, segment /
  loop-filter / quantiser headers, coefficient-probability updates, 1 – 8 token partitions, 16x16 + all ten 4x4 + chroma
  intra modes with libwebp's edge rules (127 / 129 borders, replicated top-right), WHT / IDCT, int16 coefficient stores,
  normal and simple loop filters (sharpness, per-segment levels, ref / mode deltas, inner edges only for 4x4 or coded
  MBs), then YUV 4:2:0 -> RGB with libwebp's fancy upsampler and fixed-point colour conversion. Tables in
  src/a2t/vp8_tables.py (RFC 6386 data). webp.py: ALPH alpha planes decoded (raw or headerless VP8L green channel; the
  VP8L decoder now has `_vp8l_stream` for that; horizontal / vertical / gradient unfiltering as libwebp), lossy stills
  and lossy animation frames get pixel stats, ASCII preview and a PNG child (RGBA when ALPH is present); per-image info:
  filter type / level / sharpness, segments, partitions, MB counts (i16 / i4 / skipped), mode histograms. **Pixel-exact
  with libwebp (Pillow) on every image tried**: 360 random Pillow images (sizes 1x1 – 200x150, q 0 – 100, methods 0 – 6),
  300 random cwebp 1.5 encodes (simple / strong filter, sharpness 0 – 7, 1 – 4 segments, sns, -af, -sharp_yuv, alpha
  method 0 / 1 with all alpha filters), 80 libvpx key frames (ffmpeg, 1 / 2 / 4 / 8 token partitions, loop-filter
  deltas) wrapped as WebP, hand-built raw ALPH planes with each filter. Speed: 1024x768 q80 in 2.2 s; budget 4 MP.
  Mutation fuzz (400 corrupted / truncated lossy files): no escaped exceptions, worst 1.7 s. New samples
  (tools/gen_webp_lossy_samples.py: Pillow + cwebp + ffmpeg/libvpx): lossy_odd (77x45), lossy_alpha (VP8L gradient-
  filtered alpha), lossy_anim (3 lossy frames), lossy_simple_filter (simple filter, sharpness 3, 4 segments),
  lossy_alpha_raw (raw alpha, vertical filter), lossy_partitions (8 token partitions, skipped MB); tests/test_webp.py
  (+9 tests: pixel-exact on 7 lossy files, every intra mode / alpha variant exercised, lossy animation frames, damaged
  input). README lists WebP and TIFF (both were missing). Not done: animation compositing onto the canvas (frames are
  still decoded one by one), VP8L / VP8 speed-ups (lookup tables for the YUV conversion), a real-world WebP corpus run.
- Raw split ZIPs (2026-11-28 21:50–21:57 MSK, commit d40e64f; suite 1446 passed, 3 skipped): `name.zip.001` (7-Zip `-v`:
  one archive cut into pieces, no end record in the first) opened at the first piece now joins `.002`, `.003`, ...
  from the same directory (budget-capped) and reads the result as one archive (`parts` table). A missing piece stops
  the join: the first piece alone is read by the local-header scan, as before. Sample: tests/samples/zipsplit/raw.zip.001
  - .003 (7z -v20k, added to tools/gen_zipsplit_samples.py), identical to the originals and to `7z x`; 2 more tests
  in tests/test_zip_split.py.
- Split ZIP archives (2026-11-28 21:42–21:50 MSK, commit e4f73f1; suite 1444 passed, 3 skipped): opening the last part
  (`name.zip` whose end record has a disk number > 0) now reads `name.z01` .. `name.zNN` from the same directory and
  joins them (`a2t.zipread.ZipArchive(data, disk_starts=...)`: central-directory, zip64 locator and local-header offsets
  are taken relative to their part; entry `part` numbers; `parts` table + `split_parts` in the summary). The last part
  is sniffed by name (it starts mid-data), a first part or a single-part split archive by its spanning marker
  (`PK\x07\x08` / `PK00` before the first local header). A missing part is a warning; entries in it are not found and
  an entry running into it fails its CRC (both reported, nothing misattributed). An end record with a disk number but no `.z01`
  next to it is read as before (writer quirk). Sample: tests/samples/zipsplit (Info-ZIP
  zip 3.0 `-s 64k`, tools/gen_zipsplit_samples.py: entries starting in parts 1, 2 and 3, two crossing boundaries),
  identical to the originals and to `7z x`; ZipCrypto split archive (`zip -s 64k -e`) checked by hand.
  tests/test_zip_split.py (4 tests). (Opening from `.z01` DONE 22:50 MSK; raw `.zip.001` splits: see that entry.)
- RAR 5 samples from RAR 7.12 (2026-11-28 21:32–21:41 MSK, commit 9be4f47; suite 1440 passed, 3 skipped): until now
  a2t.rar5unpack was checked only on libarchive fixtures (<= 366 KB) via CRC32 / BLAKE2sp. tools/gen_rar5_samples.py
  (RARLAB rar 7.12, -ma5) -> tests/samples/rar5 (9 archives): -m1 / -m3 / -m5, solid, DELTA (auto for audio / image, forced
  5-channel -mc5d+) and E8 (-mce+) filters, -md128k with a 600 KB file, AES-256 -p (solid) and -hp, BLAKE2sp (-htb),
  recovery record + quick-open; every member identical to the originals and to `unrar x` 7.12
  (`crosscheck_rar.py --unrar`); tests/test_rar5_samples.py (11 tests). RAR 5 members now report the filters the
  stream used (`decoder.filters`, as RAR 2.9 - 4.x members already did). Speed check by hand (not committed): a 16 MB
  mixed text / random / run file (-m3, 4.7 MB packed) decodes in 4.6 s with 95 MB peak RSS, an 11.8 MB word-soup text
  (-m5 -md32m) in 2.2 s, both identical to the original. RAR 7.12 never chose the ARM filter for synthetic ARM code
  (BL every few words; also with ELF / PE ARM headers), so libarchive's rar5_arm.rar (ARMv7 ELF, 4 ARM + 2 DELTA
  filter blocks) was added to tests/samples/rar: identical to unrar. The E8E9 filter is still not covered by any sample.
- RAR 1.5 / 2.0 formats (2026-11-28 21:01–21:31 MSK, commit a4ee3c1; suite 1429 passed, 3 skipped): finished the RAR 2.x work an
  earlier session left uncommitted, and added RAR 1.5. New pure-Python `a2t.rar2unpack` (unpack versions 20 / 26: Huffman
  LZ blocks with 4 old distances + "repeat last match", multimedia / audio blocks with 1 - 4 channels and per-channel
  adaptive predictors, table updates between solid members), `a2t.rar15unpack` (unpack version 15: adaptive flag / literal
  / distance rankings, short / long matches, the pure-literal mode; solid via the archive flag, because RAR 1.5 has no
  per-file solid flag; plus the RAR 1.5 byte-stream cipher) and `a2t.rar20crypt` (the RAR 2.0 block cipher); all written
  from the format's behaviour with unrar's sources as the reference, no code taken. With --password the password whose
  output passes the CRC32 wins (RAR 1.5 / 2.0 have no check value); members over 4 MB packed are not decrypted (the
  pure-Python ciphers run at ~0.4 MB/s) and say so. RAR 1.5 - 2.x comments embedded in the archive / file headers
  (header CRC covers only the fixed part) decoded (stored, v15, v20, v29) with their CRC16; RAR 2.x UO_HEAD Unix owner
  subblocks read; RAR 1.5 - 2.x archives without an end-of-archive block no longer warn ("end_block": "none ..."; RAR
  3.x+ archives - extended time / salt / Unicode names / service blocks - still do). Samples: tests/samples/rar2 (8
  archives from RAR 2.90 under Wine, tools/gen_rar2_samples.py: -m1 / -m3 / -m5, solid -md64, -mm / -mmf audio with
  8-bit mono + 16-bit stereo, -p stored + solid, -z comment), tests/samples/rar15 (7 archives from RAR 1.55 for DOS
  under DOSBox, tools/gen_rar15_samples.py: -m1 / -m3 / -m5, a 92 KB file across the 64 KB window, solid, -p stored +
  solid, -z comment) and two rarfile fixtures (ISC; RAR 2.0 cipher + file comments, RAR 1.5 comments), all decoded
  members identical to the originals (sha256) and to `unrar x` 7.12 (`crosscheck_rar.py --unrar`). Not committed,
  checked by hand: RAR 2.90 stress archives (11 files, 2.5 MB: random, zeros, mixed, mono / stereo / 3- / 4-channel audio - the decoder saw audio blocks with 1, 3 and 4 channels; 2 not produced -, -mm /
  -mmf, -md256 / -md4096, solid, -p solid + audio) and RAR 1.55 -m2 / -m5 archives of the same files: every member CRC ok,
  identical to unrar; the 21-member solid RAR 1.5 archive inside rar155.exe (the RAR 1.55 distribution SFX) decodes with
  every CRC ok and its 16 KB v15 comment CRC ok. Mutation fuzz (bit flips / overwrites / truncation of the samples,
  random streams into both decoders): no escaped exceptions, no hangs. tests/test_rar2.py (27 tests). Not done: the RAR
  1.3 cipher and pre-1.5 (RE~^) archives; RAR 2.0 passwords are taken as UTF-8 bytes (RAR 2.x used the OEM code page:
  identical for ASCII only); no RAR 1.5 / 2.0 multi-volume or > 4 GB sample was available.
- WebP (2026-11-28 20:00–20:10 MSK, commit 2a22e25; suite 1402 passed, 3 skipped): new src/a2t/formats/webp.py (`webp`
  converter, registered ahead of the generic RIFF walk, which keeps only a RIFF fallback). VP8X flags + canvas, ICCP (header,
  description, tag table), EXIF via containers.parse_tiff_ifds, XMP as text, ANIM (background, loop count) + ANMF frames
  (offset, size, duration, blend, dispose, per-frame bitstream), ALPH header (compression/filter/preprocessing), VP8 lossy
  frame header (keyframe, version, show_frame, partition size, dimensions + scale; lossy pixel decode not implemented and
  recorded as such). **VP8L lossless decoded in pure Python** (all four transforms, colour cache, meta Huffman codes, LZ77
  distance map) -> pixel stats, ASCII preview, PNG child per still image / per lossless animation frame; pixel-exact vs
  Pillow on 5 lossless samples (RGB, RGBA, 2-colour packed palette, gradient, noise with 5 Huffman groups). Samples via
  tools/gen_webp_samples.py into tests/samples/webp/; tests/test_webp.py.
- Tiled TIFF verified (2026-11-28 19:44–19:50 MSK, commit 0beca01; suite 1392 passed, 3 skipped): tools/gen_tiff_samples.py now builds
  tiled TIFFs by hand (Pillow writes no tiles; tifffile not installed): tiled_rgb_deflate_pred.tif (37x23 RGB, 16x16 tiles,
  partial edge tiles, Deflate + predictor 2) and tiled_gray_raw.tif (40x33 gray, uncompressed); tests/test_tiff.py::test_tiled
  checks the Tile* tags and that decoded pixels equal Pillow's (the tile path needed no fix). Full suite before: 1387 passed, 3 skipped.
- TIFF / BigTIFF / DNG (2026-11-28 19:25–19:35 MSK, commit a805a23; suite 1387 passed, 3 skipped): new
  src/a2t/formats/tiff.py (`tiff` converter; TIFF used to fall to generic). Classic + BigTIFF headers, the whole IFD
  chain (pages), SubIFDs (330), Exif / GPS / Interop IFDs, every tag with its name (baseline, Exif, DNG tables) and
  typed value (all 18 field types; long arrays capped at 64 shown values), compression / photometric meanings, XMP as
  text, DNG version + UniqueCameraModel in the summary. Strips and tiles of 1-bit bilevel and 8-bit gray(+alpha), RGB(A)
  and palette images decoded (none / LZW / Deflate / PackBits, horizontal predictor 2) → pixel stats + PNG children.
  12 samples from Pillow + libtiff (tools/gen_tiff_samples.py), decoded pixels identical to Pillow's RGBA on every page
  (tests/test_tiff.py, 26 tests).
- Deflate64 (2026-11-28 17:55–18:01 MSK, commit 2c2436e; suite 1325 passed, 5 skipped): new src/a2t/inflate64.py,
  pure-Python Deflate64 decoder (64 KiB window, length code 285 = base 3 + 16 extra bits, distance codes 30 / 31),
  wired into ZIP method 9 (budget-capped like Deflate) and 7z method 040109. Verification: tests/samples/deflate64
  (d64.zip, d64.7z built with 7-Zip 25.01 by tools/gen_deflate64_samples.py; far.bin uses distance codes 30 / 31)
  decode to the originals' sha256; 7-Zip's encoder emitted no length code 285, so that path is tested with a
  hand-built fixed-Huffman stream; plain zlib stored / Huffman-only / fixed streams decode too. A 2.3 MB -mx9
  Deflate64 ZIP of a source tree (126 files) was identical to `7z x` (checked by hand, not committed).
- Session choice (2026-11-28 17:12 MSK): the last sessions went deep on installers (Inno / NSIS / MSI); this one went to
  broad-value archive formats instead. `.7z` and `.rar` — two of the most common archive types people hand to an AI —
  fell to the generic converter (strings + hex), and password-protected ZIPs kept every entry raw.
- RAR multi-volume sets (2026-11-28 17:48–17:53 MSK, commit f83aeae; suite 1320 passed, 5 skipped): opening the first
  volume (`name.partN.rar` with the same digit width, or old-style `name.rar` + `name.r00`, `.r01`, …; RAR 5 main header
  without a volume number, RAR 4 first-volume flag or a non-partN>1 name) reads the following volumes from the same
  directory; split members (split_after → split_before chain, same name, service records skipped) are joined, checksum
  taken from the last part, `volumes` list per member + archive volume table. libarchive fixtures: the 8-volume RAR 5
  set (two ELF binaries of 144 / 366 KB, compressed, split over 3 and 6 volumes) decodes with CRC32 ok; the 3-volume
  RAR 4 stored set ok (tests/samples/rar/volumes, 11 files).
- RAR 5 decompression (2026-11-28 17:40–17:48 MSK, commit 321ed6a; suite 1318 passed, 5 skipped): new pure-Python
  `a2t.rar5unpack` (written from the published format behaviour, unrar's Unpack5 as the reference, no code taken):
  block headers with their checksum byte, bit-length code + 430-entry table set (main / distance / low-distance /
  repeat-length), canonical Huffman with a 10-bit quick table, LZ matches (length bonus for distances > 0x100 / 0x2000 /
  0x40000), 4 repeat distances + repeat-last slot, filters DELTA / E8 / E8E9 / ARM applied on the output while matches use
  the unfiltered history, solid streams across members, AES-256 members decrypted first. RAR 5 hashes: BLAKE2sp
  implemented on hashlib.blake2s tree parameters (empty-input vector dd0e8917… matches), HMAC'd CRC32 / BLAKE2sp of
  encrypted members ("use MAC for checksums") verified. Verification: 54 compressed members across the libarchive RAR 5
  fixtures (ARM filter ELF, solid sets, encrypted, window grow / shrink) decode with CRC32 / BLAKE2sp ok; the
  deliberately broken fixtures (bad tables, loop bug, window leak) are rejected, as `7z t` also rejects them. The local 7z
  (25.01) has no RAR codec ("Unsupported Method"), so byte-for-byte comparison with 7z was not possible for compressed
  members — the archive checksums are the evidence; `crosscheck_rar.py` now says so instead of reporting a diff.
- RAR archives (2026-11-28 17:31–17:40 MSK, commit 93349e1; suite 1313 passed, 5 skipped): new `rar` converter (115
  converters), `src/a2t/formats/rar.py`. RAR 1.5 – 4.x: marker / archive / file / service / end blocks with header CRC16,
  archive flags (volume, comment, lock, solid, recovery, encrypted headers, first volume), file records (64-bit sizes,
  host OS, DOS time + extended-time fractions for mtime / ctime / atime / arctime, attributes, version, method, dictionary,
  split / solid / encrypted / salt, Unicode names via the FHD_UNICODE encoding). RAR 5: vint headers with CRC32, main
  header (volume number, solid, locked, recovery, quick-open / recovery locators, original name / time), file + service
  records (compression info: algorithm version, solid, method, dictionary incl. RAR 7 fractions; host OS, attributes,
  Unix / FILETIME times with ns, CRC32, BLAKE2sp hash, encryption record with KDF rounds / salt / IV / check value
  verified, redirections (symlink / junction / hard link / file copy), Unix owner, file version), encryption header —
  headers decrypted with `--password` (PBKDF2-HMAC-SHA256 key + password check value). Stored members converted as
  children with CRC32 checked (RAR 5 AES stored members decrypted); RAR 4 compressed and RAR 4 encrypted data listed,
  packed bytes kept raw (later commit: RAR 5 compressed decoded). Samples: 23 libarchive test fixtures (BSD-2-Clause,
  `tests/samples/rar/NOTICE`, THIRD_PARTY_NOTICES row); `expected_7z.json` = `7z l -slt` listing (TZ=UTC, 7-Zip prints
  RAR 5 times in local time); `tools/crosscheck_rar.py`: on all 121 libarchive RAR files 81 identical to 7z's listing,
  the rest are multi-volume parts (7z merges volumes; handled in the later commit), RAR 4 encrypted headers (not
  attempted) or corrupt fuzz files that 7z rejects and a2t lists. RAR SFX: the PE converter's overlay child is detected
  as RAR (libarchive's RAR 4 / RAR 5 sfx.exe checked by hand, not committed). tests/test_rar.py.
- Password-protected ZIP entries (2026-11-28 17:26–17:31 MSK, commit e803434; suite 1281 passed, 5 skipped): new
  `a2t.zipcrypt`: ZipCrypto (keys from the CRC table, 12-byte header, check byte = CRC high byte or, with a data
  descriptor, the DOS-time high byte; both accepted; password tried as UTF-8 / cp437 / cp1252 bytes) and WinZip AES
  (extra field 0x9901 AE-1 / AE-2, strength 1–3, PBKDF2-HMAC-SHA1 1000 rounds, 2-byte verifier, AES-CTR little-endian
  counter from 1, HMAC-SHA1 auth code checked, AE-2 CRC 0 skipped). `ZipArchive.read(e, passwords=...)`: callers that
  pass no passwords (Office, APK, EPUB readers) keep the old behaviour; the ZIP converter passes `--password`; per
  entry `encryption` / `password` (ok / wrong / not given) / `aes_auth_ok`, summary password status; a CRC failure
  after a passing ZipCrypto check byte is reported as a probable wrong password. xz (method 95) entries now decoded.
  Samples from 7-Zip 25.01 (`tools/gen_zip_encrypted_samples.py`: ZipCrypto deflate / store, AES-256 deflate / LZMA,
  AES-128 BZip2) identical to `7z x`; a streamed (data descriptor) ZipCrypto archive and an AE-1 archive built in the
  tests; pure-Python AES path tested. tests/test_zip_encrypted.py.
- 7-Zip archives (2026-11-28 17:13–17:25 MSK, commit 054fb66; suite 1270 passed, 5 skipped): new `7z` converter (114
  converters), `src/a2t/formats/sevenzip.py`, layout from 7zFormat.txt. Signature header (start-header CRC, next header
  offset / size / CRC), header plain or encoded (packed and / or 7zAES-encrypted, CRC checked), PackInfo / UnPackInfo /
  SubStreamsInfo, folders with full coder graphs (bind pairs, packed streams; resolved recursively), FilesInfo (UTF-16
  names, empty stream / empty file / anti, ctime / atime / mtime, attributes incl. Unix mode in the high 16 bits,
  start pos). Decoders: Copy, LZMA, LZMA2, BCJ x86 / PPC / IA64 / ARM / ARMT / SPARC and Delta through liblzma (a lone
  filter is fed to liblzma inside an uncompressed-chunk LZMA2 stream), ARM64 and BCJ2 in pure Python (BCJ2 with the
  exact IsJ(prev, b) rule, regex jump to candidates), Deflate, BZip2 (multi-stream), zstd / Brotli for the 7-Zip ZS
  method ids (a2t's own decoders), 7zAES (SHA-256 key stretching 2^N, AES-256-CBC; every given password tried, the one
  whose output passes the CRC wins; 2^>24 rounds refused). PPMd / unknown methods: folder listed, packed
  bytes kept raw. Every file converted as a child with CRC32 checked; multi-volume `.7z.001` + siblings joined; bytes
  outside pack streams / header kept; budget honoured per folder. Verification: 14 samples built with 7-Zip 25.01
  (`tools/gen_7z_samples.py`; LZMA / LZMA2 / Copy / Deflate / BZip2 / PPMd / BCJ / BCJ2 / ARM / ARM64 / Delta, solid /
  non-solid, plain header, ctime/atime, AES data-only and AES with encrypted header) identical to `7z x`
  (expected.json); `tools/crosscheck_7z.py --build` on a tree with real ELF binaries + Python stdlib (mx1 / mx5 / mx9
  with 7-Zip's automatic BCJ2, BCJ2 forced, Deflate, multithreaded BZip2 + LZMA2, AES + encrypted header): 9/9
  identical; a 39 MB tree at -mx9 (LZMA2:48m + BCJ2, 140 files) identical in 3.8 s. Carved 7z inside a .bin is now a
  full child. tests/test_sevenzip.py (26).

- **Release v0.1.2** (2026-11-28 16:47–17:10 MSK; built from 25ccfdd "Version 0.1.2", tag v0.1.2,
  https://github.com/q0s0id/anything2text/releases/tag/v0.1.2; fresh suite on the tagged source 1244 passed,
  5 skipped): 113 converters; Windows x64 zip (PyInstaller under Wine with the win64 loader:
  `WINEPREFIX=/workspace/winbuild/prefix WINELOADER=/usr/lib/wine/wine64 PY="/usr/lib/wine/wine64 .../py/python.exe"`;
  the Windows Python's site-packages a2t is a copy of src/a2t, refreshed before the build; zip made with Python
  zipfile as there is no `zip` binary) smoke-tested under Wine (`--version` 0.1.2, `formats` 113, Inno 5.2.3 sample
  converted, 0 warnings); Android APK (same keystore, apksigner cert SHA-256 fd5c70b1… = 0.1.1, aapt2 versionName
  0.1.2 / versionCode 102) NOT emulator-tested: /dev/kvm is no longer accessible to user box (group pulse-access) and
  the emulator refuses TCG; instead the APK's app.imy was extracted and run with host Python 3.13 (0.1.2, 113
  converters, Inno sample ok). Assets: zip, apk, SHA256SUMS.txt (sha256sum -c ok).
- Inno Setup 4.2 – 5.4 (2026-11-28 16:05–16:15 MSK, committed 16:46 MSK as 9f4deff; suite 1244 passed, 5 skipped): the decoded range now starts at setup data
  4.2.2 instead of 5.5.0. Transcribed innoextract's older branches: header (license / info texts and the compiled
  [Code] sit after base_filename / default serial before 5.2.5, AppReadmeFile... from 4.2.4, SmallImageBackColor before
  5.0.4, InstallMode / UninstallStyle before 5.0, older compression enums, architectures from 5.1, disable-page enums
  from 5.3.3 (option flags before), UninstallDisplaySize from 5.3.6, option flags per version; `implied_options` lists
  AllowNetworkDrive, which is always on but not stored before 5.5), languages (RightToLeft from 5.2.3), components /
  tasks (DontInheritCheck from 4.2.3), dirs, files (StrongAssemblyName 5.2.5, flag set per version, RegSvrExe file
  type before 5.0), icons (AppUserModelID 5.3.5, FolderShortcut / ExcludeFromShowInNewInstall / PreventPinning),
  registry (qword 5.2.5, 32/64-bit flags 5.1), run (Verb 5.1.13, RunAsOriginalUser 5.2), data entries (SolidBreak only
  from 5.1.13, so the flags are one byte before). Bug fixed: the 4.1.8 – 5.1.x CALL filter used an operand offset that
  was 4 bytes off (relative to the end of the 5-byte instruction, as innoextract's decoder starts at 5): setup.e32 CRCs
  of 4.2 – 5.1 setups and checksums of CALL-filtered files now verify (the branch had never been reachable before).
  The pre-5.0 uninstaller file entry (no destination) becomes `$inno/uninstaller.exe`. A SetupLdr ID found only as a
  constant inside a SetupLdr.e32 / Setup.e32 (bad table CRC, no setup data where it points) is no longer reported as an
  installer. Verification: Inno Setup's own setups 4.2.7, 5.0.8, 5.1.14, 5.2.3, 5.3.11, 5.4.3 decode with no warnings
  and are identical to innoextract PR #210 (paths, contents, 139 – 202 records field-compared each); 4 new ISCC builds
  (4.2.7 / 5.0.8 / 5.1.14 / 5.2.3 installed under Wine; `tools/gen_inno_samples.py --iscc-old`, revision-less loader
  table rewrap + 4108 encoder) as samples `inno_iscc_426/504/5113/523.exe`, also identical to innoextract;
  `tools/crosscheck_inno.py` compares header options with implied ones and ignores non-user file entries like
  innoextract. Regression: all 29 existing samples + third-party setups still ok against innoextract.

- Inno Setup DiskSpanning (2026-11-28 15:56–16:04 MSK; suite 1239 passed, 5 skipped): setups whose setup-1 data lives in
  slice files are now read: `<setup>-N.bin` / `<setup>-Na.bin` (SlicesPerDisk > 1) found next to the exe
  (case-insensitive; the exe's own name, the header's BaseFilename, then "setup"), 'idska32'#26 + UInt32 size
  (<= 6.5.1) and 'idskb32'#26 + Int64 size (6.5.2+) headers checked, file locations addressed by (first slice, offset
  in that file), chunks that reach a slice's size continue after the next slice's header; `disk_slices` lists the
  files used. A setup without its slices gets one warning naming the missing file (records still decoded). Same
  path lookup precedent as Unity .resS / PSP PARAM.SFO; a child inside another container has no siblings. Samples
  from real ISCC builds (`gen_inno_samples.py --iscc-span`): 6.4.3 with 2 slices per disk (-1a / -1b) and 7.1.1
  (-1 / -2), a solid chunk crossing slices; inno_span_643 + the full-size 6.4.3 build identical to innoextract PR #210,
  7.1.1 self-checked. `crosscheck_inno.py` now passes the full path. tests/test_inno.py +3.
- Pascal Script bytecode / Inno Setup [Code] (2026-11-28 15:50–15:55 MSK; suite 1236 passed, 5 skipped): new `ifps`
  converter (113 converters) for RemObjects Pascal Script compiled code, clean-room from the loader / interpreter
  semantics of uPSRuntime.pas: header (build 12 – 23+), types (export names, records, arrays, static arrays, sets,
  classes, proc pointers, interfaces, attributes), procedures (externals by name; Inno's `class:` property / method stubs
  and `dll:` imports -> DLL, function, calling convention), exported internal procedures with their declarations decoded
  (result + parameter modes / types), globals, and every body disassembled (all 27 opcodes + nop, the 4 operand kinds,
  typed constants incl. Extended / Currency / sets / Ansi + Unicode strings) into a pseudo-Pascal listing with names
  (Result / ArgN / VarN / GlobalN, record fields `.fN`), labelled jumps and try / except / finally frames; all string
  constants collected; self-checks: each body decodes to its exact end, jump targets on instruction boundaries,
  uncovered bytes kept as blobs. Inno Setup's CompiledCode.bin child is now detected as `ifps` automatically. Samples:
  one [Code] script (records, sets, Int64 / Extended, dynamic arrays, var params, try / except, while / repeat / case,
  wizard pages, class property writes) compiled by ISCC 6.4.3 (Unicode, build 23) and 5.5.3 (ANSI, build 22)
  (`tools/gen_ifps_samples.py`); listings checked against the source by hand (e.g. `Twice`: `Arg2 := Arg1 * 2`,
  `Result := Arg2 + 1`; mbError / HKCU constants; the case / loop structure). Real installers (not committed): the
  [Code] of Git for Windows 2.56.1 (120 procedures, 220 imports, 23500 instructions, 745 strings, DLL imports from
  kernel32 / psapi / rstrtmgr / version / crypt32), WinSCP (53 / 8701), KeePass and HeidiSQL all decode completely —
  no warnings, every byte covered. No reference disassembler was available (IFPSTools needs .NET; RemObjects ships none),
  so correctness rests on the source comparison + structural checks. tests/test_ifps.py (5) + an `ifps` fuzz group.
- Inno Setup ARC4 decryption (2026-11-28 15:38–15:45 MSK; suite 1230 passed, 5 skipped): password-protected setups
  from Inno Setup 4.2 – 6.3 now decrypt with `--password`: the header's SHA-1 (5.3.9+) / MD5
  `HASH("PasswordCheckHash" + salt + password)` is checked first (password bytes UTF-16LE for Unicode setups, common
  ANSI code pages tried for ANSI ones), then each encrypted chunk's 8-byte salt (between the `zlb` magic and the data,
  outside the stored chunk size) keys ARC4 with `HASH(salt + password)`, first 1000 keystream bytes dropped; the salt is
  now counted in the setup-1 extent (no false overlay). New `a2t.arc4` (pure Python, `cryptography`'s ARC4 when
  installed; RFC 6229 vectors in the tests). Samples from real ISCC builds under Wine with Inno's official ISCrypt.dll:
  5.5.3 (ANSI, solid), 5.5.8 (Unicode, non-solid), 6.2.2 (solid), each with a stored (nocompression) encrypted chunk —
  `gen_inno_samples.py --iscc-encrypted` (replaces `--iscc643`, also rebuilds the 6.4.3 XChaCha20 sample). Cross-check:
  `crosscheck_inno.py --password a2t-test` — the 6 full-size ARC4 builds byte-identical to innoextract 1.9 and PR #210
  (+ 11 records each field-compared), and the 6.4.3 XChaCha20 sample byte-identical to innoextract PR #210 (which
  decrypts 6.4.x but not 6.5+). tests/test_inno.py +4.
- Inno Setup password-protected installers (2026-11-28 15:28–15:38 MSK; suite 1226 passed, 5 skipped): took over the
  uncommitted XChaCha20 work and finished it. New `a2t.chacha` (pure-Python ChaCha20 with the original 64-bit
  counter / 64-bit nonce layout, HChaCha20, XChaCha20; `cryptography` used for speed when installed,
  `A2T_PURE_CHACHA=1` forces pure Python; HChaCha20 + RFC 8439 block vectors in the tests). Inno Setup 6.4+ with
  `--password` (CLI, repeatable) or the web UI password field: key = PBKDF2-HMAC-SHA256(UTF-16LE password, salt,
  iterations), checked against the stored password test before use, per-chunk nonce = base nonce XOR (chunk offset,
  first slice); Encryption=yes (files) chunks and Encryption=full setup-0 blocks (contexts -2 / -3) decrypted; the
  KDF comes from the 6.5+ TSetupEncryptionHeader or, for 6.4.x, from the setup header. Status reported as
  `password: ok / wrong / not given` (encryption header or header) + a markdown "encryption" row; the password is
  never written to the output. Verified: all 18 ISCC 6.5.0 – 7.2.0 encrypted builds (files + full) decrypt with every
  stored SHA-256 verified and no warnings; `crosscheck_inno.py --password PW` (innoextract PR #210 cannot decrypt
  6.5+ setups, so paths + 33 records per files-encrypted build are compared and contents by stored checksums);
  Inno Setup 6.4.3 installed under Wine (`is643`) for a real 6.4.x build: new sample
  `inno_iscc_643_files_encrypted.exe` (`gen_inno_samples.py --iscc643`; `rewrap` now handles the revision-1 32-bit
  loader table), decrypted files byte-identical to the script's sources. Clearer warning when encrypted chunks stay
  unread ("use --password" / "none of the given passwords passed the password test"). tests/test_inno.py +3.
- Inno Setup big-installer speed + third-party cross-check (2026-11-28 14:15–15:10 MSK; suite 1223 passed, 5 skipped):
  took over the uncommitted 6.5 – 7.2 work (cea621c; re-ran `crosscheck_inno.py --fields` against the PR #210 DEBUG
  innoextract: all 70 ISCC builds ok, 42 field-compared, 7.1.1 / 7.2.0 self-checks; real Inno Setup 5.5.3 – 7.1.1 setups
  re-verified). **Fix**: setup-1 solid chunks are now decoded incrementally (`_Chunks`: one streaming LZMA1 / LZMA2 /
  zlib / bzip2 decompressor per chunk, extended in 8 MiB steps only as far as the locations need, budget charged once
  per byte) instead of re-decoding the chunk from the start whenever a location lay past the decoded prefix: Git for
  Windows 2.56.1 (setup data 7.0.0.3, 9541 files, 66 MB) went from not finishing in 12 min to 36 s, all 9536
  checksums verified, no warnings. Cross-check: Git for Windows 2.56.1, KeePass 2.x and WinSCP setups (all 6.7.0 /
  7.0.0.3) identical to innoextract PR #210 — paths, SHA-256 of every file and 19185 / 97 / 283 records
  field-compared; crosscheck_inno.py learned innoextract's uninstall* flag wording and tolerates "twin" locations
  (distinct locations with identical chunk / offset / size / checksum, e.g. two empty files, which innoextract lists
  once). tests/test_inno.py +4 (incremental solid chunk per method, one decoder per chunk).
- Inno Setup 6.5 – 7.2 setup data (2026-11-28 12:26–13:15 MSK; suite 1219 passed, 5 skipped): the record layouts of every
  setup data version after 6.4.3 transcribed from Shared.Struct.pas + Setup.MainFunc.pas / Compression.Base.pas at the
  jrsoftware/issrc tags (6.5.0 = is-6_5_0/1; 6.5.2 = 6.5.2–6.5.4; 6.6.0; 6.6.1; 6.7.0 = 6.7.0–6.7.4 + 7.0.0 preview 1;
  7.0.0.1 = previews 2–3; 7.0.0.3 = 7.0.0 beta – 7.1.0; 7.1.1; 7.2.0 = 7.2.0 preview 1), all in `NEW_DECODED`
  (info `setup_data_layout`): the CRC32-protected TSetupEncryptionHeader after the ID (use none / files / full, KDF salt,
  iterations, base nonce, password test), 64-bit compressed block sizes from 6.7.0 (not 6.5: 6.5.0 – 6.6.1 blocks keep
  the 32-bit size), TSetupHeader strings (SevenZipLibraryName; UsePreviousAppDir / Group / SetupType / Tasks / UserInfo
  as strings from 6.7.0; no BaseFilename from 7.1.1), counts (ISSigKeys) + CompiledCodeVersion (7.0.0.3+), wizard
  back colours / dark style / dynamic-dark colours / image opacities / light control styling, privileges (7.2.0 drops
  PowerUser), compression (7.2.0 zstd), the option set per version with all flags (57-bit / 8-byte set from 6.7.0);
  [ISSigKeys] entries; [Languages] 6.6 layout (4 strings, dialog / welcome font size + base scale); Byte levels for
  components / tasks (6.7.0); [Files] 15 strings + verification (none / SHA-256 hash / ISSig with allowed key indexes)
  + Download / ExtractArchive flags; TSetupEntryBitness on [Files] / [Registry] / [Run] (7.0.0.3+) replacing the
  32bit / 64bit flags; [Run] OnLog (7.0.0.1+); 64-bit chunk offsets in data entries (6.5.2+); block-1 tail with 2 / 4 / 6
  image lists (light, dark, back; count -1 = same as light, `wizard_images_same_as_light`), decompressor DLL (zip /
  bzip / zstd), 7-Zip DLL; zstd chunks via a2t.zstd. Encryption=yes (files): records + checksums decoded, encrypted
  locations flagged (`encrypted` on entries + files, one warning); Encryption=full: both encrypted blocks walked
  (header CRCs), setup.e32 still decoded. Unknown newer IDs stay guarded (header strings + checks, warning).
  Verification: Inno Setup's own 12 setups (6.5.0, 6.5.2, 6.6.0, 6.6.1, 6.7.0, 6.7.4, 7.0.0 preview 1 / 2 / beta, 7.0.2,
  7.1.1, 7.2.0 preview 1; 115–145 files each): every checksum verifies, block 1 consumed exactly, no warnings; their paths
  + SHA-256 are identical to innoextract PR #210 (dscho, unmerged; reads 6.4.2 – 7.0.0.3) except 7.1.1 / 7.2.0 which no
  innoextract reads. One script (tools/gen_inno_samples.py `iss_script`: every section incl. [ISSigKeys], download +
  hash-verified + external recursive entries, 64-bit file / HKLM64 / runhidden 64-bit run, OnLog, dark + back wizard
  images) compiled by 9 ISCC releases (6.5.0, 6.5.2, 6.6.0, 6.6.1, 6.7.4, 7.0.0 preview 2, 7.0.2, 7.1.1, 7.2.0
  preview 1) under 32-bit Wine in 8 variants (lzma2, zip, bzip, none, archive extraction, files / full encryption,
  zstd on 7.2.0): `tools/crosscheck_inno.py --fields` against a DEBUG build of PR #210 (`--debug -i` prints every
  record) — every record's strings, option flags, language fields and file locations identical for 6.5.0 – 7.0.0.3;
  also paths + bytes identical with the crazy-max fork; 7.1.1 / 7.2.0 by self-checks only. Also Git for Windows
  2.56.1 (setup data 7.0.0.3, third-party, 9.5k files): see the follow-up entry. 12 samples tests/samples/exe/inno_iscc_*.exe (16 KB each,
  zstd 50 KB: the real setup-0 / setup-1 rewrapped behind the tiny PE stub, `rewrap`; `--iscc DRIVE_C` rebuilds them);
  crosscheck_inno.py got `--fields` aliases + encrypted handling; tests/test_inno.py +12 (10 layouts, encrypted, guarded
  unknown 7.3.0 + truncations).
- Inno Setup installers (2026-11-28 11:30–11:50 MSK; suite: see below), new innosetup.py + `_inno` in executables.py:
  SetupLdr offset table (RCDATA 11111; revisions 1 and 2 = 6.5+ 64-bit offsets; legacy rDlPtS0x tables; CRC32),
  `Inno Setup Setup Data (x.y.z)` ID (ANSI / Unicode, the 5.5.7-vs-5.6.0 ID ambiguity resolved by trying both layouts
  and keeping the one that parses the block exactly), setup-0 blocks (header CRC, CRC32 per 4 KiB chunk, LZMA1),
  every record of block 1 version-conditionally (TSetupHeader strings + fixed part + option flags, languages with
  their compiled messages (count / size / CRC checked) and license / info texts, custom messages, permissions,
  types, components, tasks, dirs, files, icons, INI, registry, install / uninstall delete, run / uninstall run,
  wizard images, decompressor / decrypt DLL) and the file locations of block 2 (chunk, offsets, sizes, SHA-256 /
  SHA-1 / MD5, timestamps, file versions, flags); setup-1 `zlb\x1a` chunks decompressed (LZMA1 / LZMA2 / zlib /
  bzip2 / stored, solid chunks shared), x86 CALL/JMP filter undone (64 KiB-buffer rule for files, whole buffer for
  setup.e32), every file checksum-verified and converted as a child named by its destination (`{app}\x`), shared
  locations converted once; setup.e32 (call-filtered, CRC32 verified), wizard images, DLLs and compiled [Code]
  bytes as children; markdown tables per section ([Files], [Registry], [Run], messages, ...). Layouts follow
  innoextract's loaders (<= 6.4.0.1) and Inno Setup's Shared.Struct.pas (6.4.2: CloseApplicationsFilterExcludes,
  6.4.3: 5-flag file locations without Sign). Setup data 6.5+ / 7.x (encryption header + 64-bit block sizes):
  loader, version, encryption header, block checks, setup.e32 and the TSetupHeader strings (exact lists for data
  6.7.0 and 7.1.1, first 12 otherwise) with an explicit "not decoded" warning. tools/crosscheck_inno.py vs
  innoextract 1.9 / 1.10-dev (paths from `-l`, SHA-256 multiset from `-e`): Inno Setup's own setups 5.5.3, 5.5.8u,
  5.6.1 ANSI + Unicode, 6.2.2 (80–92 files each) and 10 ISCC 6.2.2 builds under Wine (lzma / lzma2 / zip / bzip /
  none x solid / non-solid, with components, tasks, registry, INI, icons, run entries) identical; Inno Setup 6.4.3's
  own setup (103 files) + 2 ISCC 6.4.3 builds: all checksums verified (innoextract cannot read 6.4.3); 6.7.4 and
  7.1.1 setups: header strings + setup.e32 CRC verified. Samples tests/samples/exe/inno_643_lzma2.exe +
  inno_550_zlib_ansi.exe (tools/gen_inno_samples.py, built from the record layouts; the 5.5.0 one also reads
  identically in innoextract); tools/gen_pe_samples.build got an `extra_resources` argument (existing samples
  unchanged). tests/test_inno.py (5 tests: both samples, call-filter round trip, damaged / truncated / unknown
  version / fuzz, revision-2 table).
- NSIS installers (2026-11-28 11:04–11:35 MSK; suite 1181 passed, 5 skipped), new nsis.py + nsis_bzip2.py + `_nsis` in
  executables.py: firstheader (0xDEADBEEF + NullsoftInst at a 512-byte boundary, flags uninstaller/silent/no_crc/
  force_crc, header + data sizes), CRC32 recomputed; compression detected (zlib raw deflate, NSIS bzip2 — own decoder,
  NSIS's CRC-less variant, LZMA incl. optional filter byte) in solid and non-solid layouts; header decoded (flags,
  8 blocks, install_reg, colours, callbacks, install types, install dir; x86 and amd64 layouts); pages (type, flags,
  callbacks, texts), sections (name, flags, install types, code range), all 70 opcodes (NSIS 3.11 table, 2.46 compatible)
  rendered as a script-like listing with labels, functions (call targets, callbacks, page functions), registry / file /
  exec / string / int ops with parameters resolved; strings table with NSIS 3 (ANSI + Unicode) and NSIS 2 ANSI codes
  ($VARS, $(LangStrings), shell folders incl. $PROGRAMFILES/$COMMONFILES registry lookups), language tables (LANGID,
  RTL, codepage, the 36 built-in langstring names, license text SF_TEXT/SF_RTF); installed files (File + /r with
  $_OUTDIR tracking) as children named by target path with mtime + attributes, uninstaller rebuilt (icon patch list) or
  taken prebuilt (!uninstfinalize) as a child with its own CRC checked; unreferenced data items kept as children.
  Samples tests/samples/exe/nsis_{lzma_solid,zlib_ansi,bzip2}.exe (tools/gen_nsis_samples.py, makensis 3.x, `--all`
  builds 18 variants: 3 methods x solid/non-solid x ANSI/Unicode + amd64); tools/crosscheck_nsis.py compares
  (path, sha256) multisets with `7z x`: 18/18 variants + Notepad++ 8.7.1 (248 files) + 7.5.9 (168) + VLC 2.0.0 (NSIS 2
  ANSI, 684) identical (7-Zip skips uninstallers whose script uses System::Call — BadCmd — ours are accepted when their
  CRC verifies). tests/test_nsis.py (6 tests: samples, damaged/fuzzed, bzip2 decoder vs bz2, amd64 layout).
- PE resources, release 0.1.1, ANI, ICO carving, MSI transforms, WiX Burn (2026-11-28 10:00–10:52 MSK; suite 1175 passed,
  5 skipped), commits 4d1e593, 5900a79, a6f4f75, 91e820e, b15617c, 93b16d6:
  **PE resources** (4d1e593): RT_GROUP_ICON / RT_GROUP_CURSOR + their RT_ICON / RT_CURSOR members rebuilt as .ico / .cur
  children (hotspots kept, missing members warned, members not converted twice); RT_BITMAP bare DIBs get a
  BITMAPFILEHEADER and go through the bmp converter; Wine notepad / regedit / user32 clean (user32: 28 cursors, 7 icons,
  35 bitmaps). **Release v0.1.1** (5900a79, https://github.com/q0s0id/anything2text/releases/tag/v0.1.1): Windows x64
  zip (smoke-tested under Wine) + Android APK (Android 14 emulator, same keystore as 0.1.0) + SHA256SUMS.txt; suite at
  release 1164 passed, 5 skipped. **ANI** (a6f4f75, new `ani` converter in bmpico.py): RIFF ACON anih header + flags,
  LIST INFO, rate + seq -> per-step timeline (frame, jiffies, ms), every frame converted as a child (.ico/.cur, raw DIBs
  as .bmp), damaged chunks warned; beats the generic RIFF converter; samples via tools/gen_ani_samples.py, cross-check
  tools/crosscheck_ani.py (win2xcur + Pillow): 8/8 files identical, incl. real Bibata Busy/Work.ani (54 PNG frames).
  **ICO/CUR carving** (91e820e): binscan accepts compiled-regex magics; every directory entry's image validated (PNG
  IHDR or matching BITMAPINFOHEADER); no false hits on 500 Wine DLLs + /usr/bin. **MSI transforms** (b15617c, new
  msi_transform.py + generated msi_schema_data.py): transform string pool, change records (full-row insert/replace,
  masked update, delete), _Tables/_Columns incl. the NULL-Number quirk, binary-column streams as children; embedded
  transforms applied to their database, standalone .mst / patch transforms decoded with standard schemas; transform
  summary info (product codes/versions, platform/languages, validation + error-suppression flags). Verified with
  tools/crosscheck_msi_transform.py: 60 random transforms (own encoder tools/msi_transform_encode.py, applied by Wine
  msi.dll via tools/wine_msi_apply.py) on 7-Zip / PuTTY / Python 3.12 MSIs + sample: 615 change records identical.
  (Correction: the b15617c message says the schemas came from "17 real WiX MSIs"; it was 13 real MSIs + the sample.)
  **WiX Burn** (93b16d6, new wixburn.py + `_wix_burn` in executables.py): `.wixburn` header (bundle GUID, stub size,
  original signature), UX + attached containers as cabinet children, BurnManifest decoded (registration / ARP,
  packages with product codes + conditions, payloads -> package mapping), cab members tagged with their real file
  names (`burn_file_path`) and generic members re-detected under that name; the engine's original signature is
  covered and padding + certificate after the last container no longer count as an overlay. Real Python 3.12.8
  installer: 2 containers, 52 packages, payload MSIs named (core.msi, exe.msi, ...), no warnings, ~90 s.
  Sample tests/samples/exe/burn_bundle.exe (tools/gen_burn_sample.py) + truncated / broken-magic tests.
- MSI + BMP/DIB + ICO/CUR (2026-11-28 09:25–09:35 MSK, same session; suite 1166 passed, 2 skipped), commits 8f31b55, d612f7a:
  **new `msi` converter** (`src/a2t/formats/msi.py`, .msi/.msm/.msp/.mst/.pcp + any OLE2 file whose root holds the
  encoded `!_StringPool` stream — the generic OLE2 converter delegates): stream-name decoding (0x3800–0x4840 base-64
  packing, `!` table prefix), `_StringPool`/`_StringData` (codepage, refcounts, long-string entries, 3-byte string refs),
  `_Tables` + `_Columns` schema (IDT type strings s72/L255/i2/I4/v0, keys, nullable, localizable), every table decoded
  column-major (i2 +0x8000 / i4 ^0x80000000 encodings, NULLs, binary columns resolved to `Table.key` streams), summary
  information, Property table, install paths from File → Component → Directory (short|long names, `.`/`SourceDir`),
  features / custom actions / registry / shortcuts / services / upgrades / launch conditions as Markdown tables;
  embedded cabinets (Media `#name`, MergeModule.CABinet; LZX decoded by a2t.lzx) as children with every member tagged
  with its install path, Binary / Icon / MsiDigitalCertificate streams as children, `\x05DigitalSignature` Authenticode
  summarised (signer matched by issuer+serial, certificates, indirect data); sub-storages (embedded transforms) listed +
  warned. Verified with msitools: msibuild-generated sample (tools/gen_msi_samples.py) and the real 7-Zip 24.08 x64 MSI
  (30 tables, 950 rows, LZX:21 cabinet) + PuTTY 0.85 MSI (37 tables, 896 rows) — every table, type, row and stream equal
  to `msidump` (tools/crosscheck_msi.py; 0 mismatches). **New `bmp` + `ico` converters** (`src/a2t/formats/bmpico.py`):
  BITMAPFILEHEADER + every DIB header (CORE / INFO / V2 / V3 / V4 colour space / V5 ICC profile), palettes, pixels for
  1/2/4/8/16/24/32 bpp, BI_RGB / BI_BITFIELDS / BI_ALPHABITFIELDS / RLE8 / RLE4 (deltas, absolute runs), top-down;
  BI_JPEG/BI_PNG payload as a child; stats + ASCII preview; pixel array kept as a blob. ICO/CUR: directory (sizes, bit
  counts, cursor hotspots), every image as a lossless PNG child (DIB XOR bitmap + AND mask or 32-bpp alpha; PNG entries
  passed through), raw DIB bytes kept. Verified: Pillow-written samples (tools/gen_bmp_samples.py) + hand-built CORE /
  4-bpp / 565 / 555 / top-down / V5-alpha / RLE8 / RLE4 / palette-icon-with-AND-mask variants, every pixel equal to
  Pillow's decoder (tests/test_bmpico.py).
- CHM + LZX + CAB checksums + LZ4 legacy + registry order (2026-11-28 08:48–09:25 MSK, first part of the session ending 09:35 MSK; suite 1166 passed, 2 skipped),
  commits c318980, 00a59ee, 1598f32, 0640f22, b358a39, d402126:
  `src/a2t/lzx.py` (new, stdlib, clean-room — from Microsoft's published LZX descriptions (Cabinet SDK LZX text,
  [MS-PATCH] LZX DELTA); no libmspack / cabextract / 7-Zip / Wine code): 16-bit LE word MSB-first bitstream (decoded
  through a word-swapped copy + 16-bit-indexed canonical Huffman tables), E8 header, verbatim / aligned-offset /
  uncompressed blocks (24-bit sizes, R0–R2 stored, odd pad byte), pretree-delta main / length trees (codes 17/18/19),
  position slots for windows 2^15..2^25, repeated offsets, 32 KiB frames + 16-bit realignment, E8 call translation
  undone on an output copy (frames < 32768, > 10 bytes), CHM resets, optional per-frame input-offset check (CHM reset
  table), last match may overrun the declared end (compilers encode whole frames; seen in 7-Zip's CHM), everything
  bounds-checked (LzxError); ~5 MB/s on real data. CAB: LZX folders decompressed (CFDATA blocks joined, window from the
  folder type) → per-file children; CFDATA checksums verified for every folder (stored / MSZIP / LZX / Quantum) with
  counts + warning. **New `chm` converter** (`src/a2t/formats/chm.py`, .chm/.chw/.chi/.its): ITSF v2/v3 header (LCID,
  GUIDs, header section 0 file size, content offset), ITSP header, every PMGL chunk (ENCINT entries; PMGI skipped),
  section 0 + MSCompressed (LZXC control data v1/v2, reset table, decoded one reset span at a time with frame offsets
  verified: a damaged span is zero-filled + warned, affected files flagged, the rest intact; libmspack's
  interval/32K and chmlib's interval/(window/2)*cache readings both tried when they differ), #SYSTEM (title, default
  topic, contents/index file, compiler, LCID/DBCS/FTS flags, font, window, ...), ::DataSpace NameList / SpanInfo /
  Transform list, #TOPICS + #URLTBL + #URLSTR + #STRINGS topic table, .hhc contents tree (nested, site properties) and
  .hhk keyword index → data + Markdown "Contents"/"Index" sections; every user file converted as a child, pages in TOC
  order first; undecoded internal files (#IDXHDR, #WINDOWS, $FIftiMain, $WW*, $OBJINST) kept as blobs; CHM carving
  signature (ITSF v2/v3 + ITSP + file size). Verification: real CHMs (Python 3.10.11 docs, HHA 4.74, 50.7 MB
  section, 555 files; PuTTY manual, halibut's own LZX encoder, 554 files; 7-Zip 24.08 help, 94 files) byte-identical
  to chmlib `extract_chmLib` (tools/crosscheck_chm.py); converter on the Python docs: 16 s, 540 children, 4171 TOC +
  14996 index entries. LZX test encoder `tools/lzx_encode.py` (greedy hash-chain, all block types, E8, resets, CAB
  writer with checksums) verified by libmspack `cabextract` on 30 generated cabinets + a real 7-Zip MSI cabinet
  (LZX:21, 106 files, 178/178 checksums) — tools/crosscheck_lzx.py; samples tests/samples/chm/ (gen_chm_samples.py:
  v3 multi-chunk + PMGI, v2 with the chmlib-style reset interval, LZX cabinet). LZ4 legacy frames (02 21 4C 18; `lz4
  -l`, kernel/initramfs): decoder (independent 8 MiB blocks, concatenated frames, kernel trailing size word checked),
  compressed-converter branch, carving signature (block walk + first block decoded); samples from the reference lz4
  1.10 CLI; LZ4 overlapping matches now chunk-copied. uImage comp=lzo payload child named .lzo (lzop child, decoded).
  **Bug fixed**: converter order (sniff tie-breaks) depended on import order — a test/plugin importing
  `a2t.formats.containers` early put `zip` ahead of `office` (fake.docx lost its "no Word part" warning); registry now
  restores FORMAT_MODULES order after loading (tests/test_registry_order.py). Tests: test_lzx.py (roundtrips over 5
  configs x 5 inputs, E8, resets, frame-offset check, errors, fuzz, CAB LZX + checksums), test_chm.py (sample, TOC
  order, v2 fallback, damaged span isolation, truncation, fuzz, carving, chmlib cross-check when installed),
  test_lz4_legacy.py, test_registry_order.py. Reference tools used from /tmp (cabextract 1.11 + libmspack, chmlib
  0.40 extract_chmLib, lz4 1.10 — Debian debs unpacked, not installed); the crosscheck tests skip without them.

- LZO1X + lzop (2026-11-28 08:10–08:40 MSK session; suite 1087 passed, 2 skipped), commit 775bf1b:
  `src/a2t/lzo.py` (new, stdlib, clean-room — written from the documented LZO1X stream format in the Linux kernel's
  Documentation/staging/lzo.rst + observed behaviour; no liblzo2/lzop/kernel code ported): first-byte literal runs,
  state-dependent 0000xxxx (long literal run / 2-byte match ≤1 KB / 3-byte match 2049+), M2/M3/M4 matches with
  zero-byte length extensions, end marker (M4 distance 16384); every read bounds-checked, look-behind before the
  output start, output past `max_out` (LzoOutputLimit carries the partial output) and a missing end marker raise
  LzoError (ValueError); `decompress_exact` also rejects trailing input / size mismatch; ~3–4 MB/s. lzo-rle (kernel
  zram "17 + version" prefix) not handled. **SquashFS**: LZO tables + data blocks now decoded (bytes after a block's
  end marker → problem, not failure); the "compressor lzo is not supported" path no longer triggers.
  **lzop converter** `src/a2t/formats/lzop.py` (.lzo/.tzo/.lzop, magic sniff 0.95): header (version, lib_version,
  version_needed, method LZO1X-1 / LZO1X-1(15) / LZO1X-999 / NRV / zlib names, level, flags with names, OS, charset,
  filter (warned: not reversed), mode, 64-bit mtime + UTC, name, adler32/crc32 header checksum verified, extra field +
  checksum), every block (sizes, stored flag, adler32/crc32 of uncompressed + compressed data verified → warnings),
  concatenated members, 64 MiB block-size limit, budget (budget.inflate_cap; partial payload + raw rest), damaged block →
  error + raw rest, trailing bytes → warning + unparsed; payload converted as a child (name from the header; .tzo →
  .tar); "Blocks" Markdown table. **Carving**: lzop magic in binscan.SIGNATURES (`_v_lzop`: header checksum must match,
  structural block walk → exact length; carved region goes through the lzop converter).
  Samples `tests/samples/lzop/` from `tools/gen_lzop_samples.py` (lzop 1.04 from the Debian .deb unpacked into
  /workspace/sqfs-tools/lzop-root; -9 text, -1 --crc32 3-block 600 KB, -3 .tzo (tar → png), -7 from stdin (no name;
  only this one is not reproducible: lzop stores the run time), + pure-Python stored-block writer: extra field +
  adler32 + crc32, two concatenated members); `tests/samples/squashfs/small_lzo999.squashfs` (lzo1x_999 level 9)
  added to gen_squashfs_samples.py (other images unchanged, reproducible). `tools/crosscheck_lzo.py`: liblzo2 via
  ctypes (only called) compressing random buffers (0 B–1 MiB; random / text / runs / zeros / repeats) with lzo1x_1,
  1_11, 1_12, 1_15, 999 levels 1–9 + truncations, python-lzo when importable (does not build here), lzop CLI files
  (-1/-3/-7/-9, --crc32, mode/mtime/name) through the registry: 500 streams / 178 MB OK, 0 mismatches, 2459
  truncations rejected; 50 lzop files OK. `tools/crosscheck_squashfs.py` now compresses LZO images normally (random
  -Xalgorithm / level) with a ctypes liblzo2 shim for PySquashfsImage: 8 samples + 400 random images, 48 036 files,
  0 mismatches. Tests: `tests/test_lzo.py` (25: hand-made streams for every instruction kind, error cases, 3000 random
  garbage inputs, zero-run length bomb capped, every lzop sample, checksum mismatch warnings, damaged block, budget,
  truncation + bit-flip fuzz per sample, carving + bad-checksum rejection, optional cross-check run when liblzo2 is
  installed); test_squashfs: LZO compressor cases + exact bytes + damaged LZO metadata block (25).

- SquashFS 4 full support (2026-11-28 07:55–08:06 MSK session; suite 1057 passed, 2 skipped), commit 2b29e8a:
  `src/a2t/formats/squashfs_fs.py` (new, stdlib) + `SquashfsConverter` in firmware.py. Metadata blocks (cached, read across
  block boundaries), compressor options (gzip level/window/strategies, xz dictionary + BCJ filters, lz4 version/HC, zstd
  level, lzo algorithm/level), id table, fragment table, export table (checked against every inode ref →
  `export_table.consistent`), xattr id table + key/value pairs (user./trusted./security., out-of-line values), inode
  table — all 14 inode types (basic + extended dir / file / symlink / block + char device / fifo / socket; extended-dir
  indexes, sparse counts, nlink, xattr index; devices split with the kernel's new_decode_dev), directory table (headers,
  ≤256 entries, inode-number + type cross-checks), BFS walk with loop / depth (64) / entry (200 000) limits. Report: `tree`
  (path, type, mode + mode_string incl. setuid/sticky, uid/gid via id table, mtime + UTC, nlink, inode, basic/extended
  inode type, size, blocks, fragment, sparse blocks, symlink target, device major/minor, xattrs, hard_link_to, child,
  detected, problem) + "File tree" Markdown table; regular files rebuilt from block lists (compressed / stored / sparse
  blocks) + fragment tails and converted as children (hard links converted once; per-file cap = budget.inflate_cap(),
  total = MAX_INFLATE_TOTAL via new `budget.remaining()`, child budget via convert_child). Decompressors: gzip (zlib), xz
  + lzma (lzma-alone) via stdlib lzma, lz4 via `a2t.lz4frame._block` (raw blocks), zstd via pure-Python `a2t.zstd`; LZO:
  no pure-Python decoder in the repo → one warning, only images with uncompressed tables/data (-noI -noD -noF -noX) are
  decoded. Damaged tables / inodes / blocks → warnings + per-entry `problem` + raw image in `unparsed` (no exceptions).
  Carving: carved `hsqs` regions now decode the whole tree (binscan unchanged — the child goes through the converter).
  Samples `tests/samples/squashfs/` (full_gzip: 727 entries incl. 700-entry indexed dir, sparse / multi-block /
  fragment / empty files, hard link, setuid, sticky, devices with minor 300, fifo, socket, xattrs; small_xz (BCJ x86),
  small_lzma, small_lz4 (HC), small_zstd, small_lzo, lzo_uncompressed) from `tools/gen_squashfs_samples.py` (mksquashfs
  4.6.1 from the Debian .deb unpacked into /workspace/sqfs-tools; reproducible timestamps). `tools/crosscheck_squashfs.py`
  (dev venv): every sample + 120 random mksquashfs images (random compressor, block size 4K–1M, -noI/-noD/-noF/
  -no-fragments/-always-use-fragments/-no-duplicates/-noX) vs `unsquashfs -lln` (paths, modes, owners, sizes, mtimes,
  targets) + unsquashfs extraction (bytes, user.* xattrs) + PySquashfsImage (read_file bytes, rdev): OK, 13 114 files,
  0 mismatches (PySquashfsImage 0.9.0 needed two runtime fixes in the script: its LZ4 reader uses LZ4 frames instead of
  raw blocks, and it has no legacy-lzma entry; unsquashfs 4.6.1's listing prints minors > 255 differently from the kernel
  split, so devices are compared to PySquashfsImage's raw rdev). Tests: `tests/test_squashfs.py` (20: tree / modes /
  xattrs / hard links / devices, exact file bytes, every compressor, LZO warning, carving, corrupt dir header + unknown
  inode type, budget, truncation + bit-flip fuzz per sample, optional cross-check run); test_firmware superblock test
  adapted (random-table sample now warns).

- PDF corpus follow-ups (2026-11-28 07:01–07:50 MSK session; suite 1037 passed, 2 skipped; corpus = pdf.js test/pdfs +
  py-pdf/sample-files, 1143 files vs pdftotext via tools/crosscheck_pdf_corpus.py):
  - 343b6cf (07:10 MSK) standard-14 font widths: `src/a2t/formats/std14_metrics.py` generated from Adobe's Core14 AFMs
    (copyright notice kept) by `tools/gen_std14_metrics.py` — reproducible: AFMs from a dir or downloaded from Apache
    PDFBox tag 3.0.3, SHA-256 pinned, cached in ~/.cache/a2t-std14-afm, `--check` verifies the committed module (also run
    by the test when the cache exists). `std14_name()` maps BaseFont (subset prefix, Arial / TimesNewRoman / CourierNew
    aliases, Bold / Italic / Oblique; narrow / condensed / Arial Unicode excluded). Simple-font codes missing from
    /Widths: MissingWidth → program advance → AFM width → 500 guess (`width_guessed`). Word-gap threshold 0.15 em with
    known widths, 0.25 em for Type 3 / guessed widths; letter-spaced lines need 1.35× the median gap. Corpus: equal
    772 → 789, spacing 37 → 23, words better on 62 files, marginally lower on 7 (math layout).
  - 138219f (07:18 MSK) xref repair: an entry pointing at garbage or at another object is re-read from a lazily built
    scan index; a trailer /Root that is not a catalog → the /Type /Catalog found by scanning; files without '%PDF-' but
    with the binary marker (or a .pdf name) + indirect objects sniff as PDF (0.6). bug1606566, helloworld-bad,
    issue10438_reduced, issue9105_reduced: no text → identical; issue9418: no pages → text. Equal 789 → 793.
  - b635196 (07:24 MSK) **bug**: the xref chain stopped when two sections named the same /Prev (hybrid table +
    /XRefStm update) — every older section was dropped. pdf.js prefilled_f1040.pdf (IRS form, incremental save) had
    **no pages at all**; now 2 pages, word similarity 0 → 0.994. Offsets outside the file no longer end the chain.
  - 6a1f19f (07:28 MSK) AFM: nested StartDirection blocks crashed the parser (TypeError → generic); fuzz find.
  - 9d1e8ae (07:32 MSK) CFF: short rlinecurve / rcurveline argument lists → CFFError per glyph instead of a TypeError
    that dropped the whole font to generic; fuzz find (full mutation fuzz 5 seeds = 35529 runs + structured 3 seeds =
    4278 runs: no other finds).
  - b5d2a6f (07:37 MSK) scan-repaired xref entries: first 20 warned, total in `xref.entries_repaired_by_scan` (a 10 MB
    file with 150k wrong offsets made 150k warnings; it converts in 3.6 s).
  - 90afe6b (07:46 MSK) encryption: strings decrypted with the StrF method (was StmF — AES-streams + RC4-strings files
    gave garbage field names / values), a stream's own /Crypt /Name picks its /CF entry (was always Identity), embedded
    files use /EFF, indirect /CF (+ filter dicts) resolved (pdf.js issue7665), names missing from /CF → document method.
- PDF real-world corpus run (2026-11-28 06:24 MSK; commit 02e0c66): tools/crosscheck_pdf_corpus.py (per-file subprocess,
  crash / hang detection, char + word multiset similarity vs pdftotext, annotation-aware triage, JSON report); full Adobe
  Glyph List (generated agl_data.py) + TeX CM/AMS + CMEX names, AGL ligatures; Symbol / ZapfDingbats built-in encodings;
  predefined CJK CMaps without ToUnicode (Uni*-UCS2/UTF16/UTF8/UTF32 from code units, legacy CMaps via Python codecs) +
  Adobe CID → Unicode for Japan1/GB1/CNS1/Korea1/KR (generated cid_unicode_data.py); Identity-H/V + embedded CMaps govern
  code splitting; code 32 without glyph → space; overprinted (fake bold) glyphs kept once; damaged Flate streams inflate
  up to the damage. 0 crashes / 0 hangs on 1143 files; pdf.js equal 719 → 748.

- PDF glyph maps from embedded font programs (2026-11-28 05:53 MSK; commits e0e308e, 983d313, 5c9c414; stdlib only in
  runtime code): `pdf._glyph_info` reads glyph-level facts of each converted FontFile/2/3 program once (shared by
  deduped programs; private `_glyph_info` key never written out): gid → glyph name (post format 1/2 for TrueType, CFF
  charset / Type 1 CharStrings otherwise; the font converter's U+XXXX labels are not taken as names), gid → advance in
  1/1000 em (hmtx × 1000 / unitsPerEm, CFF width × Top DICT × FDArray FontMatrix, Type 1 FontMatrix), every raw cmap
  subtable {(platform, encoding): {code: gid}} (`fonts._cmap_codes`), gid → Unicode from the best Unicode cmap (non-PUA
  lowest code first), CID → GID from a CID-keyed CFF charset. **Simple fonts** (`Font._simple_program_maps`) → per-code
  `data.fonts[*].code_map` {code: gid, glyph, unicode, unicode_from, via, pdf_width, program_advance}: TrueType per PDF
  32000 9.6.6.4 — nonsymbolic with an encoding: code → character → (3,1) cmap, else a Differences name found in post;
  symbolic / no /Encoding: (3,0) cmap at code, 0xF000/0xF100/0xF200 + code, then (1,0), then (3,1) by code; Type 1 / CFF:
  code → name (Differences, built-in encoding when the PDF gives no base, StandardEncoding) → gid by name. Unicode for a
  glyph = its name through the glyph-name table (generic names like glyph7 / cid123 / .notdef skipped), else the program's
  Unicode cmap. **Text** (TrueType without ToUnicode): every code with a program Unicode when the PDF has no /Encoding,
  otherwise only codes the encoding left U+FFFD; `encoding` says how many codes came from the program. **Type 0**
  (`Font._cid_program_maps`): CIDToGIDMap /Identity (also the default) or stream (2 bytes per CID; odd length / bad
  values → warning), CIDFontType0 → CFF charset (`cidNNNNN`), non-CID-keyed CFF → CID = GID; `data.fonts[*].cid_to_gid`
  (how) + `cid_glyphs` [{cid, gid, glyph, unicode, unicode_from, pdf_width, program_advance, problem}] (≤ 65536);
  without a ToUnicode entry the program Unicode is used for Identity-H/V and embedded CMaps (`parse_cmap` now reads
  begincidchar / begincidrange → `cid`), not for predefined non-identity CMaps (said in `encoding`). **Widths**:
  `width_check` {pdf_widths, compared, matching (|Δ| ≤ 1), mismatching, no_program_glyph, mismatches ≤ 200} for /Widths
  and /W — information only, never warnings. **/W lookup by CID** through embedded CMaps in text layout (was by raw code).
  **Font sweep** (`PdfConverter._sweep_fonts`): page resources (+ nested Form XObjects), annotation appearance N/R/D
  resources, AcroForm /DR, Type 3 font /Resources and any other /Type /Font object get the same records with
  `used_in_text: false` + `found_in` [places]; direct font dicts already used are matched by identity (no duplicates);
  `summary.fonts_not_used_in_text` (`summary.fonts` now counts them too). fonts_cff: FDArray FontMatrix kept (unrounded)
  in `cff.fd_array[*]`; **Type 2 `dotsection` (12 0) is a no-op** (was "charstring damaged" — real Type1C font in pdf.js
  issue7101.pdf). Markdown: per-font "Glyph map …", "CID glyphs …" (first 2000, rest in JSON), "Widths … vs program
  advances (info)" lines; font table gains cid_to_gid / used_in_text / found_in. Samples (`tools/gen_pdf_cid_samples.py`,
  fontTools FontBuilder in the generator only, fixed head timestamps): `fonts_truetype_symbolic.pdf` (S1 (3,0) + post +
  a /Widths mismatch, S2 (1,0) only, S3 WinAnsi + Differences name only in post → (3,1)), `fonts_cid_programs.pdf` (C1
  Identity CIDToGIDMap + /W mismatch, C2 CIDToGIDMap stream, C3 OpenType CID CFF + embedded CMap cidchar/cidrange + /W
  by CID, C4 bare CID CFF with FDArray FontMatrix 1/2048, C5 predefined UniJIS-UCS2-H), `fonts_unused_resources.pdf`
  (Type 3 resources, unused page resource, Form XObject resource, AcroForm /DR, stray font object). Verified:
  `tools/crosscheck_pdf_glyphmaps.py` (fontTools: cmap subtables, post names, advances incl. CFF widths × FontMatrix,
  CID → GID) — every program in tests/samples/pdf that fontTools reads (10) and the 12-file real pdf.js corpus (10
  programs: TrueType CID with a CIDToGIDMap stream, Identity CIDFontType2, non-CID-keyed CIDFontType0C, Type1C with
  Differences, Type 1) identical; real-corpus page text unchanged vs the pre-session HEAD; MuPDF (dev venv) prints the
  same text for S1/S2; `crosscheck_pdf.py` pins the two no-ToUnicode samples (poppler prints raw codes there). Fuzz: 2952
  + 2781 mutated runs of the new + real CID/TrueType PDFs clean. Tests: `tests/test_pdf_glyphmaps.py` (6). Suite 1017
  passed, 2 skipped.

- Adobe font metrics AFM / AMFM / ACFM + Windows PFM (2026-11-28 05:14 MSK; commit 824dd40; stdlib only): new
  `src/a2t/formats/fonts_afm.py`, converters `font_afm` (.afm .amfm .acfm; sniffed by `StartFontMetrics` /
  `StartMasterFontMetrics` / `StartCompFontMetrics`) and `font_pfm` (.pfm; sniffed by dfVersion 0x100/0x200/0x300 +
  PFMEXTENSION dfSizeFields 30 at 117 + dfWidthBytes, dfSize == file length → 0.9, mismatch → 0.45 so the .pfm extension
  still wins). **AFM** (TN #5004, line-based state machine, never raises): typed header keys (FontName, FullName,
  FamilyName, Weight, FontBBox, Version, Notice, EncodingScheme, MappingScheme, EscChar, CharacterSet, Characters,
  IsBaseFont, VVector, IsFixedV, IsCIDFont, CapHeight, XHeight, Ascender, Descender, StdHW/StdVW, MetricsSets; unknown keys
  kept verbatim + listed; duplicates kept as lists + warned), Comment lines, direction metrics (global or StartDirection
  0/1: UnderlinePosition/Thickness, ItalicAngle, CharWidth, IsFixedPitch), StartCharMetrics (C / CH <hex>, WX / W0X / W1X /
  WY / W0Y / W1Y / W / W0 / W1, VV, N, B, multiple L; unknown pieces kept per glyph in `unparsed`; `unicode` guess via
  pdf.glyph_to_unicode like fonts_t1), StartKernData (StartTrackKern / TrackKern, StartKernPairs / 0 / 1 with KP / KPX /
  KPY / KPH; EndKernPairs closes any set), StartComposites (CC / PCC, part counts checked); declared counts checked; AMFM /
  ACFM: every other Start<X> … End<X> block kept generically (key, value entries, nested children). Malformed lines →
  warnings + `unparsed_lines` (verbatim, also in Report.unparsed); unclosed blocks / missing EndFontMetrics / trailing lines
  warned. Summary stats (glyphs, encoded/unencoded, Unicode guesses, width min/max/mean/distinct, bbox union, ligatures,
  kern pair types, kern names missing from the char metrics). Markdown: header, directions, glyph metrics, track kerning,
  kern pairs, composites, blocks. **PFM** (Windows DDK + TN #5178): PFMHEADER (all 29 fields + decoded type / charset /
  pitch / family / italic…), optional width table (dfWidthBytes), PFMEXTENSION, device / face names, EXTTEXTMETRIC (26
  fields, short etmSize tolerated), extent table (code → width, char via the charset code page), origin table (warned),
  pair kern table and track kern table with or without the leading count word (`pair_kern_count_word`), driver info =
  PostScript name; byte coverage → unreferenced non-zero bytes kept as blobs, zero padding listed. URW C059-Roman.afm
  (855 glyphs, 3821 pairs) ≈ 22 ms.
  Verified (`tools/crosscheck_afm.py`; fontTools part in the dev venv): 35 URW base35 AFMs vs their .t1 programs decoded by
  fonts_t1: **28609 glyphs, widths 28609/28609 and encoding codes 28609/28609 identical, bboxes 28224 identical (exact
  outline bbox rounded outward) + 385 equal to the rounded control-point box** (URW wrote the Bezier control box for those
  curves), 0 names missing either way; **fontTools.afmLib parse-identical on all 35 (28609 chars, 110918 KPX pairs, header
  attributes, composites)** (+ the sample copy; afmLib rejects the synthetic sample's W0X, as expected). Samples:
  StandardSymbolsPS.afm (real URW, AGPL + font exception, `tests/samples/fonts/NOTICE.md`), afm_tiny.afm (every
  keyword), afm_tiny.amfm, pfm_tiny.pfm (v1.00, ANSI, counted kerning + 2 tracks, widths = afm_tiny's), pfm_tiny_v2.pfm
  (0x200, symbol charset, width table, uncounted kern table) — `tools/gen_afm_pfm_samples.py`. Tests:
  `tests/test_fonts_afm.py` (11: every keyword, AMFM blocks, real URW file, AFM vs Type 1 outlines, malformed / truncated
  AFM, sniffing, both PFMs, PFM truncation + 200 random mutations, generator reproducibility, cross-check tool). Suite
  1011 passed, 2 skipped. README format table updated.

- PDF embedded font programs → font children (2026-11-28 04:57 MSK; commit 65e95aa; stdlib only): `pdf.embedded_font_program`
  (called from `Font.__init__` for every font met in content / appearance streams, simple and Type0 → descendant
  FontDescriptor). FontFile → Type 1 converter (`font_type1`, cleartext + binary eexec as PDFs store it; Length1/2/3 recorded),
  FontFile2 → `font` (TrueType), FontFile3 /Type1C and /CIDFontType0C → bare CFF, /OpenType → OTF; unknown FontFile3
  subtypes are sniffed (+ warning). Streams are decoded with the existing filter/crypt code (`Doc.decode_stream`) and marked
  used (no raw duplicate in `objects`). Each program is converted once (`convert_child`, child name
  `font_<obj>_<BaseFont>.<ext>`, child `data.pdf_font_program` = key / kind / object / BaseFont / font subtype / resource);
  deduped by stream object and by sha256 of the decoded bytes (`objects`, `used_by`). Output: `data.fonts[*].font_program`
  (key, kind, object, stream_subtype, decoded_length, sha256, lengthN, converter, child, builtin_encoding, problem),
  `data.font_programs`, `summary.embedded_font_programs`, Markdown "Embedded font programs" table + font table `program`
  column. Built-in encodings: Type 1 custom Encoding arrays and CFF custom Encodings → `data.fonts[*].builtin_encoding`
  (glyph name → code, list when a glyph has several codes; standard encodings only named); when the PDF has no /Encoding or a
  Differences dict without /BaseEncoding the built-in encoding is now the base table (PDF 32000 9.6.6.2) — previously
  StandardEncoding was assumed. fonts_cff: custom Encoding format 0 / 1 + supplements → `cff.encoding_map` (code 0 in
  format 0 = unencoded, like fontTools). Broken programs never stop the PDF: undecodable filter, missing object, non-stream
  object, data not looking like the declared kind, converter errors → per-font `problem` + warning (undecodable stream stays
  raw). Samples (tools/gen_pdf_font_samples.py; fontTools only to re-encode one CFF): `tests/samples/pdf/fonts_embedded.pdf`
  (FontFile2 Flate, Type1C, FontFile Type 1 with custom built-in encoding, OpenType, CIDFontType0C + ToUnicode, CFF custom
  Encoding + Differences, same-bytes and same-object duplicates) — matches poppler pdftotext via crosscheck_pdf.py;
  `fonts_broken.pdf` (bad Flate, missing object, non-font data, truncated CFF, dict instead of stream).
  tests/test_pdf_fonts.py (4 tests); suite 1000 passed, 2 skipped.

- Type 1 fonts + bare CFF + SWF DefineFont4 (2026-11-26 15:52 MSK; commits 5397a42 fonts, a05bae3 SWF fuzz fixes; stdlib only):
  `src/a2t/formats/fonts_t1.py` + new converter `font_type1` (in fonts.py; .pfb .pfa .t1; sniffed by `0x80 0x01` + `%!` and by
  `%!PS-AdobeFont` / `%!FontType1`). Container: PFB segments (ASCII / binary / EOF; truncated segments and bad markers reported,
  all-ASCII PFBs handled like PFA) or PFA with the eexec part in hex or binary (trailer of zeros + cleartomark split off). Own
  PostScript tokenizer (strings with escapes/octal, hex strings, radix numbers, comments, procs/arrays, `RD` / `-|` (and any
  `{string currentfile exch readstring pop}` alias) binary strings) and a dict-stack walker: font dict (FontName, PaintType,
  FontType, FontMatrix, FontBBox, UniqueID...), FontInfo (version, Notice, Copyright, FullName, FamilyName, Weight, ItalicAngle,
  isFixedPitch, Underline*), Encoding (StandardEncoding / ISOLatin1Encoding / custom `dup code /name put` arrays), eexec decryption
  (r=55665, 4 lead bytes), Private dict (BlueValues, OtherBlues, Family*, BlueScale/Shift/Fuzz, StdHW/StdVW, StemSnapH/V — URW's
  `systemdict /internaldict known ... {pop [..]} if` idiom gives the full array + `<key>_fallback`, which is what fontTools takes
  —, ForceBold, MinFeature, password, lenIV incl. -1 (unencrypted charstrings), Subrs, OtherSubrs as a procedure count),
  `private_text` = decrypted eexec text with every binary as `<N bytes>` (readable, keeps OtherSubrs code etc.), cleartext kept
  as text, file kept as a blob. Type 1 interpreter (charstrings + subrs decrypted with r=4330 / lenIV, subrs cached): hsbw / sbw,
  rmoveto / hmoveto / vmoveto, rlineto / hlineto / vlineto, rrcurveto / hvcurveto / vhcurveto, closepath (current point kept,
  per spec), callsubr / return, callothersubr + pop with a PostScript result stack (flex = OtherSubrs 1 / 2 / 0 → two curves from
  the 7 collected points, `pop pop setcurrentpoint`; hint replacement = 3 → the hint subr runs; unknown othersubrs pass their
  arguments back), setcurrentpoint, div, dotsection, hstem / vstem / hstem3 / vstem3, 32-bit numbers, seac (base + accent as
  `components`, accent dx = adx + sbx − asb like fontTools), endchar; operator / nesting / stack / flex limits. Records have the
  glyf/CFF shape (gid in CharStrings order, name, `codes` from the encoding, `unicode` guess via pdf.glyph_to_unicode, advance =
  width, lsb = sbx, `sbw` details, stems, hint_replacements, flex, contours, points, exact bbox, lossless `outline`, cubic SVG
  `path`); stats add charstring_bytes / hint_stems / hint_replacements / flex. Markdown: Font dictionary table (header, FontInfo,
  font dict, Private), Encoding and container, Glyphs (now with a `char` column when Unicode guesses exist). P052-Roman (855
  glyphs) ≈ 0.13 s. **Bare CFF**: `.cff` (and sniffed CFF headers, weak) → FontConverter `_cff` (decode_cff without hmtx; CFF2
  warned + raw). **SWF DefineFont4**: FontData handed to the font converters as child `font_<id>.otf` / `.cff` (`font_child`
  in the character record) → CFF outlines.
  Verified (`tools/crosscheck_type1.py`, dev venv): every .pfb / .pfa / .t1 under /usr/share (35 URW base35 PFB, 35 URW .t1
  = binary-eexec PFA, 8 Bitstream PFB with 448 seac glyphs) + samples: **81 Type 1 fonts, 59086 glyphs identical to fontTools**
  (t1Lib parse + T1CharString.draw: RecordingPen segments, widths, seac components, BoundsPen bounds; FontName, FontMatrix,
  FontBBox, encoding, glyph names/order, BlueValues/OtherBlues/StdHW/StdVW/StemSnap*/BlueScale/lenIV); 2 `sbw` glyphs skipped
  (fontTools ignores sbw; unit-tested). crosscheck_cff.py now also reads bare .cff: 5 fonts incl. cff_tiny.cff and the Ruffle
  DefineFont4 font identical. Samples (`tools/gen_type1_samples.py`, own encryption, no a2t imports): t1_tiny.pfb (custom
  encoding, lenIV 4, every operator), t1_tiny.pfa (hex eexec, StandardEncoding, lenIV 0, `-|`/`|-`/`|`), p052_roman_subset.pfb
  (16 real URW glyphs, re-encrypted), cff_tiny.cff, swf/definefont4_cff.swf; Ruffle avm2__textline_validity__test.swf (real
  DefineFont4, CID-keyed CFF) copied in. Tests: `tests/test_fonts_type1.py` (10), fuzz group `fonts_type1_cff`.
  Fuzz: `tools/fuzz_samples.py --seeds 20 --ext .pfb,.pfa,.cff,.swf` → 996 font + 4482 SWF runs, and `--seeds 3` over the
  system Type 1 fonts (`--dir` X11/Type1, urw-base35, Bitstream; every 3rd) → 1170 runs: 0 escaped/internal/hang/render after
  fixing two pre-existing SWF bugs the seed-20 run found (AVM1 decompiler spinning on a bit-flipped argument count → capped;
  SetBackgroundColor without colour → KeyError). Suite 994 passed, 2 skipped.

- CFF Type 2 charstring outlines (2026-11-26 15:24 MSK; commit e622303; stdlib only):
  `src/a2t/formats/fonts_cff.py` (+ generated `cff_data.py`: 391 standard strings, StandardEncoding names), wired into
  `fonts._glyphs` for fonts with a `CFF ` table and no glyf (OTF, WOFF/WOFF2 with CFF flavour). Parses header, Name / Top DICT /
  String / Global Subr INDEXes, DICT operands (int/real BCD, escaped ops), Top DICT strings (version, Notice, Copyright,
  FullName, FamilyName, Weight...) + numbers (FontMatrix, FontBBox, ItalicAngle...), charset formats 0/1/2 + predefined
  ISOAdobe (Expert sets labelled only), CID-keyed fonts (ROS, CIDCount, FDArray with one Private DICT per FD, FDSelect 0/3,
  names `cidNNNNN`), Private DICT (delta-decoded BlueValues / OtherBlues / StemSnap*, Subrs, defaultWidthX / nominalWidthX).
  Type 2 interpreter: width (first-operand parity rules), hstem/vstem/hm counts, hintmask/cntrmask byte skipping incl.
  implicit vstems, rmoveto/hmoveto/vmoveto, rlineto/hlineto/vlineto, rrcurveto, hh/vv/hv/vh curveto (odd leading arg, final
  extra arg), rcurveline/rlinecurve, flex/hflex/hflex1/flex1, callsubr/callgsubr with bias, return/endchar, arithmetic and
  storage (and/or/not/abs/add/sub/div/neg/eq/drop/put/get/ifelse/mul/sqrt/dup/exch/index/roll), 16.16 fixed operands,
  seac-style endchar (base + accent as `components` with StandardEncoding names and gids, like fontTools), operator / depth
  limits for hostile fonts. Output `data.glyphs` has the glyf record shape: gid, name (post v2 names win, else CFF charset),
  advance/lsb (hmtx), `width` (charstring), stems, hintmask_bytes, contours, points, exact bbox (cubic extrema), lossless
  `outline` ('x,y' on-curve, '~x,y' cubic controls) and cubic SVG `path`; stats add charstring_bytes / hint_stems;
  `data.cff` = header, font name, top dict, charset, encoding, private / fd_array, fd_select_counts; summary
  `glyph_outlines.outline_type = cubic (CFF)`, `cff_font_name`, `cff_cid`; Markdown Glyphs section notes CFF. Damaged
  charstrings get a per-glyph `problem`; table-level failures warn and fall back to hmtx metrics. Pretendard (14716 CID
  glyphs, 737k points) converts in 1.7 s.
  Verified (`tools/crosscheck_cff.py`, dev venv): every .otf with CFF under /usr/share/fonts (URW base35, Pretendard CID,
  etc.) + samples: **43 fonts, 102222 glyphs identical to fontTools** (RecordingPen segments, T2CharString.width, seac
  components, BoundsPen bounds; lone-moveto contours dropped on both sides — fontTools' BoundsPen would count their point;
  fontTools cannot draw arithmetic operators, so that glyph is covered by a unit test instead).
  Samples (`tools/gen_cff_samples.py`): cff_tiny.otf (hand-written charstrings for every operator, subrs, seac, widths),
  p052_subset.otf (real subroutinised CFF), pretendard_cid_subset.otf (CID-keyed). Tests: `tests/test_fonts_cff.py` (6).

- WOFF2 glyf/loca/hmtx transform reversal + TrueType glyphs; carving signatures 2 (2026-11-26 14:36 MSK; commits ccbb4cf fonts, 6991f9b carving; stdlib only):
  **Glyph decoding** (`src/a2t/formats/fonts_glyf.py`, wired into `fonts.decode_sfnt`, so TTF / TTC / WOFF / WOFF2 alike): glyf +
  loca (short/long) + hmtx (numberOfHMetrics < numGlyphs tail) → `data.glyphs` = {stats (simple / composite / empty / damaged,
  contours, points, instruction bytes, max points/contours), units note, list}: one record per glyph with gid, name, advance, lsb,
  contours, points, bbox, instruction byte count, `outline` (lossless: `x,y` on-curve, `~x,y` off-curve, contours split by ` | `),
  `path` (SVG, quadratic, implied on-curve midpoints explicit, font units y-up), `overlap` (OVERLAP_SIMPLE), composite
  `components` (glyph + name, dx/dy or anchor points, scale / scale_xy / 2x2 matrix, ROUND_XY_TO_GRID / USE_MY_METRICS /
  OVERLAP_COMPOUND / SCALED / UNSCALED offset flags) + composite instruction length; damaged glyphs get a per-glyph `problem`.
  Summary `glyph_outlines`; Markdown "Glyphs" section (stats + first 300 rows). CFF fonts without glyf get `hmtx.metrics`.
  post format 1/2 now name standard Mac glyphs (258-name table, was `mac#N`). DejaVuSans (6253 glyphs, 123662 points) ≈ 0.2 s.
  **WOFF2 transform reversal** (`fonts_glyf.woff2_reconstruct_glyf` / `woff2_reconstruct_hmtx`): transformed glyf header (version,
  optionFlags, numGlyphs, indexFormat, 7 stream sizes) → nContour / nPoints (255UInt16) / flag / glyph (triplet-encoded deltas +
  255UInt16 instruction lengths) / composite / bbox (bitmap + values; computed bbox otherwise) / instruction streams, optional
  overlapSimpleBitmap ((numGlyphs+7)/8 bytes) → original glyf + loca, encoded exactly like the google/woff2 decoder (flag repeat
  runs, x/y short/same forms, 4-byte glyph padding, loca in indexFormat); hmtx transform (flags bit 0/1: lsb arrays dropped →
  glyph xMin). `woff2.glyf_transform` / `hmtx_transform` report the streams, flags and leftovers; failures warn and keep the
  transformed tables raw. WOFF2 output is now identical to the TTF's (head.flags bit 11 + checkSumAdjustment are genuinely
  different in WOFF2-made fonts).
  Verified (`tools/crosscheck_woff2.py`, dev venv): per font fontTools compresses glyf/loca and glyf/loca+hmtx WOFF2s; a2t
  output TTF == both WOFF2s; every glyph compiled by fontTools from a2t's reconstructed glyf/loca == compiled from the source;
  reconstructed hmtx == source hmtx; glyf/loca/hmtx **byte-identical to the google/woff2 reference decoder** (wawoff2 =
  emscripten build, `tools/woff2_ref_decompress.js`, module in /workspace/a2t-woff2ref; that build predates overlapSimpleBitmap,
  so overlap fonts are compared with OVERLAP_SIMPLE cleared); a2t glyph records == fontTools glyph data (endPts, coordinates,
  on-curve, overlap, bbox, instructions, components as matrices, metrics). Corpus: the glyf samples + their WOFF2s and the full DejaVuSans.ttf: OK 5 fonts, 12617 glyphs, 8 decodes byte-identical to google/woff2 (3 with overlapSimpleBitmap) (re-run 2026-11-26 15:15 MSK); the whole default corpus (1805 .ttf on the box) needs > 10 min even with --quick and has not been completed.
  Samples (`tools/gen_woff2_glyf_samples.py`): glyf_tiny.ttf (empty / simple / all-off-curve / overlap / hinted / every triplet
  class / composites with offset, anchors, scale, x-y scale, 2x2, nested, instructions; monospaced hmtx tail) and a hinted
  DejaVuSans subset, each + `.woff2` (glyf/loca) + `_hmtx.woff2`. Tests: `tests/test_fonts_glyf.py` (10).
  **Carving signatures** (`binscan.py`, now 56 magic entries, was 37): SquashFS 4 (`hsqs`/`sqsh`, superblock checked: block_log, compressor, table
  offsets < bytes_used → length bytes_used), cpio newc / crc / odc (header walk to TRAILER!!!, ≥2 entries), Microsoft CAB
  (`MSCF\0\0\0\0`, header + folders + file table parsed, folder data offsets inside cbCabinet), lzma-alone (props 0x5D +
  power-of-two dictionary 64 KB..64 MB as 11 exact magics, first range-coder byte 0, decompressed by stdlib lzma to EOF → consumed
  length), LZ4 frame (descriptor + xxHash32 header checksum, block-size walk), flattened device tree (header offsets, first struct
  token BEGIN_NODE → totalsize). libcrypto.so.3 (6.5 MB) carves in 0.35 s with no false hits; a noise test plants 140 fake magics.
  **New converters** (`src/a2t/formats/firmware.py`): cpio (newc / crc with sum check / odc / old binary LE+BE; type, permissions,
  owner, mtime, inode, devices; symlink targets; file children; after-trailer bytes), Microsoft Cabinet (header, reserves,
  chained cabinet names, folders with compression + LZX/Quantum window, files with DOS time / attributes / UTF-8 names; stored +
  MSZIP folders decompressed (32 KB window carried across CFDATA blocks) → children; LZX / Quantum listed, cabinet kept raw),
  DTB / DTBO (header, /memreserve/ map, node tree with properties as strings / string lists / u32 cells / bytes / flags, DTS
  text in JSON + Markdown, overlay detection), SquashFS 4 superblock (compression, block size, inodes, fragments, flags, ids,
  mkfs time, root inode, table offsets; image raw). `a2t/lz4frame.py`: LZ4 frame decoder (linked + independent blocks, stored
  blocks, block / content checksums via pure xxHash32, content size check, skippable frames) → `.lz4` frames in
  CompressedConverter (`.tlz4` → .tar). Verified (`tools/crosscheck_firmware.py`): 61 cabinets identical to cabarchive (stored +
  MSZIP, multi-block), 61 device trees identical to the `fdt` package, 60 LZ4 frames identical to python-lz4 (all frame options,
  64 KB–4 MB blocks), carve_more.bin payloads at their exact offsets/lengths. Samples (`tools/gen_carve_more_samples.py`):
  sample_newc/crc/odc.cpio, sample.cab, board.dtb, rootfs.squashfs, sample.lz4, carve_more.bin. Tests: `tests/test_firmware.py` (18).
  Bug found by the fdt cross-check: a device tree without properties (empty strings block at totalsize) was rejected.

- BC6H / ATC / PVRTC + Unity Sprite crop / SpriteAtlas + skinned Mesh (2026-11-26 13:45 MSK; commits 0223b22 textures, 8362ff2 sprites, 1a51b99 skinning; stdlib only):
  **BC6H** (`src/a2t/texdecode.py`): unsigned + signed, all 14 modes (bit layouts taken mechanically from bcdec), endpoint
  sign-extension / delta transform, unquantise + finish_unquantise, 1- and 2-subset (BC7 partition table) interpolation; reserved
  modes → opaque black (bcdec/D3D behaviour). **Output choice: no tone mapping** — the half floats are clamped to [0,1] and scaled
  to 8 bits (round-half-up), same as UnityPy/AssetStudio, so LDR-range content is exact and HDR highlights clip; the Unity
  Texture2D entry gets `hdr` = {png note, min, max, texels_outside_0_1} (range computed for ≤1024² textures) so the clipping is
  visible. ~1.4 µs/texel. Verified: half-float bit patterns identical to bcdec (imagecodecs.bcn_decode) on 6012 random + encoded
  blocks; texture2ddecoder differs on ~7% of random blocks (its endpoint saturation / modes 1, 6–9 / transparent reserved
  blocks) — documented as reference bugs in tools/crosscheck_bc6h_atc_pvrtc.py.
  **ATC** RGB (Unity TextureFormat 35 ATC_RGB4) and RGBA interpolated alpha (36 ATC_RGBA8, BC3-style alpha) plus the
  explicit-alpha variant (BC2-style, no Unity id) for standalone use; colour methods 0 (5/8–3/8 interpolation) and 1 (black / c0−c1/4).
  Identical to texture2ddecoder on 302 random images per variant.
  **PVRTC1** 2bpp (8x4) / 4bpp (4x4), RGB + RGBA: whole-image decode (Morton block order, bilinear upscale of the A/B colours over
  wrapped neighbours, punch-through, 2bpp H/V/HV interpolated modes) using packed 16-bit-lane integer arithmetic (1024² ≈ 1.8 s);
  needs a power-of-two block grid (otherwise ValueError → Unity keeps `raw_data`). Identical to texture2ddecoder and to PowerVR's
  PVRTDecompress (MIT, compiled via ziglang into a ctypes .so by the crosscheck tool) on 60 images per bit depth.
  Unity: BC6H (24, unsigned — Unity has no signed BC6H format), PVRTC_RGB2/RGBA2/RGB4/RGBA4 (30–33), ATC_RGB4 / ATC_RGBA8 (35/36)
  → first-mip PNG;
  sample tests/samples/unity/tt_mobile_tex.assets (tools/gen_unity_samples.py).
  **Sprite crop** (`src/a2t/formats/unity_sprite.py`, wired in unity.py): follows UnityPy get_image_from_sprite — render data from
  the SpriteAtlas entry (`m_SpriteAtlas` PPtr, else an atlas whose tag matches `m_AtlasTags[0]`; `m_RenderDataMap[(guid, id)]`)
  or the sprite's own `m_RD`; texture rect cropped in bottom-up space with PIL rounding; packing rotation undone (flip H / flip V /
  180 / 90); tight packing + tight mesh → pixels outside the UV triangles made transparent; `alphaTexture` red → alpha. Child
  `<name>.sprite.png`; Sprite `image` = {size, texture_path_id, render_data source, crop rect, settings} or `image_note` when the
  texture is missing/undecodable/external. Decoded RGBA is only kept for textures referenced by sprites in the same file.
  **SpriteAtlas**: tag, is_variant, packed sprite count + names, render-data entries, referenced textures.
  Verified (tools/crosscheck_unity_sprite.py): identical to UnityPy Sprite.image on 7 real atlas sprites (real SpriteAtlas via
  m_AtlasTags, settings 67), the real ASTC banner and 10 synthetic sprites (all rotations, fractional rect, split alpha, tight,
  atlased by PPtr / by tag, external texture); the real full-rect-mesh sprite xinzexi is identical on visible pixels (UnityPy
  re-renders the mesh and zeroes 6 alpha=1 texels). Sample tt_sprite_crop.assets.
  **Skinned Mesh** (`unity_mesh.py`): `m_Skin` (BoneWeights4) → blend_weight / blend_indices attributes (vertex CSV columns,
  attribute ranges) when the vertex data has none; `skin` = bones (index, name hash, path/name resolved from any Avatar `m_TOS`
  in the same file, 4×4 row-major bind pose), root bone hash/path, weights source; `blend_shapes` = channel/shape/delta counts +
  channels with frames (shape, full weight, vertex range, has normals/tangents); child `<name>.blendshapes.csv`
  (channel, frame, weight, vertex, position/normal/tangent deltas). `f32()` no longer prints needless exponents (`50`, not
  `5e+01`). Verified: weights, bind poses, bone hashes, root hash, blend-shape channels/weights vs UnityPy
  (tools/crosscheck_unity_mesh.py, now also checks skin data). Sample tt_skinned_mesh.assets (Unity 2018.4, v17).
  Fuzz: tools/fuzz_samples.py --ext .assets --seeds 10 → 1290 runs, 0 escaped/internal/hang/render. Suite 948 passed, 2 skipped.
- ASTC + Unity Mesh/Sprite + crunch (2026-11-26 13:11 MSK; commits 71c0d5b ASTC, 6f11c97 Mesh/Sprite, f5f7b46 crunch; stdlib only):
  **ASTC** (`src/a2t/texdecode.py`): 2D LDR decoder for every square block size Unity uses (4x4, 5x5, 6x6, 8x8, 10x10, 12x12;
  `block_dims`/`data_size` generalised to kw×kh blocks): block-mode table, ISE bits/trits/quints, colour + weight unquantisation,
  weight infill (cached per block size/grid), 1–4 partitions (partition hash, cached tables), dual plane (CCS), all LDR endpoint
  modes (0/1/4/5/6/8/9/10/12/13 incl. bit-transfer-signed + blue contraction), void-extent blocks (reserved bits checked), spec
  error colour (magenta; HDR endpoint modes → magenta per partition like astcenc); output = top 8 bits of the UNORM16
  interpolation. Unity ASTC_RGB/ASTC_RGBA (formats 48–59) → first-mip PNG; ASTC_HDR stays raw. ~2 µs/texel.
  Verified: pixel-identical to ARM astcenc (astc_encoder, DECOMPRESS_ONLY context) on ~100–180 encoded blocks per size from
  noise/gradient/flat/alpha images at several qualities and 6000 random blocks per size (≈600–1100 non-error); texture2ddecoder
  within ±1 (it interpolates 8-bit endpoints) — tools/crosscheck_astc.py.
  **Unity Mesh / Sprite** (`src/a2t/formats/unity_mesh.py`): VertexData channel/stream layout (Unity 3 m_Streams[0..3], Unity 4
  m_Streams, Unity 5+ streams derived from channels, 16-byte aligned), format tables by version (VertexChannelFormat <2017,
  VertexFormat2017, VertexFormat 2019+), 6/8/14-channel semantics, m_StreamData (.resS) vertex data, 16/32-bit index buffers
  (m_IndexFormat / m_Use16BitIndices), submeshes (triangles / strips / quads / lines / linestrip / points, baseVertex, firstByte,
  bounds), m_CompressedMesh PackedBitVectors; JSON summary + OBJ child (float32-exact shortest repr) + per-vertex CSV child
  (≤500k vertices decoded to text, raw always kept); Sprite rect/offset/pivot/border/PPU/settings (packing, rotation, mesh
  type), texture / alphaTexture / atlas PPtrs resolved to class + name within the file, physics shape, m_RD render mesh (also
  old SpriteVertex lists). Verified identical to UnityPy MeshHandler on 3 real bundles (1 Mesh, 9 Sprites; 2017.4 / 2018.4)
  and the synthetic sample (tools/crosscheck_unity_mesh.py).
  **Crunch** (`src/a2t/crunch.py`, `src/a2t/formats/crn.py`): port of crn_decomp.h decoding for both layouts sharing the "Hx"
  header — Unity/Daemon v1.04U (DXT1, DXT5 + CCxY/xGxR/xGBR/AGBR, DXT5A, DXN XY/YX, ETC1, ETC2A, ETC1S, ETC2AS: static Huffman
  models, XOR-coded selector palettes, 2x2 reference coding) and legacy Binomial v1.04 (DXT1/DXT5 variants/DXT5A/DXN: chunk
  encodings, index deltas, delta-coded palettes, serpentine chunks); header + data CRC16; layout detection (ETC → Unity,
  otherwise the decoder that consumes every mip stream exactly to its last byte); stream-overrun and 4096² guards.
  Unity DXT1Crunched/DXT5Crunched/ETC_RGB4Crunched/ETC2_RGBA8Crunched → transcoded first mip → PNG (layout by version like
  UnityPy: ≥2017.3 or ETC → Unity layout, else legacy; falls back to the other layout); standalone `.crn` converter (header,
  every mip level/face → PNG child, undecodable levels kept raw). Verified: transcoded blocks byte-identical to
  texture2ddecoder.unpack_unity_crunch / unpack_crunch on 94 .crn files (Daemon + Binomial encoders built locally with
  zig, 8 formats × 5 images/qualities per layout, 1024² DXT5 both layouts, the committed 12×8 samples) and RGBA identical to
  UnityPy on 6 crunched Texture2D objects (tools/crosscheck_crunch.py); 1024² DXT5 transcodes in ~0.15 s.
  Samples: tt_compressed_tex.assets (+ ASTC + crunched), tt_mesh.assets, tt_crunch_legacy.assets (Unity 2017.1),
  tests/samples/crn (tools/gen_unity_samples.py, tools/gen_crn_samples.py); tests: test_texdecode.py (ASTC), test_unity_mesh.py,
  test_crunch.py; fuzz: .crn added to the bin_dat group; fuzz runs .assets 903 + 945 and .crn 1107 → 0 crashes / hangs.

- Brotli + compressed textures (2026-11-26 12:22 MSK; commits b5b9ad9 Brotli, fb8e660 textures; stdlib only):
  **Brotli** (`src/a2t/brotli.py`): full RFC 7932 decoder — WBITS 10..24, metadata / uncompressed / compressed meta-blocks,
  simple + complex prefix codes (two-level tables, 8-bit root so hostile streams with many codes stay cheap), block
  types/counts for L/I/D, context modes LSB6/MSB6/UTF8/Signed, context maps (RLE + inverse MTF), NPOSTFIX/NDIRECT, last-distance
  ring, static dictionary + all 121 transforms; checks padding bits, superfluous length nibbles/bytes, truncation (only
  `BrotliError`, a ValueError), output budget (`BrotliBudgetError.partial`); large-window (non-RFC) rejected.
  `src/a2t/brotli_dict.py` is generated by `tools/gen_brotli_dict.py` from the RFC text: dictionary (xz+base85),
  transforms, Lut0/1/2 — each re-checked against the CRC-32s the RFC states. `budget.decompress_brotli` (native
  `brotli`/`brotlicffi` used only as a capped accelerator for inputs > 64 KiB; `unused_data` for trailing bytes). Wired into:
  `.br` files (CompressedConverter, sniff = trial decode of the head; `.tar.br` → tar child; window bits reported; budget
  partial + trailing bytes kept raw), Chromium Simple Cache (headers decoded before the body now) + blockfile streams +
  Firefox cache2 (`content-encoding` br / deflate (zlib or raw) / chains like "gzip, br" decoded via
  `browser.decode_content`; gzip/zstd bodies still go through their own converter so their headers stay visible;
  `content_decoding` records encoded/decoded sizes), WOFF2 (tables decoded like TTF; transformed glyf/loca/hmtx kept raw).
  Verified: 16 generator vectors (pip brotli q0–q11, lgwin 10–24, GENERIC/TEXT/FONT, Cyrillic dictionary transforms,
  hand-built metadata + uncompressed stream) and 45 google/brotli reference vectors identical (28 small ones committed under
  tests/samples/brotli/reference with the MIT notice; alice29/lcet10/plrabn12/mapsdatazrh/random_org checked locally only);
  250 random corpus files × random quality/window/mode identical; 3000 mutations + 3000 random inputs → only BrotliError;
  real DejaVuSans → fontTools WOFF2 → same summary as the TTF (except outlines note). Speed ~4 MB/s output on this box.
  **Textures** (`src/a2t/texdecode.py`): DXT1/BC1, DXT3/BC2, DXT5/BC3, BC4, BC5, BC7 (8 modes, 2/3-subset partitions,
  anchors, p-bits, rotation, index selection), ETC1, ETC2 RGB (individual/differential/T/H/planar), ETC2 RGBA1
  (punch-through), ETC2 RGBA8 (EAC alpha), EAC R11/RG11 (+signed); per-block cache; Unity Texture2D in these formats →
  first-mip PNG child (flipped top-down) up to 2048×2048 (`unity.MAX_BLOCK_DECODE_PIXELS`), raw data kept when streamed.
  Verified block-for-block against texture2ddecoder on random blocks (incl. 5000 BC7 blocks over all modes, odd sizes
  10×6 / 13×3) with documented deliberate differences (DXT3/5 colour always 4-colour per spec; ETC2 RGBA1 transparent =
  (0,0,0,0); BC4/EAC R as grey; signed EAC ±1); real 2048×976 ETC2_RGBA8 texture (xinzexi_2_n_tex) pixel-identical to
  UnityPy. Samples: tests/samples/brotli (tools/gen_brotli_samples.py), tests/samples/unity/tt_compressed_tex.assets
  (tools/gen_unity_samples.py); tests: tests/test_brotli.py, tests/test_texdecode.py; fuzz group `brotli` (.br).

- .bin/.dat priority part 2 (2026-11-26 11:55 MSK; commits b5589fc, 49730da Unity+FSB5, a12b523, 55c1bfc RPG Maker,
  fc102d4, 78635c7 browser, 98479af PSP; stdlib only):
  **Unity** (`formats/unity.py`, `unity_tables.py`): SerializedFile v9–v22+ header (64-bit sizes from v22, big/little endian),
  types (class IDs → names, 348-entry table incl. 687078895 SpriteAtlas), script IDs, embedded type trees (blob v10/v12+, v19
  extra field, v23 "mhtt", legacy recursive) with local + common string table, object table (path IDs, class, byte start,
  size), externals, ref types, user info; generic type-tree reader (UnityPy semantics: aligned strings, TypelessData,
  0x4000 align flag, maps as pair vectors) for every object; TextAsset → text child, Texture2D → header fields + PNG for
  Alpha8/R8/RGB24/RGBA32/ARGB32/BGRA32/RGB565/RGBA4444/ARGB4444/R16 (flipped top-down), other formats raw;
  AudioClip → resource ref + FSB child; streamed data resolved via UnityFS sibling nodes (.resS/.resource) or files next
  to a standalone .assets; without type trees: layout heuristics for Texture2D (both StreamingInfo u32/u64 layouts) and
  AudioClip (Unity 5+) marked `$heuristic`; AssetBundle m_Container paths label objects. Cross-check (tools/crosscheck_unity.py,
  UnityPy): field-by-field identical on all synthetic samples and 5 real bundles (43 objects; heuristic fields = type-tree fields).
  **FSB5** (`formats/fsb.py`): v0/v1 header, sample headers (rate/channels/offset/samples), extra chunks, name table, PCM8/16/32/float
  → WAV children, Vorbis/others raw with a note; frequency/channels/samples equal the AudioClip fields on 35 real clips.
  **RPG Maker** (`formats/rpgmaker.py`): .rgssad/.rgss2a (v1, 0xDEADCAFE key ×7+3) and .rgss3a (v3, key×9+3) with members as
  children; Ruby Marshal 4.8 for .rxdata/.rvdata/.rvdata2 (all types, symbol/object links, encodings, bignum/float, struct,
  regexp, user class, extended, _dump/marshal_load; RGSS Table/Color/Tone/Rect decoded), Scripts.* → zlib-inflated .rb
  children; MV/MZ .rpgmvp/.rpgmvo/.rpgmvm/.png_/.ogg_/.m4a_ with key from System.json (searched up to 5 dirs up) or PNG key
  recovery, else raw + note. Cross-check (tools/crosscheck_marshal.py, rubymarshal): 153 synthetic cases + 15/16 real VX Ace
  Data files identical (Scripts.rvdata2 breaks rubymarshal itself; we extract 129/129 scripts).
  **Browser** (`formats/browser.py`): Firefox mozLz4 (.jsonlz4/.mozlz4/.baklz4, shared LZ4 from psp.py) → JSON child; Chrome
  Local State / Preferences already handled as JSON; Chromium blockfile index (header, LRU, hash table of cache addresses) and
  data_N (bitmap, EntryStores with keys/times/state/sizes/addresses; streams followed into sibling data_N / f_XXXXXX — stream 0
  decoded as net::HttpResponseInfo: flags, extra flags, request/response times, raw headers, certificate chain via the X.509
  reader; bodies as children); Simple Cache entries (header, key, streams, EOF records + key SHA-256, HttpResponseInfo, body
  child; Brotli bodies decoded since 12:22 MSK) + fake index file; Firefox cache2 entries (content child, metadata: hashes, fetch count,
  times, key, elements incl. response-head). Checked on a real headless Chrome profile; python-lz4 cross-check.
  **PSP .BIN** (`formats/psp_bin.py`, executables.py): UMD_DATA.BIN, savedata DATA.BIN/SECURE.BIN/listed files paired with
  sibling PARAM.SFO (SAVEDATA_FILE_LIST entries + hashes, entropy-based encrypted verdict, payload raw), firmware PSAR
  header; ~PSP EBOOT.BIN already handled by psp.py, plain ELF EBOOT.BIN gets `psp` (sceModuleInfo) in the ELF report.
  Also: Ogg truncated Vorbis id header no longer crashes (fuzz find); `imaging.encode_png_rgba`. Samples under
  tests/samples/{unity,rpgmaker,browser,pspbin} from tools/gen_*_samples.py; tests test_unity/test_rpgmaker/test_browser/test_pspbin;
  fuzz bin_dat group extended to the new extensions.
- Unknown binaries + .dat/.bin family (2026-11-26 11:09 MSK; commits 41d6408 analysis, cff1256 converters; stdlib only):
  new `src/a2t/formats/binscan.py` used by `generic.analyse_binary` (also callable by other converters):
  **carving** — 40 signatures (ZIP local header→EOCD, PNG chunk walk + IHDR CRC, JPEG segment walk→EOI, GIF block walk,
  gzip/zlib/bzip2/xz by decompressing (exact consumed length; zlib needs ≥32 output bytes), zstd frame/block walk, 7z start
  header CRC, ELF (max of section/segment ends), PE (MZ→PE\0\0, section raw ends), RIFF, Ogg page walk, FLAC STREAMINFO,
  ID3v2 + MPEG-1 L3 frame walk, PDF (last %%EOF of an incremental chain), SQLite (page size × page count), CISO/ZISO (last
  index entry), ISO 9660 (CD001 @ +0x8001, volume size), SWF FWS/CWS/ZWS, BMP, OLE2, MP4 ftyp top-level box walk, RAR,
  q0s/q1s/qvm magics, regf, UnityFS). Every candidate validated; length from the header or "to-next" (next accepted hit /
  EOF) or "truncated". Hits inside an accepted payload are dropped (they belong to the child). Each payload → child report
  (`<path>@0x<off>.<ext>`, source.carved_offset/length; zlib streams inflated, compressed form kept raw); gaps kept as raw
  blobs, so gaps + payloads tile the file exactly (tested). Budgets: 4000 candidates per signature, 256 hits, 64 MiB
  decompressed per probe / 256 MiB per scan; terminator searches (EOCD, EOI, %%EOF) use cached occurrence lists (no
  quadratic rescans). **Entropy map** (block size 4 KiB, doubled to ≤4096 blocks; classes zero / fill(0xNN) / text /
  low-entropy / structured / compressed-or-encrypted; merged runs with mean/min/max; per-block entropies; bytes per class),
  **byte histogram** (all 256 counts, top 16, zero/printable share), **structure hints** (autocorrelation over a 16 KiB
  structured sample, lags ≤256 → record-size candidates + fundamental `record_size_guess`; endianness from small u32
  LE/BE counts; pointer-like u32 counts; monotonic u32 LE/BE offset tables ≥8 entries), **strings** ASCII + UTF-16LE +
  UTF-16BE with offsets (zero-led LE/BE ambiguity resolved by run length, ties → LE), **media hints** (square power-of-two
  raw textures 1–4 Bpp incl. mip chains, smooth 16-bit LE PCM, DOS .COM by extension + size ≤ 0xFF00 + typical first opcode).
  New converters: `regf.py` (**Windows registry hive**: base block + XOR checksum + dirty flag, hbins, nk tree via
  lf/lh/li/ri lists, class names, timestamps, security cell refs, vk values SZ/EXPAND_SZ/MULTI_SZ/DWORD/DWORD_BE/QWORD/LINK
  decoded + others raw, resident data, big-data `db` segments, free cells with content kept raw; caps 500k keys / 2M values,
  cycle guard), `gamedata.py`: **Ren'Py RPA-2.0/3.0/3.x** (index pickle read with a restricted unpickler: no globals
  except str/bytes/latin-1 `_codecs.encode`; XOR key; prefix bytes; members → children; unreferenced bytes kept),
  **Godot PCK** formats 1/2/3 (file_base, v3 directory offset, encrypted directory/files kept raw, md5 verified, files →
  children), **GameMaker data.win** (FORM with GEN8 first: chunk list, GEN8 name/filename/config/game id/guid/version/window,
  every STRG string, TXTR PNGs → children, every chunk raw), **Android boot.img** v0–v4 (addresses, os version + patch level,
  name, cmdline + extra, id; kernel/ramdisk/second/recovery_dtbo/dtb/boot_signature sections → children; trailer kept),
  **U-Boot uImage** (header + data CRC, OS/arch/type/compression tables, multi-file split → children), **UnityFS** (header,
  blocks info at front or end, none/LZMA/LZ4/LZ4HC blocks via the pure-Python LZ4 of psp.py, nodes → children) and
  **Unity serialized file** header (v9–v22+ layouts, endianness, Unity version, platform, type-tree flag, type count; body
  analysed as unknown binary). `core.partial_convert` decorator: damaged input → partial report + error + whole file raw (no
  generic fallback). Samples: `tools/gen_bin_samples.py` → `tests/samples/bindat/` (14 files; dir not named `bin/` because
  .gitignore ignores `bin/`). Tests: `tests/test_binscan_gamedata.py` (20) + fuzz group `bin_dat`;
  `tools/fuzz_samples.py --seeds 6 --ext .bin,.dat,.rpa,.pck,.win,.img,.uimg,.unity3d,.assets`: 1377 runs, 0
  escaped/internal/hang/render (28 internal RPA + 4 UnityFS + 2 PCK failures fixed by partial_convert). 32 MiB random file:
  ~4.8 s end to end.
- XLSB + TNEF (2026-11-26 10:45 MSK; commits 20e52e0 xlsb, 1a9b598 tnef; stdlib only): new `src/a2t/formats/xlsb.py`
  (+ `xlsb_records.py` with all 853 BIFF12 record names) — **.xlsb** through the OOXML package path (`office.py` kind
  "xlsb"): varint record stream, workbook.bin (sheets with state, defined names, external books/SupBook/ExternSheet,
  CalcProp flags, protection, file version), sharedStrings.bin (rich runs), styles.bin (number formats → dates/percent/
  fractions like .xlsx), every cell record (Blank/Rk/Error/Bool/Real/St/Isst/RString, undocumented short cells 12–18,
  formula cells with cached values), BIFF12 formula decompiler (refs/areas/3D/relative N refs, shared + array formulas via
  PtgExp, data tables, PtgArray, structured table refs PtgList, PtgMemArea, BIFF12-only function ids, _xlfn names),
  merged ranges, hyperlinks (rels + location + tooltip), hidden rows/cols, comments, tables, threaded comments, charts as
  parts, docProps; Markdown tables as .xlsx. Encrypted .xlsb (Agile/Standard) goes through `office_crypto` → cells.
  Samples: `tools/gen_xlsb_samples.py` → tests/samples/office/features.xlsb + office_encrypted/agile_features.xlsb; real
  POI/calamine files in tests/samples/real. Cross-check `tools/crosscheck_xlsb.py` (pyxlsb values + LibreOffice→xlsx→
  openpyxl formulas): 29 real files (11 POI + 18 calamine, /workspace/a2t-realcorpus/xlsb) — 0 value mismatches vs
  pyxlsb; POI 62815 270/270 formulas identical to LO; calamine formula_references 14/14 equal calamine's expected text;
  remaining diffs are LO artifacts (LO drops BrtName formulas → #NAME?, writes =TRUE()/=#N/A, OFFSET for structured refs,
  #REF! for external refs). Fuzz `--ext .xlsb --seeds 4`: 1938 runs, 0 failures.
  New `src/a2t/formats/tnef.py` — **TNEF** (signature 0x223E9F78; .tnef, winmail.dat by sniffing): attributes with
  checksum check, attOemCodepage, envelope (attFrom triple, subject, dates, class, ids, priority), recipient table,
  MAPI property lists (named props GUID+LID/string, multi-valued, PT_OBJECT), bodies attBody / PR_BODY / PR_HTML
  (child body.html) / PR_RTF_COMPRESSED (LZFu from mail.py → RTF converter, child body.rtf) / PR_PREVIEW, attachments as
  children (title, transport filename, dates, metafile icon), embedded IID_IMessage messages parsed recursively.
  EML: application/ms-tnef parts get a "tnef" summary + Markdown section "Outlook TNEF (...)". Samples:
  `tools/gen_tnef_samples.py` → tests/samples/mail/winmail.dat + tnef-wrapped.eml; real POI hmef files in tests/samples/real.
  Cross-check `tools/crosscheck_tnef.py` vs tnefparse 1.4.0 (attributes, attachment names + SHA, subject, bodies, MAPI
  property-value count): own sample + 5 POI files identical; POI oom.tnef makes tnefparse raise MemoryError (ours
  converts it with warnings; run the tool under `ulimit -v`). Fuzz `.dat` 270 runs, `.eml` 180 runs, 0 failures.
  Tests: tests/test_xlsb.py (21), tests/test_tnef.py (8).

- 3D interchange formats (2026-11-26 10:08 MSK; commit 1bd11e0; stdlib only): new `src/a2t/formats/fbx.py` — **FBX**
  binary (magic "Kaydara FBX Binary", version < 7500 = 32-bit node records, >= 7500 = 64-bit; nested null records;
  property types Y/C/I/F/D/L/S/R and arrays f/d/l/i/b plus the 'c' byte array seen in assimp test files; zlib arrays
  through `budget.inflate` with the declared size as cap; C stored as 'T'/'F' letters by some writers kept as that
  letter; binary strings `Name\x00\x01Class` shown as `Class::Name`; non-UTF-8 strings also kept raw; footer kept raw
  with the version repeat + the SDK closing magic f85a8c6a... checked) and **ASCII** (own tokenizer: comments,
  `*N { a: ... }` arrays, FBX 6 multi-line numeric lists folded into arrays, `Content: , "base64"` media, &quot;).
  Layer 1 = lossless typed node tree (arrays inlined up to 4096 values each / 200k per file, else count/min/max/first
  12 + bytes as stored). Layer 2 = semantics: FBXHeaderExtension (versions, creator, CreationTimeStamp, SceneInfo
  metadata + Original/LastSaved application), GlobalSettings (up/front/coord axis with sign, UnitScaleFactor -> unit
  name, TimeMode -> frame rate incl. custom, time span in seconds), Definitions, Documents, Objects (Model Lcl
  T/R/S + pivots/rotation order, Geometry vertex/polygon counts, face sizes, bounds, edges, out-of-range indices,
  layer elements Normal/UV/Material/Color/Smoothing/... with mapping/reference/counts + UV set names, Layers, shapes;
  Material shading + colour values; Texture/Video file names; Video Content -> converted child; Deformer Skin /
  Cluster (indexes, weight range, Transform/TransformLink) / BlendShapeChannel; Pose nodes + matrices;
  NodeAttribute; AnimationStack seconds; AnimationCurve keys with KTime (46186158000 ticks/s) -> seconds, values,
  interpolation from KeyAttrFlags, 20k-key budget), Connections OO/OP with property names -> scene hierarchy from
  root 0 / "Model::Scene" (attached geometry/material/attributes per model), animation stack -> layer -> curve node ->
  target.property -> curves per channel, skins (geometry, clusters, bones), material/texture/video links, Takes.
  Markdown: scene tree, Geometry / Materials / Textures and media / Animation / Skinning tables. New
  `src/a2t/formats/mesh3d.py` — **STL** (ascii: solids/endsolid names, facets, malformed lines; binary: 80-byte header
  text, declared vs actual count, binary files whose header starts with "solid" detected by size 84+50n; triangles
  listed up to 2000 then raw records; bounds, unique vertices, surface area, signed volume, closed / boundary /
  non-manifold edges, degenerate triangles, zero / non-unit / winding-opposed normals, attribute bytes incl. RGB555
  bit-15 colours, Materialise COLOR=), **PLY** (header: format, comments, obj_info, elements, scalar + list
  properties, header problems; ascii / binary LE / BE decoded generically; per-column min/max, list sizes; rows
  inlined up to 50k values else element bytes as stored; vertex bounds, normals/colours/uv detection, face sizes,
  fan-triangle count, out-of-range indices; non-integer values in int properties kept as floats with a warning),
  **COLLADA** (asset incl. contributors/unit/up_axis, geometries with sources/accessors/primitives/vcount sizes and
  position bounds, materials -> effects (phong/lambert/blinn/constant values, textures), images, cameras, lights,
  controllers skin/morph, animations with keyframes/time range/interpolations, animation clips, visual scene node tree
  with transforms + instances + bound materials, library_nodes; UTF-16 files; decimal-comma numbers read with a
  warning; DOCTYPE/entities dropped like the Office XML parser), **3DS** (chunk tree with names; version, mesh
  version, master scale, named objects -> mesh (vertices/faces/uvs/bounds/matrix/face materials/smoothing groups),
  lights (spot), cameras; materials (colours, shininess/transparency percentages, shading, maps + file names);
  keyframer node tags (name, parent, pivot, node id, track key counts + first keys); unknown chunks raw). `.dae`
  removed from the XML converter's extension hints. Tests: tests/test_model3d_more.py (24: the same scene as binary
  7.4 / binary 7.5+zlib / ASCII 7.4 gives identical semantics, FBX 6.1 ASCII, C letters + 'c' arrays, hostile FBX
  (zlib bomb, short arrays, bad zlib, unknown type, overlong strings, bad end offsets, truncations, 200-deep ASCII
  nesting), budgets, STL ascii/binary/solid-header/closed-volume/hostile/sniffing, PLY x3 encodings + budget +
  hostile, COLLADA + decimal comma + entity bomb + truncation, 3DS + hostile, generator determinism, reference-library
  cross-check via the dev venv); fuzz group `model3d_more` in tests/test_fuzz_robustness.py. tools/gen_3d_more_samples.py
  (12 samples in tests/samples/model3d), tools/crosscheck_3d_more.py. Results actually run this session:
  `tools/fuzz_samples.py --seeds 6 --ext .fbx,.stl,.ply,.dae,.3ds` on the samples: 972 runs, 0 escaped/internal/hang/
  render; on the assimp corpus (`--dir /workspace/a2t-3d-real --seeds 4`): 4218 runs clean. Cross-check (dev venv:
  numpy-stl 4.1.4, trimesh 5.2.2, plyfile 1.1.5, pycollada 0.9.3; Blender's io_scene_fbx parse_fbx.py fetched to
  /workspace/a2t-3d-real/ref, not vendored, GPL) on the assimp test corpus (github.com/assimp/assimp test/models, kept
  in /workspace/a2t-3d-real, not in the repo) + trimesh-generated closed meshes: binary FBX 13/13 node trees identical
  to Blender's parser (every name, type code, value; 1 more file is a damaged copy with NULs turned into spaces —
  Blender rejects it, a2t reports errors), STL 10/10 (triangles, every vertex + normal, bounds, area, closed vs
  trimesh watertight, unique vertices, volume on the 2 closed meshes), PLY 9/9 readable by plyfile (every value;
  3 files plyfile cannot read: header line without "comment", CRLF binary header, malformed issue623), COLLADA 23/23
  (geometries, primitive counts/sizes, positions, materials, effects, cameras/lights by id, scene nodes; 2 decimal-comma
  files pycollada drops entirely). ASCII FBX (8 real files) and 3DS (11 real files) convert without errors but have
  no independent reference. Bugs found by the real files and fixed before commit: 'c' arrays, C='T', decimal commas,
  int-typed PLY properties holding floats, duplicate light ids (cross-check compares distinct ids).

- Encrypted OOXML + PDF passwords (2026-11-26 09:35 MSK; commits 914cf5d, 288fc76): new `src/a2t/aes.py` (FIPS-197 AES-128/192/256,
  table-driven, ECB/CBC encrypt+decrypt, ~1 MB/s pure Python; the optional `cryptography` package is used when importable,
  `A2T_PURE_AES=1` forces pure Python; FIPS-197 + SP 800-38A vectors, both backends equal). `msocrypt.py`: ECMA-376
  Standard encryption (EncryptionInfo 2|3|4.2, AES-128/192/256-ECB, SHA-1 x 50 000 + CryptDeriveKey, verifier) and Agile
  (4.4 XML: keyData / dataIntegrity / password keyEncryptor, any of SHA-1/256/384/512/MD5, spinCount (capped at the spec
  max 10 000 000), keys truncated/0x36-padded, 4096-byte segments with per-segment IVs, HMAC data-integrity verified ->
  `data_integrity` ok/mismatch/absent). New converter `ooxml-encrypted` (`formats/office_crypto.py`, sniff on the
  EncryptionInfo + EncryptedPackage directory entries; CFB / .doc/.xls/.ppt converters hand over too, incl. Word-2007
  files with a stub WordDocument stream): decrypted ZIP -> the normal Office converter, report gets `encryption`
  {method, key bits, hash, spin count, salts, CSP, status, password label} + `container` (every non-package stream raw,
  DataSpaces text, EncryptionInfo XML), summary `decrypted`, an "Encryption" Markdown section. Locked files:
  format `ooxml-encrypted`, status "password required (supply with --password)", every stream incl. the encrypted
  package raw. Passwords: `--password` / web UI + "VelvetSweatshop" and "". PDF (`pdf.py` Crypt): tries "" + supplied
  passwords as user AND owner password (R2-R4: owner -> RC4-unwrapped user password), R5 (SHA-256) and R6 (ISO 32000-2
  algorithm 2.B) AES-256 with UE/OE file keys + Perms check (`perms_valid`), `opened_with` (empty user / user / owner
  password); fixed unsigned /P (pypdf writes 4294967292 -> key derivation crashed); PDF AES now on a2t.aes (fast path);
  locked PDFs no longer show still-encrypted Info strings as summary title/author/producer.
  Tests: tests/test_ooxml_crypto.py (40: AES vectors, 15 round trips docx/xlsx/pptx x Standard-128/256 + Agile
  SHA-512/SHA-1/SHA-256-192 equal to the plain documents, password required, defaults, HMAC tamper, routing (any name,
  stub WordDocument), malformed/unsupported info, mutation fuzz, spinCount cap, msoffcrypto-tool-encrypted fixtures
  (tests/samples/office_encrypted, password "Пароль-1"), CLI + web, 8 real Apache POI encrypted files), test_pdf.py +6
  (5 pypdf-encrypted fixtures in tests/samples/pdf_encrypted: AES-256 R6 user/empty, R5, AES-128, RC4-128 — user and
  owner passwords give the plain text). tools/encrypt_ooxml.py (Standard/Agile encryptor; output verified by
  msoffcrypto-tool), tools/gen_pdf_encrypted_samples.py (pypdf, installed in /workspace/a2t-devvenv). Real POI files
  (local corpus /workspace/a2t-realcorpus/office-encrypted): protect.xlsx + protected_agile.docx (VelvetSweatshop),
  protected_passtika, protected_sha512, 60320-protected, extenxls_pwd123 (truncated package stream; msoffcrypto fails,
  we decode 53 cells), bug53475 pass (AES-256 key from a 20-byte SHA-1 hash, 0x36 padding; msoffcrypto fails) +
  solrcell (stub WordDocument) — all 8 decrypt.

- Encrypted legacy Office decryption (2026-11-26 09:50 MSK; commit 5a831e4): new stdlib `src/a2t/msocrypt.py`
  ([MS-OFFCRYPTO] RC4 binary 1.1 — MD5 key derivation + verifier/MD5 hash; RC4 CryptoAPI 2|3|4.2 — EncryptionHeader/
  Verifier, SHA-1 keys, 40-bit keys zero-padded; XOR obfuscation method 1 — key/verifier/16-byte array; pure-Python
  RC4 ~7 MB/s). `.xls`: FILEPASS parsed, record data decrypted by stream position (1024-byte re-keying), BOF/FILEPASS/
  INTERFACEHDR/USREXCL/FILELOCK/RRD* and BOUNDSHEET lbPlyPos left plain; BIFF5 XOR too. `.doc`: EncryptionHeader at the
  start of the table stream (lKey), WordDocument after the 68-byte FibBase + table + Data streams decrypted (512-byte
  blocks), FIB re-read. `.ppt`: CryptSession10Container (UserEditAtom encryptSessionPersistIdRef / CurrentUser token
  0xF3D1C4DF), each persist object decrypted with its persist id, Pictures stream BLIP fields per POI's segment
  layout. Passwords: `--password` (repeatable) / web UI password field (X-A2T-Password header) + defaults
  "VelvetSweatshop", "", "/01Hannes Ruescher/01"; the password itself is never written to output (only "(supplied)"/
  default name). Locked files: `encryption.status = "password required"`, globals parsing stops at FILEPASS (no
  junk SST/BOUNDSHEET warnings), raw streams kept. Model gets `encryption` {method, key_bits, salt, CSP, status};
  summary `decrypted`. tools/encrypt_legacy_office.py (encrypts the synthetic samples: xls rc4/cryptoapi/cryptoapi40/
  xor, doc rc4/cryptoapi/cryptoapi40, ppt cryptoapi/cryptoapi40); `synthetic_doc(table_prefix)` leaves room for the
  header. tests/test_legacy_crypto.py (29): round trips equal the plain samples (offsets aside), wrong passwords,
  defaults, CLI, web header, mutation fuzz, and 11 real Apache POI encrypted files (password.xls, xor-encryption-abc,
  35897-type4 CryptoAPI, 50833 VelvetSweatshop, 60284 BIFF5 XOR VelvetSweatshop, password_tika_binaryrc4.doc,
  password_password_cryptoapi.doc, 4 encrypted .ppt incl. 7 PNG/JPEG pictures) — all decrypt to the expected text.
- Legacy binary Office .doc/.xls/.ppt (2026-11-26 08:54 MSK; commit 77c28be): `src/a2t/formats/legacy_common.py` (stream
  bookkeeping — every stream kept raw, undecoded ones in unparsed; Summary/DocumentSummary property sets; OfficeArt
  BLIP extraction; embedded storages: ObjectPool/MBD*/ExOleObjStg → doc/xls/ppt sub-converters or Ole10Native/
  Package children), `legacy_doc.py` (FIB 97+ and Word 6/95, CLX piece table ANSI+Unicode, PAPX/CHPX FKPs + sprms,
  STSH styles + toggle semantics, headings, LVL-based list labels, tables incl. nested, footnotes/endnotes/comments,
  headers/footers, text boxes, fields/HYPERLINK, bookmarks, fonts, pictures from Data stream + Dgg/BSE),
  `legacy_xls.py` (BIFF8 globals, SST across CONTINUE, XF/FORMAT dates, sheet states, cells incl. RK/MULRK/BOOLERR/
  FORMULA cached values, RPN decompiler with shared/array/table formulas, 3-D/external refs (books by file name,
  DDE), names, merged cells, notes, hyperlinks, hidden rows/cols, FILEPASS reported; BIFF5 cells), `legacy_ppt.py`
  (record tree, CurrentUser→UserEditAtom chain→persist directory with newest-edit-wins + scan fallbacks, slides in
  SlideListWithText order with shape/outline texts, titles, placeholders, notes, hidden slides, masters, headers/
  footers, hyperlinks, WordArt text, OLE storages + Pictures as children, PP97_DUALSTORAGE, PowerPoint 95 via
  Text_Content). CFB view now hands doc/xls/ppt over when the directory lies past the 64 KB sniff window; damaged
  CFB headers degrade to generic. Samples tests/samples/legacy_office (synthetic .doc/.ppt built with cfbwrite,
  xlwt workbook, LibreOffice conversions) + tools/gen_legacy_office_samples.py; tools/crosscheck_legacy_office.py;
  tests/test_legacy_office.py (22) + fuzz group legacy_office + stream-level fuzz (19.6k extra scratch mutations on
  samples + 60 real files: 0 problems).
- Documents & mail (2026-11-26 07:52 MSK; commits 1838db3 mail+html, 6b0aca9 epub, 70e05ce rtf, f84a138 msg):
  `src/a2t/htmlmd.py` event-based HTML→Markdown (headings, nested lists, tables, links/images, pre/code, dl,
  blockquote; title/lang/base/meta/scripts/styles/forms/iframes/comments inventories; charset sniffing BOM/meta/
  XML decl; safe on deeply nested/broken markup). `formats/htmldoc.py` (html/htm/xhtml; data: URIs → children,
  exact source kept). `formats/mail.py`: RFC 5322 headers (folding, RFC 2047 words incl. broken/mixed charsets,
  RFC 2231 params, addresses, dates), MIME tree with per-part coverage (QP/base64/uuencode/8bit, format=flowed,
  multipart nesting, message/rfc822 nested messages, preamble/epilogue), body pick plain→html, attachments and
  inline parts as children, MHT (multipart/related → page + resources), mbox/mboxrd (`>From` unescaping, index past
  5000 messages), Apple .emlx (byte count + plist trailer child); Outlook .msg/.oft on the own CFB reader:
  property streams (32/24/8 headers), fixed/variable/multi-valued props, string8 codepages, named properties
  (`__nameid_version1.0` → `PS_PUBLIC_STRINGS:Keywords` = categories), recipients, attachments by value / embedded
  message (recursive, depth cap 8) / OLE storage (Ole10Native package unwrapped), transport headers, PR_BODY/PR_HTML/
  PR_RTF_COMPRESSED (MS-OXRTFCP LZFu + MELA, CRC checked) with HTML-in-RTF de-encapsulation; undecoded streams kept
  raw; `cfb` hands MAPI roots to `msg`, non-message `.msg` falls back to the CFB view. `formats/rtf.py`: tokenizer
  with \uc skipping, per-font charset codepages (incl. DBCS), destinations (info, fonts, colors, stylesheet,
  header/footer, footnotes, fields/hyperlinks, pictures → children, \object/\objdata OLE1 + Package unwrap),
  paragraphs/headings via styles/outline levels, lists, tables, bold/italic/underline/strike/sub/sup, \fromhtml1
  de-encapsulation, group depth cap 4000. `formats/epub.py` (wins over zip, also when named .zip): OCF container,
  OPF metadata + EPUB3 refines, manifest, spine with fallbacks + linear flags, guide, nav toc/landmarks/page-list,
  NCX navMap/pageList, chapters via htmlmd in spine order, IDPF + Adobe font de-obfuscation, every other part as a
  child, ZIP view fallback when there is no OPF. Samples + generators: tools/gen_{mail,html,epub,rtf,msg}_samples.py
  → tests/samples/{mail,html,epub,rtf,msg}; tools/cfbwrite.py (minimal CFB v3 writer). Cross-checks (0 mismatches):
  tools/crosscheck_mail.py (stdlib `email`, samples + 300 generated), crosscheck_epub.py (EbookLib + html2text),
  crosscheck_rtf.py (striprtf, oletools rtfobj, RTFDE; + 200 generated), crosscheck_msg.py (extract_msg +
  compressed_rtf; LZFu both directions). Fuzz group `mail_docs` in tests/test_fuzz_robustness.py; extra runs
  0 escaped/internal/hang/render (mail 2934, epub/html 1494, rtf 1107, msg 2187 + 6000 targeted).
  Tests: test_mail.py, test_html.py, test_epub.py, test_rtf.py, test_msg.py.

- zstd (2026-11-26 07:10 MSK): `src/a2t/zstd.py` stdlib-only RFC 8878 decoder — frames (single-segment/windowed,
  FCS checked), raw/RLE/compressed blocks, raw/RLE/Huffman literals (1 + 4 streams, treeless repeat, FSE-compressed
  weights), sequences with predefined/RLE/FSE/repeat table modes, repeat offsets, skippable frames, seekable-format
  seek table (Blender writes 0x184D2A5E), XXH64 content checksum, output budget (`ZstdBudgetError.partial`),
  dictionaries rejected. Windowed bit reads (no big-int shifts): ~7 MB/s on mixed data, ~15 MB/s on real .blend.
  Validated byte-exact vs zstandard 0.25 (dev venv only) on 370 synthetic cases (levels -5..19) + 22 real Blender 5.x
  files; fuzzed (1500 mutations + truncations: only ZstdError). `budget.decompress_zstd`; wired into blend.py, ZIP
  method 93, CompressedConverter (.zst/.zstd/.tzst, tar inside). Real corpus: 40 glTF-Blender-IO test scenes
  (Apache-2.0; 2.78/2.79 uncompressed, 4.3 uncompressed, 22× 5.1/5.2 zstd) → 0 warnings / 0 errors. Blender 4.4+
  layered actions: slots (identifier/ID type/handle), layers/strips, channelbags → F-Curves per slot; fix: legacy
  `curves` only holds the first slot (CameraAction 2 vs 4). Tests: tests/test_zstd.py (+tools/gen_zstd_samples.py,
  tests/samples/zstd), 2 real .blend samples in tests/samples/real.

- Core: Report/Blob/Coverage model (lossless: unexplained bytes kept with offsets), registry with content
  sniffing + extension hint + generic fallback (converter exceptions fall back to generic and are recorded),
  Markdown renderer (summary → converter sections → full detail), CLI (convert/formats/sniff, dirs, --bundle).
- Readers: own OLE2/CFB reader (`a2t/cfb.py`, byte-identical to olefile on all corpus files, property sets),
  own tolerant ZIP reader (`a2t/zipread.py`, handles Flash's wrong EOCD size, zip64, data descriptors,
  local-header recovery, CRC check), ASCII image preview (`a2t/imaging.py`).
- Robustness (2026-11-26 03:05 MSK): `tools/fuzz_samples.py` mutates every sample (truncation at 9 points, bit flips, zeroed ranges,
  inflated length fields 0xFFFFFFFF/0x7FFFFFFF/0x10000/...; deterministic per seed; `--seeds N --ext .x --dir D --every K -v --json`)
  and runs registry + Markdown + JSON render under a 10 s alarm; classes: escaped / internal (converter raised, generic fallback)
  / hang / render. Fast deterministic subset = `tests/test_fuzz_robustness.py` (~17 s, all sample groups). Counts (4 seeds, 15198
  mutated files): before 0 escaped / **1292 internal** / **1 hang** / 4 render; after **0/0/0/0** (28k runs at 8 seeds: 0;
  24 seeds on q0s/q1s/q0v/qvs/mid/rmi/flp/fla: 0 for the required formats; 51 real binary FLAs from /workspace/fla-corpus x2 seeds: 0).
  Damaged input now keeps the partial result + `rep.errors` entry (`{converter, error[, offset]}`) + raw remainder as `unparsed`.
- Structure-aware fuzzing (2026-11-26 04:36 MSK, TODO #8): `tools/structfuzz.py` mutators for q0v/qvs, q0s/q1s, FLP, MIDI/RMI,
  FLA (CFB + XFL zip) keep framing valid (lengths, CRCs, re-deflated bodies, re-zipped XFL) and inject hostile values
  (counts, varints, offsets, dimensions, event/track floods, XML num/dup/deep/trunc/attr-flood/entity). Run via
  `tools/fuzz_samples.py --structured [--mem-mb 3072]` (RLIMIT_AS so runaway allocations become MemoryError). Bugs fixed:
  XFL DOMDocument with 100k duplicated `<Include href>` re-parsed the same LIBRARY symbol per include (>10 GB RAM, hang) ->
  distinct hrefs parsed once, duplicates kept as `{include, duplicate_of}`, `fla.MAX_XFL_SYMBOLS`=20000 cap with budget note
  (0.9 s / 158 MB now); non-numeric/NaN/inf frame/matrix attributes (`xfl_model.num`); XFL element nesting > 128 kept as
  `raw_xml` (iterative serialiser) with budget note; short SMPTE-offset meta crashed MIDI describe; PNG/GIF skipped pixel
  previews now carry budget notes. Regression tests in `tests/test_hostile.py` (73). Fuzz runs after the fix: 2852 structured
  runs on tests/samples (2 seeds) + 282 on /workspace/fla-corpus (every 15th, 1 seed): 0 escaped/internal/hang/render.
- Cross-checks (2026-11-26 03:05 MSK): `tools/crosscheck_midi.py` vs mido (every event type/field/delta/tick/seconds, lengths, note counts;
  samples + `--generate N` random mido-written SMFs: 237k events, 0 mismatches) and `tools/crosscheck_flp.py` + `tools/pyflp_dump.py`
  vs PyFLP (PyFLP needs Python <= 3.11: runs in /workspace/venv310 or $PYFLP_PYTHON; 81 files, 8151 events byte-identical, 2 files with models).
  Tests: `tests/test_crosscheck_tools.py`.
- AVM2 pseudocode (2026-11-26 04:49 MSK): `src/a2t/formats/swf_avm2_decompile.py` decompiles every DoABC method body like the AVM1 pass — symbolic stack, locals/params named (param names, `debug` register names, activation slot names), multinames resolved (runtime-name `obj[x]`), get/set/init/delete/call/construct property, super, slots, literals, new object/array/function/class, if/else, `&&`/`||`/`?:`, while (jump-to-condition shape), do-while, break/continue, try/catch from exception records (catch scope bookkeeping hidden); anything else is `/* unhandled: ... */` / `goto Lnnn`. JSON: `abc[].methods[].pseudocode` + `unhandled` next to `code` (raw listing kept), `abc[].decompile` = {bodies, complete}; Markdown: `### Methods (pseudocode)` per DoABC section, disassembly after. swf-corpus (213 DoABC blocks): **3537 / 3558 method bodies fully decompiled (99.4%)**, 21 partial; end-to-end conversion of all avm2/from_* movies: 0 crashes, 2.8 s. tests/test_swf_avm2_decompile.py (3 tests: synthetic if/else/while/try/&&/lookupswitch + 2 real Ruffle movies added to tests/samples/swf).
- AVM2 pseudocode follow-ups (2026-11-26 05:02 MSK): all 22 corpus `lookupswitch` sites turned out to be ASC **try/finally return-address dispatch** (catch(*) rethrow handler + `lookupswitch default->next; case 0->rethrow`), not source `switch` statements — they are now rebuilt as `try {} catch (e) {} finally {}` (nested try/catch flattened into the finally). `while (hasnext2(o, i)) { x = nextname/nextvalue(o, i); }` -> `for (x in obj)` / `for each (x in obj)` (index/object set-up lines dropped; 4 + 19 corpus loops). `else { if }` chains fold to `else if` (195 corpus sites; also in the AVM1 pass: 31 sites in top-level DoAction/DoInitAction). Values carry operator precedence, so only needed parentheses are printed (`a + b + c`, `(n + 1) * n`, `n - (n - 1)`, `o[k]` unwrapped). swf-corpus: **3549 / 3558 bodies complete (was 3537)**. tools/avm2_coverage.py reports AVM2 bodies/complete, unhandled reasons and construct counts (+ AVM1 top-level DoAction/DoInitAction: 664 scripts, 653 complete, unchanged). Tests: 4 AVM2 (for each/for in, else-if, precedence, try/finally) + 1 AVM1 else-if.
- PSD/PSB (2026-11-26 05:21 MSK, format breadth): `--list-formats` had no Photoshop converter (PSD fell to generic: strings + hex). Chosen over PDF/fonts/3D/.blend/7z as the most valuable missing family for the user's animation/game-art workflow (layered sprite/background/storyboard art next to FLA/SWF). `src/a2t/formats/psd.py` (stdlib only): header (PSD v1 / PSB v2), colour mode data (indexed palette), every image resource (1005 resolution, 1006/1045 alpha names, 1032 grid+guides, 1057 version info/writer, 1058/1059 Exif via `parse_tiff_ifds`, 1060 XMP, 1039 ICC header+description, 1033/1036 JPEG thumbnail -> child report, 1024/1026/1069/1072 ids, 1064 aspect, 4000 `mani/IRFR/AnDs` animation (timeline) descriptor, 1065/1075/1082/7000.. descriptors; unknown ids raw), Photoshop **action descriptor parser** (Objc/GlbO/VlLs/doub/UntF/UnFl/TEXT/enum/long/comp/bool/type/alis/tdta/obj  references; depth/count capped), layer records (bounds, blend mode name, opacity, clipping, visibility/protect flags, mask data, blending ranges, Pascal + `luni` Unicode names), tagged blocks (`lsct/lsdk` groups -> nested tree with group paths, `lyid`, `lclr`, `lspf`, `iOpa`, `TySh` text layers -> text + EngineData strings, `lfx2/lmfx` effects, `SoLd/SoLE` smart objects, `lnk2/lnkD/lnk3/lnkE` embedded linked files -> child reports, `shmd` metadata (timeline), `vmsk/vsms` vector mask paths, fill/adjustment descriptors, `Lr16/Lr32/Layr` 16/32-bit layer info), every channel's data (raw / PackBits RLE / zip / zip+prediction incl. 16- and 32-bit predictor) decoded -> per-layer RGBA (RGB/gray/indexed/CMYK/bitmap/16/32-bit) stats + ASCII preview (first 64 layers), global layer mask, merged composite image + preview. Raw kept: every channel's compressed bytes, undecoded resources/tagged blocks, TySh/SoLd/lnk blocks also raw, coverage gaps -> `unparsed`. Budgets: 20000 layers, 20000 resources, 50000 tagged blocks, descriptor depth 32 / 100k items, MAX_DECODE_PIXELS; damaged zip -> partial streaming inflate + `problem`. Markdown: layer tree table top-to-bottom (kind pixel/text/group/smart object/adjustment, visible, blend, opacity, bounds, text, effects), image resources table, text layers, layer previews, merged preview. `tools/gen_psd_samples.py` -> tests/samples/psd/ (layered.psd RGB 64x48 with group + RLE layer + hidden multiply zip+prediction layer + text layer with drop shadow + raw background + JPEG thumbnail + guides/XMP/version; indexed.psd; gray16.psb). Cross-check vs Pillow's PsdImagePlugin: layer names, bboxes, per-channel data offsets and composite pixels identical. Fuzz: `fuzz_samples.py --ext .psd --seeds 32` 786 runs + .psb 8 seeds 105 runs: 0 escaped/internal/hang/render (first run found 49 internal: damaged zip raised zlib.error, <26-byte header; fixed). tests/test_psd.py (4) + `psd` group in tests/test_fuzz_robustness.py.

- PDF (2026-11-26 05:38 MSK, format breadth; runner-up of the PSD session): PDF used to fall to generic (strings + hex). `src/a2t/formats/pdf.py` (stdlib only): header/version (+ garbage before header, %%EOF markers, catalog /Version), own lexer/object parser, classic xref tables and xref streams (W/Index, PNG predictors), object streams, `/Prev` + `/XRefStm` chains = incremental updates (count + **superseded objects of older revisions** parsed and kept), broken xref -> object scan + trailer/Catalog recovery, wrong /Length -> `endstream` search (warned); trailer, /Info (PDFDoc/UTF-16/UTF-8 text strings), XMP (dc/xmp/pdf/pdfaid fields + full XML); encryption detected and reported (filter, V/R, key length, P, crypt filters) and the **empty-user-password case decrypted** for RC4 40-128 bit (R2/R3/R4) and AESV2 (pure-Python AES-128/256 CBC decrypt, verified against `cryptography`); R5/R6 (AES-256) reported only. Page tree with inherited MediaBox/CropBox/Rotate/Resources, cycle guard, size in pt/mm + paper name. Text: content-stream interpreter (q/Q/cm, BT/ET, Tf/Tc/Tw/Tz/TL/Ts/Td/TD/Tm/T*, Tj/TJ/'/\", Form XObjects recursively, inline images BI/ID/EI skipped and listed), simple fonts with Standard/WinAnsi/MacRoman/PDFDoc + /Differences (glyph-name -> Unicode incl. uniXXXX/uXXXX/accented names), ToUnicode CMaps (codespace, bfchar, bfrange incl. array form), Type0/CID fonts (Identity-H/V, /W + /DW widths), Type3 FontMatrix; glyph positions through the text rendering matrix -> **reading order** (lines top-to-bottom, left-to-right in the dominant text direction, kerning gaps -> spaces). Outlines (nested, GoTo/URI/named dests -> page numbers), annotations (Link URI/GoTo/Named/JavaScript, Text, Widget, FileAttachment), AcroForm fields (full dotted names via Kids, type, value, flags, tooltip, options, XFA flag), embedded files (EmbeddedFiles name tree + FileAttachment annots) -> **child reports**, image XObjects (dims, bpc, colour space, filters, offsets, pages, masks) with **DCTDecode streams passed to the JPEG converter as children**, fonts list (base font, subtype, encoding, ToUnicode, embedded program type). Filters: Flate (+ raw deflate fallback + partial recovery), LZW (EarlyChange), ASCIIHex, ASCII85, RunLength, PNG/TIFF predictors; every stream not decoded+interpreted (font programs, unsupported filters, encrypted without key, images) kept **raw with offset** in `objects`; bytes outside objects/xref/trailer -> `unparsed`. Budgets: 2M objects, 1000 xref sections, 100k pages, depth 64, 5M content operators, 20M text chars, LZW 128 MiB, inflate via budget.inflate. Markdown: summary, encryption, Info/XMP, outline tree, per-page text blocks + annotations, form fields, fonts, images, embedded files. `tools/gen_pdf_samples.py` -> tests/samples/pdf/ (basic.pdf, modern.pdf with xref stream + object stream + Type0/ToUnicode + A85/Flate/LZW/RunLength/AHx + incremental update, rc4.pdf, aes.pdf, broken.pdf). `tools/crosscheck_pdf.py`: per-page text vs poppler `pdftotext` 25.03 -> all 5 samples identical (one page differs only in word spacing inside a word: poppler uses built-in Helvetica metrics, we fall back to 500/1000 widths). Fuzz: `fuzz_samples.py --ext .pdf --seeds 40` 2445 runs, 0 escaped/internal/hang/render. tests/test_pdf.py (11) + `pdf` group in tests/test_fuzz_robustness.py.
- Office documents (2026-11-26 05:55 MSK, format breadth): DOCX/XLSX/PPTX/ODT/ODS/ODP used to open only as ZIP archives with XML children. New `src/a2t/formats/office.py` (stdlib only, registered before the ZIP converter; sniffs `[Content_Types].xml` + word/xl/ppt parts or the ODF `mimetype`, extension hint; a zip with an Office extension but no main part falls back to the ZIP view with a warning). Shared package layer: tolerant zipread, relationships (`_rels/*.rels`, relative/absolute/external targets), core/app/custom properties, chart summaries (type, title, series name/cat/val refs + caches). **DOCX**: styles (name, basedOn chain, outline level, style-level numbering) -> heading levels (Title/heading N/outlineLvl), numbering.xml -> list level + bullet/ordered, paragraphs/runs (bold/italic/underline/strike/caps/super/subscript, char styles, tabs/breaks/symbols/no-break hyphen), hyperlinks (rel or anchor), content controls (block + inline sdt), tables (gridSpan, vMerge, header rows, nested), headers/footers (headers first), footnotes/endnotes (separators skipped), comments (author/initials/date + anchor paragraph), tracked changes ins/del/moveTo/moveFrom with author/date, images (drawing/VML blips -> media target, docPr name/descr, extent) and charts, page size. Markdown reads like the document: `#` headings, nested `-`/`1.` lists, **bold**/*italic*/<u>/~~/sub/sup, links, CriticMarkup `{++ins++}` `{--del--}`, `[^fnN]` notes + comment footnotes, pipe tables, `![descr](media)` images, header/footer quote lines. **XLSX**: workbook sheets (hidden/veryHidden state, chartsheets), shared strings (rich runs joined, phonetic rPh skipped), styles cellXfs -> numFmt (built-in table + custom), number-format kinds general/number/percent/date/time/datetime/text with rendering (thousands separators, decimals, exponent, `[h]` elapsed time, 1900 leap-bug + 1904 systems), cell types s/inlineStr/str/b/e/d/n, formulas incl. **shared formulas translated to the dependent cell** (relative refs shifted) + array/dataTable ranges, cached values kept, hidden rows/cols, merged cells, hyperlinks, legacy + threaded comments, drawing -> chart links, sheet protection flag, defined names (scope, hidden), calcPr. Markdown: one table per sheet with row numbers/column letters, formulas as `=...` next to cached values, budget 500 rows x 40 cols per sheet (note says the JSON has every cell). **PPTX**: slides in `sldIdLst` order (not file order), hidden flag, layout + master names, shapes (text frames with levels/bullets/bold/italic/link rIds, placeholders type/idx, groups, tables with spans/merges, pictures, video/audio media, charts, connectors, other graphicFrames, AlternateContent), title from title/ctrTitle placeholder, speaker notes (body placeholder), slide comments, hyperlinks. **ODF**: meta.xml, text (h/p/lists with numbered-vs-bullet from list styles/nested levels/tables/sections/spans/links/`text:s` spaces/tabs/breaks, notes, annotations, tracked-changes regions, frames with images/text boxes), spreadsheets (repeat-aware rows/cols capped at 10k so LibreOffice's 1M blank-row tails don't explode, value types float/percentage/currency/date/time/boolean/string, formulas with `of:=` stripped + raw kept, spans, `table:display` hidden, named ranges/expressions), presentations (pages, title/outline frames, images, tables, layout/master names, notes frames only). Lossless: every part is listed; semantically decoded parts keep their decompressed bytes as a raw blob (role recorded), all other parts (media, embeddings, unknown XML/binaries) become child reports exactly as the ZIP converter makes them. XML safety: DOCTYPE/ENTITY declarations stripped before parsing (entity bombs/XXE), damaged parts keep the partial tree up to the error (recorded). Budgets: 64 MiB per parsed XML part, 200k paragraphs, 1M cells, 10k slides, 4 MiB markdown, depth 64 (all with budget notes). `tools/gen_office_samples.py` -> tests/samples/office/ (sample.docx/.xlsx/.pptx/.odt/.ods/.odp, hand-written XML covering all of the above). `tools/crosscheck_office.py` (test-time only, run with /workspace/a2t-devvenv/bin/python): python-docx paragraphs, openpyxl cached values (data_only), python-pptx titles, optional `--soffice` text export. Results: python-docx/openpyxl/python-pptx-made lib.docx/.xlsx/.pptx all match (6/6 cells, 4/4 paragraphs, titles); our sample.pptx titles match python-pptx; sample.docx matches except python-docx dropping w:ins text (expected); openpyxl cannot read our sample.xlsx (no content-type overrides; our reader does) ; LibreOffice-converted lib.odt/.ods/.odp read correctly by hand inspection; soffice txt export timed out on the box (90 s), so the --soffice check is opt-in. Fuzz: `fuzz_samples.py --ext .docx,.xlsx,.pptx,.odt,.ods,.odp --seeds 15` 1134 runs, 0 escaped/internal/hang/render (found + fixed before commit: Element truthiness in `a or b` picking the wrong ODF body, KeyError on ODF without a body). tests/test_office.py (9) + `office` group in tests/test_fuzz_robustness.py.
- 3D scenes + fonts (2026-11-26 06:10 MSK, format breadth, stdlib only): new `src/a2t/formats/model3d.py` — **glTF 2.0** (.gltf JSON / .glb / .vrm): GLB header + chunks (unknown chunks + trailing bytes raw), buffers from BIN chunk or data: URIs (external URIs listed, not resolved), scenes -> node hierarchy (cycle/bad-index safe, depth-limited) with TRS/matrix transforms and mesh/camera/skin/light refs, nodes outside any scene, meshes/primitives (mode, attribute accessors/types/counts, indices, triangles drawn, bounds from accessor min/max or computed from float data within 2M vertices, morph targets + targetNames), materials (PBR factors, textures + texCoord, emissive, alpha, doubleSided, extension values), textures/samplers (GL enums named), images from data URI or bufferView converted as children, skins (joints + names, inverse bind matrices), animations (channels -> node name/path, samplers interpolation/keyframes/time range, times + actual output values with a 20k-scalar/2k-keys-per-sampler budget and budget note), cameras, KHR_lights_punctual, extensionsUsed/Required, extras; markdown: scene tree, mesh/material/animation tables. **OBJ**: v/vt/vn/vp counts, faces by shape, lines/points, objects/groups/usemtl/smoothing split into group records, mtllib, bounds, negative + out-of-range refs, vertex colours, malformed/unknown statements; **MTL**: materials with Ka/Kd/Ks/Ns/d/illum/PBR keys and maps with options. New `src/a2t/formats/fonts.py` — **TTF/OTF/TTC/WOFF/WOFF2**: table directory with checksum verification, head/hhea/maxp (glyph count)/name (all records, UTF-16/MacRoman)/OS/2 (weight, vendor, embedding fsType, ranges, metrics)/post (italic angle, v2 glyph names)/cmap (formats 0/4/6/12/13 -> code points, ranges, Unicode-block summary, sample)/kern format 0 pairs (named via post/cmap) + GPOS presence/fvar axes; TTC per-font; WOFF tables inflated under the budget + metadata XML + private data; WOFF2 header + table directory decoded, Brotli stream kept raw with a warning (brotli not importable on the box; decoded via the same path if it is, glyf/loca transforms not reversed). `tools/gen_3d_font_samples.py` -> tests/samples/model3d (scene.gltf, scene.glb, cube.obj, cube.mtl) + tests/samples/fonts (tiny.ttf, tiny.woff, tiny.woff2 stub). Real file check: DejaVuSans.ttf (6253 glyphs, 5918 code points, 2727 kern pairs, GPOS). Fuzz: `fuzz_samples.py --ext .gltf,.glb,.obj,.mtl,.ttf,.woff,.woff2 --seeds 15` 1323 runs, 0 escaped/internal/hang/render; `model3d_fonts` group in tests/test_fuzz_robustness.py. tests/test_model3d_fonts.py (9). Housekeeping: `tools/crosscheck_office.py` now runs soffice via `run_soffice()` — coreutils `timeout -k 5 $A2T_SOFFICE_TIMEOUT` (default 60 s) in its own session, then always kills the process group, any soffice.bin still on the profile, and the stale profile `.lock` (a stray soffice.bin from the 05:51 run sat at 100% CPU; killed). Test covers a forking child that outlives its parent.
- Aseprite + Blender (2026-11-26 06:27 MSK, format breadth, stdlib only): new `src/a2t/formats/aseprite.py` — header (size check, colour depth, flags, transparent index, pixel ratio, grid), frames + durations, layers as a tree (child levels -> parent/path, effective visibility, blend mode, opacity, tilemap layers + tileset index, UUIDs, reference/background flags), cels (position, opacity, z-index, raw / linked / zlib image / zlib tilemap with tile ids + flip masks; budgeted inflate; RGBA/grayscale/indexed -> colour stats + ASCII preview for up to 12 cels / 4 Mpx), cel extra, tags (range, loop direction, repeat), palette 0x2019 (names) + old 0x0004/0x0011, user data attached to the preceding layer/cel/slice/tileset/each tag (properties maps kept raw), slices (9-patch centre, pivot), tilesets (internal pixels previewed / external link), colour profile (sRGB / ICC blob), external files, frame-1 flattened preview (normal alpha-over only); unknown chunks raw. New `src/a2t/formats/blend.py` — header (pointer size, endianness, version; classic 12-byte header and the Blender 5.x `BLENDER17-01v0500` header with 32-byte BHeads), BHead list (code/len/old ptr/SDNA index/nr), DNA1 decoded (names/types/TLEN/structs with computed field offsets, incl. function pointers + multi-dim arrays), then SDNA-driven: datablocks by 2-char ID code with names, GLOB (current scene, build hash), objects (type, data, parent, loc/rot/scale (`size`|`scale`), rotation mode, material slots, modifiers walked via ListBase incl. `XxxModifierData{ModifierData modifier}`), meshes (totvert/totedge/totpoly/totloop or *_num names), materials, scenes (sfra/efra/cfra, fps = frs_sec/frs_sec_base, resolution + %, engine, camera, world), cameras, lights, actions (F-Curves: RNA path, array index, keyframe count, first 64 key [frame,value]), images (filepath, packedfile + packedfiles list -> packed bytes converted as children), collections/node trees/worlds/textures/brushes; every block payload kept raw (64 MiB budget, then full-file blob). gzip `.blend` inflated via budget; zstd tried via `compression.zstd` (3.14) / `zstandard` / `zstd` binary — none on the box (Python 3.13, no binary), so zstd files are reported + kept raw. **Blender is not installed: samples come from `tools/gen_art_samples.py`, a synthetic generator writing a minimal valid SDNA file (23 Blender structs with makesdna field names, 64-bit LE, 32-bit BE, 5.x large BHead, gzip) — real .blend files (2.7x/2.8x/3.x/4.x/5.x, zstd) still need a cross-check.** tests/test_aseprite_blend.py (11), fuzz group `art` (8 seeds) + an extended 40-seed pass: 2934 mutations, 0 crashes/hangs.
## Per-format status

| format | status | verified by |
|---|---|---|
| TIFF / BigTIFF / DNG (.tif/.tiff/.dng/.btf + TIFF-based raws by extension) | new 2026-11-28 19:35 MSK (src/a2t/formats/tiff.py): all IFDs + SubIFDs + Exif/GPS/Interop, named typed tags; 1/2/4/8/16/32-bit int + 32/64-bit float gray, RGB(A), palette, CMYK strips/tiles, chunky or planar (none/LZW/Deflate/PackBits/zstd/JPEG, predictors 2 + 3; CCITT RLE / G3 / G4 bilevel) → full-precision samples, 8-bit PNG children (2026-11-28 23:56 MSK) | 12 Pillow/libtiff samples + 2 hand-built tiled samples, pixels identical to Pillow (tiles verified 2026-11-28); 8 tifffile samples (tiff_deep) + 1398 random tifffile layouts identical to tifffile |
| 7-Zip (.7z, .7z.001 + volumes, carved) | new 2026-11-28 17:25 MSK (src/a2t/formats/sevenzip.py): full header (plain / packed / 7zAES), coder graphs, LZMA / LZMA2 / BCJ family / Delta / ARM64 / BCJ2 / Deflate / Deflate64 (since 18:02 MSK) / BZip2 / zstd / Brotli / 7zAES decoded, every file a child with CRC32; PPMd (variant H, a2t.ppmd7) decoded since 2026-11-28 18:42 MSK | 14 samples + 9 built archives + a 39 MB -mx9 tree identical to `7z x` (tools/crosscheck_7z.py) |
| ZIP encryption (ZipCrypto, WinZip AES) | new 2026-11-28 17:31 MSK (src/a2t/zipcrypt.py): decrypted with --password, status per entry; strong encryption unsupported | 5 samples from 7-Zip 25.01 identical to `7z x` + hand-built streamed / AE-1 cases |
| RAR (.rar, .rNN, .partN.rar, SFX overlay) | new 2026-11-28 17:40 MSK (src/a2t/formats/rar.py, src/a2t/rar5unpack.py): RAR 4 + RAR 5 headers fully listed; stored + RAR 5 compressed members decoded (solid, AES, volumes); RAR 2.9 - 4.x decoded (a2t.rar3unpack: LZ, PPMd H, VM standard filters) + RAR 3.x / 4.x AES-128; since 2026-11-28 21:31 MSK RAR 1.5 (a2t.rar15unpack) and RAR 2.0 LZ + audio (a2t.rar2unpack) decoded, RAR 1.5 / 2.0 ciphers, RAR 1.5 - 2.x embedded comments; RAR 7 algorithm and RAR 1.3 cipher listed, raw | listings vs `7z l` on libarchive fixtures (tools/crosscheck_rar.py); RAR 1.5 / 2.0 / 4.x samples from RAR 1.55 / 2.90 / 6.24 identical to the originals and to `unrar x` 7.12; RAR 5 by CRC32 / BLAKE2sp |
| Brotli (.br, .tar.br; HTTP content-encoding br; WOFF2 streams) | new 2026-11-26 12:22 MSK: pure-Python RFC 7932 decoder (all meta-block kinds, context modes/maps, dictionary + 121 transforms), budgeted, trailing bytes kept, window bits reported | 16 pip-brotli vectors + 45 google/brotli reference vectors identical; 250-file random cross-check; fuzz (only BrotliError) |
| Block-compressed textures (a2t.texdecode; Unity Texture2D) | new 2026-11-26 12:22 MSK: DXT1/DXT3/DXT5, BC4, BC5, BC7, ETC1, ETC2 RGB/RGBA1/RGBA8, EAC R11/RG11 (+signed) → RGBA → PNG child; 2026-11-26 13:11 MSK: + ASTC LDR 4x4..12x12 (void extent, all block modes); 2026-11-26 13:45 MSK: + BC6H unsigned/signed (14 modes, 8-bit clamp + HDR range), ATC RGB / RGBA explicit / interpolated, PVRTC1 2bpp/4bpp (power-of-two grids) | texture2ddecoder block-for-block (deliberate spec differences documented); real ETC2_RGBA8 2048×976 pixel-identical to UnityPy; ASTC pixel-identical to ARM astcenc (encoded + random blocks, all sizes); 2026-11-26 13:45 MSK: BC6H half-float bits identical to bcdec (6012 blocks), ATC identical to texture2ddecoder, PVRTC identical to texture2ddecoder + PowerVR PVRTDecompress; no real DXT/BC7/ASTC Unity texture in the corpus yet |
| Crunch (.crn; Unity *Crunched textures) | new 2026-11-26 13:11 MSK: Unity/Daemon v1.04U + legacy Binomial v1.04 layouts → DXT1/DXT5/DXT5A/DXN/ETC1/ETC2A(/ETC1S/ETC2AS) blocks → PNG; layout detection; standalone .crn → every mip/face as PNG | blocks byte-identical to texture2ddecoder on 94 encoder-made .crn (both layouts, all formats); UnityPy RGBA identical on 6 synthetic crunched Texture2D; no real crunched Unity texture in the corpus yet |
| Unity SerializedFile (.assets, CAB-* in bundles, level*, sharedassets*, globalgamemanagers) | new 2026-11-26 11:55 MSK: header v9–v22+, types, type trees (all layouts) + common strings, object table, generic field decoding, TextAsset / Texture2D (PNG for uncompressed formats; 12:22 MSK: + DXT1/3/5, BC4/5/7, ETC1/ETC2/EAC via a2t.texdecode, ≤2048²) / AudioClip children, .resS/.resource, no-type-tree heuristics (Texture2D, AudioClip), container paths; 2026-11-26 13:11 MSK: ASTC + crunched Texture2D → PNG, Mesh (vertex channels/streams, indices, submeshes, bounds, compressed mesh) → JSON + OBJ/CSV children, Sprite rect/pivot/border/texture refs + render mesh; 2026-11-26 13:45 MSK: BC6H / ATC / PVRTC Texture2D → PNG, Sprite → cropped PNG child (atlas render data, rotation/flip, tight mask, alphaTexture), SpriteAtlas summary, skinned Mesh (bone weights in CSV, bind poses, bone names via Avatar, blend shapes JSON + CSV) | UnityPy field-by-field on synthetic v15 BE / v17 / v22 / bundle samples + 5 real bundles (43 objects); block decoders vs texture2ddecoder (random blocks) + real 2048×976 ETC2_RGBA8 pixel-identical to UnityPy; 2026-11-26 13:11 MSK: + ASTC, crunched textures, Mesh / Sprite (UnityPy-identical on 3 real bundles: 1 Mesh, 9 Sprites); 2026-11-26 13:45 MSK: Sprite PNGs UnityPy-identical on 8 real + 10 synthetic sprites (1 real full-rect sprite identical on visible pixels), skin/blend shapes vs UnityPy on a synthetic 2018.4 mesh; ASTC HDR still raw |
| FMOD FSB5 (.fsb, AudioClip .resource) | new 2026-11-26 11:55 MSK: header v0/v1, sample headers, extra chunks, names; PCM → WAV children; Vorbis/ADPCM/etc. raw | synthetic pcm16.fsb; 35 real AudioClips (rate/channels/samples match) |
| RPG Maker RGSSAD (.rgssad/.rgss2a v1, .rgss3a v3) | new 2026-11-26 11:55 MSK: XOR key streams, member table, members as children | synthetic only (no real archive in the corpus yet), fuzz |
| Ruby Marshal 4.8 (.rxdata/.rvdata/.rvdata2) | new 2026-11-26 11:55 MSK: full type set, links, RGSS Table/Color/Tone/Rect, Scripts → .rb children | rubymarshal: 153 synthetic cases + 15/16 real VX Ace files identical; 129/129 real scripts extracted |
| RPG Maker MV/MZ encrypted assets (.rpgmvp/.rpgmvo/.rpgmvm/.png_/.ogg_/.m4a_) | new 2026-11-26 11:55 MSK: header, key from System.json or PNG key recovery, decrypted child; raw + note otherwise | synthetic only |
| Firefox mozLz4 (.jsonlz4/.mozlz4/.baklz4) | new 2026-11-26 11:55 MSK: header + LZ4 block → JSON child | python-lz4 cross-check, synthetic sessionstore/search |
| Chromium blockfile cache (index, data_N, f_XXXXXX) | new 2026-11-26 11:55 MSK: index header/LRU/hash table, block files with EntryStores, streams followed (HttpResponseInfo decoded, bodies as children) | synthetic cache dir; no real blockfile profile (modern Chrome uses Simple Cache) |
| Chromium Simple Cache entry (*_0, *_1, index) | new 2026-11-26 11:55 MSK: header, key, streams, EOF records, HttpResponseInfo (headers, times, cert chain), body child (12:22 MSK: content-encoding br/deflate decoded first), fake index | synthetic + 6 real entries from a headless Chrome profile |
| Firefox cache2 entry (cache2/entries/<SHA1>) | new 2026-11-26 11:55 MSK: content child (12:22 MSK: br/deflate per response-head decoded), metadata (hashes, fetch count, times, key, elements incl. response-head) | synthetic only (gzip + br entries) |
| PSP UMD_DATA.BIN / savedata DATA.BIN, SECURE.BIN / PSAR | new 2026-11-26 11:55 MSK: UMD_DATA fields; savedata paired with PARAM.SFO (file list + hashes, encrypted verdict, payload raw); PSAR header | synthetic only; PSAR layout partly guessed |
| PSP EBOOT.BIN (plain ELF) | 2026-11-26 11:55 MSK: ELF report gains `psp` (sceModuleInfo: name, attrs, version, gp, lib ent/stub) | synthetic + real ELF in pspbin/game |
| Unknown binary (.bin/.dat/anything unrecognised) | new 2026-11-26 11:09 MSK: carving (40 validated signatures, 56 magic entries since 2026-11-26 14:36 incl. SquashFS / cpio / CAB / lzma-alone / LZ4 frame / device tree, exact lengths, children + raw gaps), entropy map, histogram, structure hints, ASCII/UTF-16LE/BE strings, raw texture/PCM/.COM hints | synthetic carve_mix.bin/records.dat, false-positive + budget tests, fuzz; no real firmware corpus yet |
| Windows registry hive (regf: NTUSER.DAT, SYSTEM, SOFTWARE, UsrClass.dat, .hve) | new 2026-11-26 11:09 MSK: base block + checksum, hbins, key tree, all value types, db big data, free cells raw | synthetic hive only (no python-registry/regipy cross-check yet), fuzz |
| Ren'Py .rpa | new 2026-11-26 11:09 MSK: RPA-2.0/3.0/3.x, safe unpickler, members as children | synthetic only, fuzz |
| Godot .pck | new 2026-11-26 11:09 MSK: formats 1/2/3, md5 check, files as children; encrypted kept raw | synthetic only (format 3 layout from docs, untested on real 4.4 packs), fuzz |
| GameMaker data.win | new 2026-11-26 11:09 MSK: FORM chunks, GEN8, STRG strings, TXTR PNG children | synthetic only, fuzz |
| Android boot.img | new 2026-11-26 11:09 MSK: header v0–v4, sections as children | synthetic v2 + v3, fuzz |
| U-Boot uImage | new 2026-11-26 11:09 MSK: header/data CRC, multi-file | synthetic, fuzz |
| UnityFS bundle / Unity serialized file | new 2026-11-26 11:09 MSK: bundle header, blocks (LZMA/LZ4), nodes as children; serialized-file header only | synthetic only (UnityPy cross-check TODO), fuzz |
| Word 97–2003 .doc (+ Word 6/95) | new 2026-11-26 08:54 MSK: text via piece table, styles/headings/lists/tables/runs, notes/comments/headers/footers/text boxes, fields, pictures + embedded objects; 09:50 MSK: RC4/CryptoAPI encrypted files decrypted | antiword + catdoc on 159 Apache POI test files: 115 ok, 19 mismatch (mostly reference artifacts: cp1251 mojibake in Word 6/95, catdoc field codes, antiword drops multilevel numbers; clusterfuzz files), 25 skipped |
| Excel 97–2003 .xls (BIFF8; BIFF5 cells) | new 2026-11-26 08:54 MSK: sheets/cells/dates/formulas/names/merged/comments/hyperlinks; 09:50 MSK: RC4/CryptoAPI/XOR (BIFF8+BIFF5) decrypted | xlrd on 417 POI files: 387 ok, 0 mismatch, 30 skipped; LibreOffice xls→xlsx formulas on 178 files: 167 ok, 11 mismatch (LO #NAME?/DDE/TABLE/function-name differences); 78k formulas decompiled, 75 not (74 BIFF5) |
| PowerPoint 97–2003 .ppt | new 2026-11-26 08:54 MSK: slides in persist order, texts, titles, notes, hidden, masters, headers/footers, pictures/OLE; 09:50 MSK: CryptoAPI-encrypted decks decrypted (incl. Pictures) | catppt + LibreOffice ppt→pptx per-slide words on 145 POI files: 105 ok, 17 mismatch (catppt dumps superseded edits; LO materializes date/number fields, counts a slide for empty decks; corrupted-chain file where we recover more), 23 skipped |
| Mail: EML/MIME (.eml), MHT/MHTML, mbox/mboxrd, Apple .emlx | new 2026-11-26 07:52 MSK: headers (2047/2231), MIME tree + coverage, QP/base64/uuencode, flowed, nested messages, attachments/inline parts as children, MHT page+resources, mbox index (cap 5000) | stdlib `email` cross-check (samples + 300 generated), fuzz |
| Outlook .msg / .oft | new 2026-11-26 07:52 MSK: MAPI props, named props, recipients, attachments (value/embedded msg/OLE package), transport headers, plain/HTML/LZFu-RTF bodies | extract_msg + compressed_rtf cross-check, fuzz; synthetic samples only |
| Excel binary .xlsb (BIFF12) | new 2026-11-26 10:45 MSK: workbook/sheets/cells/number formats/formulas (decompiled, shared/array/data tables, structured refs)/names/external refs/merged/hyperlinks/comments/tables; encrypted .xlsb via --password | pyxlsb 0 value mismatches on 29 real POI+calamine files; LibreOffice formulas (62815: 270/270); calamine expected formula text 14/14; fuzz |
| TNEF winmail.dat / application/ms-tnef | new 2026-11-26 10:45 MSK: attributes + checksums, envelope, recipients, MAPI props (named/MV), plain/HTML/LZFu-RTF bodies, attachments as children, embedded messages; EML hook | tnefparse on 5 POI hmef files + own sample: identical; fuzz |
| RTF | new 2026-11-26 07:52 MSK: text/formatting/headings/lists/tables, codepages, info/fonts/colors/styles, footnotes, fields/links, pictures + OLE objects as children, HTML de-encapsulation | striprtf / rtfobj / RTFDE cross-check (samples + 200 generated), fuzz |
| EPUB 2/3 | new 2026-11-26 07:52 MSK: metadata/refines, manifest/spine/guide, nav + NCX toc/landmarks/page-list, chapters → markdown, font de-obfuscation, parts as children | EbookLib (+ html2text) cross-check, fuzz |
| MSI (.msi/.msm/.msp/.mst/.pcp + sniffed OLE2) | new 2026-11-28 09:35 MSK (src/a2t/formats/msi.py): string pool, schema, every table, summary info, properties, install paths, embedded cabinets (LZX) + Binary/Icon streams as children, Authenticode summary; 10:40 MSK: transforms (.mst, embedded, .msp patch transforms) decoded + applied (msi_transform.py) | real 7-Zip 24.08 + PuTTY 0.85 MSIs: 67 tables / 1846 rows / all streams equal to msitools msidump; msibuild sample; transforms: 60 random ones, 615 change records identical to Wine msi.dll |
| CHM (.chm/.chw/.chi/.its + carved) | new 2026-11-28 09:25 MSK (src/a2t/formats/chm.py + src/a2t/lzx.py): ITSF/ITSP headers, PMGL directory, section 0 + LZX section per reset span (damage isolated), #SYSTEM, topic table, .hhc TOC tree, .hhk index, ::DataSpace tables; pages/images as children in TOC order | real Python 3.10 docs (HHA 4.74), PuTTY (halibut), 7-Zip help: 1203 files byte-identical to chmlib; synthetic v2/v3 samples |
| BMP/DIB + ICO/CUR | new 2026-11-28 09:35 MSK (src/a2t/formats/bmpico.py): all DIB headers, 1–32 bpp, bit fields, RLE8/RLE4, palettes, ICC; icons/cursors → PNG children; 10:20 MSK: `.ani` animated cursors (timeline + frames), ICO/CUR carving, PE icon/cursor/bitmap resources | every pixel equal to Pillow on Pillow-written + hand-built variants; ANI 8/8 equal to win2xcur (real Bibata cursors); no real-world BMP corpus run |
| HTML/XHTML (standalone) | new 2026-11-26 07:52 MSK: markdown + title/meta/links/images/tables/scripts/styles/forms inventories, charset detection, data: URIs as children | html2text comparison via the EPUB cross-check, fuzz |
| Office: DOCX/XLSX/PPTX (+m/x template variants), ODT/ODS/ODP | new 2026-11-26 05:55 MSK (09:35 MSK: password-protected OOXML decrypted — ECMA-376 Standard/Agile; `ooxml-encrypted` report when locked): DOCX paragraphs/styles/headings/lists/runs/links/tables/headers-footers/notes/comments/tracked changes/images/charts/properties; XLSX sheets (hidden), shared strings, number formats + dates, formulas (shared translated) + cached values, merged, names, comments, charts; PPTX slides in order, layouts/masters, text/tables/pictures/media/charts, notes; ODF text/sheets/slides on the same model; all parts kept (raw or child) | synthetic samples (tools/gen_office_samples.py) + library-made files cross-checked with python-docx/openpyxl/python-pptx (tools/crosscheck_office.py, all match); LibreOffice-converted ODF checked by hand; fuzz 1134 runs clean; no real-world Office files yet |
| Aseprite (.ase .aseprite) | new 2026-11-26 06:27 MSK: header, frames+durations, layer tree/blend/opacity/visibility/tilemap, cels (linked, zlib pixels -> stats + ASCII previews), tags, palettes, user data, slices (9-patch/pivot), tilesets, colour profile, frame-1 composite | synthetic samples (tools/gen_art_samples.py) to the published spec; fuzz clean; no real Aseprite files or aseprite CLI cross-check yet |
| Blender (.blend, gzip; zstd if decoder) | new 2026-11-26 06:27 MSK: header (ptr size/endianness/version, 5.x header), BHead list, SDNA decode, datablocks by ID code, objects/modifiers, meshes, materials, scenes, cameras, lights, actions (F-Curves + keys), images + packed children | **synthetic SDNA files only (Blender not installed)** — needs a cross-check on real .blend files from several Blender versions; zstd untested (no decoder on box) |
| 3D: glTF 2.0 (.gltf/.glb), OBJ, MTL | new 2026-11-26 06:10 MSK: scene/node tree + transforms, meshes/primitives/bounds, materials, textures/images (children), skins, animations with keyframe values, cameras/lights, extensions; OBJ groups/counts/faces/bounds; MTL materials | synthetic samples (tools/gen_3d_font_samples.py); fuzz 1323 runs clean; no real-world exports (Blender/Sketchfab) yet; sparse accessors, Draco/meshopt, KTX2 not decoded |
| 3D: FBX binary + ASCII (.fbx) | new 2026-11-26 10:08 MSK: typed node tree (7.5+ 64-bit, zlib arrays under budget), header/global settings/definitions, objects (models, geometry + layers, materials, textures, embedded media children, skins/clusters, poses, animation curves in seconds), connections -> scene hierarchy / animation / skin bindings, takes | binary: 13 real assimp test files node-for-node identical to Blender's parse_fbx; synthetic 7.4 / 7.5+zlib / ASCII 7.4 give identical semantics; ASCII (8 real files) and FBX 6.1 (1 synthetic ASCII) without reference; binary 6.x not tested (no sample); fuzz clean |
| 3D: STL ascii/binary | new 2026-11-26 10:08 MSK: solids, triangles (listed within budget), bounds, area, signed volume, closed/boundary/non-manifold edges, unique vertices, normal sanity, degenerate triangles, attribute bytes/RGB555 | numpy-stl + trimesh on 8 assimp files + 2 trimesh-generated closed meshes + 3 samples: all equal; fuzz clean |
| 3D: PLY ascii / binary LE / BE | new 2026-11-26 10:08 MSK: header (comments, obj_info, scalar/list properties), every element decoded, bounds, colours/normals/uv, face sizes, index checks | plyfile on 7 assimp files + 2 trimesh exports + 3 samples: every value equal (3 assimp files unreadable by plyfile, read by a2t with warnings/errors); fuzz clean |
| 3D: COLLADA (.dae) | new 2026-11-26 10:08 MSK: asset/unit/up axis, geometries (sources, primitives, counts, bounds), materials/effects, images, cameras, lights, controllers, animations, visual scene tree | pycollada on 23 assimp files + sample: counts agree (2 decimal-comma files pycollada cannot read); .zae opens via the ZIP converter; fuzz clean |
| 3D: 3DS | new 2026-11-26 10:08 MSK: chunk tree, objects/meshes/uvs/face materials/matrix, materials + maps, lights, cameras, keyframer nodes/tracks | 11 real assimp files convert without errors (no reference reader); synthetic sample; fuzz clean |
| Fonts: TTF/OTF/TTC/WOFF/WOFF2 | new 2026-11-26 06:10 MSK: table directory + checksums, name, OS/2, head/hhea/maxp, post (standard Mac names since 2026-11-26 14:36), cmap coverage, kern pairs, GPOS flag, fvar axes; WOFF inflated; WOFF2 Brotli-decoded (12:22 MSK, pure Python); 2026-11-26 14:36 MSK: **TrueType glyphs** (per-glyph metrics, contours/points, bbox, point lists + SVG paths, composites, instructions length) and **WOFF2 glyf/loca + hmtx transforms reversed** (byte-identical to google/woff2); 2026-11-26 15:24 MSK: **CFF Type 2 outlines** (CID-keyed too; widths, hints, seac, cubic point lists + SVG paths); 2026-11-26 15:52 MSK: bare .cff files; 2026-11-28: CFF custom Encoding (format 0/1 + supplements) decoded; PDF FontFile2/FontFile3 programs routed here as PDF children | glyf_tiny + DejaVu-subset TTF/WOFF2 samples; crosscheck_woff2.py: fontTools glyph-for-glyph + google/woff2 (wawoff2) byte-for-byte on the glyf samples + full DejaVuSans.ttf (5 fonts, 12617 glyphs; whole /usr/share/fonts corpus run not completed); crosscheck_cff.py: 43 real CFF fonts / 102222 glyphs identical to fontTools; cff_tiny + P052/Pretendard CID subsets; crosscheck_cff also on bare .cff (5 fonts) |
| Fonts: Type 1 (.pfb .pfa .t1) | new 2026-11-26 15:52 MSK: PFB segments / PFA (hex or binary eexec), FontInfo, font dict, Encoding (standard / custom), eexec-decrypted Private dict (blues, stems + URW fallback arrays, lenIV, Subrs, OtherSubrs), readable private text; Type 1 charstrings (hsbw/sbw, lines, curves, closepath, subrs, flex + hint replacement OtherSubrs, seac, div, dotsection, stem3) → per-glyph cubic outlines, widths, lsb, codes, Unicode guesses, bboxes, point lists + SVG paths | crosscheck_type1.py: 81 Type 1 fonts / 59086 glyphs identical to fontTools (URW base35 PFB + .t1, Bitstream PFB with seac, samples); t1_tiny.pfb/.pfa (every operator) + P052-Roman subset; fuzz 2166 runs clean |
| Fonts: metrics AFM / AMFM / ACFM / PFM | new 2026-11-28 05:14 MSK (commit 824dd40): AFM header keys (unknown kept), comments, directions, per-glyph C/CH, widths (WX/W0X/W1X/WY/W/VV), names, bboxes, ligatures, Unicode guesses, track kerning, kern pairs (KP/KPX/KPY/KPH, sets 0/1), composites; AMFM/ACFM blocks generic; PFM PFMHEADER, width table, PFMEXTENSION, names, EXTTEXTMETRIC, extent table, pair/track kerning (counted or not), PostScript name, unreferenced bytes raw | crosscheck_afm.py: 35 URW AFMs / 28609 glyphs vs Type 1 outlines (widths + codes 100 %, bbox 28224 exact + 385 control-point box) and fontTools.afmLib parse-identical (110918 KPX); synthetic AFM (every keyword) / AMFM / 2 PFMs + real StandardSymbolsPS.afm; no real PFM / AMFM / ACFM file tested |
| PDF (.pdf .ai .fdf) | new 2026-11-26 05:38 MSK: xref tables/streams, object streams, incremental updates (+superseded objects), scan recovery, Info/XMP, encryption (empty-password RC4/AES-128 decrypted; 09:35 MSK: AES-256 R5/R6 + supplied user/owner passwords), pages (size/rotation), text in reading order (simple/CID fonts, encodings, Differences, ToUnicode), outlines, annotations/links, AcroForm, embedded files + JPEG images as children, fonts; Flate/LZW/AHx/A85/RL + predictors; raw streams kept; 2026-11-28 04:57 MSK: **embedded font programs** (FontFile Type 1 / FontFile2 TrueType / FontFile3 Type1C, CIDFontType0C, OpenType) → font converter children (outlines), deduped, built-in Type 1 / CFF encodings as glyph name → code and as base encoding for text; 2026-11-28 05:53 MSK: **glyph maps from the programs** (TrueType (3,0)/(1,0)/(3,1) cmap + post names → code_map + text without ToUnicode; CIDToGIDMap / CFF charset → per-CID glyph records + program Unicode fallback; /Widths, /W vs program advances as info; unused / AcroForm /DR / Type 3 resource / stray fonts swept; /W by CID via embedded CMaps); 2026-11-28 06:24 MSK: full AGL, predefined CJK CMaps + Adobe CID → Unicode, Symbol / ZapfDingbats encodings; 2026-11-28 07:50 MSK: **standard-14 AFM widths** for fonts without /Widths, width-aware word gaps, xref repair by scanning (wrong offsets, non-catalog /Root, no %PDF- header), xref chains with a shared /Prev, per-filter crypt methods (StrF / named /Crypt / EFF, indirect /CF) | synthetic samples (tools/gen_pdf_samples.py; fonts_embedded/fonts_broken.pdf from tools/gen_pdf_font_samples.py) cross-checked with poppler pdftotext per page (tools/crosscheck_pdf.py, all match); **real corpus**: pdf.js test/pdfs + py-pdf/sample-files (1143 files) vs pdftotext with tools/crosscheck_pdf_corpus.py — 0 crashes / 0 hangs, equal 793, explained by annotation text 54, spacing-only 23, differs 247 (mostly no Unicode on either side, form / soft-mask text, layout order), no reference 26; fuzz 765 PDF runs clean |
| PSD / PSB (.psd .psb .pdd) | new 2026-11-26 05:21 MSK: header, resources (+Exif/XMP/ICC/thumbnail child/guides/timeline descriptors), layers + groups + text + effects + smart objects + linked-file children, channel pixels (raw/RLE/zip/zip+prediction, 8/16/32-bit) -> previews, merged image | synthetic samples (tools/gen_psd_samples.py) cross-checked with Pillow PsdImagePlugin (names, bboxes, channel offsets, composite pixels); fuzz 891 runs clean; no real Photoshop-saved files on the box yet |
| .q0s / .q1s | complete for all versions via `q0dump` bridge (serde JSON from the real crate, beta.7 commit 28eff08); native Python: v1 q0s/q1s fully, containers (v42/900 deflate), and the whole v2+ body (src/a2t/formats/q0_v2.py: every asset kind incl. Rig with pose drivers / mirror pairs / variants and Skin/Bend/Cage deformers, q0rgs, layers, appearances, audio clips, runtime incl. physics/particles/lighting/scene3d) — bridge-free output equals q0dump on all 43 v2+ samples | 75 tests incl. samples generated by the crate's own writer for many versions, lossless JSON→binary roundtrip through the bridge; `tests/test_q0_v2.py` differential: 43/43 whole-project identical, 109/109 assets |
| .mid | complete (SMF 0/1/2, SMPTE, running status, RMID, truncated/damaged files: MThd/RMID/no-header cases give a partial report + error, never raise); same-tick tempo events resolved in file order (fixed 2026-11-26); text events carry `text_latin1` when the charset guess is not UTF-8 | 8 tests, cross-checked with mido during development |
| .flp | event stream complete & lossless; semantic model matches PyFLP's test expectations (and is a superset: PyFLP drops some slots) | 19 tests on PyFLP's real sample files; `tools/crosscheck_flp.py` |
| .fla (XFL) | complete DOM model; every element/attribute carried (generic fallback for unknown tags); embedded video library items (bin/*.dat of DOMVideoItem): header fps/size/duration, frame index, per-frame Sorenson H.263 picture header, frames re-wrapped as an FLV child | 17 FLA tests on real Ruffle FLAs; 289 corpus XFLs convert without error, script count == XML `<script>` count; video .dat fps/size/duration == DOMVideoItem attributes, H.263 TR 0..3 / I,P,P,P, FLV child 8x8 |
| .fla (binary OLE2) | streams + raw bytes complete; object trees via fla-decoder (vendored, a2t-patched), library/publish settings/scripts; timeline semantics (src/a2t/formats/fla_timeline.py): per layer name/type/lock/outline colour/parent, keyframe start+span, frame scripts, labels, sound refs, scene list; CMediaSound format byte -> rate/bits/channels/duration + WAV/MP3 child reports. Frame schemas 22 (MX), 23/24 (8/CS3), 29 (CS4) aligned; 25-28 unseen -> suspect. 2026-11-26: every object records `_span`; exact object-end check (`fla_timeline.object_end_checks`, per-stream `object_end_check` with `undecoded_ranges` = skipped byte ranges with offsets); resync after unknown tails stops at the next sibling class tag (CPicSprite no longer swallows following CPicTexts); CPicSwf (component instances) decoded far enough to continue (UTF-16 parameter strings + component XML listed); CPicText run layout fixed for run schema 10/12 (text, size, font, line spacing) + segment list + instance name (text schema 12/13 end exactly at the next tag); CS4 layer schema 13 extra u8; CPicLayer no longer jumps to the last end marker of the stream (sibling layers were swallowed). XFL-embedded video `.dat` decoded (see .fla XFL) | 30 tests; 51 corpus files: 0 crashes, **89 keyframes, all exact (end at the next class/null tag, no frame-reader resync) / 0 suspect** (`tools/check_fla_binary_corpus.py`; was 84 ok / 3 suspect), 236 objects, 0 off-tag ends, every root ends at its stream end, **tails (2026-11-26 03:10 MSK): 17 CPicSprite/CPicButton/CPicSwf tails = 6520 bytes, previously skipped (`undecoded_ranges`), now 0 unparsed: 5138 bytes are decoded UTF-16 CStrings (instance names, component XML, params, button actions) and 1382 bytes are raw runs with offsets in each object's `_tail.items`** (`src/a2t/vendor/fla_decoder/tails.py`; forms `sprite_instance_v1`, `swf_component_instance`, `button_v19`, `button_mx_raw`; unknown layouts keep `_resync`); sprite instance name == SWF twin PlaceObject name ('childinst'); instances table has instance_name / component_params; FLA<->SWF twin cross-check 27/27 twins agree (`tools/crosscheck_fla_swf.py`, `a2t/formats/fla_swf_crosscheck.py`); CPicText text + instance name == SWF twin (edittext_margins: "Noto\rSans.", `noto_base`); SWF twins: frame counts 4/4 equal, script counts 4/4 equal |
| .q0v / .qvs | complete: 80-byte header, frame index (pts, shared payloads), every frame PNG decoded (colours, transparency, change vs previous, ASCII previews), audio PCM16 / deflate blocks / source bitstream with levels; every `parse_layout` check re-implemented without stopping at the first error | 7 tests on files written by q0idmation's own `Q0vWriter` (`q0vsamplegen`), 13 damaged variants; validity + error text cross-checked against the crate's `validate_bytes` (`bin/q0vcheck`) |
| .qvm (QVM bytecode, compiled q0lang) | complete: header/version 1–3, constant pool (all 6 tags, f64 bits kept), code, line table, full disassembly (opcode names + operand shapes from q0vm's `op_*` readers, functions, jump labels, source lines), every `Chunk::decode` check with byte offsets, plus operand checks (pool index, name kinds, jump/range targets, opcode-vs-version); unknown/truncated code kept raw | 13 tests on chunks compiled + encoded by the crate (`bin/q0vmgen`), 6 damaged variants with error text cross-checked live against `Chunk::decode` (`q0vmgen check`) |
| .qir (Q0Build app bundle) | complete: 40-byte `Q0QIR` trailer, FNV-1a64 checksum verify, manifest JSON + `Manifest::problems`, TooNew check, icon PNG, prefix program (exe/AppImage) kept raw, movie handed to the q0s converter as a child | 4 tests on bundles written by `Bundle::encode` (incl. one appended to a fake exe), checksum/manifest/bundle_len compared with the crate |
| .qvs (Qlik text, fallback) | complete parser for Qlik script syntax; only used when a .qvs is clearly Qlik text, never for Q0V magic or binary data | 6 tests (`test_qlik.py`); 195-file corpus: 0 crashes |
| .swf | complete tag walk (FWS/CWS/ZWS); shapes → SVG, morph shapes, fonts (code tables, layout, kerning; **glyph outlines as SVG path strings** from DefineFont/2/3, EM 1024; DefineFont4 CFF data → font child with CFF outlines since 2026-11-26 15:52 MSK, merged per glyph with char/advance/bounds in `glyphs[]`, compact `Fonts` MD section), static text recovered as characters, edit text (HTML, layout), lossless bitmaps decoded, JPEG/PNG/binary data/MP3 handed to child converters, sounds, video streams, buttons, PlaceObject1–4 with filters/blend/clip actions, AVM1 disassembly **+ decompiled pseudocode** (`pseudocode`/`unhandled` next to the raw listing for DoAction/DoInitAction/button/clip actions; swf_avm1_decompile.py), AVM2 ABC (classes, traits, signatures, full bytecode listing **+ decompiled pseudocode** per method body, `pseudocode`/`unhandled` next to `code`; swf_avm2_decompile.py), frame-by-frame display list; DefineVideoStream + VideoFrame payloads re-wrapped as FLV children (H.263/screen/VP6/VP6A) | 9 tests on 10 real Ruffle/Shumway movies + 11 synthetic/real tests (tests/test_swf_glyphs_avm1.py: Font1/2/3 outlines, Noto Sans 'H', AVM1 if/else/while/ternary/functions/try, unhandled marking); 1142-file swf-corpus: 0 crashes, AVM2 3549/3558 method bodies decompiled with nothing unhandled (2026-11-26 05:02 MSK; was 3537 — try/finally, for..in/for each, else-if, precedence parentheses), 820 AVM1 scripts of which 809 rebuilt with nothing unhandled (2026-11-26 03:10 MSK: was 777; for..in, ifFrameLoaded, bare goto added), 110 fonts / 7965 glyph outlines; 398-file Ruffle corpus: 0 crashes, 0 tags left raw; 3 video streams -> FLV children (H.263 640x480 from the bitstream == DefineVideoStream; VP6 1 key + 15 inter) |
| mp3 / ogg / flac | MP3: ID3v2.2–2.4 (all frames, cover art as child), ID3v1, APE presence, Xing/Info/LAME/VBRI, frame scan with junk kept, exact + gapless duration; Ogg: pages with CRC, Vorbis/Opus/FLAC/Speex headers + comments, duration; FLAC: all metadata blocks | 6 tests, durations equal ffprobe; MP3 inside q0v and SWF routed here |
| video: mp4/mov/m4a/3gp, flv, avi, mkv/webm | src/a2t/formats/video.py. ISO BMFF/QuickTime: full box tree (offsets, 64-bit + size-0 boxes, uuid), ftyp/mvhd/tkhd/mdhd/hdlr/elst/stsd (visual+audio sample entries, avcC/hvcC/esds+AudioSpecificConfig/av1C/dOps/vpcC), stts/ctts/stss/stsc/stsz/stz2/stco/co64 → per-track sample list (offset/size/dts/cts/key), fps, bitrate, keyframes; ilst/keys iTunes tags + QuickTime ©xxx udta text; moof/traf/tfhd/tfdt/trun + sidx/mehd/trex; mdat as offset+size. FLV: every tag, AMF0 onMetaData, audio/video codec ids, AAC/AVC sequence headers, Sorenson H.263 dimensions, keyframes, PreviousTagSize check. AVI (id `avi`, wraps the RIFF walk): avih flags, full strh, strf BITMAPINFOHEADER/WAVEFORMATEX, strn, idx1 per-chunk summary verified against movi, odml/dmlh, indx super index, ix## standard indexes (verified against chunk ids), per-stream movi chunks/bitrate. Matroska/WebM: EBML tree (~120 known IDs, unknown-size masters), Info, Tracks (+avcC), Tags, Cues, per-track block/keyframe/time stats | 14 tests (`tests/test_video.py`) on ffmpeg clips + a synthetic OpenDML AVI (`tools/gen_video_samples.sh`); MP4 bitrates/frame counts equal ffprobe; sample table covers mdat byte-exactly; truncation/invalid sizes reported with offsets; detection checked against every other sample |
| archives & media | ZIP (recursive children), gzip/bz2/xz, tar (pax/GNU), generic OLE2, PNG (all modes, pixel-exact vs Pillow), GIF (LZW), JPEG (segments, Exif), RIFF/WAV (format, peak/RMS, envelope; WAVEFORMATEXTENSIBLE SubFormat GUIDs incl. Sony ATRAC3plus, ATRAC3 0x0270, fact skip/duration, .at3), AVI basics (WebP: see the webp row) | 11 tests (`test_containers.py`) on Pillow/stdlib-generated samples + a synthetic ATRAC3plus WAV (layout of a real PSP SND0.AT3, dummy payload) |
| webp | src/a2t/formats/webp.py. RIFF WEBP chunk walk; VP8X flags/canvas, ICCP, EXIF (TIFF IFDs), XMP text, ANIM/ANMF timeline (offset/size/duration/blend/dispose), ALPH alpha planes (raw / VP8L, all filters), VP8 lossy pure-Python decode (src/a2t/vp8.py: all intra modes, segments, partitions, normal + simple loop filter, fancy upsampling), VP8L lossless pure-Python decode (transforms, colour cache, meta Huffman) -> stats, ASCII preview, PNG child (stills + every animation frame) | tests/test_webp.py on Pillow / cwebp / libvpx samples (`tools/gen_webp_samples.py`, `tools/gen_webp_lossy_samples.py`); VP8L pixels identical to Pillow on 5 samples, VP8 (+ alpha) on 7 samples and ~740 random encodes |
| structured text | JSON (dup keys, schema of key paths), JSONL/NDJSON (per-line records, bad lines kept), generic XML (tree with comments/PIs/tails, namespaces, element paths; XFL left to FLA), CSV/TSV (dialect + header sniffing, all rows, per-column type/stats; extension required), INI/CFG (order/case kept, duplicates reported), TOML (tomllib, datetimes tagged), YAML (PyYAML if installed, else key outline); full text always in `data.text`, errors with line/column/offset | 14 tests (`test_structured.py`) incl. BOM/UTF-16/Latin-1 and malformed inputs |
| sqlite | src/a2t/formats/sqlite.py: every field of the 100-byte header (65536 page-size encoding, versions, reserved, fractions, change counter, size validity via version-valid-for, freelist, schema cookie/format, cache size, autovacuum/incremental, encoding, user_version, application_id, SQLITE_VERSION_NUMBER); own page walk (freelist trunk chain + leaves, b-tree type/cells/freeblock/fragmented/right pointer, ptrmap, lock-byte page) = full byte coverage; via stdlib sqlite3 (`mode=ro&immutable=1` on a temp copy): sqlite_master, columns (table_xinfo), FKs, all rows (+rowid) capped by `Options.max_table_rows` (default 100000), BLOBs <4 KiB as Blobs else child reports, invalid UTF-8 text kept as blob, indexes (+columns), views, triggers, quick_check, pragmas; -wal/-journal/-shm noted; corrupt/truncated -> header + page walk + warnings | 8 tests (`tests/test_sqlite.py`) on `tools/make_sqlite_samples.py` output; page/freelist counts equal sqlite's own PRAGMAs |
| elf / pe | src/a2t/formats/executables.py. ELF 32/64 LE/BE: header, phdrs (+interp), shdrs with names (offset/size/sha256, not dumped), .symtab/.dynsym, .dynamic (NEEDED/SONAME/RPATH/RUNPATH), notes (build-id, ABI tag, gold, property), .comment; gaps as blobs (`zero padding` labelled). PE32/PE32+: DOS header, stub (+message), Rich header (XOR decode + checksum), COFF, optional header, 16 data dirs, PE checksum recomputed, sections, imports (names/hints/ordinals, delay imports), exports (forwarders), resource tree (types/names/langs, VS_VERSION_INFO fixed + StringFileInfo + Translation, manifest text, string tables, sniffable leaves e.g. PNG as children), debug (CodeView RSDS/NB10 PDB path, GUID, age), base relocs count, certificate table, overlay -> registry child; (2026-11-28) RT_GROUP_ICON/CURSOR -> .ico/.cur and RT_BITMAP -> .bmp children; WiX Burn bundles (containers, manifest, payload names); NSIS installers (header, pages, sections, script listing, strings, language tables, files + uninstaller as children; `tests/test_nsis.py`, 7-Zip cross-check); Inno Setup installers 4.2.2–7.2.0 (all setup records incl. 6.5+ encryption header / ISSigKeys / Bitness / zstd, files checksum-verified as children; 6.5–7.0.0.3 field-identical to innoextract PR #210, 7.1.1 / 7.2.0 self-checked; newer IDs guarded; `tests/test_inno.py`, innoextract cross-check) | 8 tests (`tests/test_executables.py`): gcc-built `hello.elf`/`liba2t.so` (`tools/gen_elf_samples.sh`), synthetic BE ELF32, hand-built `tiny64.exe`/`tiny32.dll` (`tools/gen_pe_samples.py`, cross-checked with `objdump -p`), damaged/truncated variants, QIR appended to a PE still detected as qir; /bin/ls and libc.so.6 convert cleanly |
| apk / axml / arsc / dex | src/a2t/formats/android.py. APK/AAB/APKS: ZIP entries as children (AXML, arsc, DEX, images, .so->ELF, inner .apk), manifest summary (package, versionCode/Name, min/target/compile SDK, permissions, features, activities/services/receivers/providers with intent filters + launcher flag, application label/icon `@0x7f...` resolved via resources.arsc), DEX overview per classes*.dex, native ABIs, v1 JAR signature (MANIFEST.MF/*.SF parsed, *.RSA/DSA/EC PKCS#7 certs: subject/issuer/serial/validity/sha256 via minimal DER walker), APK Signing Block (all ID-value pairs; v2/v3/v3.1 signers: digest+signature algorithm ids, certs, min/max SDK, pubkey sha256; padding, source stamp, Play frosting named). AXML: UTF-8/UTF-16 pools, resource map (empty attr names named from android:attr ids), namespaces, elements, CDATA, typed values (refs, attrs, bools, ints, floats, colors, dimensions, fractions) -> XML text + tree. arsc: global pool, packages, type specs, types per config (locale/density/sdk/mcc qualifiers), simple entries + bags, sparse types; listing capped `A2T_ARSC_MAX_ENTRIES` (5000), counts exact. DEX: header with adler32 + sha1 verify, map list, strings/types/protos/fields/methods, class defs (super, interfaces, flags, source file, fields, methods with signatures, code item regs/size); caps `A2T_DEX_MAX_CLASSES` (2000) / `A2T_DEX_MAX_STRINGS` (5000), counts exact | 11 tests (`tests/test_android.py`) on a synthetic APK from `tools/gen_apk_sample.py` (no Android SDK/java on the box; encoder and decoder written by the same session, so not cross-checked against aapt/apksigner/dexdump) |
| plist (binary / XML / text) | src/a2t/formats/plist.py. bplist00: trailer validated (offset/ref sizes, object count, top object, offset table inside the file), every offset checked, all object types (null, bool, fill, 1/2/4/8/16-byte ints, real32/64, date with raw seconds kept, data, ASCII/UTF-16/UTF-8 strings, UID, array, set, ordered set, dict incl. non-string keys), cycles/bad refs/overlaps/duplicate keys as warnings, unreachable objects decoded separately, byte coverage (gaps kept raw); typed JSON (`$date`/`$uid`/`$set`/`$ordered_set`/`$fill`, data as blobs); NSKeyedArchiver class summary. XML: own ElementTree walk (hex ints, dates, base64 data, dup keys, unknown elements), source text kept. OpenStep text plists + brace-less `.strings` (UTF-8/UTF-16, escapes, comments, `<hex>`) | tests/test_ios.py: binary + XML roundtrip equal to `plistlib.loads` (3 value sets, 100% coverage), hand-written all-types bplist, NSKeyedArchiver, damage cases (cycle, bad ref, junk gap, broken trailer, every 37-byte truncation) |
| Mach-O (thin + fat/fat64) | src/a2t/formats/macho.py. Header (cpu/subtype names incl. arm64e/armv7s, file type, flags), every load command (unknown kept raw): segments + sections (contents as offset/size/sha256, C-string sections listed), symtab (names, types, sections, library ordinals, weak), dysymtab (groups, indirect table), dylibs (load/weak/reexport/lazy/upward/ID + versions), dylinker, rpaths, UUID, build version (platform/minos/sdk/tools) + version-min, source version, LC_MAIN, (UNIX)THREAD entry PC (x86/x86_64/arm/arm64/ppc), encryption info (warns on cryptid), function starts, data in code, exports trie, chained fixups (header, per-segment starts, imports), dyld info (rebase size, bind/weak/lazy opcode streams -> symbols + libraries, export trie), linker options, notes, fileset entries. LC_CODE_SIGNATURE: SuperBlob index, CodeDirectory (all versions to 0x20600 fields: identifier, team id, flags, hash type, page size, code limit, exec segment, runtime, cdhash), every code page hash recomputed, special slots verified (requirements, entitlements, DER entitlements; Info.plist + CodeResources when called from the IPA), requirements decompiled to Apple's requirement language, entitlements XML + DER, CMS (certs, signer, signed attributes incl. CDHashes plist / V2). Fat: arch table checks (bounds, alignment, overlap, header/table arch mismatch), slices as child reports; CAFEBABE vs Java .class by nfat_arch < 30. Gaps outside headers/sections/linkedit tables kept raw | tests/test_ios.py on hand-built samples (`tools/gen_ipa_sample.py`: armv7+arm64 fat, x86_64+arm64 fat64, ppc big-endian, ad-hoc dylib); `tools/crosscheck_macho.py` (dev venv with LIEF 0.16/1.0 + macholib, not runtime deps): segments, sections, dylibs, symbols, UUID, exports, binds, chained imports, function starts, code-signature range, entry all equal; generated CMS verifies with `openssl cms -verify`; page-hash tamper detected; fuzz (truncation + random byte flips, ~20k variants): 0 crashes |
| mobileprovision / CMS | src/a2t/formats/ios.py + src/a2t/asn1.py (own BER/DER walker: indefinite lengths, constructed OCTET STRINGs, long tags). CMS SignedData: version, digest algorithms, encapsulated content, certificates (subject/issuer/serial/validity/sha256 via android.parse_cert + DER blobs), CRL count, signer infos (sid, algorithms, signed attributes: contentType, messageDigest, signingTime, Apple CDHashes), signature value, TLV tree. Profile plist: name, UUID, type (development / ad-hoc / enterprise / app store), team, app id + bundle id, platforms, creation/expiry/validity days, devices (count + ids), get-task-allow, aps-environment, entitlements, developer certificates | DER profile made with `cryptography`, BER (indefinite length) profile made with `openssl cms -stream`; truncations keep raw bytes |
| ipa | src/a2t/formats/ios.py. ZIP entries as children through the registry (Info.plist/CodeResources -> plist, executables -> Mach-O, profile, PNGs, .strings), plus Info.plist summary (bundle id, names, versions, min OS, device family, URL + queried schemes, NS*UsageDescription permissions, background modes, orientations, ATS, icons, SDK/Xcode, extension point), main + nested bundle executables (frameworks, appex) re-converted with their bundle's Info.plist/CodeResources so CodeDirectory slots -1/-3 are verified, embedded.mobileprovision summary, CodeResources (files/files2/rules, every files2 hash checked against the archive), consistency checks (profile app id vs bundle id, signing identifier, team id, entitlements subset, slot hashes, page hashes), iTunesMetadata.plist, SC_Info presence; summary failure never loses the ZIP children | hello.ipa end-to-end + tampered IPA (changed bundle id, modified resource: exactly the expected 3 checks fail + files2 mismatch), truncated main executable, Payload-less .ipa; member-level fuzz (800 rebuilt IPAs): 0 summary errors |
| iso9660 (.iso/.img/.bin raw) | src/a2t/formats/iso9660.py. System area, all volume descriptors (PVD/SVD/EVD/boot/partition/terminator) with both-endian field checks, L and M path tables checked against the tree, full directory tree (flags, dates with tz, extended attributes, interleave, multi-extent files), SUSP/Rock Ridge (NM/PX/TF/SL/PN/CL/PL/RE/CE continuation areas/ER/SP/ST, ZF reported but zisofs not decompressed, deep-directory relocation followed), Joliet tree matched to ISO files by extent (names attached, not converted twice), El Torito catalog + boot images (no-emulation/floppy/HDD, platform ids, sections), raw 2352-byte MODE1/MODE2 sector images (converted to cooked view, offsets mapped back), UDF bridge discs (UDF tree decoded and matched by extent); every file is converted as a child | pycdlib-generated plain/rich (RR + Joliet + El Torito + 9-level relocation + symlink)/udf_bridge images; tools/crosscheck_iso.py compares file contents/dirs/symlinks for ISO, RR, Joliet and UDF views to pycdlib: all equal; truncation + 1200-variant fuzz: 0 crashes |
| udf (.iso/.udf) | src/a2t/formats/udf.py (ECMA-167 / OSTA UDF). Volume recognition sequence (BEA01/NSR02/NSR03/TEA01), AVDP at 256 + backup anchors, main + reserve VDS and integrity sequence with tag checksum and CRC-CCITT checks, PVD/IUVD/PD/LVD/USD, partition maps (type 1; type 2 identified), File Set Descriptor, File Entry / Extended File Entry (short/long/embedded allocation descriptors, perms as rwx, uid/gid, links, times), FIDs, CS0 (8/16-bit) names; files become child reports. Used standalone for UDF-only discs and inside iso9660 for bridge discs | bridge image + synthesized UDF-only image (recognition sequence moved to sector 16); damaged anchor keeps raw bytes; 1500-variant fuzz: 0 crashes |
| psp: sfo / pbp / psp-prx / psar / cso (+ UMD summary in iso9660) | src/a2t/formats/psp.py. PARAM.SFO: header (version, table offsets), index entries (key offset, fmt utf8/utf8-S/int32, len, max_len, data offset), keys, values, padding (zero count or kept blob), key-table padding, sort/alignment/overlap/bounds checks, known keys explained (CATEGORY, DISC_ID product code -> media/licensing/region/kind, PSP_SYSTEM_VER, REGION, PARENTAL_LEVEL, ATTRIBUTE bits with PS3-wiki names, TITLE_n languages, savedata keys). PBP: header + 8 section offsets (monotonic/bounds checks with field offsets), each section a child (SFO, PNG, ELF, ~PSP, PSAR), plain-ELF DATA.PSP sceModuleInfo. ~PSP: all 0x150 header fields (PPSSPP PSP_Header layout), payload kept raw. DATA.PSAR: PSISOIMG/PSTITLEIMG disc ids, 32-byte block index, stored/deflate 0x9300 blocks inflated, raw 2352 disc image -> iso9660 child, STARTDAT PNG; NPUMDIMG recognised. CSO v0/v1/v2 + ZSO: header, index (shift, flag bit, v2 rules, monotonic, bounds, trailing bytes), per-block deflate/LZ4 (lz4 module or pure-Python decoder), alignment padding accounted, decompressed sha256, ISO child (temp file + mmap above 256 MiB, not decompressed above 8 GiB). UMD: detected by system id PSP GAME / UMD_DATA.BIN / PSP_GAME/; summary (title, disc id, version, category, region, firmware, parental level), UMD_DATA.BIN fields, SFO vs UMD id check, PSP layout with roles (BOOT.BIN zero-filled flag) | tests/test_psp.py (14) on tools/gen_psp_samples.py output: pycdlib PSP ISO; CSO v1 (shift 0 and 2), CSO v2 (deflate + LZ4), ZSO written by our own writers following maxcso's README_CSO.md, LZ4 compressor cross-checked with the lz4 module; decompressed == original ISO for all four (both lz4-module and pure-Python paths); homebrew / NPUMDIMG / PS1-classic PBPs (PS1 built on the fly from tests/samples/iso/plain.iso as MODE2 raw sectors); damaged variants (truncation, bad offsets, corrupt blocks, v2 rule violations) reported with offsets; ~300-variant fuzz (SFO 150, CSO/ZSO 75, PBP 80): 0 crashes |

| cpio / CAB / DTB / SquashFS / LZ4 frame | new 2026-11-26 14:36 MSK: cpio newc/crc/odc/binary members + children; CAB stored + MSZIP + LZX (since 2026-11-28 09:25 MSK, clean-room a2t.lzx; CFDATA checksums verified) → children (Quantum listed); LZ4 legacy frames decoded + carved (2026-11-28); DTB tree + DTS; SquashFS 4 superblock (full SquashFS row below); LZ4 frames decompressed (pure Python) | synthetic samples; cabarchive / fdt / python-lz4 cross-checks; LZX: cabextract on 30 generated + 1 real (7-Zip MSI, LZX:21) cabinet byte-identical; LZ4 legacy samples from the lz4 1.10 CLI; no real firmware image, no cpio reference tool on the box |
| SquashFS 4 (.squashfs/.sqsh/.sfs/.snap + carved) | updated 2026-11-28 08:40 MSK (src/a2t/formats/squashfs_fs.py): all tables (inode — 14 basic/extended types, directory + indexes, id, fragment, export, xattr, compressor options), full file tree (path, mode, uid/gid, mtime, size, symlink target, devices, nlink, hard links, xattrs) and file data (blocks, sparse, fragments) → children; gzip / xz / lzma / lz4 / zstd / lzo decoded (LZO via the clean-room a2t.lzo) | mksquashfs 4.6.1 samples (all compressors incl. lzo1x_999) + 400 random images (LZO included) vs unsquashfs (listing + extraction) and PySquashfsImage: 0 mismatches / 48 036 files; truncation + bit-flip fuzz: 0 crashes; no real firmware image yet |
| lzop (.lzo/.tzo + carved) | new 2026-11-28 08:40 MSK (src/a2t/formats/lzop.py + src/a2t/lzo.py): header (version, method, level, flags, OS, mode, mtime, name, header/extra-field checksums), blocks (stored / LZO1X, adler32 + crc32 verified), concatenated members, payload → child; carving signature | lzop 1.04 samples + stored-block writer; crosscheck_lzo.py vs liblzo2 (ctypes, all lzo1x_1* + 999 levels) 500 streams / 178 MB and 50 lzop CLI files: 0 mismatches; truncation + bit-flip fuzz |

## Where the q0/q1/qv formats came from

- `.q0s`, `.q1s`: github.com/q0s0id/q0idmation, crate `q0s-format` at tag v0.1.0-beta.7 (commit 28eff08):
  `q0s-format/src/parser.rs` (q0s v1 records), `model.rs`, `q1s.rs` (q1s v1, containers, versions),
  `q0s_v2.rs`, `v2.rs` (v2 body model). Local worktree: `/workspace/q0-ref`.
- `.q0v` / `.qvs`: `.qvs` is the early name of q0idmation's `.q0v` (confirmed by the author). Layout from
  `q0video/src/q0v.rs` at beta.7 (`Q0vWriter::finish`, `parse_layout`, `validate_audio_blocks`; identical in
  `/workspace/q0-ref` HEAD 28eff08 and `/workspace/q0-b7`). The magic has always been `Q0V\0` in the git history
  (no separate "QVS" magic exists), so `.qvs` files are parsed exactly like `.q0v`.
- `.qvm`: `q0vm/src/lib.rs` at beta.7 commit 28eff08 (`BYTECODE_MAGIC`/`BYTECODE_VERSION`, `Chunk::encode`/`decode`,
  `Opcode`, `op_*` operand readers, `read_named_constant`). No file extension is fixed by the crate (chunks are
  in-memory/test artefacts); a2t uses `.qvm` and sniffs `QVM\0`. Samples: `bridges/q0vmgen` compiles q0lang with
  `q0s_format::q0lang::compiler` and writes with `Chunk::encode`.
- `.qir`: `q0qir/src/lib.rs` at 28eff08 (`MAGIC`, `Bundle::encode`/`decode`, `Trailer::read`, `checksum`,
  `Manifest::problems`); written by `q0build/src/app.rs`/`builder.rs`.

## Real-file verification (2026-11-26 06:30 MSK session)

Corpus (outside the repo): /workspace/a2t-realcorpus (NOTICE lists every source URL + licence; run.sh converts all
files under ulimit -v 2 GB / timeout 60 s into /workspace/a2t-realcorpus-out). 53 files, 0 crashes, 0 timeouts.
Reference cross-checks: tools/crosscheck_pdf.py (pdftotext), tools/crosscheck_office.py (python-docx/openpyxl/
python-pptx), new tools/crosscheck_psd_gltf.py (psd-tools 1.27 / pygltflib 1.16, installed in /workspace/a2t-devvenv).
Regression copies: tests/samples/real (9 files, own NOTICE) + tests/test_real_files.py (9 tests).

| format | real files | reference | status |
|---|---|---|---|
| PDF | 12 pdf.js test PDFs (Type3, CID/Type0, embedded CMap, forms, encrypted incremental update, broken startxref, TCPDF, 22-page Word export) | pdftotext | 7/12 identical; 9655 fixed (was garbage); diffs left are glyphs with no Unicode mapping on both sides (poppler prints raw codes, we print U+FFFD + new warning) and widget text (now reported per annotation) |
| PDF (2026-11-28) | 1143 files: pdf.js test/pdfs (1105) + py-pdf/sample-files (38) | pdftotext | 793 identical after whitespace normalisation + 54 identical once annotation appearance text is added; 0 crashes / 0 hangs; remaining diffs: glyphs without any Unicode source (TAMReview g18-style names, poppler garbage too), form-field / soft-mask-group text, reading order of rotated / CAD pages |
| DOCX/XLSX/PPTX | 9 Apache POI / python-docx / python-pptx files | python-docx, openpyxl, python-pptx | all match (paragraphs, 110 cells incl. shared formulas, slide titles) |
| PSD | 8 psd-tools fixtures (8/16/32-bit, groups, text, effects, masks, vector masks) | psd-tools | all match (header, layer names, opacity, visibility, bbox, text) after vector_bounds fix |
| glTF/GLB | 7 Khronos samples (skins, morphs, animations, cameras, embedded, external .bin) | pygltflib | node/mesh/material/skin/animation/camera/accessor counts match |
| Aseprite | 7 asefile fixtures (RGBA/indexed/grayscale, old palette chunk, tags, background, cel overflow) | none (asefile PNG renders not compared) | no errors; summaries plausible |
| .blend | 6 assimp files: 2.48 (32-bit ptr), 2.52 gzip x2, 2.52, 2.71, 2.79 | none (Blender not installed) | no errors; default-scene camera transform + cube 8v/12e/6f correct; "SN" screens fixed |

Bugs found + fixed: (1) PDF Type3/subset fonts with code-named glyphs (/C41, /G2c, /g65 matching their code) decoded to
U+FFFD -> now mapped like poppler/pdf.js; (2) PDF Type3 em: Tf 0.24 + FontMatrix [1 0 0 1 0 0] made every glyph gap look
like a word break ("P ro p e rty") -> text-space em = FontMatrix x FontBBox height; (3) PDF Type0 fonts with an embedded
CMap stream reported "<Stream object at 0x...>" as encoding and ignored its codespace -> "embedded CMap <name>" + codespace;
(4) PDF pages with unmappable glyphs were silent -> per-page unmapped_glyphs + warning; (5) PDF widgets without /AP lost
their value -> annotation value (inherited /V) + appearance_text from /AP /N for widgets/FreeText/stamps;
(6) PSD shape layers have an empty pixel rect -> vector_bounds from the vector-mask path (matches psd-tools bbox);
(7) Blender < 2.80 screens (ID code "SN") were listed as "SN".

Real-file gaps: no Blender 2.8+/3.x/4.x/zstd .blend yet (assimp only has <= 2.79; Blender test-files are LFS/svn);
PDF CID TrueType without ToUnicode (TAMReview pages 2-22) -> could map via the embedded font's cmap; no real PSB,
CMYK/Lab/indexed PSD, smart-object PSD (fixture download failed); Aseprite/blend have no reference decoder;
glTF only count-checked (keyframe values not compared); no real ODF, OBJ/MTL or font files checked this session.

## Known gaps
- PDF embedded fonts (2026-11-28 04:57 MSK, commit 65e95aa; glyph maps / sweep 05:53 MSK, commits e0e308e, 983d313,
  5c9c414): predefined non-identity CMaps (UniJIS-UCS2-H, 90ms-RKSJ-H, …) have no code → CID data here, so Type 0 fonts
  using them without ToUnicode get CID records but no text guess (and /W is looked up by code); CID-keyed CFF without a
  Unicode cmap (bare CIDFontType0C) gives no Unicode (no Adobe-Japan1/GB1/CNS1/Korea1 CID → Unicode tables); per-FD
  FontMatrix only applied when all FDs share one; Unicode from glyph names is the partial table (full AGL TODO);
  TrueType nonsymbolic fonts: the (1,0) fallback uses the PDF code, not the MacRoman code of the glyph name; the program
  Unicode replaces the base-encoding text only when the PDF has no /Encoding (symbolic fonts that do carry an /Encoding
  keep the encoding's text except for U+FFFD codes); Type 3 glyph procedures are not interpreted for text (their resource
  fonts are only listed); vertical metrics (/W2, /DW2, vmtx) not compared; Type 1 (FontFile) programs and two synthetic
  CFFs using Type 2 `put` are not read by the fontTools cross-check; FontFile3 /OpenType CFF2 inside OTF falls back to the
  font converter's CFF2 gap; Length1/2/3 are only recorded, not validated. (Update 2026-11-28 07:50 MSK: predefined CJK
  CMaps, Adobe CID → Unicode and the full AGL landed in 02e0c66; the 1143-file corpus run is done.) Still open after the
  corpus: glyphs whose names carry no Unicode (g18 / uniXXXX-less subsets, TAMReview.pdf ~50k U+FFFD — only shape
  matching / OCR could help); text drawn inside soft-mask groups (ExtGState /SMask /G, issue22489) is not extracted;
  AcroForm field values / widget text not merged into page text (54 corpus files differ only by that; prefilled_f1040
  style forms); standard-14 widths assume the base face for Arial/Times aliases (Arial Black → Helvetica-Bold);
  letter-spacing heuristic is per line (mixed letter-spaced + normal runs on one line can still glue words); xref repair
  takes the last 'n g obj' occurrence (an older revision placed after the newer one would win).

- Font metrics AFM / PFM (2026-11-28 05:14 MSK, commit 824dd40): no real PFM, AMFM or ACFM file on the box (PFM layout verified on synthetic files only; the counted / uncounted kern table heuristic follows FreeType + the DDK); AMFM / ACFM blocks (axes, masters, primary fonts, conversion programs, descendents) kept as generic key/value entries, not interpreted (no blend / instance metrics); AFM 4.x CID metrics (IsCIDFont true, CH ranges) only parsed per line; PFM widths are not mapped to glyph names (Windows charset code page chars only) and AFM↔PFM pairs are not merged; a found .afm next to a .pfb is not linked to the font report (cross-check tool only); Unicode is the same partial glyph-name guess (447 of 855 URW names; full AGL is a TODO); Comment order relative to header keys not kept.

- Type 1 (2026-11-26 15:52 MSK): hint values (stem positions, hstem3/vstem3 triples) and dotsection counted, not listed;
  hint replacement is followed like fontTools (the hint subr runs), counter-control OtherSubrs 12/13 just consume their
  arguments; Multiple Master fonts (OtherSubrs 14-18 blend, WeightVector, /Blend dict) not interpreted (arguments passed back
  = first master values only by accident); CID-keyed Type 1 (CIDFontType 0, .cid / CMap resources), Type 3 / Type 42
  PostScript fonts, Mac LWFN / POST resources, synthetic fonts and cleartext-only charstrings not handled; Unicode is a
  glyph-name guess (pdf.glyph_to_unicode, no full AGL); (AFM / PFM metric files: converter since 2026-11-28 05:14 MSK, commit 824dd40);
  (PDF-embedded FontFile / FontFile3 streams routed to these converters since 2026-11-28 04:57 MSK, commit 65e95aa); `sbw` glyphs could not be
  cross-checked (fontTools ignores sbw). No real .pfa with hex eexec on the box (hex path tested on the synthetic sample).
- CFF (2026-11-26 15:24 MSK): CFF2 tables (variable fonts: blend / vsindex, VariationStore) not interpreted; Expert / ExpertSubset
  predefined charsets give gidN names; (custom Encoding tables decoded since 2026-11-28, `encoding_map`); multi-font
  FontSets: only the first font; Type 2 hint values (stem positions) counted, not listed; `random` operator unsupported
  (glyph marked damaged); (bare .cff files, Type 1 fonts and SWF DefineFont4 handled since 2026-11-26 15:52 MSK).
- WOFF2 / glyphs / carving 2 (2026-11-26 14:36 MSK): WOFF2 collections (TTC flavour, collection directory) not parsed; (CFF outlines decoded since 2026-11-26 15:24 MSK)
  CFF2 (variable, blend/vsindex) outlines not decoded; gvar variations / hinting bytecode not disassembled (instruction byte count
  only, bytes in raw glyf); glyph records for huge fonts are not capped (outline strings dropped past 20 M points). SquashFS:
  (4.x tables + file extraction done 2026-11-28 08:06 MSK; LZO images decoded since 2026-11-28 08:40 MSK); big-endian v4 (`sqsh`) handled by the code but untested (no tool makes
  it); xattrs of hard-linked files repeated per path; tree order is BFS (unsquashfs lists depth-first); no real firmware
  image tested; SquashFS 1–3 and cramfs / JFFS2 / UBI not decoded/carved. LZO / lzop (2026-11-28 08:40 MSK): lzo-rle (zram) and
  LZO1/LZO1A/LZO2A/LZO1Z… variants not decoded; lzop NRV / zlib methods and the F_H_FILTER filter not reversed (warned); no
  real-world .lzo corpus, python-lzo did not build in the dev venv (liblzo2 via ctypes + lzop CLI used instead); decoder
  is pure Python (~3–4 MB/s), so a 128 MiB lzop payload takes ~40 s; u-boot uImage LZO payloads and UBIFS/JFFS2 LZO not
  wired to the decoder yet (uImage comp=lzo done 2026-11-28 09:25 MSK). CAB: (LZX + checksums done 2026-11-28 09:25 MSK) Quantum folders not decompressed (raw), multi-cabinet spanning files not joined, LZX only up to 2^21 windows in CAB (decoder handles 2^25: LZX DELTA / WIM framing not wired).
  cpio: no reference tool here (only own samples); hard links not resolved. lzma-alone carving only for default properties
  (0x5D) and power-of-two dictionaries 64 KB–64 MB; (LZ4 legacy frames decoded + carved since 2026-11-28 09:25 MSK; legacy carving needs a decodable first block ≥ 64 bytes). No real firmware corpus.
  MSI (2026-11-28 09:35 MSK; transforms done 10:40 MSK): .msp patch payload cabinets with MS-PATCH LZX DELTA files are not
  delta-decoded; standalone transforms of non-standard tables need the base MSI (only standard schemas are known);
  cfbwrite (test tool) cannot write files > ~6.8 MB (no DIFAT); `_Validation`
  ranges not checked; sample text is ASCII only (msitools' msibuild mangles non-ASCII IDT text), codepage decoding
  covered by a unit test only; no MSI with 3-byte string refs from the wild seen yet.
  BMP/ICO (2026-11-28 09:35 MSK): CMYK / OS/2 2.x Huffman-1D and RLE24 bitmaps not decoded (header only); ICO DIB pixels
  whose AND bit is set over a non-black colour ("invert screen") become transparent in the PNG child (raw DIB kept);
  (.ani done 10:20 MSK) no real-world BMP/ICO corpus run.
  WiX Burn (2026-11-28 10:51 MSK): only cabinet containers (format 1) are decoded; WiX 4/5 bundles checked only on the
  own sample + Python 3.12.8 (WiX 3.x); detached containers / external payloads only listed (download URL); big bundles
  are slow (~90 s for 27 MB, LZX in pure Python).
  NSIS (2026-11-28 11:35 MSK): LZMA x86 BCJ filter flag and NSIS 2 Unicode ("park" fork, 0xE000.. codes) untested (no
  sample); EW_LOG (NSIS_CONFIG_LOG) builds shift the opcode table — warned, not remapped; NSIS 2 SetBrandingImage rendered
  with the NSIS 3 parameter layout; user variable / function / custom langstring names are not stored in the binary
  ($_N_, func_N, LSTR_n — same as 7-Zip); page parms only partly interpreted; $OUTDIR tracking is linear (ignores jumps);
  plug-in calls only recognised via the $PLUGINSDIR\x.dll pattern; bzip2 decoder is pure Python (~2 MB/s).
  Inno Setup (2026-11-28 13:15 MSK): setup data 6.5.0 – 7.2.0 decoded, but 7.1.1 and 7.2.0 are verified only by
  self-checks (checksums, exact block consumption, ISCC script values in tests) — no innoextract (1.9, master, PR #210,
  crazy-max fork) reads them; 7.2.0 is a preview (is-7_2_0_0) and may still change; field-level checks ran against the
  unmerged PR #210 DEBUG build only; IDs newer than 7.2.0 stay guarded (strings + checks); ISSig signatures and
  download hashes are reported, not checked (the files are downloaded at install time); ExtractArchive entries are
  reported as records (the archive is extracted at install time, not here); setup data < 5.5.0 not decoded (record layouts differ; loader + ID + blocks only);
  encrypted installers: chunks with ChunkEncrypted (ARC4 / XChaCha20) are not decrypted (warned, password needed) and
  Encryption=full 6.5+ records stay encrypted (only the encryption header, block headers and setup.e32 are read); disk-spanning installers (setup-1.bin / slices) only list file
  locations; the 5.5.7.1 / 5.4.2.1 / 5.3.10.1 "BlackBox" variants are not handled; ANSI header strings are decoded as
  cp1252 (languages / messages use their own codepage); permission entries decoded as SID + mask only; the compiled
  [Code] (ROPS bytecode) is kept as a child, not disassembled; 6.4.0 – 6.4.2 layouts follow Shared.Struct.pas but no
  such installer was tested; innoextract cannot read 6.4.2+, so 6.4.3 is verified by checksums only.
  CHM (2026-11-28 09:25 MSK): PMGI index chunks skipped (all PMGL chunks are walked instead); #WINDOWS, #IDXHDR, #TOCIDX
  (binary TOC), $FIftiMain (full-text index), $WWKeywordLinks / $WWAssociativeLinks B-trees, $OBJINST kept raw, not decoded;
  .chw / .chi companion files only as plain ITSF; ITSS-in-other-containers (.lit e-books, .its in MHT) not handled; which
  reset-interval reading is right for windows other than 64 KiB is unresolved (both tried; no real non-64K file seen);
  LZX decoding is pure Python (~5 MB/s; Python docs CHM 16 s end to end); Transform/List is truncated to 38 bytes in real
  files (reported as found). Real CHMs used came from public downloads (python.org, PuTTY, 7-Zip) into /tmp, not committed.

- BC6H / ATC / PVRTC / Sprite / skinning (2026-11-26 13:45 MSK): BC6H is clamped to [0,1] for the PNG (no tone mapping, no EXR/HDR output; the HDR range is only reported); ASTC HDR (66–71) still raw; PVRTC2 (PVRTC v2) not supported and PVRTC1 with non-power-of-two block grids is kept raw; no real BC6H / ATC / PVRTC Unity texture in the corpus (verification on random/encoded blocks only). Sprites: tight-packed tight meshes are masked by their UV triangles rather than re-rendered through the vertex mesh like UnityPy's full re-render path (UnityPy zeroes RGB of transparent texels there; we keep them); SpriteAtlas variants (is_variant, scaled copies), secondary textures and `downscaleMultiplier` are not applied; sprites whose texture lives in another file get only an `image_note`; the synthetic tt_mesh `icon` sprite has UVs inconsistent with its rotate_90 flag and is excluded from the UnityPy crosscheck. Skinning: bone names resolve only when an Avatar with m_TOS is in the same file (else hashes only); 2019+ meshes keep weights in the BlendWeight/BlendIndices vertex channels (decoded as normal channels; `m_VariableBoneCountWeights` only flagged, not expanded); no real skinned Unity mesh in the corpus; OBJ child has no skin (OBJ cannot carry it — weights are in the vertex CSV).
- ASTC / Mesh / crunch (2026-11-26 13:11 MSK): ASTC HDR (formats 66–71 and HDR void extent) and 3D ASTC not decoded; only square block sizes are registered/verified (the ones Unity uses); ASTC is ~2 µs/texel (2048² ≈ 8 s). Meshes without type trees get no heuristic decoding; (skinning, Sprite crop and SpriteAtlas done 2026-11-26 13:45 MSK — see above). No real ASTC, crunched, or type-tree-less mesh Unity asset in the corpus (all crunch/ASTC verification is on encoder-made data). Crunch: cubemap (faces > 1) and DXT3 crunch untested (no encoder output); legacy/Unity layout detection for standalone .crn relies on exact stream consumption (ETC formats are always Unity). FSB5 Vorbis → Ogg still not feasible stdlib-only (needs FMOD's setup-header table).
- Brotli / textures (2026-11-26 12:22 MSK): Brotli large-window variant and shared dictionaries (Compression Dictionary Transport "dcb"/"dcz" content-encodings) unsupported; pure decoder ~4 MB/s (native module only used for > 64 KiB inputs when installed); .br detection is extension-only (no magic) and binscan does not carve Brotli; (WOFF2 glyf/loca/hmtx transforms reversed since 2026-11-26 14:36 MSK.) Textures: DXT3/DXT5 colour blocks with c0 <= c1 decode per spec (4-colour) and so differ from AssetStudio/UnityPy; texdecode is not used for raw-texture heuristics in unknown binaries; Texture2DArray/Cubemap/Sprite atlases not cut.
- .bin/.dat part 2 (2026-11-26 11:55 MSK): Unity — files without type trees only get the Texture2D/AudioClip heuristics
  (other classes stay raw bytes per object); compressed texture format ASTC HDR still kept raw (PVRTC / ATC / BC6H decoded since 2026-11-26 13:45 MSK)
  (DXT/BC1-5/BC7/ETC/ETC2/EAC decoded since 12:22 MSK, ASTC LDR + crunch since the Mesh/ASTC session; only the first mip; >2048×2048 kept raw); MonoBehaviour without a type tree raw;
  FSB5 Vorbis can't be rebuilt into Ogg (needs FMOD setup-header CRC table), ADPCM/MPEG/ATRAC9 raw. RPG Maker — no real
  .rgss*a or MV/MZ encrypted file tested yet; MZ .ogg_/.m4a_ key recovery only via System.json. Browser — blockfile
  sparse entries (stream 2) / long keys not followed; real blockfile profile not tested; (Brotli bodies decoded since 12:22 MSK — no real
  br-encoded cache entry from a browser profile tested yet); HttpResponseInfo trailing fields after the cert chain (cert status, connection info,
  ALPN, key exchange group, vary data) kept raw; Simple Cache real index (index-dir/the-real-index) not decoded; Firefox cache2
  hash chunks not verified. PSP — savedata not decrypted (needs KIRK keys / game key), SAVEDATA_FILE_LIST layout assumed
  (13-byte names + 16-byte hash), PSAR header layout partly guessed, PSAR entries not extracted.
- Unknown binary / .dat family (2026-11-26 11:09 MSK): carving has no (LZMA-alone, LZ4 frame, CAB, cpio, squashfs 4, device tree: done 2026-11-26 14:36 MSK) ARJ,
  cramfs/JFFS2/UBI, TIFF/WebP-in-RIFF special handling, Mach-O, DEX at offset; FLAC / OLE2 /
  RAR / q0 magics length "to-next"; PE length ignores overlay/certificate table; MP3 without ID3 not carved; only
  MPEG-1 L3 frames walked. Autocorrelation only on one 16 KiB sample, lags ≤256. No DXT/ETC texture detection, no
  8-bit/float PCM. regf: no transaction-log (.LOG1/.LOG2) replay, sk security descriptors not decoded, deleted keys
  only kept raw (not parsed), no REG_RESOURCE_LIST decoding. Unity serialized files: object table/type trees/objects not
  decoded (header only); .resS/.resource streams raw; UnityWeb/UnityRaw (old) bundles not supported. Godot: encrypted
  packs need the key; .pck embedded at the end of an .exe not detected. GameMaker: chunks other than GEN8/STRG/TXTR raw
  (no CODE/VARI/FUNC disassembly, no SPRT/TPAG mapping). Not done from the priority list: Firefox/Chrome .dat, RPG Maker
  (.rgssad/.rgss3a/.rvdata2), PSP .bin pieces (EBOOT pieces), DOS .COM only a hint (no disassembly).

- XLSB / TNEF (2026-11-26 10:45 MSK): .xlsb not decoded beyond raw records (record-type histogram kept per part):
  pivot caches/tables, conditional formats, data validation, sparklines, VBA (vbaProject.bin kept raw), chart contents
  (charts are XML parts), PtgElf*/PtgSxName only named minimally, external-link (externalLink*.bin) defined names; real
  files only from POI/calamine test data (no Excel 365-authored corpus). TNEF: checksum errors only warned (no strict
  mode), OLE-object attachments kept raw beyond the class id, no calendar/meeting semantics (IPM.Microsoft Schedule.*
  attributes listed but not interpreted), legacy attachment rendering (attAttachRenddata) only decoded to basic fields.
- 3D interchange (2026-11-26 10:08 MSK): FBX — binary 6.x files only exercised through the shared 32-bit record path
  (no real 6.x binary sample), ASCII FBX has no independent reference reader, encrypted FBX (EncryptionType != 0) not
  handled, Model/Geometry semantics do not evaluate transforms (no world matrices, pivots/pre-rotation only listed),
  layer-element values (normals/UVs/colours) are counted, not checked against mapping modes, NurbsCurve/Line/
  Shape-specific semantics minimal, AnimationCurve tangents/weights (KeyAttrDataFloat) not decoded, blend-shape
  channel -> shape geometry not resolved into a table, Definitions PropertyTemplate defaults not merged into objects;
  embedded TGA media become generic children (no TGA converter). STL — colour per facet only reported as counts
  (no per-material grouping), Materialise COLOR/MATERIAL header partly; signed volume only meaningful for closed
  meshes (reported via topology.closed). PLY — tristrips / material / edge elements decoded generically only;
  ascii elements beyond the inline budget refer to the text blob instead of their own byte range. COLLADA — only
  profile_COMMON effects interpreted (GLSL/CG/other profiles listed), kinematics/physics libraries counted only,
  skin weights / morph weights not tabulated, animation output values not listed (keyframes + time range only),
  .zae handled as a plain ZIP (manifest not followed). 3DS — viewport/background/fog/atmosphere chunks kept as raw
  or summarised, track TCB values skipped, .prj/.mli variants not tested; no reference cross-check. None of these
  formats were checked on large production files (all real files are small assimp test models).
- Encryption (2026-11-26 09:50 MSK): not done — CryptoAPI encrypted summary stream ("encryption" stream with
  encrypted \x05SummaryInformation / DocumentSummaryInformation; kept raw), Word XOR obfuscation (fObfuscated; reported),
  embedded ObjectPool / MBD storages of encrypted files (not decrypted), no password guessing beyond the defaults.
  (2026-11-26 09:35 MSK: ECMA-376 OOXML encryption done.) OOXML: certificate-only key encryptors (no password encryptor -> reported
  unsupported), non-AES Agile ciphers (RC2/DES/3DES), RC4 CryptoAPI-encrypted OOXML (rare; reported unsupported),
  (encrypted .xlsb now converted, 2026-11-26 10:45 MSK) DRM/IRM-protected (DRMEncryptedDataSpace)
  files only reported. Pure-Python AES ~1 MB/s (a 50 MB encrypted file takes ~1 min without `cryptography`).
  PDF: public-key (/Adobe.PubSec) and other security handlers, SASLprep normalisation of R6 passwords (UTF-8 as
  typed), per-stream /Crypt filters naming a non-default filter. Real
  files without known passwords stay locked (51832.xls, PasswordProtected.doc).
- Legacy Office (.doc/.xls/.ppt, 2026-11-26 08:54 MSK): not decoded (kept raw): encrypted files with unknown passwords (decryption added 09:50),
  Word 2 and pre-OLE BIFF2–4 .xls (go to generic), (.xlsb done 10:45 MSK), fast-saved Word (complex) files beyond the piece table,
  revision marks/ATRD details, drawing-object geometry, PPT StyleTextPropAtom (bullets/levels), animations, tables as
  structure in .ppt, VBA projects. Known differences: external-book refs print the file name (`[Book2.xls]Sheet1!A1`
  as Excel shows it); formulas keep stored error constants (`IF(FALSE,#VALUE!,1)`) where LibreOffice prints blanks;
  .ppt notes/text of superseded incremental edits are ignored on purpose (only the newest persist objects count);
  real corpus is Apache POI test data in /workspace/a2t-realcorpus/office-legacy (not in the repo).
- Documents & mail (2026-11-26): verified on synthetic + library-generated files only (no real Outlook/Thunderbird/
  Apple Mail exports, Word RTF or retail EPUBs on the box). Not decoded: (TNEF done 2026-11-26 10:45 MSK)
  S/MIME and PGP (signatures/encrypted parts kept raw), CSS (no converter; kept as text),
  .pst/.ost. MSG: named-property names only for the bundled GUID table, OLE attachment storages other than
  Ole10Native just listed + streams as children, no appointment/contact/task-specific field model. RTF: no list
  numbering from \listtable/\listoverride (bullets/numbers taken from \pntext/\listtext), no table cell widths/
  merges, annotations/comments not modelled. EPUB: no media overlays (SMIL), no fixed-layout/rendition semantics,
  DRM (Adobe ADEPT/LCP-encrypted resources) only reported. EPUB sniff is 1.2 when the `mimetype` signature is present
  (deliberately above the zip score).
- Office: verified on synthetic + library-generated files only (no real Word/Excel/PowerPoint/LibreOffice-authored documents on the box). Not done: legacy binary .doc/.xls/.ppt (still OLE2 generic), DOCX fields (TOC/PAGE/REF as fields; only their result text), text boxes inside drawings (wps:txbx) and SmartArt text, numbering text with lvlText patterns/start values (Markdown uses 1./- counters), section-level header/footer mapping (first/even), style inheritance for run formatting (only direct formatting); XLSX conditional formats, data validation, pivot tables, tables (ListObjects), sparklines, rich text formatting in cells, locale-specific built-in formats 27-36/50-58 rendered as ISO dates, fractions/`?` formats approximated, A1-shift of shared formulas does not handle ranges with sheet prefixes containing quotes perfectly; PPTX: placeholder text inherited from layouts, SmartArt, animation/timings, section list; ODS hidden sheets via automatic table styles (`table:display` in a style, as LibreOffice writes) not resolved yet, ODF styles (bold/italic via automatic text styles) not mapped; OOXML strict namespace handled by local names but not tested on a real strict file; encrypted OOXML (CFB EncryptedPackage) is still the CFB converter.
- PDF: verified only on synthetic files + pdftotext. Not done: standard-14 font metrics (widths fall back to 500/1000 when /Widths is missing -> word-gap heuristics weaker), predefined CJK CMaps without ToUnicode (codes shown as U+FFFD), embedded CMap streams for Type0 /Encoding, (R5/R6 AES-256 + passwords done 09:35 MSK) public-key/other security handlers, Type3 glyph procedures, tagged-PDF structure tree / marked-content reading order, multi-column layout analysis (lines are global per page), vertical writing, JBIG2/CCITT/JPX image decoding (raw kept; only JPEG goes to a child), image pixel previews for Flate images, XFA forms content, JavaScript names tree, signatures detail, superseded objects that lived in object streams of older revisions, linearization hints, structure-aware PDF mutator.
- PSD/PSB: verified only on synthetic files (no real Photoshop/Krita/Clip Studio/Aseprite-exported PSDs on the box). Not decoded yet: EngineData as a structured tree (only its strings), style runs/fonts of text layers, `lrFX` (pre-CS effects), `Patt` pattern pixels, `Txt2`, `FMsk`/`FEid` filter data, `Anno` annotations, path resources 2000-2997 as point lists (raw kept), IPTC 1028 records (raw kept), slices 1050 (raw); layer pixels are not alpha-composited by us (we preview each layer + the file's own merged image); LAB previews use L only; no structure-aware PSD mutator in tools/structfuzz.py.
- Hostile XFL: only the first 20000 library `<Include>`s are kept (budget note); duplicate includes reference the first parse instead of being re-listed in full. Structured fuzzing has covered only 2 seeds on samples and 1/15 of fla-corpus so far.
- ISO 9660 / UDF: verified only on pycdlib-generated images (no real CD/DVD/BD images on the box). zisofs (ZF) files are
  reported, not decompressed; HFS/HFS+ hybrid partitions and multisession (later sessions) are not decoded; UDF metadata
  partitions (UDF 2.50+ type-2 maps, i.e. most Blu-ray discs), VAT (packet-written CD-R) and sparable maps are reported but
  not followed; UDF named streams / extended attributes are not decoded.
- PSP: cross-checked on one real retail UMD CSO (CISO v1 with header_size 0, 403 MiB
  compressed / 451 MiB image): detection, PARAM.SFO, UMD_DATA.BIN (hyphenated vs unhyphenated DISC_ID match), CSO
  decompress sha256 vs independent inflater, ISO tree, ~PSP EBOOT/PRX headers, zero-filled BOOT.BIN, empty UPDATE
  stubs, and SND0.AT3 as ATRAC3plus all matched; no official PS1-classic EBOOT or PSN PBP on the box yet. ~PSP / PRX
  payloads, NPUMDIMG and official (encrypted) PSAR contents are not decrypted (needs KIRK/PGD keys); UMD_DATA.BIN fields
  2-3 and the PSISOIMG header beyond the disc id are only partly understood (strings listed, bytes kept raw); ATTRIBUTE
  bit names come from the PS3 wiki; ICON1.PMF (PSMF) is still only detected as a generic/unknown child; DAX and JSO
  compressed images and the PSTITLEIMG unknown fields (0x28C-0x3D0) are not decoded; CD-DA tracks after a PS1 image
  are not split out; .cso images over 8 GiB are indexed but not decompressed.
- iOS (IPA / Mach-O / mobileprovision): verified only on synthetic samples built by tools/gen_ipa_sample.py (no real iOS
  files on the box; no Mach-O linker). Chained-fixup page chains are summarised (header, segments, imports), not walked;
  rebase opcodes counted, not decoded; CMS signatures are parsed, not cryptographically verified; ObjC/Swift metadata not
  decoded (C-string sections are listed); bplist15/16/01 rejected (raw kept).
- q0: native (bridge-free) q1s v2+ decoding is complete for everything the crate writes (no `Unported` left, 2026-11-26). Not ported: `wire::read_model_raw` validation (Model envelopes pass through as b64, equal for crate-written files), `motion_tween::recover_legacy_pivots` for v<42, `validate(&project)` (errors only), particles `read_first_layout` / lighting-absent v41 path and non-empty audio_clips have no sample.
  `.q7s` themes and `.q0build` profiles: done in src/a2t/formats/q7s.py (2026-11-25), see TODO #1.
  `.qx`/`.q0ex` plugins are q0ex source text (like .q0l: no converter). QIR: `.qir` files by name; any other
  file (e.g. a bundle appended to an exe/AppImage) is detected by its trailer (no `-f qir` needed).
- QVM: disassembly is a linear sweep (correct for compiler output; hand-crafted data hidden behind jumps is shown as
  instructions anyway).
- q0v: frame pixels are decoded within a 12 Mpixel budget per file (beyond that: offset, length, sha256 only).
- SWF: (DefineFont4 CFF → font child with outlines since 2026-11-26 15:52 MSK) AVM1 pseudocode leaves marked `/* unhandled */`: unstructured jumps (emitted as goto Lnnn), stack underflow / leftover stack in odd compiler output (16+6 scripts in the Gnash stack-dump tests), conditional expressions that change stack depth (1), Enumerate not in the compiler's loop shape (2, stack-dump tests); for..in, ifFrameLoaded (WaitForFrame/2) and bare GotoFrame/GotoLabel are rebuilt (2026-11-26 03:10 MSK; for..in `break` inside the loop is rendered as a plain jump to the loop exit and not verified against leftover enumerated names); AVM2 pseudocode (05:02 MSK) leaves 9/3558 corpus bodies partial: unstructured jumps (8 marks), `with` blocks marked not rebuilt (4), hasnext2 loops that reuse register 0 (`leftover stack`, 2), loop condition with statements (1); source-shaped `switch` (ASC compare chain + lookupswitch) is NOT rebuilt — the corpus has no such site (all 22 lookupswitches are try/finally dispatch), other lookupswitch shapes stay `/* unhandled: opcode lookupswitch */`; finally only recognised in the single-case ASC shape (finally with `return` inside, i.e. several cases, stays unhandled); conditions inside `if (...)` use precedence but unknown-origin values fall back to the text heuristic; AVM1: no `switch` rebuild (compare chain shows as if/else-if), AVM1 expression parentheses unchanged; `dup` duplicates the expression text (side effects can appear twice); `callmethod`/`callstatic` print `method#N`; activation slot names only for the method's own activation (outer closures print `.slotN`). Video frames go to an FLV child (codec bitstreams themselves not decoded; screen-video key flags assumed: first frame key); codec 7 (AVC) VideoFrames are not re-wrapped.
- Video: codec bitstreams are not decoded (no H.264 SPS parse for dimensions beyond the container; frames are offset+size only). MP4 `meta` inside non-ilst places and HEIF item boxes (iloc/iinf) are kept raw; QuickTime `cmov` compressed movie header is not inflated. FLV AMF3 script data is kept raw. AVI: OpenDML verified only on a synthetic file (ffmpeg writes it only past 1 GB); AVIX continuation RIFFs are reported as trailing RIFF bytes by the RIFF walk. MKV: laced blocks counted as one block; EBML Void/unknown IDs kept as blobs.
- FLP: event ids 31, 35–40, 157, 158 have no known meaning (kept raw with id); FL 21+ playlist/automation
  details beyond PyFLP knowledge; plugin state of 3rd-party VSTs is a raw blob (by nature).
- FLA binary: tween type/easing NOT decoded — blocked on samples: every one of the 89 corpus keyframes has the same
  constants (frame_188 1536/9728, frame_238 1/0, frame_244 0x3FFFFFFF, frame_248 0xFFFF, all other raw fields 0), i.e. no
  corpus binary FLA contains a motion/shape tween; values stay in `raw_fields`. The 3 schema-0 "suspect" frames of the last
  session are FIXED (2026-11-26) and the cause was not the CPicShape body: (1) get_instance_at_depth Page 1: the CPicSprite
  tail skip jumped to the first null+INT_MIN marker, which was inside the header of the following sibling CPicText, so both
  texts vanished and the frame read garbage (now: resync stops at the sibling tag); (2) BoundsChild8 (bounds_6/7): the frame
  holds a CPicSwf (v2 component instance), a class the decoder did not know, so the whole tree stopped at it. Still
  heuristic: CPicSprite / CPicButton / CPicSwf tails (and one MX layer tail) are skipped to the next tag/end marker —
  6520 bytes in 17 ranges, listed in `object_end_check.undecoded_ranges`; CPicSymbol field_90 (u8 marker + 4 u16) reading
  is suspicious (values 256/0/256/0); CPicText run fields between the flags and the text other than size/font/colour/line
  spacing are zero in the corpus (names from the decompile, order unverified; run schema 11 and text schema 14+ unseen;
  multiline master run unverified); CPicText `text_post_str_2` meaning unknown ("1|2|3|4" in edittext_margins); layer
  schema 12 unseen. MX `format_type 2` (button symbol frames) reads no script. Label vs comment vs anchor not distinguished
  (no corpus file has a label); sound path unverified on real data (no corpus FLA has a CMediaSound); scripts outside
  frames still found by string heuristics. The exact check proves tag boundaries, not field semantics: a mis-read that
  happens to land on 00 00 inside zero padding would still pass.
- FLA XFL: `cubics` edge attribute kept raw (not decoded); bin/*.dat sound data not parsed; video .dat layout measured on ONE sample (H.263, 4 frames): header bytes 0-4/13-28/45-75, per-frame u32 fields (1, 5/4) and the tail are kept raw; other codecs (VP6, screen) unverified — the decoder only accepts a self-consistent index;
  embedded SWFs (bin/*.swf) only sniffed.
- QVS: expressions are kept as text (no expression AST); WHEN/UNLESS conditional prefixes kept raw.
- Android: verified only on the synthetic sample (no real APK, no aapt2/apksigner/dexdump cross-check). AAB manifests
  (protobuf, base/manifest/AndroidManifest.xml) and resources.pb are not decoded; signing-block signatures and v1
  signatures are not cryptographically verified (structure + digests listed only); APK v4 (.idsig) not handled;
  arsc bag item names are raw ids (not resolved to attr names), overlayable/library/staged-alias chunks only skipped;
  DEX: no bytecode disassembly, annotations/static values/debug info not decoded, hiddenapi/compact-dex (cdex) not
  handled; manifest @refs resolved to the default config only (other configs listed in the arsc child).
- Robustness: fuzzing covers samples under tests/samples (+ extra dirs via --dir); no coverage-guided fuzzing, no stateful/huge-size mutations (memory bombs are only bounded for SWF zlib/AVM1 decompiler step budget). Converters that still rely on the registry fallback (generic dump + traceback) instead of partial results are not known on the sample set, but new formats must be re-run through the harness.
- MIDI: mido drops the delta of unknown meta events and rejects unknown chunks / F7 escapes as sysex (harness works around it); SMF text charset is a guess (utf-8 -> shift_jis -> cp1251 -> cp1252, latin-1 reading kept alongside); only 5 real-ish MIDI files exist on the box (4 generated + RMI) — realistic coverage comes from the 2000-file mido corpus.
- FLP: PyFLP can build models for only 2 box samples (FL 20.8.4.flp, multi-channel.flp); PyFLP drops plugins from insert slots it cannot attribute (a2t keeps them: 2 inserts in FL 20.8.4.flp) and normalises bool bytes (0x03 -> 0x01; a2t keeps the file byte).

## Prioritized TODO (next sessions)

- WebP follow-ups (from 2026-11-28 20:10 MSK): (VP8 lossy pixel decode + ALPH alpha planes DONE 22:37 MSK, pixel-exact with libwebp; animation compositing DONE 22:44 MSK; Google gallery check + VP8 LUT speed-up DONE 22:58 MSK); VP8L speed (pure Python, budget 4 MP); child PNGs are re-decoded by the png converter (a third of the time on animations).
- (JPEG pixels, 2026-11-28 23:56 MSK) next: (libjpeg's block smoothing for incomplete progressive files DONE 2026-11-29 01:50 MSK); speed (pure
  Python ~1 s / MP, budget 2.1 MP; 1/8 DC preview for bigger ones DONE 00:04 MSK — libjpeg's 2x2 chroma IDCT would make
  it exact for subsampled files; (Exif thumbnail as a fallback preview DONE 2026-11-29 00:42 MSK; MPF / appended images as children DONE 00:50 MSK)); (arithmetic
  coding SOF9 / SOF10 DONE 2026-11-29 02:29 MSK — next: QM decoder speed, ~2.5 s / MP); (12-bit DCT JPEGs DONE 2026-11-29 02:47 MSK — next: (12-bit
  JPEG-in-TIFF DONE 2026-11-29 03:25 MSK), libjpeg's 2x2 chroma IDCT for the DC preview); (lossless SOF3 DONE 02:29 MSK, also DNG tiles — next: SOF11 arithmetic lossless has no libjpeg reference;
  (real camera DNG check vs rawpy DONE 2026-11-29 03:31 MSK: 5 DNGs identical, linearization tables applied — next: BlackLevel / WhiteLevel / ActiveArea, CFA pattern names));
  (Exif orientation applied to the preview DONE 2026-11-29 00:45 MSK, TIFF too).
- (TIFF, 2026-11-28 19:35 MSK) next (tiled path verified 2026-11-28 19:50 MSK; 16-bit / float samples, planar
  configuration 2, CMYK DONE 23:35 MSK; CCITT G3/G4 fax + zstd DONE 23:43 MSK; JPEG-in-TIFF (7) DONE 23:56 MSK): (uncompressed / LZW / Deflate YCbCr DONE 2026-11-29 03:25 MSK, libtiff-identical), CIELab, old-style JPEG (6) strip data without JPEGInterchangeFormat (the interchange-format case DONE 2026-11-29 00:42 MSK),
  (DNG lossless JPEG (CFA raws → stats of the mosaic) DONE 2026-11-29 02:29 MSK), WebP-in-TIFF (50001), CCITT uncompressed-mode extension; MakerNote decoding (Nikon / Canon / Sony); real camera DNG /
  NEF / CR2 cross-check vs exiftool / rawpy; carve TIFF inside unknown binaries.
- (Archives, 2026-11-28 17:58 MSK; 7z / encrypted ZIP / RAR done this session) next: (RAR 1.5 – 4.x decompression,
  RAR 3.x / 4.x AES-128, RAR 1.5 / 2.0 ciphers and RAR 1.5 – 4.x comments DONE by 21:31 MSK; RAR 5 samples from RAR
  7.12 + unrar cross-check + big-file speed check DONE 21:41 MSK) RAR 7 large-dictionary
  algorithm (version 1: 80 distance codes); RAR 1.3 cipher / pre-1.5 archives; recovery-record details; (PPMd H for 7z folders DONE 2026-11-28 18:42 MSK; ZIP method 98 PPMd I DONE 2026-11-29 01:37 MSK — next: a WinZip-made PPMd sample, PPMd8 speed); a big-file speed
  check of BCJ2; no sample uses the RAR 5 E8E9 filter; ZIP: PKWARE strong encryption stays
  unsupported; (multi-volume ZIP .z01 joined 21:50 MSK, raw `.zip.001` splits 21:57 MSK).
- (Inno Setup, 2026-11-28 13:15 MSK) next: re-check 7.2.0 when it leaves preview (new tag -> diff Shared.Struct.pas,
  add the ID to NEW_DECODED, `gen_inno_samples.py --iscc`); cross-check 7.1.1+ field by field once an innoextract
  reads them; (XChaCha20 6.4+ decryption with --password DONE 15:38 MSK, ARC4 4.2 – 6.3 DONE 15:45 MSK); (ROPS / IFPS disassembly of the compiled [Code] DONE 15:55 MSK: `ifps` converter; next: reconstruct structured Pascal (if / while / case) from the jump patterns, name locals from Inno's debug info when present); (setup-1.bin / disk slices next to the exe DONE 16:04 MSK); (pre-5.5 layouts 4.2.2 – 5.4 DONE 16:46 MSK, 9f4deff; 1.x – 4.1 still guarded: no samples to verify);
  more third-party Inno installers in the cross-check (Git for Windows, KeePass, WinSCP done 15:10 MSK).
- (NSIS, 2026-11-28 11:35 MSK) next: an LZMA+BCJ and an NSIS 2 Unicode sample (needs those makensis builds), EW_LOG
  opcode remap, NSIS 2 SetBrandingImage layout, follow jumps for $OUTDIR, more real installers (Firefox/7-Zip/Python
  launchers), (plug-in calls already listed as `System::Call` etc. — checked 16:00 MSK), faster bzip2; then Inno Setup and InstallShield.
- (MSI + BMP/ICO, 2026-11-28 09:35 MSK; transforms, .ani, ICO carving, PE icons done 10:08–10:40 MSK) next: MS-PATCH
  LZX DELTA payloads in .msp cabinets (a2t.lzx already has the 2^25 window; needs reference-data seeding); CMYK / RLE24 /
  Huffman-1D bitmaps; real-world BMP/ICO corpus run; WiX Burn: more real bundles (WiX 4/5, VC++ redist, dotnet
  installers), non-cabinet containers, speed of big LZX containers; other installers (NSIS, Inno Setup, InstallShield).
- (CHM + LZX, 2026-11-28 09:25 MSK — new `chm` converter + clean-room `a2t.lzx`, commits 00a59ee, 1598f32) next: other
  LZX users — WIM images (LZX with 32 KiB chunk tables; also XPRESS / LZMS), XNA .xnb (LZX-compressed game assets),
  Exchange .oab, MS-PATCH LZX DELTA (.msp/.psf deltas); CHM: decode #WINDOWS (window definitions), #TOCIDX binary TOC
  (for CHMs without .hhc), $WWKeywordLinks (binary index when .hhk is absent), $FIftiMain word list; .lit (Microsoft
  Reader, ITOL/ITLS container with LZX); a CHM with a non-64 KiB window to settle the reset-interval reading; CAB
  Quantum decompressor; speed (LZX ~5 MB/s pure Python).
- (Type 1 fonts, 2026-11-26 15:52 MSK; Type 1 .pfb/.pfa/.t1, bare .cff, SWF DefineFont4 → font child DONE — commits 5397a42,
  a05bae3) next: PDF FontFile / FontFile2 / FontFile3 streams → the font converters as children (outlines for embedded fonts,
  glyph-name → code maps for text extraction) — PARTLY DONE 2026-11-28 04:57 MSK (commit 65e95aa: children, dedupe, warnings,
  Type 1 / CFF built-in encodings recorded + used as base encoding); remaining: TrueType symbolic fonts (embedded cmap
  (3,0)/(1,0) + post names → code map / text), CID fonts (CIDToGIDMap / CFF charset → per-CID glyph records, Unicode
  fallback from the program), fonts in unused resources / AcroForm /DR / Type 3 resources, PDF widths vs program advances,
  a real-world PDF corpus run — DONE 2026-11-28 05:53 MSK except the corpus run (commits e0e308e, 983d313, 5c9c414:
  TrueType symbolic code maps + text, CIDToGIDMap / CFF charset per-CID records + program Unicode fallback, /Widths + /W
  vs program advances, unused / AcroForm /DR / Type 3 resource fonts swept; remaining: predefined CJK CMaps (code → CID)
  + Adobe CID → Unicode tables for bare CID CFF, Type 3 glyph procedures as text, /W2 vertical metrics, a big real-world
  PDF corpus run — corpus run + CJK CMaps + CID tables DONE 2026-11-28 06:24 MSK (02e0c66); standard-14 widths, xref
  repair, crypt filters DONE 07:50 MSK (343b6cf … 90afe6b); next: soft-mask group text (issue22489), optional
  AcroForm values merged into page text (flag), Type 3 glyph procedures as text, /W2, a second corpus (arXiv LaTeX,
  Word / LibreOffice exports, scanned) to tune the word-gap thresholds on non-test files); (AFM / PFM metrics converter + cross-check AFM widths/bboxes against the Type 1
  outlines on the URW .afm files DONE 2026-11-28 05:14 MSK, commit 824dd40; follow-ups: real PFM / AMFM / ACFM corpus, AMFM
  blend interpretation, link .afm/.pfm to the sibling font report), CID-keyed Type 1 + Multiple Master blend at the default instance, full AGL glyph-name →
  Unicode table (generated data module), stem positions listed per glyph (Type 1 + CFF).
- (CFF outlines, 2026-11-26 15:24 MSK; CFF Type 2 charstrings DONE — commit e622303) next: CFF2 variable outlines (blend at default
  + per-instance via fvar/avar, VariationStore), (Type 1 fonts, bare .cff files, SWF DefineFont4 → fonts_cff done 2026-11-26
  15:52 MSK), WOFF2 collections, gvar deltas + TrueType bytecode disassembly.
- (WOFF2 glyf/loca + carving 2, 2026-11-26 14:36 MSK; WOFF2 glyf/loca/hmtx reversal, TrueType glyphs, SquashFS/cpio/CAB/lzma-alone/LZ4/DTB
  carving + converters DONE — commits ccbb4cf, 6991f9b) next: (CFF charstring outlines done 2026-11-26 15:24 MSK, commit e622303; CFF2 open)
  WOFF2 collections, gvar deltas + TrueType bytecode disassembly; (SquashFS 4 directory/inode tables + file extraction
  (gzip/xz/lzma/lz4/zstd) DONE 2026-11-28 08:06 MSK, commit 2b29e8a; pure-Python LZO1X + lzop converter DONE 2026-11-28 08:40 MSK, commit
  775bf1b; remaining: SquashFS 1–3; next LZO uses: u-boot uImage comp=lzo payloads, lzo-rle, Linux kernel lzo-compressed
  bzImage/initramfs), cramfs / UBI / JFFS2; (CAB LZX decompressor + CAB checksums + LZ4 legacy frames DONE
  2026-11-28 09:25 MSK, commits 00a59ee, b358a39, d402126) CAB Quantum; real firmware corpus (OpenWrt sysupgrade,
  initramfs cpio.gz, Android vendor_boot / dtbo.img).
- (Unity follow-ups 2, 2026-11-26 13:45 MSK; BC6H / ATC / PVRTC, Sprite crop + SpriteAtlas, skinned Mesh DONE — commits 0223b22, 8362ff2, 1a51b99)
  next: a real Unity corpus with BC6H / ATC / PVRTC / ASTC / crunched textures, skinned meshes and tight-packed atlases; ASTC HDR
  decoder (+ optional HDR output for BC6H, e.g. Radiance .hdr child, stdlib-friendly); PVRTC2; full mesh re-render for
  tight sprites (pixel-exact with UnityPy's path); SpriteAtlas variants / secondary textures; Texture2DArray / Cubemap faces;
  heuristic Mesh decoding for type-tree-less files; (WOFF2 glyf/loca transform reversal done 2026-11-26 14:36 MSK, commit ccbb4cf).
- (ASTC / Mesh / crunch, 2026-11-26 13:11 MSK; ASTC, Unity Mesh/Sprite, crunch DONE — commits 71c0d5b, 6f11c97, f5f7b46) next: a real
  Unity corpus with ASTC / crunched / DXT / BC7 textures and type-tree-less meshes; Sprite crop → PNG (rect + rotation/tight
  mesh) and SpriteAtlas; skinned mesh data (bone weights, bind poses, blend shapes) in the OBJ/CSV children; PVRTC / ATC /
  BC6H decoders (all four done in the follow-ups 2 session); ASTC HDR decoder; WOFF2 glyf/loca transform reversal; Simple Cache the-real-index + HttpResponseInfo tail fields;
  FSB5 Vorbis → Ogg only if a stdlib-friendly setup-header source appears.
- (bin/dat part 2, 2026-11-26 11:55 MSK) (Brotli decoder + DXT/BC1-5/BC7/ETC/ETC2/EAC texture decoders done 12:22 MSK,
  commits b5b9ad9, fb8e660); next: (ASTC + crunch decoders, Unity Mesh/Sprite done — see above) WOFF2 glyf/loca transform reversal, a real
  br-encoded browser cache entry + real DXT/BC7 Unity textures as corpus; FSB5 Vorbis → Ogg rebuild; Simple Cache the-real-index + HttpResponseInfo tail fields;
  real .rgss3a / MV / MZ samples and a real Firefox profile (sessionstore + cache2) as corpus; PSAR entry table.
- (bin/dat, 2026-11-26 11:09 MSK) Unity serialized-file object table + type trees (UnityPy cross-check) and Texture2D /
  TextAsset / AudioClip extraction; regf transaction-log replay + sk decoding + deleted-cell recovery and a
  python-registry/regipy cross-check on real hives; RPG Maker archives (.rgssad/.rgss2a/.rgss3a XOR stream, .rvdata2
  Marshal); GameMaker CODE/FUNC/VARI + SPRT/TPAG; carving: (squashfs 4 / device-tree / LZMA-alone / LZ4 frame / CAB / cpio done 2026-11-26 14:36 MSK, commit 6991f9b) cramfs/UBI,
  PE overlay; real firmware (OpenWrt sysupgrade, Android factory images) as a corpus.
- (xlsb/tnef, 2026-11-26 10:45 MSK) .xlsb pivot caches + conditional formats + data validation; externalLink*.bin names;
  Excel-365-authored .xlsb corpus (dynamic arrays, LAMBDA, threaded comments); TNEF calendar items (meeting requests)
  and real winmail.dat from Exchange/Outlook beyond POI samples.
- (encryption, 2026-11-26 09:50 MSK; OOXML + PDF passwords done 2026-11-26 09:35 MSK) CryptoAPI encrypted summary stream →
  properties; Word XOR obfuscation (method 2); decrypt embedded storages; (.xlsb converter done 10:45 MSK);
  real encrypted files authored by Word/Excel 2010-365 + LibreOffice (only POI samples so far); real
  AES-256 PDFs from Acrobat/Word export (only pypdf-made fixtures so far); faster pure-Python AES if large encrypted
  files without `cryptography` matter.
- (legacy Office, 2026-11-26 08:54 MSK) (RC4/CryptoAPI/XOR decryption done 09:50 MSK) BIFF2–5 standalone (non-OLE) .xls + Word 2 .doc; (.xlsb done 10:45 MSK); PPT text
  styles (StyleTextPropAtom → bullets/levels/bold), tables as grids, slide layouts/master inheritance; .doc revision
  marks + form fields + SDTs; Word 95 "Bug51944"-style wIdent 0xA699 files; Visio .vsd / Publisher .pub / Project .mpp
  text; real corpus beyond POI test data (Office 97–2003 originals, Google/LibreOffice exports, Cyrillic .doc).
- (documents & mail, 2026-11-26) real-file verification (Outlook .msg with calendar/contact items, Thunderbird mbox,
  Word-saved RTF, retail/Calibre EPUBs); (TNEF decoder done 10:45 MSK); RTF \listtable
  numbering + table cell geometry; (legacy .doc/.xls/.ppt done 2026-11-26 08:54 MSK); CSS converter (rules/
  selectors summary); .pst/.ost reader.
- (real-file, 2026-11-26) PDF: unmapped CID TrueType glyphs -> embedded font cmap reverse map (TAMReview.pdf);
  fetch real Blender 2.8+/4.x (zstd) files; real PSB/CMYK/smart-object PSDs; glTF keyframe-value cross-check with
  pygltflib; Aseprite composite vs asefile PNG renders; real ODF/OBJ/font files; Subsurf levels in blend modifiers.

1. (done: QVM bytecode, QIR bundles — tests/test_qvm.py; `.q7s` themes + `.q0build` profiles in
   src/a2t/formats/q7s.py — every field of editor settings.rs `Theme` (+ ThemeGradients/CursorColors) and player
   theme.rs `Theme`, set/default state, hex+rgba, unknown keys, read_q7s checks (magic/kind/version, backdrop ext,
   base64, 64 MiB limit, image decodes -> image child), separate editor/player validity; Profile with serde
   defaults, type errors as Profile::load would, file stems via Target::slug, Manifest::problems. q7s wins over JSON
   only on magic "q7s"+kind "theme" or .q7s ext. QIR found by trailer on any name via registry `sniff_tail(tail,
   size, path)` hook (last 64 bytes). Samples hand-made to the Rust structs (q0editor/q0build need egui, no
   bridge); tests/test_q7s.py; suite 211 passed).
   Skip .q0l/.q0lang and .qx/.q0ex: plain code.
2. (done: MP3/Ogg/FLAC; MP4/MOV/M4A/3GP, FLV, AVI/OpenDML, MKV/WebM in src/a2t/formats/video.py) — (done 2026-11-26: XFL video .dat + SWF VideoFrame streams -> FLV children) next media: binary-FLA video Media streams (no corpus sample), H.264 SPS parse; walk AVIX continuation RIFFs; MKV BlockGroup lacing frame split, Chapters/Attachments as children.
3. SWF polish: (done 2026-11-26 02:40 MSK: font glyph SVG paths, AVM1 decompile-to-pseudocode; done 2026-11-26 03:10 MSK: (c) FLA<->SWF twin cross-check of scenes / frame labels / frame scripts (AS2 DoAction frames, AS3 `frameN` ABC methods) / named instances + positions, XFL and binary FLA, 27/27 corpus twins agree — SWF has no layer names, binary-FLA scene names are not decoded, AS2 SWFs carry no scene tag so only the frame total is checked; (d) for..in, ifFrameLoaded, bare goto) next (AVM2 pseudocode done 2026-11-26 04:49 MSK): DefineFont4 CFF outlines, (done 05:02 MSK: AVM2 for..in/for each, else-if (AVM2+AVM1), try/finally, precedence parens) source-shaped `switch` for AVM2 (needs a real ASC/Flex sample — none in corpus) and AVM1, AVM2 `with` blocks, multi-case finally (return inside finally), a decompiler pass for the remaining stack-dump/conditional-expression cases.
4. Native Python port of q1s v2 body decoding, differential-tested against q0dump on every gen/ sample.
   - Status (2026-11-25, stage 1 done, session 3): `src/a2t/formats/q0_v2.py` ports `parse_body` up to the end of the asset table: body header (meta, serde shape), `parse_asset` for Bitmap, Vector (unpacked + packed, PACKED_PATHS_REPEATED), Q0v, Q0v reference (MediaPayloads.by_id), Raster (`pixels::read_raster` + `from_packed` validity, BTreeMap tile order), Model (only the `wire::inflate_from` envelope: serde emits b64 of the re-written model, equal to the stored envelope for crate-written files; inner `read_model_raw` NOT validated/decoded), `asset_names`; `read_packed_path`, `packed_value`/`nudged`/`quadratic_handle` (f32-exact via struct rounding), `read_optional_vec2`, `Cursor` incl. `read_varint`/`read_zigzag`. NOT ported: Rig assets (`read_rig_asset` 8483–8803 -> raises internal `Unported`, no sample has one). Reader stops at the first unported section (`stopped_at={section, body_offset}`, `rest` bytes); currently always at `q0rgs`. Output = serde_json shape exactly (sorted keys; q0dump widens f32->f64 via `to_value`, so Python float repr == its digits). Differential `tests/test_q0_v2.py`: all 34 v2+ samples, meta + every asset + asset_names identical, **89/89 assets**; skipped keys listed per sample (q0rgs, layer_metadata, asset_appearances, audio_clips, runtime). Stress samples `tests/samples/q0/gen/paths_stress*.q?s` (+ `.source.json`, built with `q0dump from-json`/`convert`) cover every packed handle mode (raw/on-grid/quadratic/shared), nudges, off-grid points, repeats, all caps/joins. `q0.py` now attaches `native.decoded_v2` (+ `stats.native_v2_assets`, embedded q0v children) when q0dump is absent; `body_rest` starts at the stop offset. Suite 293 passed.
   - Stage 2 (2026-11-25, session 4): ported `parse_q0rg` 8912– (instance_id, Target, Transform2D+skew, Tween None/Linear/Eased/Shape, `read_easing` 8891, `read_placement_fx` 7360–7571 incl. playback/tint/outline + `three::wire::read_space` with Space3d::sanitize, pivots, explicit keyframes, timeline_frame_count), layer_metadata 7815–7916 (LayerFx filters+outline; serde `pairs` = HashMap order, test compares it order-insensitively), asset_appearances 7918–8020 (`read_mask_path`, `read_affine`, SoftHalo, fragments, gradients; map keys as sorted strings), audio_clips 8022–8080. Runtime prefix 8082–8180 ported (`read_runtime_prefix`: project_graph incl. Embedded as u8 list, frame_scripts, instance_names/frame_labels/library_item_folders as serde pairs, `read_camera_track` 6224, scenes v29+, library_folders); `project.runtime` is partial and `runtime_complete` lists finished sub-keys (also exposed by q0.py `decoded_v2`). Reader now stops at `runtime.physics` (physics.rs `read` 957). Differential (`test_differential_summary` prints per-key N/N): meta/assets/asset_names/q0rgs/layer_metadata/asset_appearances/audio_clips **37/37** each, 89/89+ assets; runtime.{project_graph,frame_scripts,instance_names,frame_labels,library_folders,library_item_folders} 37/37, runtime.scenes 34/34 (v29+; older files get scenes from ProjectV2 post-processing, not ported), runtime.camera 32/32 pre-v48 + v48+ compared sans frame_count (set later by `read_camera_lengths`); runtime as a whole 0/37. New sample `tests/samples/q0/gen/timeline_stress.q?s` (tools/gen_q0_timeline_stress.py, q0dump from-json) covers every fx flag/tween/easing/layer kind/appearance field. timeline_stress also carries every runtime-prefix field + camera keys. Coverage gap: NO sample has non-empty audio_clips (crate requires an audio-only q0v asset; generator keeps AUDIO_CLIPS ready) — port is unverified on real clip data. Suite 301 passed.
   - Stage 3 (2026-11-25, session 5): runtime finished. Ported `physics::read` 957 (layout mark/2..3, scenes/bodies/liquids/links, `::new` defaults, `PhysicsData::sanitize` 147 + 219/412/546/754 with f32 `finite_clamp`, dedup/drops), `particles::read` 548 (layout 2 `read_emitter` + `read_first_layout` 646, ParticleLook codes, `ParticleEmitter::new`, sanitize incl. `Varied`), `lighting::read` 573 (only if bytes remain; MAX_LIGHTS, key sort+dedup), `three::wire::read_scene` 885 (`In` count checks, poses with `Quat::normalized` f32-exact, 3D physics/liquids/fog layout 2, `Scene3dData::sanitize` scene.rs 798 incl. NaN-aware f32 max/clamp), `parenting::read` 628 (serde pairs, order-insensitive in test), scene_cameras v47 (BTreeMap -> string-sorted keys), `read_camera_lengths` 6167, `c.finish()` (trailing bytes -> V2Error); post-parse fix-ups: pre-v29 `scenes=[]`, pre-v36 q0rg-clock `set_range` (8245–8278; unverified: q0dump cannot write old versions and no old sample triggers it). **Whole-project equality vs q0dump: 39/39 v2+ samples** (`test_differential_vs_q0dump` asserts `canon_project(native)==canon_project(q0dump)` whenever the reader finishes; summary prints `whole project identical N/N`; every per-key and runtime.* key 39/39; 97/97 assets). New sample `tests/samples/q0/gen/physics_stress.q?s` (tools/gen_q0_physics_stress.py, from timeline_stress.source.json via `q0dump from-json`) covers physics (every kind/shape/momentum, clamps, dup/zero-id/self-link drops), 9 particle emitters (every look/shape, clamps, dup), lighting (35 lights, dup setups/lights, unsorted dup keys, clamps), scene3d (ortho camera + dup/unsorted keys + zoom<1, Spot/Sun/Point 3D lights with clamps, 3D bodies/liquid frames/fog, pose tracks incl. zero/denormal quats, zero-instance and empty tracks dropped), layer_parents, 3 extra scenes with scene cameras + camera frame_count. `q0.py`: when q0dump is absent and the reader finishes, `decoded_v2.complete=True`, no `body_rest`, full byte coverage, project markdown rendered natively, no bridge warning (tests/test_q0.py + test_q0_v2 converter test updated); `parse_body` sorts object keys like serde_json, so native-only markdown equals the bridged markdown on all fully native samples except the order of HashMap pairs (instance_names/frame_labels/..., random per run in the crate). Suite 309 passed.
   - Rig (started): `read_rig_asset` header (all 10 counts, version-gated v17/v18) + nodes (parent, rest Transform2D, length, binding with affine) + controls (every RigControlKind) + constraints (all 6 RigConstraint variants; writer validation needs IK/aim targets to be targetless Position2D controls) + channels (`read_rig_property_ref` 8804, keys with easing) + drivers + poses (RigPoseValue) + deformers (Skin verified by sample; Bend/Cage ported but unverified — q0dump rejects the sample's Bend as 'rig bend deformer is invalid', see v2.rs validate for its rules) ported; non-empty pose_drivers/mirror_pairs/variants still raise `Unported` at the asset start. Sample `tests/samples/q0/gen/rig_nodes.q?s` (tools/gen_q0_rig_nodes.py) is whole-project identical -> **41/41 whole-project, 103/103 assets**. Suite 317 passed.
   - Stage 4 (2026-11-26): `read_rig_asset` tail ported (pose drivers + blend mode, mirror pairs, variant sets with Asset/Q0rg targets); new sample `tests/samples/q0/gen/rig_tail.q?s` (tools/gen_q0_rig_tail.py, q0dump from-json; adds a 2nd q0rg + vector instance) also verifies Bend + Cage deformers. **43/43 whole-project identical, 109/109 assets; no `Unported` left — native decoding complete for crate-written files.** Suite 418 passed.
   - Remaining (optional): `wire::read_model_raw` validation (Model envelope bytes pass through as b64, equal for crate-written files); `motion_tween::recover_legacy_pivots` for v<42 (geometry-based, not ported; old samples match without it); `validate(&project)` 8279 and the v<13 nested-folder check (errors only); particles `read_first_layout` and lighting-absent v41 path have no sample (q0dump writes only the current layout); audio_clips still lacks a sample with an audio-only q0v asset.
   - Decoder map (q0-ref v0.1.0-beta.7, q0s-format/src/v2.rs): `parse_body` 7768–8285 (assets -> q0rgs -> layer metadata v6+ -> runtime/labels/camera/scenes/library/... sections), `parse_asset` 8286–8482 (bitmap/vector/q0v/audio/raster/3D kinds, MediaPayloads sharing v38+), `read_packed_path` 6671–6775 (+ `packed_value`/`nudged`/`quadratic_handle` 6471–6538, needed when body flag PACKED_PATHS), `read_rig_asset` 8483–8803, `read_placement_fx` 7360–7571, `parse_q0rg` 8912–end of reader, `read_camera_track` 6224, `read_camera_lengths` 6167; helpers 8804–8911. Section readers also live in physics.rs (~90 reads) and particles.rs (~78 reads). Roughly 4–5k lines of Rust reader.
   - Output must match q0dump's JSON, which is serde_json of `ProjectV2` via `to_value` (14 `#[serde(...)]` attrs in v2.rs + serde_support.rs: bytes as standard base64, externally tagged enums, unit variants as strings, map keys as strings, all object keys sorted). Plan: port in order header -> assets(bitmap, vector unpacked, packed paths) -> q0rg/layers/placements -> sections, with a differential test that compares the native result to `bin/q0dump dump` per sample and per top-level key, so partial ports can land with key-level xfails; keep the undecoded tail as a raw Blob with body offset.
5. FLA binary: (stage 1 done 2026-11-25: fla_timeline.py, spans/scripts/labels/layers/scenes/sound info+children; stage 2 done 2026-11-26: MX schema-22 + CS4 schema-29 frame tails, layer names, CS4 scripts; stage 3 done 2026-11-26 02:00 MSK: exact object-end check in tools/check_fla_binary_corpus.py, sibling-tag resync, CPicSwf, CPicText run/segments/instance name, layer schema 13, no last-marker layer jump -> **89/89 keyframes exact, 0 suspect**) — stage 4 done 2026-11-26 03:10 MSK: the CPicSprite/CPicButton/CPicSwf tails (6520 bytes) are fully accounted for (strings decoded, rest raw with offsets; 1382 raw bytes remain unnamed: sprite 24-byte block `01 00 00 00 | 00 00 00 08 | 04 00 00 00 | 01 00 00 00 | <u16 varies per instance> 00 00 | 00*4`, 22-byte block with a per-keyframe counter (1,2,3), 6 zero bytes + `ff ff ff ff`, component param flags/GUIDs — fields need a corpus FLA with colour effect / blend / filters / tracking / visibility set to be named); next: name those raw fields (needs FLAs with instance colour transform, blend mode, filters, button tracking, cacheAsBitmap + SWF twins), re-check CPicSymbol field_90 (all 15 corpus instances read marker 1 + [256,0,256,0]; 256 = 1.0 in 8.8 fixed point, so likely an identity (1.0, 0, 1.0, 0) multiplier/offset set, unverified because no corpus instance differs), find schema 25-28 FLAs, decode tween/easing fields (no corpus FLA has a motion tween with a SWF twin yet: need samples), find FLAs with labels + sounds to verify.
6. (done: JSON/JSONL/XML/CSV/TSV/INI/TOML/YAML structured text; SQLite; ELF/PE, 2026-11-26).
7. (done: `--summary-only`, `--max-md-bytes`, `-f html|all` (src/a2t/html.py), `--progress`, `--list-formats`, exit codes 0/1/2/3; stdlib web UI `python3 -m a2t serve` in src/a2t/web.py; tests/test_cli.py + tests/test_web.py — suite 187 passed).

8. Robustness (started 2026-11-26 03:05 MSK): (done: fuzz harness + deterministic pytest subset, all crash/hang classes found fixed; structure-aware mutation of q0v/q0s/FLP/MIDI/FLA 2026-11-26 04:36 MSK, see Done) next: longer structured runs (`--seeds 8`, whole fla-corpus, under `ulimit -v`), coverage-guided fuzzing (atheris/coverage feedback), slow-but-ok cases (MIDI event_flood600000 ~5 s, track_flood65535 ~2.5 s) could get tighter per-event cost, memory/time budgets for decoders that allocate from header sizes (PNG/GIF/BMP dimensions, FLV/MP4 box counts), run the harness on every new converter before merge, CI-style `tools/fuzz_samples.py --seeds 8` before releases.
9b. Office follow-ups (from 2026-11-26 05:55 MSK): real-world corpus (Word/LibreOffice/Google Docs exports, big Excel workbooks with pivots/tables, PPTX with SmartArt/media) cross-checked with python-docx/openpyxl/python-pptx in /workspace/a2t-devvenv and LibreOffice (get `soffice --convert-to` working headless within a timeout); ODF automatic styles (bold/italic, hidden sheets via table style); wps:txbx text boxes, fields, lvlText numbering; (legacy .doc/.xls/.ppt done 2026-11-26 08:54 MSK — see Done); structure-aware OOXML mutator in tools/structfuzz.py (mutate XML inside valid zips — byte fuzzing mostly breaks CRCs).
9a. PDF follow-ups (from 2026-11-26 05:38 MSK): cross-check on real PDFs (LaTeX, Word/LibreOffice export, scanned, Acrobat forms, PDF/A, linearized, encrypted with owner-only password) vs pdftotext/qpdf if installable; (standard-14 AFM width tables done 2026-11-28 07:10 MSK, 343b6cf); Flate/raw image previews via imaging.stats_and_preview; tagged-PDF structure tree reading order; column detection; AES-256 (R6) empty-password decrypt (needs SHA-2 loop + AES-ECB, both doable stdlib); predefined CJK CMaps (UniGB/UniJIS) via Adobe CMap resources if available; structure-aware PDF mutator in tools/structfuzz.py.
9. PSD follow-ups (from 2026-11-26 05:21 MSK): get real PSDs (Photoshop CS6/CC, Krita, Clip Studio, Aseprite, Photopea exports; timeline/frame-animation PSDs) and cross-check vs Pillow + psd-tools; EngineData parser (paragraph/style runs, fonts, sizes, colours), path resources as SVG paths, vector masks -> SVG, `lrFX`, patterns, slices, IPTC; frame-animation (AnDs + `shmd mlst`) rendered as a per-frame layer-visibility table; structure-aware PSD mutator. Next format-breadth candidates (still generic or child-only today): TrueType/OpenType/WOFF fonts, glTF/GLB + OBJ (+FBX binary), TIFF/DNG as its own converter, 7z/RAR headers, Blender .blend (SDNA-driven), OOXML/ODF semantic text (today: zip children as XML).

9c. 3D/font follow-ups (from 2026-11-26 06:10 MSK): real Blender/Sketchfab glTF + OBJ exports, external buffer/image URIs resolved relative to the file, sparse accessors, KHR_draco/meshopt/KHR_texture_basisu notes, fontTools cross-check (pip in /workspace/a2t-devvenv), GPOS/GSUB feature + script lists, CFF charset/glyph names, WOFF2 via a pure-Python Brotli decoder (+ glyf/loca transform reversal), (done 2026-11-26 10:08 MSK, commit 1bd11e0: FBX binary+ASCII, STL, PLY, COLLADA, 3DS — src/a2t/formats/fbx.py, mesh3d.py, tests/test_model3d_more.py, tools/gen_3d_more_samples.py, tools/crosscheck_3d_more.py). Next for that family: real production exports (Blender/Maya/3ds Max/Unity FBX 7.x incl. a binary 6.1 file, big textured+skinned+animated scenes, Mixamo characters) cross-checked with Blender parse_fbx (in /workspace/a2t-3d-real/ref) and assimp if it can be installed; world transforms (pre/post rotation, pivots, Z-up conversion), layer elements validated against mapping/reference modes, AnimationCurve tangents, blend shapes table, PropertyTemplate defaults merged into objects; .zae manifest; COLLADA animation output values and skin weights; 3DS cross-check (lib3ds or assimp); a TGA converter for FBX/COLLADA embedded textures; USD/USDZ, Alembic (.abc), X3D/VRML, .x (DirectX), .blend-embedded meshes linking.

9d. Aseprite/Blender follow-ups (from 2026-11-26 06:27 MSK): cross-check real .blend files (2.79 32/64-bit, 2.8x, 3.x zstd, 4.x with `*_num` mesh fields + attribute layers, 4.4+ layered actions — walk slots/layers/strips/channelbags, 5.x) against `blender --background --python` dumps when Blender can be installed; embedded struct arrays (`MVert` legacy) for vertex bounds, mesh attribute names (CustomData layers), node tree nodes/links, library links (LI + indirect IDs), armature bones, shape keys, grease pencil; (zstd + layered actions done 07:10 MSK; still no Blender binary for a dump cross-check) Aseprite: real files from the Aseprite sample repo + `aseprite -b --list-layers --list-tags --data` cross-check, user-data properties maps decoded, blend modes in the composite, tileset previews per tile, external-file palettes.

## USER PRIORITY (Nov 26, 00:19 MSK) — do these next, before other TODOs
1. (done 2026-11-26 00:27 MSK: src/a2t/formats/android.py, tests/test_android.py, tools/gen_apk_sample.py) APK (Android): ZIP + binary AndroidManifest.xml (AXML) decoding, resources.arsc, DEX headers/classes/methods, signatures (v1 META-INF + v2/v3 signing block). Next: cross-check on a real APK the user supplies (or one built with an SDK), AAB protobuf manifest, arsc bag attr names, DEX annotations/static values, optional crypto verification.
2. (done 2026-11-26 00:55 MSK: src/a2t/formats/plist.py, macho.py, ios.py, src/a2t/asn1.py, tests/test_ios.py (16), tools/gen_ipa_sample.py, tools/crosscheck_macho.py) IPA (iOS): ZIP + Info.plist (binary/XML/text plist), embedded.mobileprovision (CMS/plist), Mach-O executables (fat/fat64/thin, load commands, segments, symbols, entitlements, code signature with hash verification). Next: cross-check on a real App Store / Xcode IPA (only synthetic samples so far; real binaries will exercise Swift/ObjC sections, DYLD_CHAINED_PTR_ARM64E formats, LC_DYLD_INFO export trees with re-exports, CMS chains with Apple roots), walk the chained-fixup page chains (per-pointer rebases/binds), ObjC metadata (__objc_classlist -> class/method names), Swift reflection names, bplist15/16 (newer Swift archives) and bplist01, cryptographic CMS signature verification, LC_SEGMENT_SPLIT_INFO / LC_LINKER_OPTIMIZATION_HINT decoding (summaries only now), dyld shared cache, .xcarchive/.app folders (works via directory mode but without the IPA summary).
3. (done 2026-11-26 01:03 MSK: src/a2t/formats/iso9660.py, udf.py, tests/test_iso.py (7), tools/gen_iso_sample.py, tools/crosscheck_iso.py) ISO 9660 disc images in general (PVD, Joliet, Rock Ridge, UDF if feasible, full file tree, children converted recursively). Next: cross-check on real images (Linux live ISOs = RR + El Torito + hybrid MBR/GPT system area, Windows/DVD-video = UDF bridge, Blu-ray = UDF 2.50 metadata partition), follow UDF type-2 metadata partitions + VAT + sparing tables, zisofs decompression, HFS/HFS+ hybrid (Mac CDs) and multisession, ISO-in-system-area MBR/GPT partition table decoding, .cue/.bin pairing and .nrg/.mdf/.cdi containers.
4. (done 2026-11-26 01:26 MSK: src/a2t/formats/psp.py (sfo, pbp, psp-prx, psar, cso converters + UMD summary hooked into iso9660), tests/test_psp.py (14), tools/gen_psp_samples.py, tests/samples/psp/; real-dump cross-check 2026-11-26 02:09 MSK: retail PSP UMD CSO, CSO header_size 0 regression, WAVEFORMATEXTENSIBLE ATRAC3plus for SND0.AT3, APP_VER in the UMD summary) PSP game images: ISO (UMD) + CSO/ZSO compressed images, PARAM.SFO, EBOOT.BIN/PBP (PSAR/DATA.PSP etc.), ICON0/PIC1 images, UMD_DATA.BIN. Next: more real dumps (a PSN EBOOT, a popstation PS1 EBOOT and a multi-disc one, homebrew EBOOT/PRX built with pspsdk), DAX/JSO images, PSMF header for ICON1.PMF, PSP savedata (PARAM.SFO + SAVEDATA_PARAMS hashes), PS1 CD-DA tracks / CUE info in PSISOIMG, optional decryption only if the user supplies keys.
Tell the user (WakeParent) as each one lands.

## USER PRIORITY (Nov 26, 10:45 MSK): generic .bin / .dat — DONE 2026-11-26 11:55 MSK (commits 41d6408, cff1256; part 2 b5589fc, 49730da, a12b523, 55c1bfc, fc102d4, 78635c7, 98479af)
Status: items 1–4 done (see Done entries): regf/NTUSER.DAT, UnityFS + full serialized-file object decoding (+ FSB5), Godot .pck, GameMaker data.win, Ren'Py .rpa, Android boot.img, u-boot uImage, DOS COM (hint only), RPG Maker (RGSSAD v1/v3, Marshal .rvdata2/.rxdata/.rvdata, MV/MZ encrypted), Firefox/Chrome files (mozLz4, Chromium blockfile + Simple Cache, Firefox cache2), PSP .BIN pieces (UMD_DATA.BIN, savedata, PSAR, EBOOT.BIN ELF). Remaining follow-ups are in Known gaps / TODO (Brotli, compressed textures, savedata decryption).
.dll is already done (pe converter). .bin/.dat are catch-all extensions, so make the unknown-binary path excellent:
1. binwalk-style carving: scan for embedded known signatures at any offset (zip, png, jpeg, gzip, zlib streams, elf, pe, riff, ogg, sqlite, cso, iso, q0 magics...) and convert each found payload as a child, with offsets.
2. entropy map per block (compressed/encrypted/text/zero regions), byte histogram, structure hints (repeating record sizes, aligned tables, pointer-like values, endianness guess).
3. strings (ASCII + UTF-16LE/BE) with offsets; texture/audio heuristics for raw data.
4. sniff well-known .dat/.bin types: winmail.dat (done), Windows registry hive (regf), NTUSER.DAT, Firefox/Chrome dat, Unity *.assets / data.unity3d (UnityFS), Godot .pck, RPG Maker, GameMaker data.win (FORM), Ren'Py .rpa, raw CD 2352 (done), firmware images (u-boot, Android boot.img), PSP .bin pieces, DOS COM.
Tell the user (WakeParent) when it lands.

## BUG (Nov 28, from Android port): registry load race — FIXED 2026-11-28 04:40 MSK (RLock + _LOADED set only after every format import; re-entrant call from the loading thread returns; tests/test_registry_race.py races 16 threads on a cold interpreter and fails reliably on the old code; suite 997 passed, 2 skipped). Android pre-load workaround can stay as harmless.
`a2t.registry._load()` sets `_LOADED=True` before the format imports finish, so a concurrent request (web UI `serve`, Windows/Android builds on cold start) can see a partial registry (seen: formats=3). Fix with a lock + set the flag only after all imports; add a threaded test. Android app (packaging/android, commit 46845b6) pre-loads as a workaround.
