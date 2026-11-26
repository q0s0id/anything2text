"""Hand-made HTML samples for tests/samples/html/ (UTF-8 page with every block type, a legacy windows-1251
page declared by <meta>, an XHTML file with an XML declaration, a tag-soup page without </head>/<body>).

  python3 tools/gen_html_samples.py [outdir]
"""
import base64
import os
import sys

PNG = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                    "1f15c4890000000d49444154789c6360f8cfc000000301010018dd8db00000000049454e44ae426082")

PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="description" content="q0idmation toolkit overview">
<meta property="og:title" content="q0idmation">
<title>q0idmation — toolkit</title>
<link rel="stylesheet" href="/site.css">
<style>body {{ font-family: sans-serif; }}</style>
<script src="/app.js" defer></script>
<script>window.q0 = {{version: "beta.6"}};</script>
</head>
<body>
<!-- navigation -->
<nav><a href="/">Home</a> | <a href="/docs">Docs</a></nav>
<h1>q0idmation <small>toolkit</small></h1>
<p>A <strong>Rust</strong> animation editor with a <em>stroke-drawing</em> system. See
<a href="https://github.com/q0s0id/q0idmation">the repo</a> &amp; <code>q0lang</code>.</p>
<h2>Formats</h2>
<table>
<thead><tr><th>Tool</th><th>Extension</th><th>Notes</th></tr></thead>
<tbody>
<tr><td>q0editor</td><td>.q1s</td><td>projects</td></tr>
<tr><td>q0v</td><td>.q0v</td><td>lossless | PNG frames</td></tr>
<tr><td colspan="2">themes</td><td>.q7s</td></tr>
</tbody>
</table>
<h2>Steps</h2>
<ol>
<li>Install</li>
<li>Draw<ul><li>strokes</li><li>fills</li></ul></li>
<li>Export</li>
</ol>
<blockquote><p>Grown by word of mouth.</p></blockquote>
<pre>gorun!
  do! draw
gostop!</pre>
<p>Logo: <img src="data:image/png;base64,{base64.b64encode(PNG).decode()}" alt="q0 logo" width="1" height="1"></p>
<form action="/register" method="post"><input type="text" name="user" placeholder="user name"><input type="hidden" name="t" value="x"><button>Join</button></form>
<iframe src="https://q0id.com/player?embed=1" title="q0player"></iframe>
<hr>
<footer><p>&copy; 2026 Q0S0ID</p></footer>
</body>
</html>
"""

LEGACY = """<html><head><meta http-equiv="Content-Type" content="text/html; charset=windows-1251">
<title>Привет</title></head><body><h3>Заголовок</h3><p>Текст в кодировке windows-1251.</p></body></html>
"""

XHTML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE html>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en"><head><title>Chapter</title></head>
<body><section><h2>Chapter 1</h2><p>Self-closing <br/> break and <span>inline</span> text.</p><dl><dt>q0v</dt><dd>video</dd></dl></section></body></html>
"""

SOUP = """<html><head><title>soup
<p>No closing head, no body tag.<p>Second para with <b>bold <i>both</b> italic</i>
<ul><li>one<li>two</ul><table><tr><td>a<td>b<tr><td>c</table>
"""


def main(out):
    os.makedirs(out, exist_ok=True)
    files = {"page.html": PAGE.encode("utf-8"), "legacy-cp1251.htm": LEGACY.encode("cp1251"),
             "chapter.xhtml": XHTML.encode("utf-8"), "soup.html": SOUP.encode("utf-8")}
    for n, b in files.items():
        with open(os.path.join(out, n), "wb") as f:
            f.write(b)
        print(n, len(b))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "tests", "samples", "html"))
