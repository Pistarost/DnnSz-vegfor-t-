#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DNN Fordító Segéd
=================
Egyszerű asztali eszköz a DotNetNuke modulokban található szövegek
áttekintésére és magyarra fordítására.

Mit tud:
  - Beolvassa a projekt összes .resx, .cshtml és .ascx fájlját
  - Egy fában megmutatja a könyvtárszerkezetet
  - .resx fájlok kulcs/érték párjait táblázatban szerkesztheted
  - .cshtml/.ascx fájlokban szövegszerkesztőben pirossal kiemeli
    a vélhetően angol részeket
  - Mentés vissza ugyanabba a fájlba (a .resx XML struktúrája megmarad)
  - Egy "Mindent listázni" nézet, ami EGY táblázatban mutatja
    az ÖSSZES szöveget az ÖSSZES fájlból

Indítás:
  python dnn_forditosegedprogram.py

(Csak Python 3.x kell hozzá, semmilyen külső csomag nincs.)
"""

import os
import re
import json
import threading
import webbrowser
import http.server
import socketserver
from urllib.parse import urlparse, parse_qs
import xml.etree.ElementTree as ET
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext


# ----------------------------------------------------------------------
#  Segédfüggvények angol/magyar szöveg felismerésére (heurisztika)
# ----------------------------------------------------------------------

HUNGARIAN_CHARS = set("áéíóöőúüűÁÉÍÓÖŐÚÜŰ")

# Tipikus angol szavak, amik gyakran fordulnak elő DNN moduloknál
COMMON_ENGLISH = {
    # Kötőszavak, névmások, segédigék
    "the", "and", "or", "is", "are", "was", "were", "have", "has", "with",
    "for", "from", "this", "that", "these", "those", "please",
    # Adatmezők
    "name", "date", "time", "type", "status", "title", "description",
    "comment", "details", "address", "email", "phone", "field",
    "username", "password", "user", "users", "account", "profile",
    # Akció gombok / linkek
    "add", "edit", "delete", "save", "cancel", "submit", "create", "update",
    "remove", "search", "find", "select", "choose", "click", "view",
    "login", "logout", "signin", "signout", "signup", "register",
    "reset", "remember", "back", "next", "previous", "forward",
    "yes", "no", "ok", "close", "open", "send", "share", "download",
    "upload", "browse", "preview", "publish", "draft", "approve",
    # Modulhoz közeli szavak (időpontegyeztető stb.)
    "booking", "appointment", "schedule", "available", "unavailable",
    "day", "month", "year", "week", "hour", "minute",
    "first", "last", "middle", "loading", "required", "optional",
    # Visszajelzések
    "error", "success", "warning", "info", "help", "settings",
    "actions", "label", "button", "link", "page", "home", "about",
    "here", "more", "less", "all", "none", "some",
    # DNN-specifikus szavak
    "module", "portal", "tab", "skin", "container", "permissions",
}


def looks_hungarian(text: str) -> bool:
    """Tartalmaz magyar ékezetes karaktert?"""
    return any(c in HUNGARIAN_CHARS for c in text)


def looks_english(text: str) -> bool:
    """Heurisztika: angolnak látszik-e a szöveg."""
    if looks_hungarian(text):
        return False
    # Csak az írásjeleket leszedjük a szavak kinyerése előtt
    words = re.findall(r"[a-zA-Z]{2,}", text.lower())
    if not words:
        return False
    # Ha van benne tipikus angol szó (akár egyetlen is), valószínűleg angol
    if any(w in COMMON_ENGLISH for w in words):
        return True
    # Csupa nagybetűs label egy kettősponttal: pl. "USERNAME:" – szinte biztos UI label
    stripped = text.strip().rstrip(":").strip()
    if stripped.isupper() and 3 <= len(stripped) <= 20 and stripped.isalpha():
        return True
    # Több rövid latin szó folyamatos szövegben gyanús (pl. "Please enter the name")
    if len(words) >= 3 and all(len(w) <= 12 for w in words):
        return True
    return False


# ----------------------------------------------------------------------
#  Böngésző-híd: helyi HTTP szerver + bookmarklet
# ----------------------------------------------------------------------
#
#  Hogy működik:
#  1. A Python program elindít egy kis HTTP szervert a 127.0.0.1:8765 porton.
#  2. A felhasználó beilleszt egy bookmarkletet (egysoros JS kódot)
#     a böngészőjében a megnyitott DNN oldalon.
#  3. A bookmarklet betölti a /helper.js -t a Python szerverről.
#  4. A helper átveszi a kattintásokat az oldalon: amikor egy szövegre
#     kattintasz, lekérdezi a /find?text=... végpontot.
#  5. A találatok között szerepel egy gomb: ha azt megnyomod, a /open
#     végpont meghívja a Python programot, ami azonnal megnyitja a fájlt.

BRIDGE_PORT = 8765

BRIDGE_BOOKMARKLET = (
    "javascript:(function(){var s=document.createElement('script');"
    f"s.src='http://127.0.0.1:{BRIDGE_PORT}/helper.js?t='+Date.now();"
    "document.body.appendChild(s);})();"
)

# A kliens oldali JS (a böngészőben fut).  Egyszerű, függőség nélküli.
BRIDGE_HELPER_JS = r"""
(function(){
  var PORT = __PORT__;
  function teardown(){
    window._dnnActive = false;
    if(window._dnnBox) window._dnnBox.remove();
    if(window._dnnLastHover) window._dnnLastHover.style.outline = '';
    document.body.style.outline = '';
    document.removeEventListener('click', window._dnnClick, true);
    document.removeEventListener('mouseover', window._dnnOver, true);
    document.removeEventListener('mouseout', window._dnnOut, true);
  }
  if(window._dnnActive){ teardown(); return; }
  window._dnnActive = true;
  document.body.style.outline = '3px dashed #b91d47';
  document.body.style.outlineOffset = '-3px';

  var box = document.createElement('div');
  box.id = '_dnnBox';
  box.style.cssText =
    'position:fixed;bottom:20px;right:20px;width:460px;background:#fff;' +
    'border:2px solid #b91d47;border-radius:10px;padding:14px;' +
    'z-index:2147483647;box-shadow:0 10px 40px rgba(0,0,0,0.3);' +
    'font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#222;' +
    'max-height:70vh;overflow:auto';
  box.innerHTML =
    '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
    '<b style="color:#b91d47">🔍 DNN Fordító Híd</b>' +
    '<button id="_dnnClose" style="border:none;background:#eee;border-radius:6px;padding:4px 10px;cursor:pointer">Kikapcsolás</button>' +
    '</div>' +
    '<div id="_dnnInfo" style="line-height:1.5">Mozgasd az egeret egy szöveg fölé (narancs keret), majd kattints rá.</div>';
  document.body.appendChild(box);
  window._dnnBox = box;
  document.getElementById('_dnnClose').onclick = teardown;

  function safe(s){
    return String(s).replace(/[<>&"']/g, function(c){
      return {'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;',"'":'&#39;'}[c];
    });
  }
  function getText(el){
    if(!el) return '';
    if(el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'){
      return el.placeholder || el.value || el.title ||
             el.getAttribute('aria-label') || '';
    }
    var t = '';
    for(var i = 0; i < el.childNodes.length; i++){
      var n = el.childNodes[i];
      if(n.nodeType === 3) t += n.textContent;
    }
    t = t.trim();
    if(!t) t = (el.textContent || '').trim();
    return t.slice(0, 200);
  }

  window._dnnOver = function(e){
    if(!window._dnnActive) return;
    if(box.contains(e.target)) return;
    if(window._dnnLastHover) window._dnnLastHover.style.outline = '';
    window._dnnLastHover = e.target;
    e.target.style.outline = '2px solid #ff8800';
    e.target.style.outlineOffset = '1px';
  };
  window._dnnOut = function(e){
    if(window._dnnLastHover === e.target){
      e.target.style.outline = '';
      window._dnnLastHover = null;
    }
  };
  window._dnnClick = function(e){
    if(!window._dnnActive) return;
    if(box.contains(e.target)) return;
    e.preventDefault();
    e.stopPropagation();
    if(window._dnnLastHover){
      window._dnnLastHover.style.outline = '';
      window._dnnLastHover = null;
    }
    var text = getText(e.target);
    var info = document.getElementById('_dnnInfo');
    if(!text){ info.innerHTML = '<i>Nem találtam szöveget ezen az elemen.</i>'; return; }
    info.innerHTML = '<i>Keresés: "' + safe(text) + '"...</i>';
    fetch('http://127.0.0.1:' + PORT + '/find?text=' + encodeURIComponent(text))
      .then(function(r){ return r.json(); })
      .then(function(d){
        if(!d.results || !d.results.length){
          info.innerHTML = '<b>Nincs találat:</b> "' + safe(text.slice(0,80)) +
            '"<br><small>Lehet, hogy az index még nincs felépítve. Nyisd meg az "Összes szöveg listázása" ablakot egyszer.</small>';
          return;
        }
        var html = '<b>' + d.results.length + ' találat erre:</b> "' + safe(text.slice(0,80)) + '"';
        d.results.forEach(function(m){
          var url = 'http://127.0.0.1:' + PORT + '/open?file=' +
                    encodeURIComponent(m.file) + '&key=' + encodeURIComponent(m.key);
          html += '<div style="border-top:1px solid #eee;margin-top:10px;padding-top:8px">' +
            '<div style="color:#888;font-size:11px">' + safe(m.file) + '</div>' +
            '<div style="margin:2px 0"><b>' + safe(m.key) + ':</b> ' + safe(m.text.slice(0,120)) + '</div>' +
            '<a href="#" data-url="' + safe(url) + '" class="_dnnOpen" ' +
            'style="display:inline-block;background:#b91d47;color:#fff;padding:5px 12px;' +
            'border-radius:5px;text-decoration:none;font-size:12px;margin-top:4px;cursor:pointer">' +
            '📂 Megnyitás szerkesztőben</a></div>';
        });
        info.innerHTML = html;
        var as = info.querySelectorAll('._dnnOpen');
        for(var j = 0; j < as.length; j++){
          as[j].onclick = function(ev){
            ev.preventDefault();
            var u = this.getAttribute('data-url');
            var self = this;
            fetch(u).then(function(){
              self.textContent = '✓ Megnyitva';
              self.style.background = '#28a745';
            });
            return false;
          };
        }
      })
      .catch(function(err){
        info.innerHTML = '<b style="color:red">Hiba:</b> ' + safe(err.message) +
          '<br><small>Fut a Python program? Be van kapcsolva a "Böngésző-híd"?</small>';
      });
  };
  document.addEventListener('mouseover', window._dnnOver, true);
  document.addEventListener('mouseout', window._dnnOut, true);
  document.addEventListener('click', window._dnnClick, true);
})();
""".replace("__PORT__", str(BRIDGE_PORT))


# A felhasználóbarát beállító oldal, amit a böngészőben megnyit a program.
# A piros gombot innen ÁT LEHET HÚZNI a könyvjelzősávra.
_SETUP_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="hu">
<head>
<meta charset="utf-8">
<title>DNN Fordító Híd – Beállítás</title>
<style>
  body { font-family: 'Segoe UI', Arial, sans-serif; max-width: 780px;
         margin: 30px auto; padding: 20px; color: #222; line-height: 1.55;
         background: #fafafa; }
  h1 { color: #b91d47; }
  h2 { color: #b91d47; margin-top: 32px; border-bottom: 1px solid #eee;
       padding-bottom: 6px; }
  .ok { background: #d4edda; border-left: 4px solid #28a745;
        padding: 10px 14px; margin: 10px 0; border-radius: 4px; }
  .warn { background: #fff3cd; border-left: 4px solid #ffc107;
          padding: 10px 14px; margin: 14px 0; border-radius: 4px; }
  .danger { background: #ffebee; border-left: 4px solid #c62828;
            padding: 10px 14px; margin: 14px 0; border-radius: 4px; }
  .bookmark-link {
    display: inline-block;
    background: linear-gradient(180deg,#c91955,#9a1340);
    color: white; padding: 14px 28px; border-radius: 8px;
    text-decoration: none; font-weight: bold; font-size: 17px;
    margin: 16px 0; cursor: grab; user-select: none;
    box-shadow: 0 4px 12px rgba(185, 29, 71, 0.3);
    border: 2px solid #fff; outline: 2px solid #b91d47;
  }
  .bookmark-link:active { cursor: grabbing; }
  pre { background: #fff; border: 1px solid #ddd; padding: 10px;
        overflow-x: auto; font-size: 12px; border-radius: 4px;
        white-space: pre-wrap; word-break: break-all; }
  button { background: #b91d47; color: white; border: none;
           padding: 8px 16px; border-radius: 4px; cursor: pointer;
           font-size: 13px; }
  button:hover { background: #981438; }
  kbd { background: #eee; border: 1px solid #ccc; border-radius: 3px;
        padding: 1px 6px; font-family: monospace; font-size: 12px; }
  ol li, ul li { margin: 4px 0; }
</style>
</head>
<body>

<h1>🔍 DNN Fordító Híd – Beállítás</h1>

<div class="ok">✅ A híd <b>fut</b> a 127.0.0.1:__PORT__ címen.</div>

<h2>1. Módszer (a legegyszerűbb): húzd a könyvjelzősávra</h2>

<p>Húzd át az alábbi piros gombot a böngésződ <b>könyvjelzősávjára</b>
(felül, a címsor alatt). Ha nem látszik a sáv, kapcsold be:
<kbd>Ctrl</kbd> + <kbd>Shift</kbd> + <kbd>B</kbd>.</p>

<a class="bookmark-link" href="__BOOKMARKLET__"
   onclick="event.preventDefault(); alert('Ne kattints rá itt — HÚZD ÁT a könyvjelzősávra! Aztán a DNN oldaladon kattints a létrejött könyvjelzőre.'); return false;">
  📌 DNN Fordító
</a>

<p>Ezután:</p>
<ol>
  <li>Menj a DNN oldaladra (pl. <code>dnndev.me</code> vagy
      <code>localhost</code>).</li>
  <li>Kattints a könyvjelzősávon az új <b>"DNN Fordító"</b> gombra.</li>
  <li>Egy piros panel jelenik meg jobb alul. Mostantól a szövegekre kattintva
      megjelennek a forráshelyek.</li>
</ol>

<h2>2. Módszer: könyvjelző kézzel</h2>

<ol>
  <li>Jobb klikk a könyvjelzősávra → <b>"Oldal hozzáadása…"</b>
      (Chrome) / <b>"Új könyvjelző"</b> (Firefox).</li>
  <li>Név: <code>DNN Fordító</code></li>
  <li>URL mezőbe illeszd be ezt:</li>
</ol>
<pre id="bm">__BOOKMARKLET__</pre>
<button onclick="navigator.clipboard.writeText(document.getElementById('bm').textContent).then(()=>this.textContent='✓ Másolva')">
  📋 Bookmarklet másolása
</button>

<h2>3. Módszer: böngésző-konzol (DevTools)</h2>

<div class="danger">
<b>FONTOS:</b> A Chrome/Edge/Firefox <b>biztonsági okokból törli</b> a
<code>javascript:</code> prefixet, ha közvetlenül a címsorba illeszted —
ezért keres rá a Google a kódra! Ne ezt csináld. Helyette:
</div>

<ol>
  <li>Menj a DNN oldaladra.</li>
  <li>Nyomj <kbd>F12</kbd>-t (vagy jobb klikk → "Vizsgálat") → válaszd a
      <b>Console</b> fület.</li>
  <li>Másold be ezt a kódot, és nyomj <kbd>Enter</kbd>-t:</li>
</ol>
<pre id="snippet">__SNIPPET__</pre>
<button onclick="navigator.clipboard.writeText(document.getElementById('snippet').textContent).then(()=>this.textContent='✓ Másolva')">
  📋 Konzol-kód másolása
</button>

<h2>Ezután hogy működik?</h2>
<ol>
  <li>Aktiválás után <b>narancsszínű</b> keret mutatja az egér alatti
      elemet.</li>
  <li>Kattints a fordítani kívánt szövegre.</li>
  <li>A jobb alsó panel listázza a forráshelyeket. A
      <b>📂 Megnyitás szerkesztőben</b> gomb a Python programba ugrik
      és kijelöli a sort.</li>
  <li>Az oldali panel <b>"Kikapcsolás"</b> gombja a hidat csak a
      böngészőben állítja le; a Python szerver tovább fut.</li>
</ol>

</body>
</html>
"""

_BRIDGE_SNIPPET = BRIDGE_BOOKMARKLET[len("javascript:"):]
BRIDGE_SETUP_HTML = (_SETUP_HTML_TEMPLATE
                    .replace("__PORT__", str(BRIDGE_PORT))
                    .replace("__BOOKMARKLET__", BRIDGE_BOOKMARKLET)
                    .replace("__SNIPPET__", _BRIDGE_SNIPPET))


class _BridgeHandler(http.server.BaseHTTPRequestHandler):
    """HTTP kérelem-kezelő. Az `app` osztály-attribútumon keresztül éri el
    a futó alkalmazást."""

    app = None  # DNNTranslator példány

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        url = urlparse(self.path)
        path = url.path
        params = parse_qs(url.query)

        if path == "/" or path == "/setup":
            self._send(200, "text/html", BRIDGE_SETUP_HTML)
        elif path == "/helper.js":
            self._send(200, "application/javascript", BRIDGE_HELPER_JS)
        elif path == "/find":
            text = params.get("text", [""])[0]
            self._send_json({"results": self._find(text)})
        elif path == "/open":
            file = params.get("file", [""])[0]
            key = params.get("key", [""])[0]
            if self.app:
                # UI módosítás csak a fő szálon
                self.app.root.after(0,
                    lambda: self.app._open_from_bridge(file, key))
            self._send_json({"ok": True})
        elif path == "/ping":
            self._send_json({"ok": True, "indexed": len(self.app._text_index) if self.app else 0})
        else:
            self.send_error(404)

    def _find(self, text: str):
        if not self.app or not self.app._text_index:
            return []
        norm = self._normalize(text)
        if not norm:
            return []
        exact, partial = [], []
        for e in self.app._text_index:
            etext = self._normalize(e["text"])
            if etext == norm:
                exact.append(e)
            elif norm in etext or etext in norm:
                partial.append(e)
        # Csak a legszükségesebb mezőket adjuk vissza
        return [{"file": x["file"], "key": x["key"], "text": x["text"]}
                for x in (exact + partial)[:25]]

    @staticmethod
    def _normalize(s: str) -> str:
        return re.sub(r"\s+", " ", s.strip().lower().rstrip(":"))

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send(self, code: int, ctype: str, body):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self._cors()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj):
        self._send(200, "application/json",
                   json.dumps(obj, ensure_ascii=False))

    # Csendes – ne köpködje a konzolra a kéréseket
    def log_message(self, *_a, **_kw):
        pass


class TranslationBridge:
    def __init__(self, app, port: int = BRIDGE_PORT):
        self.app = app
        self.port = port
        self.server = None
        self.thread: threading.Thread | None = None

    def is_running(self) -> bool:
        return self.server is not None

    def start(self):
        if self.server:
            return
        _BridgeHandler.app = self.app

        class _S(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = _S(("127.0.0.1", self.port), _BridgeHandler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def stop(self):
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except Exception:
                pass
            self.server = None
            self.thread = None


# ----------------------------------------------------------------------
#  Fő alkalmazás osztály
# ----------------------------------------------------------------------

class DNNTranslator:

    SKIP_DIRS = {"bin", "obj", "node_modules", ".git", ".vs", "packages", "Install"}
    SUPPORTED_EXTS = (".resx", ".cshtml", ".ascx")

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("DNN Fordító Segéd")
        self.root.geometry("1300x780")

        self.project_root: Path | None = None
        self.current_file: Path | None = None
        self.modified_files: set[Path] = set()

        # Aktuálisan nyitva lévő .resx adatok (mentéshez)
        self.resx_xml_tree: ET.ElementTree | None = None
        self.resx_data: dict[str, ET.Element] = {}  # kulcs név -> <value> elem
        self.resx_table: ttk.Treeview | None = None

        # Aktuális szöveges szerkesztő (cshtml/ascx)
        self.text_editor: scrolledtext.ScrolledText | None = None

        # Indexelt szövegek gyorsítótára a "Mindent listázni" nézethez.
        # Egyszer épül föl a projekt megnyitásakor (vagy fájl mentésekor frissül),
        # utána a keresés már csak ezt a listát szűri memóriából.
        # Egy bejegyzés:
        #   {"file": "Views/Auth/Login.cshtml",
        #    "kind": "view"|"resx",
        #    "key":  "lblUsername.Text"  vagy  "42. sor",
        #    "text": "USERNAME:",
        #    "lang": "english"|"hungarian"|""}
        self._text_index: list[dict] = []
        self._index_dirty: bool = True

        # Böngésző-híd (helyi HTTP szerver, ami fogadja a kattintásokat
        # az oldalról és megnyitja a megfelelő fájlt)
        self.bridge = TranslationBridge(self)

        self._build_ui()

    # ------------------------------------------------------------------
    #  Felület felépítése
    # ------------------------------------------------------------------
    def _build_ui(self):
        # Felső eszköztár
        toolbar = ttk.Frame(self.root)
        toolbar.pack(side=tk.TOP, fill=tk.X, padx=5, pady=5)

        ttk.Button(toolbar, text="📂 Projekt megnyitása",
                   command=self.open_project).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="💾 Aktuális mentése",
                   command=self.save_current).pack(side=tk.LEFT, padx=2)
        ttk.Button(toolbar, text="📋 Összes szöveg listázása",
                   command=self.show_all_texts).pack(side=tk.LEFT, padx=2)

        self.bridge_btn = ttk.Button(toolbar,
                                     text="🌐 Böngésző-híd indítása",
                                     command=self._toggle_bridge)
        self.bridge_btn.pack(side=tk.LEFT, padx=2)

        self.path_label = ttk.Label(toolbar, text="Nincs megnyitott projekt",
                                    foreground="gray")
        self.path_label.pack(side=tk.LEFT, padx=10)

        # Két részre osztott fő terület
        paned = ttk.PanedWindow(self.root, orient=tk.HORIZONTAL)
        paned.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)

        # ---- Bal oldal: fájl fa + szűrők ----
        left = ttk.Frame(paned)
        paned.add(left, weight=1)

        filt = ttk.Frame(left)
        filt.pack(fill=tk.X, padx=2, pady=2)
        ttk.Label(filt, text="Szűrés:").pack(side=tk.LEFT)
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self.populate_tree())
        ttk.Entry(filt, textvariable=self.filter_var).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=2)

        types = ttk.Frame(left)
        types.pack(fill=tk.X, padx=2)
        self.show_resx = tk.BooleanVar(value=True)
        self.show_views = tk.BooleanVar(value=True)
        ttk.Checkbutton(types, text=".resx", variable=self.show_resx,
                        command=self.populate_tree).pack(side=tk.LEFT)
        ttk.Checkbutton(types, text=".cshtml/.ascx", variable=self.show_views,
                        command=self.populate_tree).pack(side=tk.LEFT)

        tree_frame = ttk.Frame(left)
        tree_frame.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tree_frame, show="tree")
        sb = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL,
                           command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        # ---- Jobb oldal: szerkesztő ----
        right = ttk.Frame(paned)
        paned.add(right, weight=3)

        self.editor_label = ttk.Label(
            right,
            text="Nyiss meg egy projekt mappát, majd válassz egy fájlt a bal oldalon",
            font=("TkDefaultFont", 10, "bold"))
        self.editor_label.pack(anchor=tk.W, padx=5, pady=4)

        self.editor_container = ttk.Frame(right)
        self.editor_container.pack(fill=tk.BOTH, expand=True)

        # Állapotsor
        self.status = ttk.Label(self.root, text="Kész", relief=tk.SUNKEN,
                                anchor=tk.W)
        self.status.pack(side=tk.BOTTOM, fill=tk.X)

    # ------------------------------------------------------------------
    #  Projekt megnyitása és fa feltöltése
    # ------------------------------------------------------------------
    def open_project(self):
        folder = filedialog.askdirectory(
            title="Válaszd ki a DNN projekt gyökerét")
        if not folder:
            return
        self.project_root = Path(folder)
        self.path_label.config(text=str(self.project_root), foreground="black")
        self._index_dirty = True
        self._text_index = []
        self.populate_tree()
        self._set_status(f"Projekt megnyitva: {self.project_root}")

    def populate_tree(self):
        if not self.project_root:
            return

        for item in self.tree.get_children():
            self.tree.delete(item)

        exts = []
        if self.show_resx.get():
            exts.append(".resx")
        if self.show_views.get():
            exts.extend([".cshtml", ".ascx"])

        flt = self.filter_var.get().lower()
        files: list[Path] = []
        for p in self.project_root.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix.lower() not in exts:
                continue
            if any(part in self.SKIP_DIRS for part in p.parts):
                continue
            rel = p.relative_to(self.project_root)
            if flt and flt not in str(rel).lower():
                continue
            files.append(rel)

        files.sort()

        # Csoportosítás könyvtár szerint
        by_dir: dict[str, list[Path]] = {}
        for rel in files:
            by_dir.setdefault(str(rel.parent), []).append(rel)

        for d in sorted(by_dir):
            dnode = self.tree.insert("", "end", text=f"📁  {d}", open=True)
            for rel in by_dir[d]:
                icon = "📄" if rel.suffix == ".resx" else "🌐"
                self.tree.insert(dnode, "end",
                                 text=f"{icon}  {rel.name}",
                                 values=(str(rel),))

        self._set_status(f"{len(files)} fájl található a projektben")

    # ------------------------------------------------------------------
    #  Fájl betöltése
    # ------------------------------------------------------------------
    def _on_tree_select(self, _evt):
        sel = self.tree.selection()
        if not sel:
            return
        vals = self.tree.item(sel[0], "values")
        if not vals:
            return
        full = self.project_root / vals[0]
        if full.is_file():
            self._load_file(full)

    def _load_file(self, path: Path):
        # Korábbi szerkesztő törlése
        for w in self.editor_container.winfo_children():
            w.destroy()
        self.resx_xml_tree = None
        self.text_editor = None

        self.current_file = path
        rel = path.relative_to(self.project_root) if self.project_root else path
        self.editor_label.config(text=f"📝  {rel}")

        if path.suffix.lower() == ".resx":
            self._load_resx(path)
        else:
            self._load_view(path)

    # -------- .resx betöltés táblázatba --------
    def _load_resx(self, path: Path):
        try:
            tree = ET.parse(path)
        except ET.ParseError as e:
            ttk.Label(self.editor_container,
                      text=f"XML értelmezési hiba:\n{e}",
                      foreground="red").pack(padx=10, pady=10)
            return

        self.resx_xml_tree = tree
        root = tree.getroot()

        info = ttk.Label(
            self.editor_container,
            text="DUPLA KATTINTÁS egy soron a szerkesztéshez. "
                 "Az angolnak tűnő értékek sárga háttérrel jelennek meg.",
            foreground="#555")
        info.pack(anchor=tk.W, padx=5, pady=2)

        cont = ttk.Frame(self.editor_container)
        cont.pack(fill=tk.BOTH, expand=True)

        cols = ("name", "value", "comment")
        tv = ttk.Treeview(cont, columns=cols, show="headings")
        tv.heading("name", text="Kulcs (Name)")
        tv.heading("value", text="Érték (Value)")
        tv.heading("comment", text="Megjegyzés")
        tv.column("name", width=280, anchor="w")
        tv.column("value", width=520, anchor="w")
        tv.column("comment", width=200, anchor="w")
        tv.tag_configure("english", background="#fff3cd")
        tv.tag_configure("hungarian", background="#d4edda")

        sb = ttk.Scrollbar(cont, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.resx_data.clear()
        for data in root.findall("data"):
            name = data.get("name", "")
            val_elem = data.find("value")
            value = val_elem.text if val_elem is not None and val_elem.text else ""
            cmt_elem = data.find("comment")
            comment = cmt_elem.text if cmt_elem is not None and cmt_elem.text else ""

            tag = ""
            if looks_english(value):
                tag = "english"
            elif looks_hungarian(value):
                tag = "hungarian"

            tv.insert("", "end", iid=name, values=(name, value, comment),
                      tags=(tag,) if tag else ())

            # Ha nincs <value>, létrehozzuk üresen, hogy szerkeszthető legyen
            if val_elem is None:
                val_elem = ET.SubElement(data, "value")
            self.resx_data[name] = val_elem

        tv.bind("<Double-1>", self._edit_resx_cell)
        self.resx_table = tv

    def _edit_resx_cell(self, event):
        tv = self.resx_table
        if not tv:
            return
        if tv.identify("region", event.x, event.y) != "cell":
            return
        col = tv.identify_column(event.x)
        if col != "#2":  # csak a "value" oszlop szerkeszthető
            return
        item = tv.identify_row(event.y)
        if not item:
            return

        name, value, comment = tv.item(item, "values")
        self._open_edit_dialog(name, value, comment, item)

    def _open_edit_dialog(self, name: str, value: str, comment: str, item_id: str):
        win = tk.Toplevel(self.root)
        win.title(f"Szerkesztés: {name}")
        win.geometry("640x340")
        win.transient(self.root)

        ttk.Label(win, text=f"Kulcs:  {name}",
                  font=("TkDefaultFont", 9, "bold")).pack(
            anchor=tk.W, padx=8, pady=(8, 0))
        if comment:
            ttk.Label(win, text=f"Megjegyzés:  {comment}",
                      foreground="#555").pack(anchor=tk.W, padx=8)

        ttk.Label(win, text="Érték:").pack(anchor=tk.W, padx=8, pady=(8, 0))
        txt = scrolledtext.ScrolledText(win, wrap=tk.WORD, height=10,
                                        font=("Segoe UI", 10))
        txt.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        txt.insert("1.0", value)
        txt.focus()

        btns = ttk.Frame(win)
        btns.pack(fill=tk.X, padx=8, pady=8)

        def save():
            new_val = txt.get("1.0", "end-1c")
            self.resx_table.item(item_id, values=(name, new_val, comment))

            # Új tag a háttérszínhez
            tag = ""
            if looks_english(new_val):
                tag = "english"
            elif looks_hungarian(new_val):
                tag = "hungarian"
            self.resx_table.item(item_id, tags=(tag,) if tag else ())

            # XML elemen frissítjük az értéket
            if name in self.resx_data:
                self.resx_data[name].text = new_val

            self.modified_files.add(self.current_file)
            self._set_status(f"Módosítva (még nincs mentve): {self.current_file.name}")
            win.destroy()

        ttk.Button(btns, text="Mégse",
                   command=win.destroy).pack(side=tk.RIGHT, padx=2)
        ttk.Button(btns, text="OK",
                   command=save).pack(side=tk.RIGHT, padx=2)

    # -------- .cshtml/.ascx betöltés szövegszerkesztőbe --------
    def _load_view(self, path: Path):
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = path.read_text(encoding="latin-1")

        info = ttk.Label(
            self.editor_container,
            text="A vélhetően angol szövegrészek SÁRGA, a magyarok ZÖLD háttérrel "
                 "jelennek meg.  Szerkesztés után kattints a 'Aktuális mentése' gombra.",
            foreground="#555")
        info.pack(anchor=tk.W, padx=5, pady=2)

        ed = scrolledtext.ScrolledText(self.editor_container, wrap=tk.NONE,
                                       font=("Consolas", 10), undo=True)
        ed.pack(fill=tk.BOTH, expand=True, padx=5, pady=5)
        ed.insert("1.0", content)

        ed.tag_configure("english", background="#fff3cd")
        ed.tag_configure("hungarian", background="#d4edda")

        self._highlight_view(ed, content)
        ed.edit_modified(False)
        ed.bind("<<Modified>>", self._on_view_modified)

        self.text_editor = ed

    def _highlight_view(self, widget: scrolledtext.ScrolledText, content: str):
        # HTML elem szövegtartalmak: > ... <
        for m in re.finditer(r">([^<>{}@]{3,})<", content):
            text = m.group(1).strip()
            if not text or len(text) < 3:
                continue
            if looks_english(text):
                self._tag_range(widget, m.start(1), m.end(1), "english")
            elif looks_hungarian(text):
                self._tag_range(widget, m.start(1), m.end(1), "hungarian")

        # Gyakori felhasználó-látható attribútumok értékei
        attr_re = re.compile(
            r'(?:placeholder|title|alt|value|aria-label|data-tooltip)\s*=\s*"([^"]+)"',
            re.IGNORECASE)
        for m in attr_re.finditer(content):
            text = m.group(1)
            if len(text) < 3:
                continue
            if looks_english(text):
                self._tag_range(widget, m.start(1), m.end(1), "english")
            elif looks_hungarian(text):
                self._tag_range(widget, m.start(1), m.end(1), "hungarian")

    def _tag_range(self, widget, start_off: int, end_off: int, tag: str):
        widget.tag_add(tag, f"1.0+{start_off}c", f"1.0+{end_off}c")

    def _on_view_modified(self, _evt):
        if self.text_editor and self.text_editor.edit_modified():
            if self.current_file:
                self.modified_files.add(self.current_file)
                self._set_status(
                    f"Módosítva (még nincs mentve): {self.current_file.name}")
            self.text_editor.edit_modified(False)

    # ------------------------------------------------------------------
    #  Mentés
    # ------------------------------------------------------------------
    def save_current(self):
        if not self.current_file:
            return
        if self.current_file.suffix.lower() == ".resx":
            self._save_resx()
        else:
            self._save_view()

    def _save_resx(self):
        if not self.resx_xml_tree or not self.current_file:
            return
        try:
            self.resx_xml_tree.write(self.current_file,
                                     encoding="utf-8",
                                     xml_declaration=True)
            self.modified_files.discard(self.current_file)
            self._index_dirty = True
            self._set_status(f"Mentve: {self.current_file.name}")
            messagebox.showinfo("Mentés sikeres",
                                f"A fájl mentve lett:\n{self.current_file}")
        except Exception as e:
            messagebox.showerror("Hiba", f"Hiba a mentés során:\n{e}")

    def _save_view(self):
        if not self.text_editor or not self.current_file:
            return
        content = self.text_editor.get("1.0", "end-1c")
        try:
            self.current_file.write_text(content, encoding="utf-8")
            self.modified_files.discard(self.current_file)
            self._index_dirty = True
            self._set_status(f"Mentve: {self.current_file.name}")
            messagebox.showinfo("Mentés sikeres",
                                f"A fájl mentve lett:\n{self.current_file}")
        except Exception as e:
            messagebox.showerror("Hiba", f"Hiba a mentés során:\n{e}")

    # ------------------------------------------------------------------
    #  Gyors index építése (egyszer fut, utána memóriából szűrünk)
    # ------------------------------------------------------------------
    def _build_index(self) -> list[dict]:
        """A projekt összes szövegét egy listába gyűjti és cache-eli."""
        entries: list[dict] = []
        if not self.project_root:
            return entries

        # Cshtml/ascx-ben csak ezekre az attribútumokra vadászunk
        attr_re = re.compile(
            r'(?:placeholder|title|alt|value|aria-label|data-tooltip)\s*=\s*"([^"]+)"',
            re.IGNORECASE)
        # HTML elem-tartalmak: > ... <
        text_re = re.compile(r">([^<>{}@]{3,})<")

        for p in self.project_root.rglob("*"):
            if not p.is_file():
                continue
            if any(part in self.SKIP_DIRS for part in p.parts):
                continue
            ext = p.suffix.lower()
            if ext not in (".resx", ".cshtml", ".ascx"):
                continue
            rel = str(p.relative_to(self.project_root))

            if ext == ".resx":
                try:
                    tree = ET.parse(p)
                except ET.ParseError:
                    continue
                for data in tree.getroot().findall("data"):
                    name = data.get("name", "")
                    val_elem = data.find("value")
                    val = (val_elem.text
                           if val_elem is not None and val_elem.text else "")
                    if not val.strip():
                        continue
                    lang = ("english" if looks_english(val)
                            else "hungarian" if looks_hungarian(val) else "")
                    entries.append({
                        "file": rel, "kind": "resx",
                        "key": name, "text": val, "lang": lang,
                    })
            else:
                try:
                    content = p.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    content = p.read_text(encoding="latin-1")

                # Sor-indexek a sorszám gyors számolásához
                line_starts = [0]
                for i, ch in enumerate(content):
                    if ch == "\n":
                        line_starts.append(i + 1)

                def line_of(offset: int) -> int:
                    # Bináris keresés
                    lo, hi = 0, len(line_starts) - 1
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if line_starts[mid] <= offset:
                            lo = mid
                        else:
                            hi = mid - 1
                    return lo + 1

                for m in text_re.finditer(content):
                    txt = m.group(1).strip()
                    if not txt or len(txt) < 3:
                        continue
                    if not (looks_english(txt) or looks_hungarian(txt)):
                        continue
                    lang = "english" if looks_english(txt) else "hungarian"
                    entries.append({
                        "file": rel, "kind": "view",
                        "key": f"{line_of(m.start())}. sor",
                        "text": txt, "lang": lang,
                    })

                for m in attr_re.finditer(content):
                    txt = m.group(1)
                    if len(txt) < 3:
                        continue
                    if not (looks_english(txt) or looks_hungarian(txt)):
                        continue
                    lang = "english" if looks_english(txt) else "hungarian"
                    entries.append({
                        "file": rel, "kind": "view",
                        "key": f"{line_of(m.start())}. sor (attr)",
                        "text": txt, "lang": lang,
                    })

        return entries

    def _ensure_index(self):
        """Ha az index érvénytelen vagy üres, fölépítjük."""
        if not self._index_dirty and self._text_index:
            return
        self._set_status("Indexelés folyamatban...")
        self.root.update_idletasks()
        self._text_index = self._build_index()
        self._index_dirty = False
        self._set_status(
            f"Index kész: {len(self._text_index)} szöveg indexelve.")

    # ------------------------------------------------------------------
    #  "Mindent listázni" – élő kereséssel
    # ------------------------------------------------------------------
    def show_all_texts(self):
        if not self.project_root:
            messagebox.showwarning("Figyelem",
                                   "Először nyiss meg egy projektet.")
            return

        self._ensure_index()

        win = tk.Toplevel(self.root)
        win.title("Összes szöveg keresése")
        win.geometry("1200x720")

        # ---- Fejléc: keresőmező + szűrők + számláló ----
        top = ttk.Frame(win)
        top.pack(fill=tk.X, padx=8, pady=6)

        ttk.Label(top, text="Keresés:").pack(side=tk.LEFT)
        search_var = tk.StringVar()
        search_entry = ttk.Entry(top, textvariable=search_var, width=40)
        search_entry.pack(side=tk.LEFT, padx=4)
        search_entry.focus()

        only_english = tk.BooleanVar(value=False)
        only_resx = tk.BooleanVar(value=False)
        only_views = tk.BooleanVar(value=False)

        ttk.Checkbutton(top, text="Csak angol",
                        variable=only_english).pack(side=tk.LEFT, padx=6)
        ttk.Checkbutton(top, text="Csak .resx",
                        variable=only_resx).pack(side=tk.LEFT, padx=2)
        ttk.Checkbutton(top, text="Csak view",
                        variable=only_views).pack(side=tk.LEFT, padx=2)

        ttk.Button(top, text="🔄 Újra-indexelés",
                   command=lambda: (self._invalidate_and_rescan(),
                                    refresh())).pack(side=tk.LEFT, padx=8)

        counter_label = ttk.Label(top, text="", foreground="#333")
        counter_label.pack(side=tk.RIGHT, padx=4)

        ttk.Label(win,
                  text="Tipp: írd be pl. 'username' és azonnal látod, "
                       "melyik fájl(ok)ban szerepel. Dupla kattintás megnyitja.",
                  foreground="#555").pack(anchor=tk.W, padx=8)

        # ---- Találati lista ----
        cont = ttk.Frame(win)
        cont.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

        cols = ("file", "key_or_line", "text")
        tv = ttk.Treeview(cont, columns=cols, show="headings")
        tv.heading("file", text="Fájl")
        tv.heading("key_or_line", text="Kulcs / Sor")
        tv.heading("text", text="Szöveg")
        tv.column("file", width=320, anchor="w")
        tv.column("key_or_line", width=180, anchor="w")
        tv.column("text", width=620, anchor="w")
        tv.tag_configure("english", background="#fff3cd")
        tv.tag_configure("hungarian", background="#d4edda")

        sb = ttk.Scrollbar(cont, orient=tk.VERTICAL, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        tv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        MAX_ROWS = 3000  # biztonsági plafon

        def refresh(*_args):
            # Régi sorok törlése
            tv.delete(*tv.get_children())

            q = search_var.get().lower().strip()
            f_eng = only_english.get()
            f_resx = only_resx.get()
            f_view = only_views.get()

            shown = 0
            total_match = 0
            for e in self._text_index:
                if f_eng and e["lang"] != "english":
                    continue
                if f_resx and e["kind"] != "resx":
                    continue
                if f_view and e["kind"] != "view":
                    continue
                if q:
                    if (q not in e["file"].lower()
                            and q not in e["key"].lower()
                            and q not in e["text"].lower()):
                        continue
                total_match += 1
                if shown < MAX_ROWS:
                    tag = (e["lang"],) if e["lang"] else ()
                    tv.insert("", "end",
                              values=(e["file"], e["key"], e["text"]),
                              tags=tag)
                    shown += 1

            if total_match > MAX_ROWS:
                counter_label.config(
                    text=f"{total_match} találat "
                         f"(első {MAX_ROWS} látszik) – {len(self._text_index)} indexelt")
            else:
                counter_label.config(
                    text=f"{total_match} találat / {len(self._text_index)} indexelt")

        search_var.trace_add("write", refresh)
        only_english.trace_add("write", refresh)
        only_resx.trace_add("write", refresh)
        only_views.trace_add("write", refresh)

        # Dupla kattintás: megnyitja a fájlt és odaugrik a megfelelő sorra
        def open_selected(_e=None):
            sel = tv.selection()
            if not sel:
                return
            file_rel, key, _text = tv.item(sel[0], "values")
            full = self.project_root / file_rel
            if not full.is_file():
                return
            self._load_file(full)
            self.root.lift()
            self.root.focus_force()

            # Ha .resx, ugorjunk a kulcsra a táblázatban
            if full.suffix.lower() == ".resx" and self.resx_table:
                try:
                    self.resx_table.selection_set(key)
                    self.resx_table.see(key)
                except tk.TclError:
                    pass
            # Ha .cshtml/.ascx, ugorjunk a megfelelő sorra
            elif self.text_editor and key.split(".")[0].isdigit():
                line = key.split(".")[0]
                try:
                    self.text_editor.see(f"{line}.0")
                    self.text_editor.tag_add("sel", f"{line}.0", f"{line}.end")
                    self.text_editor.mark_set("insert", f"{line}.0")
                except tk.TclError:
                    pass

        tv.bind("<Double-1>", open_selected)
        tv.bind("<Return>", open_selected)

        refresh()

    def _invalidate_and_rescan(self):
        self._index_dirty = True
        self._ensure_index()

    # ------------------------------------------------------------------
    #  Böngésző-híd kezelése
    # ------------------------------------------------------------------
    def _toggle_bridge(self):
        if self.bridge.is_running():
            self.bridge.stop()
            self.bridge_btn.config(text="🌐 Böngésző-híd indítása")
            self._set_status("Böngésző-híd kikapcsolva.")
            return

        if not self.project_root:
            messagebox.showwarning("Figyelem",
                                   "Először nyiss meg egy projektet.")
            return

        self._ensure_index()
        try:
            self.bridge.start()
        except OSError as e:
            messagebox.showerror(
                "Hiba",
                f"Nem sikerült elindítani a hidat a {BRIDGE_PORT} porton.\n"
                f"({e})\n\nLehet, hogy egy másik program már használja a portot.")
            return

        self.bridge_btn.config(text="🌐 Böngésző-híd LEÁLLÍTÁSA")
        self._set_status(
            f"Böngésző-híd fut: http://127.0.0.1:{BRIDGE_PORT}  "
            f"({len(self._text_index)} szöveg indexelve)")

        # A beállító oldal automatikus megnyitása az alapértelmezett böngészőben.
        # Innen átkonyveljelzőzéssel könnyedén beállítható minden böngészőben.
        try:
            webbrowser.open(f"http://127.0.0.1:{BRIDGE_PORT}/")
        except Exception:
            pass

        self._show_bridge_dialog()

    def _show_bridge_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Böngésző-híd – Beállítás")
        win.geometry("680x500")

        info_text = (
            "✅ A böngésző-híd elindult a 127.0.0.1:" + str(BRIDGE_PORT)
            + " címen.\n\n"
            "AUTOMATIKUSAN MEGNYITOTTAM egy beállító oldalt a böngésződben.\n"
            "Onnan a piros 'DNN Fordító' gombot ÁT KELL HÚZNI a könyvjelzősávra.\n"
            "Ezután a DNN oldaladon a könyvjelzőre kattintva aktiválódik a híd.\n\n"
            "❗ MIÉRT NEM MŰKÖDIK A 'CÍMSORBA ILLESZTÉS'?\n\n"
            "A Chrome, Edge és Firefox biztonsági okokból TÖRLI a 'javascript:'\n"
            "prefixet, amikor URL-t illesztesz a címsorba — emiatt a Google\n"
            "csak rákeres a maradékra. Ezért NE ezt a módszert használd!\n\n"
            "MŰKÖDŐ MÓDSZEREK (a megnyitott oldalon mind szerepel):\n\n"
            "  1. Húzd át a piros gombot a könyvjelzősávra (legegyszerűbb).\n"
            "  2. Hozz létre kézzel egy új könyvjelzőt és illeszd be az URL-t.\n"
            "  3. Nyisd meg a böngésző-konzolt (F12 → Console fül),\n"
            "     és illeszd be a 'konzol-kód' részt.\n\n"
            "MAJD: menj a DNN oldaladra (dnndev.me, localhost stb.), kattints\n"
            "a könyvjelzőre, és minden szövegre kattintva mutatja a forrásfájlt.\n\n"
            "MEGJEGYZÉSEK:\n"
            "• A szerver csak helyileg (127.0.0.1) érhető el.\n"
            "• Mentés után az index automatikusan frissül.\n"
            "• A híd kikapcsolásához ezt a gombot: '🌐 Böngésző-híd LEÁLLÍTÁSA'."
        )

        txt = scrolledtext.ScrolledText(win, wrap=tk.WORD,
                                        font=("Segoe UI", 10), height=20)
        txt.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 4))
        txt.insert("1.0", info_text)
        txt.config(state=tk.DISABLED)

        btns = ttk.Frame(win)
        btns.pack(fill=tk.X, padx=10, pady=8)

        def open_setup():
            try:
                webbrowser.open(f"http://127.0.0.1:{BRIDGE_PORT}/")
            except Exception as e:
                messagebox.showerror("Hiba",
                    f"Nem sikerült megnyitni a böngészőt: {e}\n\n"
                    f"Nyisd meg kézzel: http://127.0.0.1:{BRIDGE_PORT}/")

        def copy_bm():
            self.root.clipboard_clear()
            self.root.clipboard_append(BRIDGE_BOOKMARKLET)
            self.root.update()
            messagebox.showinfo(
                "Vágólapra másolva",
                "A bookmarklet a vágólapon van.\n\n"
                "Hozz létre egy új könyvjelzőt, és az URL mezőbe illeszd be.\n\n"
                "(NE a címsorba illeszd be! A böngésző törli a 'javascript:' "
                "prefixet, és a Google rákeres a maradékra.)")

        ttk.Button(btns, text="🌐 Beállító oldal újra-megnyitása",
                   command=open_setup).pack(side=tk.LEFT, padx=4)
        ttk.Button(btns, text="📋 Bookmarklet vágólapra",
                   command=copy_bm).pack(side=tk.LEFT, padx=4)
        ttk.Button(btns, text="Bezárás",
                   command=win.destroy).pack(side=tk.RIGHT, padx=4)

    def _open_from_bridge(self, rel_file: str, key: str):
        """A böngészőből érkező 'Megnyitás' kérés feldolgozása.
        Ezt a fő szálon hívjuk (root.after-en keresztül)."""
        if not self.project_root:
            return
        try:
            full = self.project_root / rel_file
        except (TypeError, ValueError):
            return
        if not full.is_file():
            self._set_status(f"Nem található: {rel_file}")
            return

        self._load_file(full)

        # Ablak előtérbe hozása
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(150,
                lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except tk.TclError:
            pass

        # Pontos sor / kulcs kijelölése
        if full.suffix.lower() == ".resx" and self.resx_table:
            try:
                self.resx_table.selection_set(key)
                self.resx_table.see(key)
                self.resx_table.focus(key)
            except tk.TclError:
                pass
        elif self.text_editor:
            # "42. sor" vagy "42. sor (attr)" formátum
            m = re.match(r"(\d+)", key)
            if m:
                line = m.group(1)
                try:
                    self.text_editor.tag_remove("sel", "1.0", "end")
                    self.text_editor.see(f"{line}.0")
                    self.text_editor.tag_add("sel",
                                             f"{line}.0", f"{line}.end")
                    self.text_editor.mark_set("insert", f"{line}.0")
                    self.text_editor.focus_set()
                except tk.TclError:
                    pass

        self._set_status(f"Böngészőből megnyitva: {rel_file} – {key}")

    # ------------------------------------------------------------------
    def _set_status(self, text: str):
        self.status.config(text=text)


# ----------------------------------------------------------------------
def main():
    root = tk.Tk()
    # Egyszerű, modern téma ahol elérhető
    try:
        style = ttk.Style()
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
    except tk.TclError:
        pass
    app = DNNTranslator(root)

    # Az ablak bezárásakor állítsuk le a hidat is
    def on_close():
        try:
            app.bridge.stop()
        except Exception:
            pass
        root.destroy()
    root.protocol("WM_DELETE_WINDOW", on_close)

    root.mainloop()


if __name__ == "__main__":
    main()