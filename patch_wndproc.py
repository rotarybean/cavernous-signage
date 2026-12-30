# Patches signplayer.py: real WINFUNCTYPE window proc instead of ctypes.cast
import ast

path = "/tmp/cavesign/signplayer.py"
src = open(path).read()

old = "    wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)\n"
assert old in src, "cast line not found"
new = ("    cb = WNDPROC(proc)\n"
       "    _callbacks.append(cb)\n"
       "    wc.lpfnWndProc = cb\n")
src = src.replace(old, new)

anchor = "def _register(hinstance, name, proc):\n"
assert anchor in src, "anchor not found"
decl = ("# Real window-proc callback type. ctypes.cast() cannot wrap a raw\n"
        "# Python callable (ArgumentError: wrong type) -- must use WINFUNCTYPE,\n"
        "# and keep a global reference so the callback is never GC'd.\n"
        "WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_long, HANDLE, wt.UINT,\n"
        "                            wt.WPARAM, wt.LPARAM)\n"
        "_callbacks = []\n\n\n")
src = src.replace(anchor, decl + anchor, 1)

ast.parse(src)
open(path, "w").write(src)
print("patched OK")