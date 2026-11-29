# anything2text (`a2t`)

**Convert (almost) any file into complete, AI-readable JSON and Markdown, losslessly.**
By [q0s0id](https://github.com/q0s0id).

`a2t` opens a file, works out what it is by looking at its bytes (not just the extension), decodes everything it
understands, and writes a structured report: **JSON** with every field, and **Markdown** with a readable summary
first and the details after it. Files that contain other files (archives, disc images, APKs, Unity bundles, PDFs with
embedded fonts, …) are unpacked and each part is converted in turn. It is written in plain Python with no required
dependencies, and everything runs locally.

> Status: early (v0.1.1). Many decoders are checked against reference tools, but several have only been tested on
> files generated for the test suite; see [Known limits](#known-limits).

## The lossless principle

Nothing is silently dropped. Bytes a converter cannot explain are kept as raw blobs (base64 or hex, with their offset,
length and SHA-256), so the JSON output can always be traced back to every byte of the input. Things that look wrong
(bad checksums, truncated tables, unknown record types) are reported as warnings instead of being skipped. The
Markdown output can be capped with `--max-md-bytes`; the JSON stays complete.
(`--blob-mode summary` and `--summary-only` are explicitly *not* lossless.)

## What it reads

There are **115 converters** (`python3 -m a2t --list-formats`). By family:

- **q0idmation and related**: `.q0s`, `.q1s`, `.q0v`/`.qvs`, QVM bytecode and `.qir` bundles, `.q7s`, `.q0build`
- **Music, animation, Flash**: MIDI, FL Studio (`.flp`), Adobe Animate/Flash `.fla` (XFL and legacy binary), `.swf`
  (shapes as SVG, fonts, ActionScript 1/2/3 pseudocode)
- **Audio, video, images**: WAV (incl. ATRAC3plus), MP3, FLAC, Ogg, MP4/MOV/3GP, FLV, AVI, MKV/WebM, PNG, GIF, JPEG, BMP/DIB,
  TIFF/BigTIFF/DNG, WebP (lossy, lossless, alpha and animation frames decoded), ICO/CUR, animated cursors (.ani)
- **Art and 3D**: PSD/PSB, Aseprite, Blender, glTF/GLB/VRM, FBX, OBJ, STL, PLY, COLLADA, 3DS
- **Executables and apps**: PE (`.exe`/`.dll`, …), ELF, Mach-O, Android APK (manifest, resources, DEX), iOS IPA,
  Windows Installer `.msi`/`.msm`/`.mst`/`.msp` (every table, install paths, embedded cabinets, transforms), NSIS, Inno Setup
  (incl. password-protected) and WiX Burn installers (installed files extracted, Inno [Code] disassembled), Pascal Script bytecode, WIM images (`.wim`/`.esd`)
- **Discs and consoles**: ISO 9660/UDF, raw CD `.bin`, PSP UMD/CSO/ZSO, `PARAM.SFO`, `EBOOT`/`PBP`, savedata
- **Game data**: Unity bundles and assets (textures to PNG, audio to WAV, meshes to OBJ, sprites), RPG Maker archives,
  Ren'Py `.rpa`, Godot `.pck`, GameMaker `data.win`, FMOD `.fsb`
- **Documents and mail**: PDF (encrypted ones too), DOCX/XLSX/PPTX/XLSB, ODF, legacy DOC/XLS/PPT (encrypted too), RTF,
  EPUB, HTML, CHM help files, EML/MBOX/MSG, TNEF (`winmail.dat`)
- **Fonts**: TrueType/OpenType/WOFF/WOFF2, CFF, Type 1, AFM/PFM metrics, with glyph outlines as SVG paths
- **Archives and data**: ZIP (password-protected, split `.z01` and `.zip.001` sets too), 7-Zip `.7z` (incl. BCJ2 and password-protected), RAR 1.5 – 5 (full listing; RAR 1.5 / 2.0 / 2.9 – 4.x / 5 members decompressed), tar, gzip/bzip2/xz/zstd/brotli/LZ4/lzop, CAB (incl. LZX), cpio, SquashFS, OLE2, SQLite, JSON, CSV, XML, INI,
  TOML, YAML, Windows registry hives, browser caches, Android boot images, U-Boot images
- **Anything else** (`.bin`, `.dat`, …): files hidden inside the blob are found and converted, and you get a map of
  empty/text/compressed regions, entropy, record-size guesses and strings with offsets.

The full table is under [Format reference](#format-reference).

## Run it

You need Python 3.10 or newer; there is nothing to install.

```bash
git clone https://github.com/q0s0id/anything2text
cd anything2text
export PYTHONPATH=$PWD/src                    # or: pip install -e .

python3 -m a2t convert song.mid               # Markdown to the screen
python3 -m a2t convert game.iso -f all -o out # out/game.iso.json, .md and .html
python3 -m a2t convert some_dir/ -o out       # one report per file
python3 -m a2t serve                          # web UI on http://127.0.0.1:8765
```

- **Web UI**: `python3 -m a2t serve` starts a local page where you drop a file and get Markdown, JSON or HTML back
  (uploads up to 64 MiB by default, deleted after conversion, bound to localhost).
- **Windows**: a zip with `a2t.exe` and double-click launchers (`a2t-web.bat`, `a2t-drop.bat`) is attached to each
  [release](https://github.com/q0s0id/anything2text/releases). Unzip the whole folder. It is unsigned, so SmartScreen
  will warn you ("More info" > "Run anyway").
- **Android**: an offline APK (Python built in, arm64 and x86_64, Android 7+) with the same web UI, the system file
  picker, and "Open with / Share to" support, also on the releases page. It is self-signed, so Android will warn about
  an unknown developer.
- Release downloads come with `SHA256SUMS.txt`.

## Command-line reference

```bash
python3 -m a2t convert project.flp -f both -o out/     # out/project.flp.json + .md
python3 -m a2t convert some_dir/ --bundle -o out/      # one report for the whole folder
python3 -m a2t formats                                 # list converters
python3 -m a2t sniff file.bin                          # which converter would be used
python3 -m a2t convert x.swf -f html -o out/           # self-contained collapsible HTML
python3 -m a2t convert x.flp --summary-only            # just identification + summary
python3 -m a2t convert x.fla --max-md-bytes 200000     # cap Markdown (marked truncation; JSON stays complete)
python3 -m a2t convert locked.docx --password secret   # encrypted Office files and PDFs (repeatable)
python3 -m a2t serve [--host 127.0.0.1] [--port 8765]  # local web UI
```

Options: `--blob-mode base64|hex|summary` (summary is NOT lossless), `--max-blob N`, `--md-preview N`,
`--md-max-rows N`, `--pretty`, `-c <converter-id>` (force), `--no-bridge` (don't call q0dump),
`--password PW` (password-protected Office 2007+ and 97–2003 files, PDFs (tried as user and owner password), 7-Zip archives (7zAES, encrypted headers too), ZIP entries (ZipCrypto, WinZip AES-128/192/256), RAR 5 encrypted headers and members, RAR 3.x / 4.x AES-128 and the RAR 1.5 / 2.0 ciphers, and Inno Setup installers (ARC4 4.2 – 6.3, XChaCha20 6.4+); the
password is never written into the output; the web UI has a password field sent as an `X-A2T-Password` header, not in
the URL). AES is pure Python (`src/a2t/aes.py`); if the optional `cryptography` package is installed it is used for speed.
`--progress` (per-file progress on stderr; automatic when stderr is a TTY). Exit codes: 0 ok, 1 some file
had conversion errors, 2 usage error / missing input, 3 unexpected failure. The web UI uses only the stdlib,
binds to localhost by default, limits uploads (`--max-bytes`, default 64 MiB) and deletes them after conversion.

## Format reference

| id | extensions | what you get |
|---|---|---|
| q0s / q1s | .q0s .q1s | q0idmation movies/projects, every version (q0s v1, v2–41, packed v42; q1s v1, v2–51, container 900). Exact decode via the `q0dump` Rust bridge built from the real `q0s-format` crate; native Python decode of v1 + containers + body header without it. |
| midi | .mid .midi .smf .kar .rmi | header, every chunk & event (delta/abs ticks, seconds via tempo map, raw bytes), meta/sysex decoding, paired notes, bar:beat:tick, per-track/channel stats |
| flp | .flp .fst .fsc .fpc .fnv | FL Studio: full FLhd/FLdt event stream (every event, unknown ids kept raw), project/channels/patterns+notes/arrangements/playlist/time markers/mixer/slots/plugins (native plugin structs, VST wrapper, NoteBook) |
| fla | .fla .xfl (+ unpacked XFL folders) | XFL zip/folder: full DOM (timelines, layers, frames, elements, shapes with decoded edges, text, symbols, media, fonts, filters, tweens), ActionScript, settings, XMP, bin/*.dat bitmaps decoded (ASCII preview). Legacy OLE2 binary FLA: own CFB reader, streams, MFC object trees (vendored fla-decoder), library, publish settings, all strings & scripts |
| q0v | .q0v .qvs | q0idmation video/audio container (.qvs is its early name): header, frame index with shared payloads, decoded frame PNGs (colours, changes, ASCII previews), PCM/deflate/source audio with levels, full q0video validation |
| swf | .swf | Flash movies: every tag, shapes as SVG, text, fonts (DefineFont4 CFF data as font children), bitmaps, sounds, buttons, filters, AVM1 + AVM2 disassembly, per-frame display list |
| zip, compressed, tar, cfb, png, gif, jpeg, riff | archives & media | recursive archive members (ZIP: stored / Deflate / Deflate64 / BZip2 / LZMA / zstd / xz / PPMd (variant I, method 98); ZipCrypto and WinZip AES entries decrypted with `--password`), image chunks/pixels/previews (JPEG baseline + progressive pixels at 8 or 12 bits, Huffman or arithmetic-coded, and lossless JPEG at 2 – 16 bits decoded in pure Python, identical to libjpeg-turbo, 1/8-scale DC preview for big photos, upright per Exif Orientation; Exif / GPS tags named, the Exif thumbnail, Multi-Picture Format images (MPO, gain / depth maps) and appended JPEGs as children), WAV levels; RIFF also names ATRAC3 / ATRAC3plus (`.at3`) |
| qlik | .qlik (and text .qvs that is clearly Qlik) | fallback Qlik load script: tabs, every statement classified, LOAD fields/sources/clauses, SQL tables, variables, subs/calls, includes, connections, tables & lineage, full numbered text |
| sqlite | .sqlite .sqlite3 .db .db3 .s3db .sl3 | SQLite 3: full 100-byte header, own page walk (b-tree types, cell counts, freelist, overflow), schema, every table's columns + rows (cap `Options.max_table_rows`, default 100000), BLOBs as base64 or child reports (≥4 KiB), indexes, views, triggers, quick_check; WAL/journal side files noted; header + page walk fallback for corrupt files |
| elf | .so .o .elf .ko (any `\x7fELF`) | ELF 32/64 LE/BE: header, program headers, interpreter, sections (offset/size/sha256), .symtab/.dynsym, dynamic (NEEDED/SONAME/RPATH/RUNPATH), notes (build-id, ABI tag), .comment |
| pe | .exe .dll .sys .ocx .scr .cpl .efi .mui | PE32/PE32+: DOS header + stub, Rich header (checksum verified), COFF + optional header, 16 data directories, sections, imports (names/ordinals), exports (forwarders), resource tree (VS_VERSION_INFO strings, manifest, string tables, icon / cursor groups rebuilt as .ico/.cur, bitmaps as .bmp, PNG etc. as children), debug CodeView PDB path/GUID, relocations, PE checksum, overlay as a child (a Q0QIR trailer still wins detection); WiX Burn bundles (`.wixburn`): UX + attached cabinet containers as children, Burn manifest (registration / ARP, packages with product codes + conditions, payloads) and container members tagged with their real file names; NSIS installers (NSIS 2 / 3, ANSI / Unicode, x86 / amd64 stubs; zlib, bzip2 (NSIS's header-less variant, own decoder) and LZMA, solid or not; CRC32 verified): header (flags, install dir, InstallDirRegKey, install types, callbacks), pages, sections, every instruction decoded into a script-like listing (Section / Function blocks, labels, File / registry / shortcut / plug-in calls), strings table with variables, shell folders and language-string references resolved, language tables (per-language strings, license text), installed files as children named by their target path, the uninstaller rebuilt exactly like exehead (its own CRC32 verifies) and converted, unreferenced data items as children; Inno Setup installers (setup data 4.2.2 – 7.2.0, i.e. Inno Setup 4.2 – 7.2, ANSI / Unicode): SetupLdr offset table (CRC32), `Inno Setup Setup Data (x.y.z)` ID, CRC-checked LZMA blocks, the setup header (app name / version / publisher / ids, dirs, privileges, compression, options), languages with their compiled messages + license texts, [CustomMessages], [Types], [Components], [Tasks], [Dirs], [Files], [Icons], [INI], [Registry], [InstallDelete] / [UninstallDelete], [Run] / [UninstallRun], file locations (timestamps, versions, flags); every installed file decompressed (LZMA / LZMA2 / zlib / bzip2 / stored, solid chunks, x86 CALL filter undone; DiskSpanning setups read from the `setup-N[x].bin` slice files next to the exe), verified against its SHA-256 / SHA-1 / MD5 and converted as a child named by its destination; the embedded Setup program (setup.e32, CRC32 verified), wizard images (light / dark / back) and DLLs as children; 6.5+: encryption header, [ISSigKeys], file verification (SHA-256 / ISSig), entry bitness, zstd chunks; password-protected installers (4.2 – 6.3: ARC4 with a salted SHA-1 / MD5 key; 6.4+: Encryption=yes and Encryption=full, XChaCha20 + PBKDF2-SHA256) decrypted with `--password` (password test checked first), otherwise records decoded and encrypted parts flagged; unknown newer versions: loader table + version + header strings + an explicit warning |
| iso9660 / udf | .iso .img .bin (raw 2352) .udf | ISO 9660 + Joliet + Rock Ridge + El Torito, UDF trees, every file converted as a child; PSP UMD discs get a PSP section (title, disc id, firmware, region, UMD_DATA.BIN, layout) |
| cso | .cso .ciso .zso | CSO v1/v2 (deflate, v2 + LZ4) and ZSO (LZ4) images: header, block index checks (alignment, plain flag, sizes), every block decompressed (pure-Python LZ4 fallback), ISO converted as a child (temp file + mmap above 256 MiB) |
| sfo | .sfo (PARAM.SFO) | PSF header, index/key/data tables, every entry (utf8 / utf8-S / int32, len/max_len, padding kept), PSP keys explained (category, product code, firmware, region, parental level, attribute bits) |
| pbp | .pbp (EBOOT.PBP) | PBP header + 8 sections as children (PARAM.SFO, ICON0/PIC0/PIC1 PNG, ICON1.PMF, SND0.AT3, DATA.PSP ~PSP or plain ELF with sceModuleInfo, DATA.PSAR) |
| psp-prx | .prx, EBOOT.BIN (`~PSP`) | 0x150-byte ~PSP header of encrypted PSP modules (name, attributes, sizes, segments, devkit, decrypt mode, tag, keys/hashes); payload kept raw (not decrypted) |
| psar | DATA.PSAR | PS1 classics: PSISOIMG / PSTITLEIMG (disc ids, block index, unencrypted blocks inflated, raw disc image converted, STARTDAT PNG); NPUMDIMG recognised |
| eml / mht / mbox | .eml .mht .mhtml .mbox .mbx .emlx | e-mail: decoded headers (RFC 2047/2231), MIME tree with coverage, plain/HTML bodies as Markdown, attachments + nested messages as children; MHT web archives; mbox mailboxes; Apple .emlx |
| msg | .msg .oft | Outlook items: MAPI properties (named too), sender/recipients, plain/HTML/compressed-RTF bodies, transport headers, attachments, embedded messages, OLE packages |
| tnef | .tnef, winmail.dat (sniffed), application/ms-tnef parts inside e-mail | Outlook TNEF: attributes, envelope, recipients, MAPI properties (named, multi-valued), plain/HTML/compressed-RTF bodies, attachments + embedded messages as children |
| rtf | .rtf | RTF: text with formatting/headings/lists/tables, codepages, document info, fonts/colors/styles, footnotes, links, pictures and OLE objects as children, Outlook HTML-in-RTF |
| office | .docx .xlsx .xlsb .pptx (+ macro/template variants) .odt .ods .odp | Word/Excel/PowerPoint OOXML and OpenDocument: paragraphs/headings/lists/runs/tables/notes/comments/tracked changes, cells with number formats/dates/formulas (XLSB: binary BIFF12 records + formula decompiler), slides with notes; every part kept |
| ooxml-encrypted | password-protected .docx/.xlsx/.xlsb/.pptx (OLE file with EncryptedPackage) | ECMA-376 Standard (AES-ECB) and Agile (AES-CBC, SHA-1…SHA-512, HMAC integrity checked) decryption with `--password` or the Office defaults, then the full Office conversion; without the password: encryption parameters + every stream raw, status "password required" |
| pdf | .pdf .ai .fdf | xref/object streams, incremental updates, page text in reading order, outlines, annotations, forms, embedded files, images, fonts; encrypted PDFs opened with the empty or a supplied user/owner password (RC4, AES-128, AES-256 R5/R6) |
| doc | .doc .dot .wiz | Word 97–2003 (and Word 6/95 text): FIB, piece table (ANSI + Unicode pieces), paragraphs with styles/headings/lists/tables/runs, footnotes/endnotes/comments, headers/footers, text boxes, fields (hyperlinks), bookmarks, fonts, pictures and embedded objects as children, summary info, every stream raw; RC4 / RC4 CryptoAPI encrypted files decrypted (`--password`) |
| xls | .xls .xlt .xla | Excel 97–2003 BIFF8 (BIFF5 cells): sheets incl. hidden/chart/macro, cells with types/number formats/dates, formulas decompiled (shared/array/table, 3-D and external refs, names), merged cells, comments, hyperlinks, embedded objects as children; RC4 / RC4 CryptoAPI / XOR-obfuscated workbooks decrypted ("VelvetSweatshop" default or `--password`) |
| ppt | .ppt .pps .pot | PowerPoint 97–2003: record tree, persist directory / incremental saves, slides in order with texts/titles/placeholders, notes, hidden slides, masters, headers/footers, hyperlinks, pictures + OLE objects as children; PowerPoint 95 via Text_Content; RC4 CryptoAPI encrypted decks decrypted incl. Pictures (`--password`) |
| epub | .epub | EPUB 2/3: metadata, manifest/spine, table of contents (nav/NCX), chapters as Markdown in reading order, font de-obfuscation, every part kept |
| msi | .msi .msm .msp .mst .pcp (+ sniffed OLE2 with an MSI string pool) | Windows Installer databases: every table decoded (string pool + codepage, column types/keys), summary information, product properties, install file list with target paths, features, custom actions, registry, shortcuts; embedded cabinets (LZX too) and Binary/Icon streams as children, cabinet members tagged with their target path; Authenticode signature summarised; transforms: standalone .mst (standard table schemas), language transforms embedded in an MSI (applied: before -> after) and patch transforms in .msp, as per-table inserts / updates / deletes, new tables/columns, transform summary (base/target product + version, validation flags); cross-checked by applying random transforms with Wine's msi.dll (tools/crosscheck_msi_transform.py) |
| bmp | .bmp .dib .rle | Windows bitmaps: file + DIB header (CORE/INFO/V2-V5: bit masks, colour space, ICC profile), palette, pixels decoded (1/2/4/8/16/24/32 bpp, RGB / bit fields / RLE8 / RLE4, top-down) -> colour stats + ASCII preview; BI_JPEG/BI_PNG payload as a child; pixel array kept |
| webp | .webp | RIFF WEBP: VP8X canvas/flags, ICC, Exif, XMP, ANIM/ANMF animation timeline; pixels decoded in pure Python for VP8 lossy (all intra modes, segments, token partitions, normal + simple loop filter, libwebp's fancy upsampling), VP8L lossless and ALPH alpha planes (raw / lossless, all prediction filters), pixel-exact with libwebp -> colour stats, ASCII preview and a PNG child per still image / animation frame, plus each animation frame composited onto the canvas (blend / dispose) as libwebp shows it |
| tiff | .tif .tiff .dng .nef .cr2 .arw ... | TIFF / BigTIFF / DNG: every IFD (SubIFDs, Exif / GPS / Interop) with named, typed tags; strips / tiles (chunky or planar) of 1 – 16-bit (10 / 12 / 14-bit packed raws) and 32-bit integer and 32/64-bit float gray, RGB(A), YCbCr (packed data units, subsampling 1x1 – 4x4, libtiff's conversion), palette and CMYK images (none / LZW / Deflate / PackBits / zstd / 8- and 12-bit JPEG, DNG raws (CFA mosaic / LinearRaw, uncompressed or lossless JPEG, 2 – 16 bits, LinearizationTable applied; real DNGs identical to LibRaw), predictors 2 and 3; bilevel CCITT RLE / Group 3 / Group 4 fax; old-style JPEG thumbnail IFDs) decoded to pixel stats (preview upright per Orientation) + 8-bit PNG children |
| ico | .ico .cur | Icon / cursor directory (sizes, bit counts, hotspots); every image as a lossless PNG child (DIB XOR bitmap + AND mask / 32-bpp alpha decoded, PNG entries passed through) |
| ani | .ani | Animated cursors / icons (RIFF ACON): anih header, INFO title/author, `rate` + `seq ` -> per-step timeline (frame, jiffies, ms), every frame (.cur/.ico or raw DIB) as a child; cross-checked against win2xcur + Pillow (tools/crosscheck_ani.py) |
| wim | .wim .swm .esd | Windows Imaging Format: header (version, flags, chunk size, GUID, parts, boot index), XML image info, blob table (refcounts, SHA-1), per-image metadata (security descriptors with owner / group SIDs and ACE counts, full directory tree with names, short names, attributes, times, hard links, reparse points + symlink / junction targets, named data streams), integrity table verified; stored / XPRESS / LZX chunked and solid resources decompressed and SHA-1 checked, one child per unique file blob; LZMS resources listed, not decoded |
| 7z | .7z | 7-Zip archives: signature header (start / next header CRCs), plain, packed or encrypted header, pack streams, folders with their coder graphs (LZMA, LZMA2, BCJ / PPC / IA64 / ARM / ARMT / SPARC / ARM64, Delta, BCJ2, Deflate, Deflate64, PPMd (variant H), BZip2, zstd / Brotli from 7-Zip ZS, 7zAES with `--password`), sub-streams, every file record (name, size, mtime / ctime / atime, Windows + Unix attributes, empty files / directories / anti-items) and each file converted as a child with its CRC32 checked |
| rar | .rar .r00 .cbr | RAR 1.5 – 4.x and RAR 5 / 7: every block header with its CRC checked, archive flags (volume, solid, locked, recovery record, comment, encrypted headers), file and service records (names incl. the RAR 4 Unicode name encoding, sizes, host OS, attributes, DOS / Unix / Windows times with extended-time fractions, CRC32 / BLAKE2sp, method + dictionary size, solid / split flags, encryption parameters, symlinks / junctions / hard links / file copies, Unix owner, file versions), quick-open / recovery locators; stored members and RAR 5 compressed members (pure-Python RAR 5 decompressor: Huffman tables, LZ with repeat distances, DELTA / E8 / E8E9 / ARM filters, solid streams) converted as children with CRC32 / BLAKE2sp checked; RAR 5 AES-256 and RAR 3.x / 4.x AES-128 members and encrypted headers opened with `--password` (several passwords tried; for RAR 3.x / 4.x the one whose output passes the CRC32 wins); multi-volume sets (`name.partN.rar`, `name.rNN`) read from the first volume, split members joined; RAR 2.9 / 3.x / 4.x compressed members decoded too (pure-Python RAR 3 LZ, PPMd variant H blocks, the RAR VM standard filters E8 / E8E9 / Itanium / Delta / RGB / Audio, solid streams); RAR 1.5 (unpack version 15, solid archives too) and RAR 2.0 (versions 20 / 26: LZ and multimedia / audio blocks, solid streams) members decoded, the RAR 1.5 and RAR 2.0 ciphers opened with `--password`, RAR 1.5 – 2.x embedded archive / file comments decoded; the RAR 7 large-dictionary algorithm is listed but not decoded (packed bytes kept raw); listings identical to `7z l` on the libarchive RAR fixtures, decoded bytes identical to libarchive (`tools/crosscheck_rar.py`) |
| ifps | .ifps .psb (any `IFPS` + build 12–40; Inno Setup's CompiledCode.bin) | RemObjects Pascal Script bytecode (Inno Setup [Code]): header, types (export names, records, arrays, sets, classes, proc pointers, attributes), imports (Inno `class:` property / method stubs and `dll:` imports with DLL, function, calling convention), exported procedures with signatures (parameter modes / types, result), globals, every procedure disassembled to a pseudo-Pascal listing (assignments, arithmetic, comparisons, calls by name, labelled jumps, try / except / finally frames, typed constants), all string constants; self-checks: each body decodes to its exact end, jump targets on instruction boundaries |
| chm | .chm .chw .chi .its | Microsoft Compiled HTML Help: headers + full directory, LZX-compressed section decoded (clean-room LZX, damaged reset spans isolated), title/default topic/compiler from #SYSTEM, topic table, contents tree (.hhc) and keyword index (.hhk); every page converted as a child in table-of-contents order |
| html | .html .htm .xhtml | HTML pages as Markdown + title/meta/links/images/tables/scripts/forms, charset detection, data: URIs as children |
| gltf / obj / mtl | .gltf .glb .vrm .obj .mtl | glTF 2.0 scenes (node tree, meshes, materials, skins, animations with keyframe values, cameras, lights, embedded images as children); OBJ groups/counts/faces/bounds; MTL materials |
| fbx | .fbx | Autodesk FBX binary (7.x incl. 7.5+ 64-bit records, zlib arrays; 6.x shares the 32-bit record path, untested) and ASCII: full typed node tree (big arrays summarised + kept as stored bytes), creator/version, axes/units/frame rate, models with transforms, geometry counts/bounds/layers, materials, textures, embedded media as children, skins/clusters, poses, animation curves (key times in seconds), connections resolved into the scene hierarchy |
| stl | .stl | ASCII and binary STL (binary with a "solid" header detected): solids, triangles, bounds, area, volume, closed/boundary edges, normal sanity, degenerate triangles, attribute colours |
| ply | .ply | PLY ascii / binary little / big endian: header (comments, obj_info, list properties), every element decoded, bounds, colours/normals/uv, face sizes |
| collada | .dae | COLLADA: asset/unit/up axis, geometries, materials/effects, images, cameras, lights, controllers, animations, visual scene node tree |
| 3ds | .3ds | 3D Studio: chunk tree, meshes (vertices/faces/uvs/face materials), materials + maps, lights, cameras, keyframer tracks |
| font | .ttf .otf .ttc .otc .woff .woff2 .dfont .cff | TrueType/OpenType/collections/WOFF/WOFF2 (pure-Python Brotli, glyf/hmtx transforms reversed) and bare CFF: table directory + checksums, name/OS/2/head/hhea/maxp/post/cmap/kern, per-glyph metrics + outlines (TrueType quadratic, CFF Type 2 cubic incl. CID-keyed; lossless point lists + SVG paths) |
| font_type1 | .pfb .pfa .t1 | Adobe Type 1: PFB segments / PFA (hex or binary eexec), FontInfo / font dict / Encoding, decrypted Private dict (blues, stems, lenIV, Subrs), Type 1 charstrings interpreted (flex, hint replacement, seac, div, sbw) -> per-glyph cubic outlines, widths, side bearings, encoding codes, Unicode guesses |
| font_afm | .afm .amfm .acfm | Adobe Font Metrics (AFM text, TN #5004): header keys (unknown kept), comments, direction metrics, per-glyph codes / widths (WX W0X W1X WY W VV) / names / bboxes / ligatures + Unicode guesses, track kerning, kern pairs (KP KPX KPY KPH, sets 0/1), composites (CC/PCC); AMFM / ACFM blocks kept generically; malformed lines -> warnings |
| font_pfm | .pfm | Windows Printer Font Metrics: PFMHEADER, width table, PFMEXTENSION, device / face names, EXTTEXTMETRIC, extent table (per-code widths), pair + track kerning, PostScript font name; unexplained bytes kept raw |
| generic | anything | magic sniffing, entropy, text decoding, strings, full content blob |

## Known limits

- The Windows build has only been tested under Wine and the Android build only on an emulator, not on real devices.
- A number of converters were validated on generated samples (and, where a reference tool exists, cross-checked against
  it) rather than on large sets of real files. Real-world files will find bugs; please open an issue with a sample.
- Encrypted payloads are not decrypted unless the format has a public key scheme (e.g. PDF/Office passwords). PSP
  `EBOOT.BIN` modules and similar are kept as raw bytes.
- See [`PROGRESS.md`](PROGRESS.md) for the detailed status, gaps and TODO list.

## Layout

- `src/a2t/core.py` – Report/Blob/Options/BinReader; `registry.py` – plug-in registry; `markdown.py` – renderer; `cli.py`
- `src/a2t/formats/*.py` – one module per format; `cfb.py` (OLE2) and `zipread.py` (tolerant ZIP) readers; `imaging.py`
- `src/a2t/vendor/fla_decoder/` – vendored MIT decoder for legacy binary FLA (see its LICENSE/NOTICE)
- `bridges/q0dump/` – optional Rust bridge to the real `q0s-format` crate (build: `tools/build_q0dump.sh`, binaries land in ignored `bin/`); the native Python decoder is used when it is absent
- `tools/` – sample generators and cross-checkers (`crosscheck_flp.py` needs `/workspace/venv310` with PyFLP)
- `tests/` – pytest suite on real and spec-built samples (`python3 -m pytest -q tests/`)

See `PROGRESS.md` for status, gaps and the prioritized TODO.

## License and credits

anything2text is released under the [MIT License](LICENSE). Third-party code, data tables and test files keep their
own licenses; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md). Releases: see [`RELEASING.md`](RELEASING.md).

Made by q0s0id.
