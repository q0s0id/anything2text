"""FMOD Sample Bank FSB5 (Unity AudioClip payloads, FMOD Studio banks); stdlib only.

Header (version, sample count, table sizes, codec), every sample header (frequency, channels, data offset, sample
count, extra chunks: channels/frequency/loop/vorbis setup CRC + seek table/...), name table, per-sample data.
PCM8/16/32/float samples are rewrapped as WAV children; other codecs (Vorbis needs FMOD's external setup headers,
ADPCM/MPEG/AT9/Opus ...) stay as raw per-sample blobs.
"""
from __future__ import annotations

import struct

from ..core import Blob, Report, partial_convert as _partial
from ..markdown import esc
from ..registry import register

CODECS = {0: "none", 1: "PCM8", 2: "PCM16", 3: "PCM24", 4: "PCM32", 5: "PCMFLOAT", 6: "GCADPCM", 7: "IMAADPCM", 8: "VAG",
          9: "HEVAG", 10: "XMA", 11: "MPEG", 12: "CELT", 13: "AT9", 14: "XWMA", 15: "VORBIS", 16: "FADPCM", 17: "OPUS"}
RATES = {0: 4000, 1: 8000, 2: 11000, 3: 11025, 4: 16000, 5: 22050, 6: 24000, 7: 32000, 8: 44100, 9: 48000, 10: 96000}
CHUNKS = {1: "channels", 2: "frequency", 3: "loop", 4: "free_comment", 6: "xma_seek", 7: "dsp_coefficients", 9: "atrac9_config",
          10: "xwma_config", 11: "vorbis_seek", 13: "peak_volume", 14: "vorbis_intra_layers", 15: "opus_data_size"}
MAX_SAMPLES = 100_000


def _wav(pcm, ch, rate, bits, fmt_tag=1):
    ba = ch * bits // 8
    fmt = struct.pack("<HHIIHH", fmt_tag, ch, rate, rate * ba, ba, bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm + (b"\0" if len(pcm) & 1 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def parse_fsb5(data):
    if data[:4] != b"FSB5":
        raise ValueError("not FSB5")
    ver, n, shs, nts, ds, mode = struct.unpack_from("<6I", data, 4)
    base = 0x40 if ver == 0 else 0x3C
    hdr = {"version": ver, "samples": n, "sample_headers_size": shs, "name_table_size": nts, "data_size": ds,
           "codec_id": mode, "codec": CODECS.get(mode, f"unknown {mode}"), "header_size": base,
           "header_extra": data[0x1C:base].hex()}
    if n > MAX_SAMPLES:
        raise ValueError(f"implausible sample count {n}")
    p = base
    samples = []
    for i in range(n):
        m, = struct.unpack_from("<Q", data, p)
        p += 8
        s = {"index": i, "frequency": RATES.get((m >> 1) & 0xF, f"index {(m >> 1) & 0xF}"), "channels": ((m >> 5) & 3) + 1,
             "data_offset": ((m >> 7) & 0x7FFFFFF) * 32, "num_samples": (m >> 34) & 0x3FFFFFFF, "chunks": []}
        nxt = m & 1
        while nxt:
            c, = struct.unpack_from("<I", data, p)
            p += 4
            nxt, size, typ = c & 1, (c >> 1) & 0xFFFFFF, (c >> 25) & 0x7F
            body = data[p:p + size]
            ch = {"type": CHUNKS.get(typ, typ), "size": size}
            if typ == 1 and size >= 1:
                ch["value"] = body[0]
                s["channels"] = body[0]
            elif typ == 2 and size >= 4:
                ch["value"] = struct.unpack_from("<I", body)[0]
                s["frequency"] = ch["value"]
            elif typ == 3 and size >= 8:
                ch["loop_start"], ch["loop_end"] = struct.unpack_from("<II", body)
            elif typ == 11 and size >= 4:
                ch["setup_crc32"] = f"0x{struct.unpack_from('<I', body)[0]:08x}"
                ch["seek_entries"] = (size - 4) // 8
                ch["raw"] = Blob(body, p)
            else:
                ch["raw"] = Blob(body, p)
            s["chunks"].append(ch)
            p += size
        samples.append(s)
    nt = base + shs
    if nts:
        for i, s in enumerate(samples):
            if nt + 4 * i + 4 <= len(data):
                o, = struct.unpack_from("<I", data, nt + 4 * i)
                z = data.find(b"\0", nt + o)
                if z > 0:
                    s["name"] = data[nt + o:z].decode("utf-8", "replace")
    d0 = base + shs + nts
    for i, s in enumerate(samples):
        a = d0 + s["data_offset"]
        b = d0 + (samples[i + 1]["data_offset"] if i + 1 < n else ds)
        s["data_range"] = [a, min(b, len(data))]
    return hdr, samples, d0


@register
class Fsb5Converter:
    id = "fsb5"
    name = "FMOD sample bank (FSB5)"
    extensions = (".fsb",)
    description = "FSB5 header, sample headers (rate/channels/samples/extra chunks), names; PCM samples as WAV children."

    def sniff(self, head, path):
        return 0.95 if head[:4] == b"FSB5" and len(head) >= 0x3C else 0.0

    @_partial
    def convert(self, rep, data, path, opts):
        from .containers import convert_child
        hdr, samples, d0 = parse_fsb5(data)
        bits = {1: 8, 2: 16, 3: 24, 4: 32, 5: 32}.get(hdr["codec_id"])
        for s in samples:
            a, b = s["data_range"]
            body = data[a:b]
            rate = s["frequency"] if isinstance(s["frequency"], int) else 44100
            if isinstance(s["frequency"], int) and s["frequency"]:
                s["duration_s"] = round(s["num_samples"] / s["frequency"], 6)
            if bits:
                pcm = body[:s["num_samples"] * s["channels"] * bits // 8] if s["num_samples"] else body
                if hdr["codec_id"] == 1:  # FSB PCM8 is signed; WAV 8-bit is unsigned
                    pcm = bytes((x + 128) & 255 for x in pcm)
                ch = convert_child(_wav(pcm, s["channels"], rate, bits, 3 if hdr["codec_id"] == 5 else 1),
                                   f"{path}!/{s.get('name') or 'sample_%d' % s['index']}.wav", opts)
                s["child"], s["detected"] = len(rep.children), ch.format_id
                rep.children.append(ch)
                if len(pcm) < len(body):
                    s["padding"] = Blob(body[len(pcm):], a + len(pcm), "bytes after the PCM frames")
            else:
                s["data"] = Blob(body, a, f"{hdr['codec']} sample data")
                if hdr["codec_id"] == 15:
                    s["note"] = "FMOD Vorbis: packets without setup headers (FMOD keeps them in its library, keyed by setup_crc32)"
        rep.data = {"header": hdr, "samples": samples}
        if samples and samples[-1]["data_range"][1] < len(data):
            rep.unparsed.append(Blob(data[samples[-1]["data_range"][1]:], samples[-1]["data_range"][1], "bytes after the sample data"))
        rep.summary = {"codec": hdr["codec"], "samples": len(samples), "version": hdr["version"],
                       "first": {k: samples[0].get(k) for k in ("name", "frequency", "channels", "num_samples", "duration_s")} if samples else None}
        cols = ["index", "name", "frequency", "channels", "num_samples", "duration_s", "data_offset"]
        rep.markdown_sections.append(("Samples", "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n" + "\n".join(
            "| " + " | ".join(esc(str(s.get(c, ""))) for c in cols) + " |" for s in samples[:2000])))
