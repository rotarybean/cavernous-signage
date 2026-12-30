# -*- coding: utf-8 -*-
"""
signweb.py -- M2 for the Cave RGB LED sign (cavernous-signage).

LAN HTTP server running on the airgapped Windows XP sign controller under
Python 2.7. Stdlib only (BaseHTTPServer + cgi) -- no external dependencies.

Serves a single-page UI on port 8080 where Cave network users can:
  - upload images (PNG/JPG/GIF, including animated GIFs)
  - list the current queue
  - delete queue items
  - set per-item display duration (seconds)

State contract with signplayer.py (M3 glue):
  - queue.json  -- ordered list of items, mutated ATOMICALLY (write temp +
                   rename) so the player never sees a half-written file:
                   [{"id": "...", "file": "media/<id>.gif",
                     "duration": 5, "added": <epoch>}, ...]
  - media/      -- uploaded files, named <id>.<ext>
  - signplayer.py polls queue.json's mtime and reloads on change.

Airgap posture: LAN-only, no auth beyond an optional shared token (?t= or
/token path). No telemetry, no external calls, no user tracking. The box
stores the images and nothing else.
"""

import os
import sys
import json
import time
import uuid
import shutil
import tempfile
from BaseHTTPServer import HTTPServer, BaseHTTPRequestHandler
from SocketServer import ThreadingMixIn
try:
    from urlparse import urlparse, parse_qs  # Python 2.7
except ImportError:
    from urllib.parse import urlparse, parse_qs
import cgi

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

PORT = 8080
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
MEDIA_DIR = os.path.join(BASE_DIR, "media")
QUEUE_PATH = os.path.join(BASE_DIR, "queue.json")

# Optional shared token: if set here (or via SIGNWEB_TOKEN env var), every
# request must include ?t=<token> or it gets a 403. Empty = no auth.
TOKEN = os.environ.get("SIGNWEB_TOKEN", "")

# Accepted uploads. Extension -> kept as-is; we never transcode, the player
# handles decoding (Pillow in M3).
ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".bmp"}
MAX_UPLOAD = 4 * 1024 * 1024  # 4 MB per file, plenty for 112x48 content


# --------------------------------------------------------------------------
# Queue helpers (atomic writes)
# --------------------------------------------------------------------------

def load_queue():
    if not os.path.exists(QUEUE_PATH):
        return []
    try:
        with open(QUEUE_PATH, "rb") as f:
            data = json.load(f)
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def save_queue(items):
    """Atomic: write to temp file in same dir, then rename. signplayer.py
    polls mtime, so the rename is the 'commit' point it sees."""
    fd, tmp = tempfile.mkstemp(dir=BASE_DIR, suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(json.dumps(items, indent=1))
        # os.rename on Windows fails if dst exists; remove first.
        if os.path.exists(QUEUE_PATH):
            os.remove(QUEUE_PATH)
        os.rename(tmp, QUEUE_PATH)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def find_item(items, item_id):
    for it in items:
        if it.get("id") == item_id:
            return it
    return None


# --------------------------------------------------------------------------
# HTTP handler
# --------------------------------------------------------------------------

class SignHandler(BaseHTTPRequestHandler):
    server_version = "CavernousSign/1.0"

    # -- helpers ----------------------------------------------------------

    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        # NOTE: in Python 2, str IS bytes -- only unicode bodies need
        # encoding. isinstance(body, str) would wrongly catch binary image
        # data and try to ASCII-decode it (UnicodeDecodeError on 0x89 = PNG).
        if isinstance(body, unicode):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, code, obj):
        self._send(code, json.dumps(obj), "application/json")

    def _check_token(self):
        if not TOKEN:
            return True
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        return qs.get("t", [""])[0] == TOKEN

    def _redirect(self, loc):
        self.send_response(302)
        self.send_header("Location", loc)
        self.end_headers()

    def log_message(self, fmt, *args):
        # Quiet by default; XP console shouldn't fill with request spam.
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # -- GET --------------------------------------------------------------

    def do_GET(self):
        if not self._check_token():
            self._send(403, "forbidden")
            return
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._send(200, _render_page())
        elif path == "/queue":
            self._send_json(200, load_queue())
        elif path.startswith("/media/"):
            self._serve_media(path)
        else:
            self._send(404, "not found")

    def _serve_media(self, path):
        # Only serve files from media/, never traverse outside it.
        name = os.path.basename(path)
        full = os.path.join(MEDIA_DIR, name)
        if not os.path.isfile(full):
            self._send(404, "not found")
            return
        ctype = {
            ".png": "image/png", ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg", ".gif": "image/gif",
            ".bmp": "image/bmp",
        }.get(os.path.splitext(name)[1].lower(), "application/octet-stream")
        with open(full, "rb") as f:
            self._send(200, f.read(), ctype)

    # -- DELETE -----------------------------------------------------------

    def do_DELETE(self):
        if not self._check_token():
            self._send(403, "forbidden")
            return
        parsed = urlparse(self.path)
        # Expected: /queue/<id>
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) != 2 or parts[0] != "queue":
            self._send(404, "not found")
            return
        item_id = parts[1]
        items = load_queue()
        it = find_item(items, item_id)
        if it is None:
            self._send(404, "no such item")
            return
        items.remove(it)
        save_queue(items)
        # Remove the media file too.
        try:
            media = os.path.join(BASE_DIR, it.get("file", ""))
            if os.path.isfile(media):
                os.remove(media)
        except OSError:
            pass
        self._send_json(200, {"ok": True, "removed": item_id})

    # -- POST (upload + config) -------------------------------------------

    def do_POST(self):
        if not self._check_token():
            self._send(403, "forbidden")
            return
        parsed = urlparse(self.path)

        if parsed.path == "/upload":
            self._handle_upload()
        elif parsed.path == "/config":
            self._handle_config()
        else:
            self._send(404, "not found")

    def _handle_upload(self):
        form = cgi.FieldStorage(
            fp=self.rfile,
            headers=self.headers,
            environ={"REQUEST_METHOD": "POST",
                     "CONTENT_TYPE": self.headers.getheader("Content-Type"),
                     "CONTENT_LENGTH": self.headers.get("Content-Length")})

        fileitem = form["file"] if "file" in form else None
        if fileitem is None or not getattr(fileitem, "filename", None):
            self._send(400, "no file")
            return

        name = os.path.basename(fileitem.filename)
        ext = os.path.splitext(name)[1].lower()
        if ext not in ALLOWED_EXTS:
            self._send(400, "unsupported type: %s" % ext)
            return

        # Read with a size cap.
        data = fileitem.file.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            self._send(400, "file too large")
            return

        item_id = uuid.uuid4().hex[:12]
        fname = "%s%s" % (item_id, ext)
        if not os.path.isdir(MEDIA_DIR):
            os.makedirs(MEDIA_DIR)
        with open(os.path.join(MEDIA_DIR, fname), "wb") as f:
            f.write(data)

        # Duration comes from the form (default 5s).
        try:
            duration = int(form["duration"].value) if "duration" in form else 5
        except ValueError:
            duration = 5
        duration = max(1, min(duration, 3600))

        items = load_queue()
        items.append({
            "id": item_id,
            "file": "media/" + fname,
            "duration": duration,
            "added": int(time.time()),
        })
        save_queue(items)
        self._send_json(200, {"ok": True, "id": item_id})

    def _handle_config(self):
        # JSON body: {"id": "...", "duration": 10}
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        try:
            cfg = json.loads(raw)
        except ValueError:
            self._send(400, "bad json")
            return
        item_id = cfg.get("id")
        items = load_queue()
        it = find_item(items, item_id)
        if it is None:
            self._send(404, "no such item")
            return
        if "duration" in cfg:
            try:
                it["duration"] = max(1, min(int(cfg["duration"]), 3600))
            except ValueError:
                self._send(400, "bad duration")
                return
        save_queue(items)
        self._send_json(200, {"ok": True})


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True


# --------------------------------------------------------------------------
# Single-page UI (XHR-based; no frameworks, works on modern browsers)
# --------------------------------------------------------------------------

_PAGE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Cave Sign</title>
<style>
  body { font-family: sans-serif; background: #111; color: #eee;
         margin: 0; padding: 1em; }
  h1 { font-size: 1.2em; }
  .box { background: #1e1e1e; border: 1px solid #333; padding: 1em;
         margin-bottom: 1em; max-width: 480px; }
  input, button { font-size: 1em; }
  table { border-collapse: collapse; width: 100%; }
  td, th { border-bottom: 1px solid #333; padding: 4px 6px; text-align: left; }
  img { max-height: 48px; image-rendering: pixelated; }
  .del { color: #f66; cursor: pointer; }
  #upmsg { margin-left: 8px; color: #8f8; }
</style>
</head>
<body>
<h1>Cave Sign &mdash; queue</h1>

<div class="box">
  <b>Upload image</b> (PNG/JPG/GIF, max 4MB)<br><br>
  <form id="upform" onsubmit="return doUpload();">
    <input type="file" name="file"><br><br>
    Duration (sec): <input type="number" name="duration" value="5"
      min="1" max="3600" style="width:5em">
    &nbsp;<button type="submit">Upload</button>
    <span id="upmsg"></span>
  </form>
</div>

<div class="box">
  <b>Current queue</b>
  <table id="qt">
    <tr><th>Preview</th><th>File</th><th>Sec</th><th></th></tr>
  </table>
</div>

<script>
function doUpload() {
  var f = document.getElementById("upform");
  var msg = document.getElementById("upmsg");
  var fileInput = f.elements["file"];
  if (!fileInput.files || !fileInput.files.length) {
    msg.innerHTML = "choose a file";
    return false;
  }
  msg.innerHTML = "uploading...";
  var fd = new FormData();
  fd.append("file", fileInput.files[0]);
  fd.append("duration", f.elements["duration"].value || 5);
  var x = new XMLHttpRequest();
  x.open("POST", "/upload", true);
  x.onreadystatechange = function() {
    if (x.readyState != 4) return;
    if (x.status == 200) {
      msg.innerHTML = "uploaded";
      f.reset();
      refresh();
    } else {
      msg.innerHTML = "FAILED (" + x.status + "): " +
        (x.responseText || "").substring(0, 100);
    }
  };
  x.send(fd);
  return false;
}

function refresh() {
  var x = new XMLHttpRequest();
  x.onreadystatechange = function() {
    if (x.readyState != 4) return;
    if (x.status != 200) return;
    var items = JSON.parse(x.responseText);
    var t = document.getElementById('qt');
    // keep header row
    while (t.rows.length > 1) t.deleteRow(1);
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var r = t.insertRow(-1);
      var c0 = r.insertCell(0);
      var im = document.createElement('img');
      // it.file is "media/<fname>"; the HTTP route is /media/<fname>.
      im.src = '/media/' + it.file.replace('media/', '');
      c0.appendChild(im);
      r.insertCell(1).innerHTML = it.file;
      // Editable duration: number input + save button (POST /config).
      var c2 = r.insertCell(2);
      var di = document.createElement("input");
      di.type = "number"; di.value = it.duration; di.min = 1; di.max = 3600;
      di.style.width = "4em"; di.id = "dur_" + it.id;
      c2.appendChild(di);
      var sb = document.createElement("button");
      sb.innerHTML = "save";
      sb.onclick = (function(id){ return function(){
        var v = document.getElementById("dur_" + id).value;
        var y = new XMLHttpRequest();
        y.open("POST", "/config", true);
        y.setRequestHeader("Content-Type", "application/json");
        y.onreadystatechange = function(){ if (y.readyState == 4) refresh(); };
        y.send(JSON.stringify({id: id, duration: parseInt(v, 10)}));
      }; })(it.id);
      c2.appendChild(sb);
      var c3 = r.insertCell(3);
      var d = document.createElement('span');
      d.className = 'del';
      d.innerHTML = 'delete';
      d.onclick = (function(id){ return function(){
        var y = new XMLHttpRequest();
        y.open('DELETE', '/queue/' + id, true);
        y.onreadystatechange = function(){
          if (y.readyState == 4) refresh();
        };
        y.send(null);
      }; })(it.id);
      c3.appendChild(d);
    }
  };
  x.open('GET', '/queue', true);
  x.send(null);
}
refresh();
setInterval(refresh, 5000);
</script>
</body>
</html>
"""


def _render_page():
    if TOKEN:
        return _PAGE.replace("/queue", "/queue?t=" + TOKEN) \
                    .replace("/upload", "/upload?t=" + TOKEN)
    return _PAGE


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main():
    if not os.path.isdir(MEDIA_DIR):
        os.makedirs(MEDIA_DIR)
    server = ThreadedHTTPServer(("0.0.0.0", PORT), SignHandler)
    sys.stderr.write("cavernous signweb listening on port %d\n" % PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()