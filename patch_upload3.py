# Replace iframe upload hack with clean XHR + FormData upload
path = "/srv/samba/share/projects/cavernous-signage/signweb.py"
src = open(path).read()

start = src.index("function doUpload() {")
end = src.index("function refresh() {")

new_block = '''function doUpload() {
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

'''

src = src[:start] + new_block + src[end:]
open(path, "w").write(src)
print("rewritten to XHR OK")