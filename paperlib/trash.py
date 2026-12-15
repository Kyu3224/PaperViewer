"""Move a file to the macOS Trash (restorable with Finder's "Put Back")."""
import ctypes
import ctypes.util
import os
import subprocess
import sys


def _objc_trash(path):
    objc = ctypes.CDLL(ctypes.util.find_library("objc"))
    ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
    objc.objc_getClass.restype = ctypes.c_void_p
    objc.objc_getClass.argtypes = [ctypes.c_char_p]
    objc.sel_registerName.restype = ctypes.c_void_p
    objc.sel_registerName.argtypes = [ctypes.c_char_p]
    send = objc.objc_msgSend

    def msg(restype, argtypes, obj, sel, *args):
        send.restype = restype
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p] + argtypes
        return send(obj, objc.sel_registerName(sel), *args)

    cls = objc.objc_getClass
    s = msg(ctypes.c_void_p, [ctypes.c_char_p], cls(b"NSString"),
            b"stringWithUTF8String:", os.fsencode(path))
    url = msg(ctypes.c_void_p, [ctypes.c_void_p], cls(b"NSURL"), b"fileURLWithPath:", s)
    fm = msg(ctypes.c_void_p, [], cls(b"NSFileManager"), b"defaultManager")
    err = ctypes.c_void_p(0)
    ok = msg(ctypes.c_bool, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p], fm,
             b"trashItemAtURL:resultingItemURL:error:", url, None, ctypes.byref(err))
    return bool(ok)


def move_to_trash(path):
    """True when `path` is now in the Trash (or was already gone)."""
    if not os.path.lexists(path):
        return True
    if sys.platform != "darwin":
        return False
    try:
        if _objc_trash(path):
            return True
    except Exception:
        pass
    esc = path.replace("\\", "\\\\").replace('"', '\\"')
    r = subprocess.run(["osascript", "-e",
                        f'tell application "Finder" to delete (POSIX file "{esc}")'],
                       capture_output=True)
    return r.returncode == 0 and not os.path.lexists(path)
