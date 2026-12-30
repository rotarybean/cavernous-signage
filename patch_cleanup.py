# Remove dead FormData lines from doUpload() in signweb.py
path = "/srv/samba/share/projects/cavernous-signage/signweb.py"
src = open(path).read()
old = '''  var x = new XMLHttpRequest();
  var fd = new FormData();
  fd.append("file", f.file.value ? null : null); // placeholder, real below
  // FormData from a file input: build manually for old browsers
  var fileInput = f.elements["file"];
'''
new = '''  var fileInput = f.elements["file"];
'''
assert old in src, "dead code block not found"
src = src.replace(old, new)
open(path, "w").write(src)
print("cleaned")