"""Exact accounting of the CPicSprite / CPicButton / CPicSwf instance tails (a2t, 2026-11-26).

The range of a tail is found by decoder.resync() (up to the parent's end marker / next
sibling class tag).  This module then walks the bytes of that range and turns EVERY byte
into an item: MFC Unicode CStrings (FF FE FF len [u16 len]) are decoded, everything else is
kept as raw runs with absolute offsets.  Only fields that are justified by the corpus
(SWF twin or text content) get names; the rest are `raw_*` fields.

Justification (corpus, 51 binary FLAs):
  * sprite instance name = 3rd string of a sprite tail -> 'childinst' ==
    PlaceObject name of the SWF twin avm1__custom_clip_methods (matrix tx/ty 106/94 equal
    to symbol_matrix).
  * component XML = the last string (UTF-16 `<component metaDataFetched=...>`), params of a
    v2 component = records `03 name 08 <type> ... value ... name GUID category flag`.
    type 7 for the Boolean parameters enabled/visible (value 'true'), 6 for the Number
    parameters minHeight/minWidth (value '0'), 2 for 'labels' (no value string).
  * button actions = the `on(press) {...}` string of a CPicButton (CS4 schema 19).
"""
from __future__ import annotations

import struct

STR_MARK = b'\xff\xfe\xff'


def _read_str(buf: bytes, i: int, end: int):
    """(text, next_pos) for an MFC Unicode CString at i, else None."""
    if buf[i:i + 3] != STR_MARK or i + 4 > end:
        return None
    ln = buf[i + 3]
    j = i + 4
    if ln == 0xFF:
        if j + 2 > end:
            return None
        ln = struct.unpack_from('<H', buf, j)[0]
        j += 2
    if j + 2 * ln > end:
        return None
    return buf[j:j + 2 * ln].decode('utf-16le', 'replace'), j + 2 * ln


def tokenize(buf: bytes, start: int, end: int) -> list[dict]:
    """Split buf[start:end] into string items and raw runs (absolute offsets)."""
    items: list[dict] = []
    i = start
    rs = start
    while i < end:
        s = _read_str(buf, i, end) if buf[i] == 0xFF else None
        if s is not None:
            if rs < i:
                items.append({'kind': 'raw', 'offset': rs, 'length': i - rs, 'hex': buf[rs:i].hex()})
            items.append({'kind': 'str', 'offset': i, 'length': s[1] - i, 'text': s[0]})
            i = rs = s[1]
        else:
            i += 1
    if rs < end:
        items.append({'kind': 'raw', 'offset': rs, 'length': end - rs, 'hex': buf[rs:end].hex()})
    return items


def _kinds(items):
    return ''.join('s' if it['kind'] == 'str' else 'r' for it in items)


def _u32(it, at):
    return struct.unpack_from('<I', bytes.fromhex(it['hex']), at)[0]


def _parse_params(items: list[dict], k: int, count: int):
    """Component parameter records starting at items[k] (raw run beginning with 03).
    Returns (params, next_k) or None if the pattern does not hold."""
    # Flatten: each record spans raw(03) str(name) raw(08 type ..) [str(value) raw(type ..)] str(name) raw(00 guid16) str(category) raw(flag u32 [03 ...])
    params = []
    for n in range(count):
        # raw ending with 03 (the first record's 03 closes the 02-count raw)
        if n == 0:
            r0 = items[k - 1]
            if not r0['hex'].endswith('03'):
                return None
        if k >= len(items) or items[k]['kind'] != 'str':
            return None
        name = items[k]['text']
        t = items[k + 1] if k + 1 < len(items) else None
        if not t or t['kind'] != 'raw' or not t['hex'].startswith('08'):
            return None
        ptype = int(t['hex'][2:4], 16)
        p = {'name': name, 'type_code': ptype, 'offset': items[k]['offset']}
        k += 2
        if ptype in (6, 7):
            if items[k]['kind'] != 'str':
                return None
            p['value'] = items[k]['text']
            k += 1
            if items[k]['kind'] != 'raw' or items[k]['hex'][:2] != f'{ptype:02x}':
                return None
            k += 1
        if items[k]['kind'] != 'str' or items[k]['text'] != name:
            return None
        k += 1
        g = items[k]
        if g['kind'] != 'raw' or len(g['hex']) < 34 or g['hex'][:2] != '00':
            return None
        p['guid_raw'] = g['hex'][2:34]
        p['guid'] = _guid(bytes.fromhex(g['hex'][2:34]))
        k += 1
        # the raw run holding the guid may be followed directly by the category string
        if items[k]['kind'] != 'str':
            return None
        p['category'] = items[k]['text']
        k += 1
        params.append(p)
        if n < count - 1:
            tr = items[k]
            if tr['kind'] != 'raw' or not tr['hex'].endswith('03') or len(tr['hex']) != 10:
                return None
            p['raw_flag_u32'] = _u32(tr, 0)
            k += 1
    return params, k


def _guid(b: bytes) -> str:
    a, b2, c = struct.unpack_from('<IHH', b, 0)
    return f'{a:08x}-{b2:04x}-{c:04x}-{b[8:10].hex()}-{b[10:16].hex()}'


def parse_tail(buf: bytes, start: int, end: int, cls: str) -> dict:
    """Account for every byte of buf[start:end]; name only the justified fields."""
    items = tokenize(buf, start, end)
    kinds = _kinds(items)
    out: dict = {'offset': start, 'length': end - start, 'items': items}
    fields: dict = {}
    form = 'unknown'
    # CPicSprite (sprite_schema 1 instance): raw10 s raw24 s s raw22 s
    if cls == 'CPicSprite' and kinds == 'rsrssrs' and items[0]['length'] == 10 \
            and items[2]['length'] == 24 and items[5]['length'] == 22:
        form = 'sprite_instance_v1'
        fields['instance_name'] = items[4]['text']
        if items[6]['text']:
            fields['component_xml'] = items[6]['text']
        if items[1]['text'] or items[3]['text']:
            fields['raw_str_1'] = items[1]['text']
            fields['raw_str_2'] = items[3]['text']
        r24 = bytes.fromhex(items[2]['hex'])
        r22 = bytes.fromhex(items[5]['hex'])
        fields['raw_u32_block1'] = list(struct.unpack('<6I', r24))
        fields['raw_u32_block2_counter'] = struct.unpack_from('<I', r22, 18)[0]
        fields['raw_block2_hex'] = r22[:18].hex()
    # CPicSwf (v2 component instance): raw s s raw(...02 count 03) params... raw s
    elif cls == 'CPicSwf' and kinds[:4] == 'rssr' and items[3]['hex'].startswith('02') \
            and len(items[3]['hex']) == 12:
        n = struct.unpack('<I', bytes.fromhex(items[3]['hex'][2:10]))[0]
        res = _parse_params(items, 4, n)
        if res is not None:
            params, k = res
            rest = items[k:]
            if _kinds(rest) == 'rsr' or _kinds(rest) == 'rs':
                form = 'swf_component_instance'
                fields['instance_name'] = items[1]['text'] or items[2]['text']
                fields['raw_str_1'] = items[1]['text']
                fields['raw_str_2'] = items[2]['text']
                fields['component_params'] = params
                fields['raw_params_trailer_hex'] = rest[0]['hex']
                fields['component_xml'] = rest[1]['text']
    # CPicButton CS4 (schema 19): raw s raw s(actions) raw s raw
    elif cls == 'CPicButton' and kinds == 'rsrsrsr':
        form = 'button_v19'
        fields['button_actions'] = items[3]['text']
        fields['raw_str_1'] = items[1]['text']
        fields['raw_str_3_unverified_instance_name'] = items[5]['text']
    # CPicButton MX (schema 10): no strings
    elif cls == 'CPicButton' and kinds == 'r':
        form = 'button_mx_raw'
    out['form'] = form
    out['fields'] = fields
    out['structured'] = form != 'unknown'
    out['raw_bytes'] = sum(it['length'] for it in items if it['kind'] == 'raw')
    out['string_bytes'] = sum(it['length'] for it in items if it['kind'] == 'str')
    return out
