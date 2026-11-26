# SWF test samples

Compiled `test.swf` files taken unchanged from the Ruffle test-suite
(https://github.com/ruffle-rs/ruffle, `tests/tests/swfs/**`, branch master, fetched 2026-11-25).
Ruffle is dual-licensed MIT / Apache-2.0; the `from_shumway` tests come from Mozilla Shumway (Apache-2.0).
File names are the original path with `/` replaced by `__`. No GPL (gnash) samples are included.

| file | why |
|---|---|
| avm1__goto_frame2__test.swf | AVM1 frame scripts, ConstantPool, DefineFunction2, labels, sprite; matches tests/samples/fla/avm1__goto_frame2__test.fla |
| avm2__bitmap_properties__test.swf | DoABC (3 classes), DefineBitsLossless, SymbolClass |
| from_shumway__acid__acid-text-3__test.swf | DefineFont3 + DefineText → text recovered via the code table |
| avm1__sound__test.swf | two DefineSound MP3 sounds with export names |
| avm1__bitmap_data_colortransform__test.swf | DefineBitsLossless2 (32-bit ARGB) |
| swf__swfs__DefineMorphShape-MX.swf | DefineMorphShape with morph gradient |
| avm1__button_v6__test.swf | DefineButton2 records |
| visual__filters__drop_shadow_angles__test.swf | PlaceObject3 with DropShadow filters |
| avm1__edittext_margins__test.swf | DefineEditText with HTML text and layout |
| from_shumway__bitmapdata__getpixel-from-embedded__test.swf | DefineBitsJPEG2 handed to the JPEG converter |
| visual__video__colorconversion__h263__test.swf | DefineVideoStream (Sorenson H.263, 640×480 = 16-bit custom picture size) + VideoFrame → FLV child |
| visual__video__vp6_inter_frames__test.swf | DefineVideoStream (On2 VP6, 16 frames: 1 key + 15 inter) → FLV child |
| avm2__textline_validity__test.swf | DefineFont4 with embedded OpenType CFF (CID-keyed) FontData → font child with CFF outlines |
