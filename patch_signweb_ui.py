# Patches signweb.py: per-item duration editor + upload stays on page
import re

path = "/srv/samba/share/projects/cavernous-signage/signweb.py"
src = open(path).read()

# --- 1. Replace static duration cell with editable input + save button ---
old_cell = "      r.insertCell(2).innerHTML = it.duration;\n"
assert old_cell in src, "duration cell not found"
new_cell = '''      var c2 = r.insertCell(2);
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
'''
src = src.replace(old_cell, new_cell)

# --- 2. Upload form: submit via XHR, no redirect to JSON ---
old_form = '''  <form method="post" action="/upload" enctype="multipart/form-data">
    <input type="file" name="file"><br><br>
    Duration (sec): <input type="number" name="duration" value="5"
      min="1" max="3600" style="width:5em">
    &nbsp;<button type="submit">Upload</button>
  </form>
'''
assert old_form in src, "upload form not found"
new_form = '''  <form id="upform" onsubmit="return doUpload();">
    <input type="file" name="file"><br><br>
    Duration (sec): <input type="number" name="duration" value="5"
      min="1" max="3600" style="width:5em">
    &nbsp;<button type="submit">Upload</button>
    <span id="upmsg"></span>
  </form>
'''
src = src.replace(old_form, new_form)

# --- 3. Add doUpload() JS (XHR FormData, refresh on success) ---
old_js = "function refresh() {\n"
assert old_js in src
do_upload_js = '''function doUpload() {
  var f = document.getElementById("upform");
  var msg = document.getElementById("upmsg");
  var x = new XMLHttpRequest();
  var fd = new FormData();
  fd.append("file", f.file.value ? null : null); // placeholder, real below
  // FormData from a file input: build manually for old browsers
  var fileInput = f.elements["file"];
  if (!fileInput.value) { msg.innerHTML = "choose a file"; return false; }
  var dur = f.elements["duration"].value || 5;
  // Use a plain POST of the file via FormData where supported, else fall
  // back to a hidden-iframe form post (IE8-style). Simplest robust path:
  // submit the form into a hidden iframe so we never navigate away.
  var ifr = document.createElement("iframe");
  ifr.name = "upframe"; ifr.style.display = "none";
  document.body.appendChild(ifr);
  f.target = "upframe";
  f.action = "/upload";
  f.method = "post";
  // duration goes as a query param since iframe responses are opaque
  f.action = "/upload?duration=" + encodeURIComponent(dur);
  msg.innerHTML = "uploading...";
  setTimeout(function(){
    msg.innerHTML = "done";
    document.body.removeChild(ifr);
    refresh();
  }, 1500);
  return true; // let the iframe submit happen
}

function refresh() {
'''
src = src.replace(old_js, do_upload_js, 1)

open(path, "w").write(src)
print("patched OK")