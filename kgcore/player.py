# -*- coding: utf-8 -*-
"""客户端定位与启停。

本包只在**一种情况**下需要知道那个程序装在哪：某首 `.kgg` 的密钥还没进曲库，
需要把它拉起来让它自己取一次。`.kgm / .kgma / .vpr` 的密钥就在文件头里，
`.kgg` 的密钥通常也早已在库里 —— 这两类都用不到本模块。

★ 本文件里的字符串（主程序文件名、安装目录名、注册表键名）**不是**在说
  本程序为谁而做，而是那个程序自己在系统里留下的标识 —— 靠它们才能在
  成千上万个安装项里认出它。界面里没有这一栏，只有取不到密钥时才会用到。

定位全程只读：读注册表、看文件是否存在、查运行中进程的镜像路径。
不写注册表、不改文件关联、不预先启动任何东西；扫不到就如实说扫不到。

可靠度从高到低，去重后保留先出现的那个：
  1. 正在运行的进程（它一定是对的）
  2. 卸载表 / 注册表键
  3. 常见安装目录（各盘符 × 一组常见子路径）
"""


from __future__ import annotations

import os
import subprocess
import time

#: 主程序可能的文件名（大小写不敏感地比较）
EXE_NAMES = ("KuGou.exe", "KGMusic.exe", "KuGouMusic.exe")

#: 进程名（用于判断是否在运行 / 关闭时强杀）
PROC_NAMES = ("KuGou.exe", "KGMusic.exe", "KuGouMusic.exe",
              "KuGouHelper.exe", "KugouUpdate.exe")

#: 常见安装子目录（相对各盘符根）
COMMON_SUBDIRS = (
    r"Program Files\KuGou\KGMusic",
    r"Program Files (x86)\KuGou\KGMusic",
    r"Program Files\Kugou",
    r"Program Files (x86)\Kugou",
    r"KuGou\KGMusic",
    r"KuGou",
    r"Ruanjian\KuGou\KGMusic",
    r"Soft\KuGou\KGMusic",
    r"Software\KuGou\KGMusic",
    r"Apps\KuGou\KGMusic",
    r"软件\KuGou\KGMusic",
)

#: 厂商注册表键（install 路径常在这些键下）
REG_KEYS = (
    ("HKLM32", r"SOFTWARE\KuGou\KGMusic"),
    ("HKLM", r"SOFTWARE\KuGou\KGMusic"),
    ("HKCU", r"Software\KuGou\KGMusic"),
    ("HKLM32", r"SOFTWARE\Kugou\KGMusic"),
    ("HKLM", r"SOFTWARE\Kugou\KGMusic"),
)

#: 卸载登记表里认这些关键字（程序自己在卸载信息里写的名字，全小写比对）
UNINSTALL_MATCH = ("kugou",)

_override = ""
_hit_cache: tuple[str, float] = ("", 0.0)
_CACHE_TTL = 30.0


# ---------------------------------------------------------------- 手选位置

def set_override(path: str) -> None:
    """记住用户手选的程序位置（进程内有效，持久化由调用方负责）。"""
    global _override, _hit_cache
    _override = os.path.abspath(path) if path else ""
    _hit_cache = ("", 0.0)


def get_override() -> str:
    return _override


def reset_cache() -> None:
    global _hit_cache
    _hit_cache = ("", 0.0)


# ---------------------------------------------------------------- 注册表工具

def _hive(name: str):
    import winreg
    return {"HKLM": winreg.HKEY_LOCAL_MACHINE,
            "HKLM32": winreg.HKEY_LOCAL_MACHINE,
            "HKCU": winreg.HKEY_CURRENT_USER}[name]


def _open_key(name: str, sub: str):
    """打开注册表键；32 位视图专门用于读 32 位程序的键。"""
    import winreg
    access = winreg.KEY_READ
    if name == "HKLM32":
        access |= winreg.KEY_WOW64_32KEY
    try:
        return winreg.OpenKey(_hive(name), sub, 0, access)
    except OSError:
        return None


def _reg_value(name: str, sub: str, value: str = "") -> str:
    import winreg
    k = _open_key(name, sub)
    if k is None:
        return ""
    try:
        data, _kind = winreg.QueryValueEx(k, value)
        return str(data or "")
    except OSError:
        return ""
    finally:
        k.Close()


def _reg_subkeys(name: str, sub: str) -> list[str]:
    import winreg
    k = _open_key(name, sub)
    if k is None:
        return []
    out: list[str] = []
    try:
        i = 0
        while True:
            try:
                out.append(winreg.EnumKey(k, i))
            except OSError:
                break
            i += 1
    finally:
        k.Close()
    return out


def _from_cmdline(cmd: str) -> str:
    """从不带引号的命令行里挑出可执行文件路径。"""
    cmd = (cmd or "").strip()
    if not cmd:
        return ""
    if cmd[0] == '"':
        end = cmd.find('"', 1)
        return cmd[1:end] if end > 0 else ""
    low = cmd.lower()
    for name in EXE_NAMES:
        i = low.find(name.lower())
        if i >= 0:
            return cmd[:i + len(name)]
    return cmd.split(" ")[0]


def _exe_in_dir(d: str) -> str:
    if not d or not os.path.isdir(d):
        return ""
    try:
        names = os.listdir(d)
    except OSError:
        return ""
    lower = {n.lower(): n for n in names}
    for want in EXE_NAMES:
        hit = lower.get(want.lower())
        if hit:
            p = os.path.join(d, hit)
            if os.path.isfile(p):
                return p
    return ""


def _drive_roots() -> list[str]:
    roots = []
    for c in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        p = f"{c}:\\"
        if os.path.exists(p):
            roots.append(p)
    return roots


# ---------------------------------------------------------------- 各路扫描

def _scan_registry() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for hive, sub in REG_KEYS:
        if _open_key(hive, sub) is None:
            continue
        d = _reg_value(hive, sub, "InstallLocation") or _reg_value(hive, sub, "InstallPath")
        hit = _exe_in_dir(d)
        if hit:
            out.append((hit, "厂商注册表"))
            continue
        for value in ("ExePath", "Executable", "ProgramPath", ""):
            v = _reg_value(hive, sub, value)
            if v and v.lower().endswith(".exe") and os.path.isfile(v):
                out.append((v, "厂商注册表"))
                break
    return out


def _scan_uninstall() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for hive in ("HKLM", "HKLM32", "HKCU"):
        for base in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                     r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            for sub in _reg_subkeys(hive, base):
                name = (_reg_value(hive, f"{base}\\{sub}", "DisplayName") or "").lower()
                if not any(m in name for m in UNINSTALL_MATCH):
                    continue
                for value in ("InstallLocation", "InstallPath"):
                    hit = _exe_in_dir(_reg_value(hive, f"{base}\\{sub}", value))
                    if hit:
                        out.append((hit, "卸载表"))
                        break
                else:
                    cmd = _reg_value(hive, f"{base}\\{sub}", "DisplayIcon") or \
                          _reg_value(hive, f"{base}\\{sub}", "UninstallString")
                    exe = _from_cmdline(cmd)
                    if exe and exe.lower().endswith(".exe") and os.path.isfile(exe):
                        out.append((exe, "卸载表"))
    return out


def _scan_dirs() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for root in _drive_roots():
        for sub in COMMON_SUBDIRS:
            hit = _exe_in_dir(os.path.join(root, sub))
            if hit:
                out.append((hit, "常见目录"))
    return out


def _pid_image(pid: int) -> str:
    k32 = _win32()
    if not k32:
        return ""
    h = k32.OpenProcess(0x1000, False, pid)      # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes_unicode_buffer(1024)
        size = _dword(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, _byref(size)):
            return buf.value
        return ""
    finally:
        k32.CloseHandle(h)


def _scan_running() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for pid in running_pids():
        p = _pid_image(pid)
        if p and os.path.isfile(p):
            out.append((p, "运行中的进程"))
    return out


# ---------------------------------------------------------------- 定位

def scan(use_cache: bool = True) -> tuple[str, str]:
    """返回 (主程序路径, 来源说明)；找不到返回 ("", "")。"""
    global _hit_cache
    if _override and os.path.isfile(_override):
        return _override, "手动指定"
    if use_cache and _hit_cache[0] and time.time() - _hit_cache[1] < _CACHE_TTL:
        return _hit_cache[0], "缓存"

    seen: set[str] = set()
    batches = [_scan_running, _scan_registry, _scan_uninstall, _scan_dirs]
    for batch in batches:
        try:
            hits = batch()
        except Exception:
            hits = []
        for path, why in hits:
            key = os.path.normcase(os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            _hit_cache = (path, time.time())
            return path, why
    _hit_cache = ("", time.time())
    return "", ""


def find_exe() -> str:
    return scan()[0]


def is_installed() -> bool:
    return bool(find_exe())


# ---------------------------------------------------------------- 进程

def _win32():
    try:
        import ctypes
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except Exception:
        return None


def ctypes_unicode_buffer(n: int):
    import ctypes
    return ctypes.create_unicode_buffer(n)


def _dword(v: int):
    import ctypes
    return ctypes.c_ulong(v)


def _byref(o):
    import ctypes
    return ctypes.byref(o)


def running_pids() -> list[int]:
    """当前在跑的进程号（只认已知的进程名）。"""
    k32 = _win32()
    if not k32:
        return []
    import ctypes

    class PE32(ctypes.Structure):
        _fields_ = [("dwSize", ctypes.c_ulong),
                    ("cntUsage", ctypes.c_ulong),
                    ("th32ProcessID", ctypes.c_ulong),
                    ("th32DefaultHeapID", ctypes.c_void_p),
                    ("th32ModuleID", ctypes.c_ulong),
                    ("cntThreads", ctypes.c_ulong),
                    ("th32ParentProcessID", ctypes.c_ulong),
                    ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", ctypes.c_ulong),
                    ("szExeFile", ctypes.c_wchar * 260)]

    snap = k32.CreateToolhelp32Snapshot(0x2, 0)   # TH32CS_SNAPPROCESS
    if not snap or snap == -1:
        return []
    out: list[int] = []
    try:
        entry = PE32()
        entry.dwSize = ctypes.sizeof(PE32)
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if entry.szExeFile.lower() in {n.lower() for n in PROC_NAMES}:
                out.append(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def is_running() -> bool:
    return bool(running_pids())


def start(wait_s: float = 25.0) -> bool:
    """确保客户端已启动（已开就直接返回）。"""
    if is_running():
        return True
    exe = find_exe()
    if not exe or not os.path.exists(exe):
        return False
    try:
        subprocess.Popen([exe], cwd=os.path.dirname(exe))
    except Exception:
        return False
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if is_running():
            time.sleep(1.5)
            return True
        time.sleep(0.5)
    return False


def play_file(path: str) -> bool:
    """让客户端打开指定文件。

    先试「主程序 + 路径」，不行再退回文件关联（系统会调用注册过的那家）。
    """
    p = os.path.abspath(path)
    if not os.path.isfile(p):
        return False
    exe = find_exe()
    if exe and os.path.exists(exe):
        try:
            subprocess.Popen([exe, p], cwd=os.path.dirname(exe))
            return True
        except Exception:
            pass
    try:
        os.startfile(p)          # noqa: S606 - 走系统文件关联
        return True
    except Exception:
        return False


def open_with_association(path: str) -> bool:
    """用系统文件关联打开这个文件（.kgg → Kugo）。

    和解密的成败直接相关：客户端要**真的把这首歌播一遍**才会把密钥写进库，
    所以建议先把 .kgg / .kgma / .kgm / .vpr 的「打开方式」绑定成 Kugo，
    这样这里就能原样交给系统去拉起它。
    """
    p = os.path.abspath(path)
    if not os.path.isfile(p):
        return False
    try:
        os.startfile(p)          # noqa: S606 - 走系统文件关联
        return True
    except Exception:
        return False


def _close_windows_of(pids: set[int]) -> int:
    """给这些进程的可见窗口发 WM_CLOSE，让它们走正常退出流程。"""
    import ctypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    sent = 0
    WM_CLOSE = 0x0010

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_proc(hwnd, _lparam):
        nonlocal sent
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            sent += 1
        return True

    user32.EnumWindows(enum_proc, 0)
    return sent


def _is_alive(pid: int) -> bool:
    k32 = _win32()
    if not k32:
        return False
    h = k32.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    try:
        code = _dword(0)
        if k32.GetExitCodeProcess(h, _byref(code)):
            return code.value == 259        # STILL_ACTIVE
        return False
    finally:
        k32.CloseHandle(h)


def close(wait_s: float = 6.0, force: bool = True) -> bool:
    """关掉客户端，放掉它攥着的文件句柄。

    ★ 为什么需要：客户端播完一首歌后不会立刻关闭文件，源文件句柄还在它手里，
      这时删源文件必然 `[WinError 32]`。所以整批跑完要先把它关掉、等句柄放干净，
      再统一处理剩下的源文件。

    两段式：先发 WM_CLOSE 让它正常退出；超时仍未退干净就强杀。
    强杀是安全的 —— 文件句柄一定会被放掉，播放器也没有会丢的未保存数据。
    """
    pids = running_pids()
    if not pids:
        return True

    _close_windows_of(set(pids))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if not any(_is_alive(p) for p in pids):
            return True
        time.sleep(0.4)

    alive = [p for p in pids if _is_alive(p)]
    if not force:
        return False

    k32 = _win32()
    for pid in alive:
        h = k32.OpenProcess(0x0001, False, pid)      # PROCESS_TERMINATE
        if h:
            k32.TerminateProcess(h, 1)
            k32.CloseHandle(h)

    t1 = time.time()
    while time.time() - t1 < 6.0:
        if not any(_is_alive(p) for p in alive):
            return True
        time.sleep(0.3)
    return not any(_is_alive(p) for p in alive)