"""Windows desktop, no Android launcher or FOTOS handoff."""
import ctypes

from wifi_looks import windows_connect
from looks_window import run


if __name__ == '__main__':
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    run(windows_connect)
