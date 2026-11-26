"""Cross-check the a2t EPUB converter against EbookLib (dev venv only: /workspace/a2t-devvenv):
DC metadata (title, creators, language, identifiers), manifest (id -> path, media type), spine order
(idref, linear) and the table of contents labels (EbookLib reads nav for EPUB 3, NCX otherwise; both
are compared when present), plus chapter body word sets vs html2text where installed.

  /workspace/a2t-devvenv/bin/python tools/crosscheck_epub.py [files or dirs]   (default tests/samples/epub)
"""
import os
import sys
import warnings

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from a2t.formats.epub import flat_toc  # noqa: E402
from a2t.registry import convert_file  # noqa: E402

warnings.filterwarnings("ignore")


def ref_toc(toc, out):
    from ebooklib import epub
    for t in toc:
        if isinstance(t, tuple):
            sec, kids = t
            out.append(" ".join(sec.title.split()))
            ref_toc(kids, out)
        elif isinstance(t, (epub.Link, epub.Section)):
            out.append(" ".join(t.title.split()))
    return out


def check(path):
    from ebooklib import epub
    bad = []
    rep = convert_file(path)
    if rep.format_id != "epub":
        return [f"{path}: detected as {rep.format_id}"]
    b = rep.data["book"]
    ref = epub.read_epub(path, options={"ignore_ncx": False})
    md = b["metadata"]
    titles = [v for v, _ in ref.get_metadata("DC", "title")]
    if titles and md.get("title") not in titles:
        bad.append(f"title {md.get('title')!r} not in {titles}")
    cre = [v for v, _ in ref.get_metadata("DC", "creator")]
    if [c["name"] for c in md.get("creators", [])] != cre:
        bad.append(f"creators {md.get('creators')} vs {cre}")
    lang = [v for v, _ in ref.get_metadata("DC", "language")]
    if lang and md.get("language") != lang[0]:
        bad.append(f"language {md.get('language')} vs {lang}")
    ids = [v for v, _ in ref.get_metadata("DC", "identifier")]
    if [i["value"] for i in md.get("identifiers", [])] != ids:
        bad.append(f"identifiers {md.get('identifiers')} vs {ids}")
    opf_dir = os.path.dirname(b["opf_path"])
    ours = {m["id"]: (m["path"], m["media_type"]) for m in b["manifest"]}
    for it in ref.get_items():
        if it.id not in ours:
            continue
        p = os.path.normpath(os.path.join(opf_dir, it.file_name)) if opf_dir else os.path.normpath(it.file_name)
        if ours[it.id][0] != p or ours[it.id][1] != it.media_type:
            bad.append(f"manifest {it.id}: {ours[it.id]} vs {(p, it.media_type)}")
    rs = [(i, l if isinstance(l, bool) else l != "no") for i, l in ref.spine]
    os_ = [(c["idref"], c["linear"]) for c in b["chapters"]]
    if rs != os_:
        bad.append(f"spine {os_} vs {rs}")
    labels = ref_toc(ref.toc, [])
    nav = [e["label"] for e in flat_toc(b["toc"].get("nav", {}).get("toc", {}).get("entries", []))]
    ncx = [e["label"] for e in flat_toc(b["toc"].get("ncx", {}).get("nav_map", []))]
    if labels not in (nav, ncx):  # EbookLib prefers the NCX when there is one
        bad.append(f"toc nav={nav} ncx={ncx} vs {labels}")
    try:
        import html2text
        h = html2text.HTML2Text()
        h.body_width = 0
        for c in b["chapters"]:
            if "markdown" not in c:
                continue
            it = next((x for x in ref.get_items() if os.path.normpath(os.path.join(opf_dir, x.file_name)) == (c.get("fallback_used") or c["path"])), None)
            if it is None:
                continue
            strip = lambda s: {w.strip("*_`#[]()!|>-.:,") for w in s.split()} - {""}
            a, r = strip(c["markdown"]), strip(h.handle(it.get_content().decode("utf-8", "replace")))
            miss = {w for w in r - a if not w.startswith(("../", "http")) and "." not in w and "\\" not in w and "/" not in w}
            if miss:
                bad.append(f"chapter {c['path']}: words only in html2text: {sorted(miss)[:10]}")
    except ImportError:
        pass
    return [f"{path}: {x}" for x in bad]


def generate(outdir, n=5):
    """Books written by EbookLib itself (nav + NCX + chapters + image), independent of our sample generator."""
    from ebooklib import epub
    paths = []
    for k in range(n):
        b = epub.EpubBook()
        b.set_identifier(f"gen-{k}")
        b.set_title(f"Generated book {k} — тест")
        b.set_language("en")
        b.add_author("Артем")
        b.add_author("Goji")
        chs = []
        for i in range(k + 2):
            c = epub.EpubHtml(title=f"Chapter {i}", file_name=f"chap_{i}.xhtml", lang="en")
            c.content = f"<h1>Chapter {i}</h1><p>Paragraph {i} with <b>bold</b> text and a <a href='https://q0id.com/{i}'>link</a>.</p><ul><li>item{i}a</li><li>item{i}b</li></ul>"
            b.add_item(c)
            chs.append(c)
        b.add_item(epub.EpubItem(uid="img", file_name="images/x.png", media_type="image/png",
                                 content=bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                                                       "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")))
        b.toc = [epub.Link(chs[0].file_name, "Intro", "intro"), (epub.Section("Part"), chs[1:])]
        b.add_item(epub.EpubNcx())
        b.add_item(epub.EpubNav())
        b.spine = ["nav"] + chs
        p = os.path.join(outdir, f"gen{k}.epub")
        epub.write_epub(p, b)
        paths.append(p)
    return paths


def main(args):
    if args[:1] == ["--generate"]:
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            paths = generate(d, int(args[1]) if len(args) > 1 else 5)
            bad = [x for p in paths for x in check(p)]
            for x in bad:
                print("MISMATCH", x)
            print(f"{len(paths)} generated books, {len(bad)} mismatches")
            return 1 if bad else 0
    paths = []
    for a in args or [os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "epub")]:
        paths += [os.path.join(a, f) for f in sorted(os.listdir(a)) if f.endswith(".epub")] if os.path.isdir(a) else [a]
    bad = []
    for p in paths:
        bad += check(p)
    for x in bad:
        print("MISMATCH", x)
    print(f"{len(paths)} books, {len(bad)} mismatches")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
