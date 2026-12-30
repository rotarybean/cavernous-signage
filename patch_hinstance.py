# patches signplayer.py on the rack: robust hinstance resolution
import ast

path = "/tmp/cavesign/signplayer.py"
src = open(path).read()

old = '    hinstance = ctypes.windll.kernel32.LoadLibrary("user32")\n'
assert old in src, "target line not found"
src = src.replace(old, "    hinstance = _get_hinstance()\n")

helper = '''
def _get_hinstance():
    """Get a valid module handle. Tries several resolution paths because
    minimal/old ctypes builds on XP can fail to auto-map LoadLibrary
    (A/W-suffixed export names may not be aliased by the loader)."""
    k32 = ctypes.windll.kernel32
    for name, arg in (("LoadLibraryA", "user32"),
                      ("LoadLibraryW", u"user32"),
                      ("LoadLibrary", "user32")):
        try:
            fn = getattr(k32, name)
        except Exception:
            continue
        try:
            h = fn(arg)
        except Exception:
            continue
        if h:
            return h
    raise RuntimeError("cannot resolve LoadLibrary from kernel32")


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
'''

marker = '''
# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
'''
assert marker in src
src = src.replace(marker, helper, 1)

ast.parse(src)
open(path, "w").write(src)
print("patched, syntax OK")