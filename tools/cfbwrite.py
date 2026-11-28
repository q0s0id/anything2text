"""Minimal Compound File Binary (OLE2) writer for test samples (v3, 512-byte sectors, mini stream for
streams < 4096 bytes, balanced directory trees). Dev tool only.

  build_cfb({"Stream": b"...", "Storage/": {"Sub": b"..."}}, root_clsid=b"") -> bytes
A dict value that is a dict is a storage; bytes are streams.
"""
import struct

FREE, END, FATSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF


class _Node:
    def __init__(self, name, kind, data=b"", kids=None, clsid=b"\0" * 16):
        self.name, self.kind, self.data, self.kids, self.clsid = name, kind, data, kids or [], clsid
        self.sid = None
        self.left = self.right = self.child = NOSTREAM
        self.start, self.size = END, 0


def _tree(d):
    out = []
    for name, v in d.items():
        if name == "__clsid__":
            continue
        if isinstance(v, dict):  # storage; an optional "__clsid__" key (16 bytes) sets its CLSID
            out.append(_Node(name, 1, kids=_tree(v), clsid=v.get("__clsid__", b"\0" * 16)))
        else:
            out.append(_Node(name, 2, data=bytes(v)))
    return out


def _key(n):
    return (len(n.name), n.name.upper())


def _balance(nodes):
    if not nodes:
        return NOSTREAM
    nodes = sorted(nodes, key=_key)
    mid = len(nodes) // 2
    n = nodes[mid]
    n.left = _balance(nodes[:mid])
    n.right = _balance(nodes[mid + 1:])
    return n.sid


def build_cfb(tree: dict, root_clsid: bytes = b"\0" * 16) -> bytes:
    root = _Node("Root Entry", 5, kids=_tree(tree), clsid=root_clsid)
    order = []

    def number(n):
        n.sid = len(order)
        order.append(n)
        for k in n.kids:
            number(k)
    number(root)

    def link(n):
        if n.kids:
            n.child = _balance(n.kids)
            for k in n.kids:
                link(k)
    link(root)
    # mini stream
    mini = bytearray()
    minifat = []
    big = []
    for n in order:
        if n.kind != 2:
            continue
        n.size = len(n.data)
        if n.size == 0:
            n.start = END
        elif n.size < 4096:
            n.start = len(mini) // 64
            cnt = (n.size + 63) // 64
            minifat += [n.start + i + 1 for i in range(cnt - 1)] + [END]
            mini += n.data + b"\0" * (cnt * 64 - n.size)
        else:
            big.append(n)
    secs = lambda b: (len(b) + 511) // 512
    dir_bytes = bytearray()
    ndir = (len(order) + 3) // 4
    mf_bytes = b"".join(struct.pack("<I", x) for x in minifat)
    n_mf = secs(mf_bytes)
    n_mini = secs(mini)
    n_big = [secs(n.data) for n in big]
    data_secs = ndir + n_mf + n_mini + sum(n_big)
    nfat = 1
    while nfat * 128 < data_secs + nfat:
        nfat += 1
    assert nfat <= 109
    fat = [FATSECT] * nfat
    cur = nfat

    def chain(count):
        nonlocal cur
        start = cur
        for i in range(count):
            fat.append(cur + 1 if i < count - 1 else END)
            cur += 1
        return start if count else END
    dir_start = chain(ndir)
    mf_start = chain(n_mf)
    mini_start = chain(n_mini)
    for n, c in zip(big, n_big):
        n.start = chain(c)
    root.start = mini_start if mini else END
    root.size = len(mini)
    fat += [FREE] * (nfat * 128 - len(fat))
    for n in order:
        nm = n.name.encode("utf-16-le") + b"\0\0"
        e = nm.ljust(64, b"\0") + struct.pack("<HBB", len(nm), n.kind, 1) + struct.pack("<III", n.left, n.right, n.child)
        e += n.clsid + struct.pack("<I", 0) + b"\0" * 16 + struct.pack("<IQ", n.start, n.size)
        dir_bytes += e
    while len(dir_bytes) % 512:
        dir_bytes += (b"\0" * 64 + struct.pack("<HBB", 0, 0, 0) + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM)
                      + b"\0" * 36 + struct.pack("<IQ", 0, 0))[:128]
    hdr = bytes.fromhex("d0cf11e0a1b11ae1") + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\0" * 6
    hdr += struct.pack("<IIIIIIIII", 0, nfat, dir_start, 0, 4096, mf_start if n_mf else END, n_mf, END, 0)
    difat = list(range(nfat)) + [FREE] * (109 - nfat)
    hdr += b"".join(struct.pack("<I", x) for x in difat)
    pad = lambda b: bytes(b) + b"\0" * (-len(b) % 512)
    body = b"".join(struct.pack("<I", x) for x in fat)
    body += pad(dir_bytes) + pad(mf_bytes) + pad(mini) + b"".join(pad(n.data) for n in big)
    return hdr + body
