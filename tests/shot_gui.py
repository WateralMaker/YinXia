# -*- coding: utf-8 -*-
"""音匣 GUI 真截图 —— 源码运行 + DPI 感知 + 按窗口矩形裁剪。

为什么要这个：
  exe 是 console=False 且**没有声明 DPI 感知**，150% 缩放下 Windows 会把位图
  放大，按逻辑坐标截图会截到错的地方。所以必须自己 SetProcessDpiAwareness，
  再按 GetWindowRect 拿真实像素矩形去裁。

★ 用 PrintWindow(PW_RENDERFULLCONTENT) 直接取**窗口自己的 DC**，而不是截屏幕：
  截屏幕只能拿到"最上面那个窗口"，SetForegroundWindow 对后台进程经常被系统
  拒绝 —— 上一版就是这么把浏览器（正好压在我们窗口那块区域）截了回来。

跑法：
    python -X utf8 tests/shot_gui.py [输出png] [等待秒数]

输出默认写到 _gui_shot.png（仓库根）。
"""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time
from ctypes import wintypes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = sys.executable
TITLE_PREFIX = "音匣 V"          # 版本号跟着，避免命中浏览器标签页
OWNER_EXES = {"python.exe", "pythonw.exe", "音匣.exe"}

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
gdi32 = ctypes.windll.gdi32


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long),
                ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long),
                ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def dpi_aware() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def enum_titles() -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _l):
        if not user32.IsWindowVisible(hwnd):
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.strip():
                out.append((hwnd, buf.value))
        return True

    user32.EnumWindows(cb, 0)
    return out


def _owner_exe(hwnd: int) -> str:
    """取窗口所属进程的 exe 文件名（小写）；拿不到返回空串。"""
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)      # QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if not kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return ""
        return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)


def find_window(prefix: str) -> int:
    for hwnd, title in enum_titles():
        if not title.startswith(prefix):
            continue
        if _owner_exe(hwnd) in OWNER_EXES:
            return hwnd
    return 0


def capture_window(hwnd: int):
    """用 PrintWindow 取窗口像素，返回 PIL.Image。"""
    from PIL import Image

    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top

    hdc = user32.GetWindowDC(hwnd)
    mfc = gdi32.CreateCompatibleDC(hdc)
    bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
    gdi32.SelectObject(mfc, bmp)
    try:
        # 2 = PW_RENDERFULLCONTENT（Win8.1+，能抓到 DWM 合成后的内容）
        ok = user32.PrintWindow(hwnd, mfc, 2)

        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h            # 负 = 自上而下
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0        # BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        got = gdi32.GetDIBits(mfc, bmp, 0, h, buf, ctypes.byref(bi), 0)
        img = Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1)
        return img.convert("RGB"), ok, got
    finally:
        gdi32.DeleteObject(bmp)
        gdi32.DeleteDC(mfc)
        user32.ReleaseDC(hwnd, hdc)


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "_gui_shot.png")
    wait_s = float(sys.argv[2]) if len(sys.argv) > 2 else 8.0

    dpi_aware()
    proc = subprocess.Popen([PY, "-X", "utf8", os.path.join(ROOT, "yinxia_gui.py")],
                            cwd=ROOT)
    try:
        hwnd = 0
        deadline = time.time() + wait_s
        while time.time() < deadline:
            hwnd = find_window(TITLE_PREFIX)
            if hwnd:
                break
            time.sleep(0.25)
        if not hwnd:
            print("[!!] 没等到「音匣 V*」窗口（只认 python / 音匣.exe）。当前可见窗口：")
            for _h, t in enum_titles():
                print("   ", t)
            return 1

        time.sleep(1.8)                       # 等控件布局完成
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        print("窗口矩形: (%d,%d)-(%d,%d)  客户区 %dx%d"
              % (rect.left, rect.top, rect.right, rect.bottom,
                 rect.right - rect.left, rect.bottom - rect.top))

        img, ok, got = capture_window(hwnd)
        print("PrintWindow=%s  GetDIBits=%s  图像 %dx%d"
              % (bool(ok), got, img.width, img.height))

        # PrintWindow 失败或者整幅纯色（有些窗口会返回全黑）→ 退回落前台再截
        ex = img.getextrema()
        flat = all(lo == hi for lo, hi in ex)
        if flat:
            print("[!] PrintWindow 返纯色，退回截屏方式")
            user32.ShowWindow(hwnd, 9)        # SW_RESTORE
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0043)   # TOPMOST|SHOW
            time.sleep(0.8)
            from PIL import ImageGrab
            img = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right,
                                       rect.bottom), all_screens=True)

        img.save(out)
        print("[OK] 截图已存:", out, "%dx%d" % img.size)
        return 0
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=8)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
