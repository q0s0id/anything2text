"""Android glue for anything2text: runs the stock a2t web UI (a2t.web) inside the app.

Nothing in the converters is touched. This module only
  * starts a2t.web's HTTP server on 127.0.0.1 in a background thread,
  * patches the served page at runtime (mobile viewport, native file save/share/copy hooks, shared-file intake),
  * adds a few token-protected /_android/* endpoints used by the WebView bridge.
"""
import os
import threading
import urllib.parse

DEFAULT_PORT = 8765
_state = {}


def _extra_page_js():
    return r"""
<script>
(function(){
 var A=window.A2TAndroid; if(!A) return;   // native bridge (WebMessageListener restricted to this page's origin, not injected into sandboxed iframes)
 function post(o){A.postMessage(JSON.stringify(o))}
 function T(){return window.__a2tToken||''}
 function q(o){var s=[];for(var k in o)s.push(k+'='+encodeURIComponent(o[k]));return s.join('&')}
 // Save: the stock page downloads via <a download href=blob:...>, which a WebView cannot do. Hand the bytes to the app instead.
 function saveBlob(blob,name,share){
   return fetch('/_android/export?'+q({t:T(),name:name}),{method:'POST',body:blob}).then(function(r){return r.json()}).then(function(j){
     if(j.error){post({op:'toast',text:j.error});return}
     post({op:share?'share':'save',id:j.id,name:name,mime:blob.type||'text/plain'});
   }).catch(function(e){post({op:'toast',text:'save failed: '+e})});
 }
 var origClick=HTMLAnchorElement.prototype.click;
 HTMLAnchorElement.prototype.click=function(){
   if(this.download && this.href.indexOf('blob:')===0){
     var n=this.download;fetch(this.href).then(function(r){return r.blob()}).then(function(b){saveBlob(b,n,false)});return;}
   return origClick.apply(this,arguments);
 };
 var dl=document.getElementById('dl');
 if(dl){dl.textContent='Save to Downloads';
   var sh=document.createElement('button');sh.textContent='Share';sh.style.marginLeft='.4em';dl.parentNode.insertBefore(sh,dl.nextSibling);
   sh.onclick=function(){ if(!res)return; var types={md:'text/markdown',json:'application/json',html:'text/html'};
     saveBlob(new Blob([res.output],{type:types[res.output_format]+';charset=utf-8'}),res.filename,true)};}
 var cp=document.getElementById('copy');
 if(cp){cp.onclick=function(){ if(res) post({op:'copy',text:res.output}) }}
 // Files shared/opened into the app: fetch from the app (token-protected), then run the normal pick() + Convert flow.
 window.a2tShared=function(name){
   fetch('/_android/shared?'+q({t:T(),name:name})).then(function(r){ if(!r.ok) throw new Error('HTTP '+r.status); return r.blob()}).then(function(b){
     pick(new File([b],name,{type:b.type||'application/octet-stream'})); if(!go.disabled) go.click();
   }).catch(function(e){st.textContent='could not open shared file: '+e});
 };
 post({op:'ready'});
})();
</script>"""


def _patch_page(web):
    meta = '<meta name="viewport" content="width=device-width,initial-scale=1">'
    css = "<style>body{padding:.8em!important;word-break:break-word}pre{font-size:11px!important}button,select{min-height:40px}#drop{padding:2.2em 1em!important}</style>"
    page = web.PAGE
    if meta not in page:
        page = page.replace('<meta charset="utf-8">', '<meta charset="utf-8">' + meta + css, 1)
        page = page.replace("</body></html>", _extra_page_js() + "</body></html>")
    web.PAGE = page


def _safe(name):
    name = os.path.basename((name or "").replace("\\", "/")).replace("\0", "")
    return name if name not in ("", ".", "..") else None


def _make_handler_factory(web, token, shared_dir, export_dir, orig):
    def make_handler(max_bytes=web.DEFAULT_MAX_BYTES):
        base = orig(max_bytes)

        class H(base):
            def _authed(self, q):
                return (q.get("t") or [""])[0] == token

            def do_GET(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/_android/shared":
                    q = urllib.parse.parse_qs(u.query)
                    name = _safe((q.get("name") or [""])[0])
                    p = name and os.path.join(shared_dir, name)
                    if not self._authed(q) or not p or not os.path.isfile(p):
                        return self._json(403, {"error": "forbidden"})
                    with open(p, "rb") as fh:
                        data = fh.read()
                    return self._send(200, data, "application/octet-stream")
                if u.path == "/_android/info":
                    return self._json(200, {"app": "anything2text-android", "version": version(),
                                            "formats": formats_count(), "port": _state.get("port")})
                return super().do_GET()

            def do_POST(self):
                u = urllib.parse.urlparse(self.path)
                if u.path == "/_android/export":
                    q = urllib.parse.parse_qs(u.query)
                    if not self._authed(q):
                        return self._json(403, {"error": "forbidden"})
                    try:
                        n = int(self.headers.get("Content-Length") or "-1")
                    except ValueError:
                        n = -1
                    if n < 0:
                        return self._json(411, {"error": "Content-Length required"})
                    if n > 512 * 1024 * 1024:
                        return self._json(413, {"error": "output too large to export"})
                    _state["export_seq"] = _state.get("export_seq", 0) + 1
                    eid = "e%d" % _state["export_seq"]
                    tmp = os.path.join(export_dir, eid)
                    left = n
                    with open(tmp, "wb") as fh:
                        while left > 0:
                            chunk = self.rfile.read(min(left, 1 << 20))
                            if not chunk:
                                break
                            fh.write(chunk)
                            left -= len(chunk)
                    return self._json(200, {"id": eid})
                return super().do_POST()

        return H

    return make_handler


def start(files_dir, cache_dir, token, port=DEFAULT_PORT):
    """Start the server (idempotent). Returns the bound port."""
    if "port" in _state:
        return _state["port"]
    from a2t import web

    threading.stack_size(32 * 1024 * 1024)  # deep recursive decoders: don't rely on bionic's 1 MB default thread stack
    shared_dir = os.path.join(cache_dir, "shared")
    export_dir = os.path.join(cache_dir, "exports")
    for d in (shared_dir, export_dir):
        os.makedirs(d, exist_ok=True)
    # Load every converter BEFORE serving: a2t.registry._load() sets its flag before the imports finish, so a request that
    # arrives mid-load would see a partial registry (a latent race in ThreadingHTTPServer use; not touched here).
    from a2t import registry
    registry.all_converters()
    _patch_page(web)
    web.make_handler = _make_handler_factory(web, token, shared_dir, export_dir, web.make_handler)
    try:
        srv = web.make_server("127.0.0.1", port)
    except OSError:  # port taken: fall back to any free port
        srv = web.make_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True, name="a2t-http").start()
    _state["srv"] = srv
    _state["port"] = srv.server_address[1]

    return _state["port"]


def version():
    from a2t import __version__
    return __version__


def formats_count():
    from a2t.registry import all_converters
    return len(list(all_converters()))
