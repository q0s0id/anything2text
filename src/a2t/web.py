"""Minimal stdlib web UI: `python3 -m a2t serve [--host 127.0.0.1] [--port 8765]`.

GET /           single page (drag & drop / upload, pick output, copy + download)
POST /convert   raw file body; query: name=<filename>&format=md|json|html[&summary_only=1]
                -> JSON {format_id, format_name, output, output_format, filename, errors}
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from .core import Options
from .html import render_html, summary_view
from .markdown import render
from .registry import convert_file

DEFAULT_MAX_BYTES = 64 * 1024 * 1024

PAGE = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>anything2text</title>
<style>
body{font:14px/1.45 system-ui,sans-serif;margin:0;padding:1.5em;background:#fafafa;color:#222;max-width:1100px}
#drop{border:2px dashed #999;border-radius:8px;padding:2em;text-align:center;background:#fff;cursor:pointer}
#drop.over{border-color:#05a;background:#eef6ff}
.row{margin:.8em 0}button,select{font-size:14px;padding:.3em .7em}
pre{background:#fff;border:1px solid #ddd;padding:.7em;white-space:pre-wrap;max-height:65vh;overflow:auto;font:12.5px ui-monospace,Consolas,monospace}
iframe{width:100%;height:65vh;border:1px solid #ddd;background:#fff}
#status{color:#555}.err{color:#b00}
</style></head><body>
<h1>anything2text</h1>
<div id="drop">Drop a file here or click to choose<input type="file" id="file" hidden></div>
<div class="row">Output: <select id="fmt"><option value="md">Markdown</option><option value="json">JSON</option><option value="html">HTML</option></select>
<label><input type="checkbox" id="sum"> summary only</label>
<label title="for password-protected Office files (.docx/.xlsx/.pptx, .doc/.xls/.ppt), PDFs, 7-Zip / ZIP / RAR 5 archives and encrypted Inno Setup installers; Office defaults are always tried">password <input type="password" id="pw" size="12" autocomplete="off"></label>
<button id="go" disabled>Convert</button> <span id="status"></span></div>
<div class="row" id="actions" hidden><b>Detected:</b> <span id="det"></span>
 <button id="copy">Copy</button> <button id="dl">Download</button></div>
<div id="out"></div>
<script>
var f=null,res=null,maxb=__MAX__;
var drop=document.getElementById('drop'),inp=document.getElementById('file'),go=document.getElementById('go'),st=document.getElementById('status');
function pick(x){f=x;st.textContent=x.name+' ('+x.size+' bytes)';go.disabled=false;if(x.size>maxb){st.innerHTML='<span class=err>too large (limit '+maxb+' bytes)</span>';go.disabled=true}}
drop.onclick=function(){inp.click()};inp.onchange=function(){if(inp.files[0])pick(inp.files[0])};
drop.ondragover=function(ev){ev.preventDefault();drop.classList.add('over')};
drop.ondragleave=function(){drop.classList.remove('over')};
drop.ondrop=function(ev){ev.preventDefault();drop.classList.remove('over');if(ev.dataTransfer.files[0])pick(ev.dataTransfer.files[0])};
go.onclick=function(){if(!f)return;go.disabled=true;st.textContent='converting…';
 var fmt=document.getElementById('fmt').value,q='name='+encodeURIComponent(f.name)+'&format='+fmt+(document.getElementById('sum').checked?'&summary_only=1':'');
 var hd={},pw=document.getElementById('pw').value;if(pw)hd['X-A2T-Password']=encodeURIComponent(pw);
 fetch('convert?'+q,{method:'POST',body:f,headers:hd}).then(function(r){return r.json()}).then(function(j){go.disabled=false;
  if(j.error){st.innerHTML='<span class=err></span>';st.firstChild.textContent=j.error;return}
  res=j;st.textContent='done';document.getElementById('actions').hidden=false;
  document.getElementById('det').textContent=j.format_id+' ('+j.format_name+')'+(j.errors?' — '+j.errors+' error(s)':'');
  var o=document.getElementById('out');o.innerHTML='';
  if(j.output_format==='html'){var fr=document.createElement('iframe');fr.setAttribute('sandbox','allow-scripts');fr.srcdoc=j.output;o.appendChild(fr)}
  else{var p=document.createElement('pre');p.textContent=j.output;o.appendChild(p)}
 }).catch(function(e){go.disabled=false;st.textContent='error: '+e})};
document.getElementById('copy').onclick=function(){if(res)navigator.clipboard.writeText(res.output).then(function(){st.textContent='copied'})};
document.getElementById('dl').onclick=function(){if(!res)return;var types={md:'text/markdown',json:'application/json',html:'text/html'};
 var a=document.createElement('a');a.href=URL.createObjectURL(new Blob([res.output],{type:types[res.output_format]+';charset=utf-8'}));a.download=res.filename;a.click()};
</script></body></html>"""


def convert_upload(data: bytes, name: str, fmt: str, summary_only: bool = False, opts: Options | None = None) -> dict:
    opts = opts or Options()
    name = os.path.basename(name.replace("\\", "/")).replace("\0", "")
    if name in ("", ".", ".."):
        name = "upload.bin"
    tmp = tempfile.mkdtemp(prefix="a2t-web-")
    try:
        p = os.path.join(tmp, name)
        with open(p, "wb") as fh:
            fh.write(data)
        rep = convert_file(p, opts)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    rep.source["path"] = name  # don't leak temp paths
    view = summary_view(rep) if summary_only else rep
    if fmt == "json":
        out = json.dumps(view.to_json(opts), ensure_ascii=False, indent=2)
    elif fmt == "html":
        out = render_html(view, opts)
    else:
        fmt, out = "md", render(view, opts)
    return {"format_id": rep.format_id, "format_name": rep.format_name, "output_format": fmt,
            "output": out, "filename": f"{name}.{fmt}", "errors": len(rep.errors)}


def make_handler(max_bytes: int = DEFAULT_MAX_BYTES):
    class H(BaseHTTPRequestHandler):
        server_version = "a2t"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: dict) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                self._send(200, PAGE.replace("__MAX__", str(max_bytes)).encode("utf-8"), "text/html; charset=utf-8")
            elif path == "/health":
                self._json(200, {"ok": True})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            if u.path != "/convert":
                return self._json(404, {"error": "not found"})
            q = parse_qs(u.query)
            try:
                n = int(self.headers.get("Content-Length") or "-1")
            except ValueError:
                n = -1
            if n < 0:
                return self._json(411, {"error": "Content-Length required"})
            if n > max_bytes:
                return self._json(413, {"error": f"file too large ({n} bytes; limit {max_bytes})"})
            data = self.rfile.read(n)
            fmt = (q.get("format") or ["md"])[0]
            if fmt not in ("md", "json", "html"):
                return self._json(400, {"error": "format must be md, json or html"})
            pw = self.headers.get("X-A2T-Password")  # header, not query string: kept out of URLs/logs
            opts = Options(passwords=(unquote(pw),)) if pw else None
            try:
                res = convert_upload(data, (q.get("name") or ["upload.bin"])[0], fmt,
                                     (q.get("summary_only") or ["0"])[0] in ("1", "true", "yes"), opts)
            except Exception as ex:  # pragma: no cover
                return self._json(500, {"error": f"{type(ex).__name__}: {ex}"})
            self._json(200, res)

    return H


def make_server(host: str = "127.0.0.1", port: int = 8765, max_bytes: int = DEFAULT_MAX_BYTES) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(max_bytes))


def serve(host: str = "127.0.0.1", port: int = 8765, max_bytes: int = DEFAULT_MAX_BYTES) -> int:
    srv = make_server(host, port, max_bytes)
    h, p = srv.server_address[:2]
    print(f"a2t web UI on http://{h}:{p}/  (limit {max_bytes} bytes, Ctrl+C to stop)", file=sys.stderr)
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("warning: listening on a non-localhost address; anyone who can reach it can upload files", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


def serve_in_thread(host: str = "127.0.0.1", port: int = 0, max_bytes: int = DEFAULT_MAX_BYTES):
    srv = make_server(host, port, max_bytes)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t
