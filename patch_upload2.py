# Rewrite doUpload(): robust iframe upload with real response reading
path = "/srv/samba/share/projects/cavernous-signage/signweb.py"
src = open(path).read()

start = src.index("function doUpload() {")
end = src.index("function refresh() {")
old_block = src[start:end]

new_block = '''function doUpload() {
  var f = document.getElementById("upform");
  var msg = document.getElementById("upmsg");
  var fileInput = f.elements["file"];
  if (!fileInput.value) { msg.innerHTML = "choose a file"; return false; }

  // Duration rides as a real hidden form field (server reads form fields,
  // not query params).
  var hid = document.createElement("input");
  hid.type = "hidden"; hid.name = "duration";
  hid.value = f.elements["duration"].value || 5;
  f.appendChild(hid);

  // Submit into a hidden iframe so the page never navigates.
  var ifr = document.createElement("iframe");
  ifr.name = "upframe"; ifr.style.display = "none";
  document.body.appendChild(ifr);
  f.target = "upframe";
  f.action = "/upload";
  f.method = "post";
  f.enctype = "multipart/form-data";
  msg.innerHTML = "uploading...";

  // Poll the iframe document for the server's JSON response.
  var tries = 0;
  var iv = setInterval(function(){
    tries++;
    var txt = "";
    try {
      var doc = ifr.contentDocument || ifr.contentWindow.document;
      txt = doc.body ? doc.body.innerText || doc.body.textContent : "";
    } catch (e) { txt = ""; }
    if (txt || tries > 40) {
      clearInterval(iv);
      if (txt && txt.indexOf('"ok": true') >= 0) {
        msg.innerHTML = "uploaded";
      } else if (txt) {
        msg.innerHTML = "FAILED: " + txt.substring(0, 80);
      } else {
        msg.innerHTML = "no response";
      }
      document.body.removeChild(ifr);
      f.removeChild(hid);
      refresh();
    }
  }, 250);
  return true;
}

'''

src = src.replace(old_block, new_block)
open(path, "w").write(src)
print("rewritten OK")