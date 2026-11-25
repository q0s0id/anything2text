# FLA test samples

All `.fla` files here are real Flash/Animate authoring documents taken unchanged from the
Ruffle test-suite: https://github.com/ruffle-rs/ruffle (`tests/tests/swfs/**`, branch master,
fetched 2026-11-25). Ruffle is dual-licensed MIT / Apache-2.0. File names are the original
path with `/` replaced by `__`.

| file | container | why it is here |
|---|---|---|
| avm1__goto_frame2__test.fla | XFL zip (CS6) | 2 scenes, 17 frame scripts, labels, symbol with shapes; zip with wrong EOCD size |
| from_shumway__acid__acid-text__test.fla | XFL zip | dynamic text runs |
| avm2__bitmap_properties__test.fla | XFL zip | DOMBitmapItem + palette bitmap .dat + PNG |
| from_shumway__acid__acid-mask__test.fla | XFL zip | groups, folders, motion-object tweens (AnimationCore) |
| avm2__bevel_filter__test.fla | XFL zip | filters |
| avm2__soundmixer_stopall__test.fla | XFL zip | DOMSoundItem (MP3 .dat) |
| swf__tests__swfs__DefineVideoStream.fla | XFL zip | DOMVideoItem / video instance |
| swf__tests__swfs__DefineButton-MX.fla | OLE2 (Flash MX) | pre-Unicode strings, button symbol |
| avm1__custom_clip_methods__test.fla | OLE2 (MX 2004/8) | Page + Symbol streams, AS2 scripts, publish settings |
| avm1__movieclip_library_state_values__test.fla | OLE2 (CS4-era) | timestamped `P 1 t` / `S 1 t` streams |
| avm1__edittext_margins__test.fla | OLE2 | text fields created from script |
| avm1__movieclip_get_instance_at_depth__test.fla | OLE2 (Flash 8) | CPicSprite followed by sibling CPicTexts in one frame (resync must stop at the sibling tag) |
| avm1__movieclip_invalid_get_bounds_6__BoundsChild8.fla | OLE2 (CS4) | CPicSwf (v2 component instance) on a frame; CS4 layer schema 13 |
