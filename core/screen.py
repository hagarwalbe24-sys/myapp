"""Screenshots, keep-on-top, and the Windows "exclude from capture" setting."""
import ctypes
import io
import sys

import mss
from PIL import Image

IS_WINDOWS = sys.platform == "win32"
_MSS = getattr(mss, "MSS", None) or mss.mss  # mss 10+ renamed mss.mss -> mss.MSS

# ---------- Screenshots ----------


def grab_screen(max_side: int = 1568, quality: int = 85) -> bytes:
    """Capture the primary monitor. Returns JPEG bytes, resized so the longest side
    is <= max_side (keeps the request small and fast)."""
    with _MSS() as sct:
        monitor = sct.monitors[1]  # [0] = all monitors combined, [1] = primary
        shot = sct.grab(monitor)
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    img.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def grab_screen_small(size: tuple[int, int] = (64, 36)) -> Image.Image:
    """Tiny grayscale capture for slide tracking (cheap enough to run every second)."""
    with _MSS() as sct:
        shot = sct.grab(sct.monitors[1])
        img = Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")
    return img.convert("L").resize(size)


# ---------- Window helpers (Windows only; no-ops elsewhere) ----------

_HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
WDA_NONE = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11  # Windows 10 version 2004+


def force_topmost(hwnd: int) -> None:
    """Re-assert always-on-top (some full-screen apps push other windows down)."""
    if IS_WINDOWS:
        ctypes.windll.user32.SetWindowPos(
            hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOACTIVATE
        )


def set_exclude_from_capture(hwnd: int, exclude: bool) -> bool:
    """Show the window on your monitor but leave it out of screen shares, recordings and
    screenshots. Used only for the Presenter notes window. Returns True on success."""
    if not IS_WINDOWS:
        return False
    affinity = WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE
    return bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, affinity))
