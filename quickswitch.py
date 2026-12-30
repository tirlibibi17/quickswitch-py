"""
QuickSwitch.py - jump Open/Save file dialogs to folders open in File Explorer.

A Python reimplementation of the idea behind QuickSwitch (AutoHotkey) for
Windows 10/11, File Explorer only.

Features
  * Menu: while a file dialog is active, press the hotkey (default Ctrl+Q)
    to get a menu of every folder open in Explorer (Windows 11 tabs included,
    most recently used window first). Pick one and the dialog jumps there.
  * Auto switch: Alt-Tab to an Explorer window and back to the dialog, and
    the dialog follows the folder that was active in Explorer.
  * Optional: when a dialog opens, switch it to the most recent Explorer
    folder, or pop up the menu straight away.
  * Per-application "auto switch" toggle, saved in
    %APPDATA%\\QuickSwitchPy\\config.json
  * Runs hidden with an icon in the notification area (system tray).
    Right-click (or left-click) it for settings, "Start with Windows",
    the log file and Exit.

Requirements: Python 3.8+ and pywin32  (pip install pywin32)
Run:          python quickswitch.py            starts hidden (relaunches
                                               itself with pythonw.exe)
              python quickswitch.py --console  stays in the console and
                                               prints the log there
Custom icon:  put a quickswitch.ico next to this script.
Log file:     %APPDATA%\\QuickSwitchPy\\quickswitch.log
Updates:      checked at startup and once a day (installed version), or with
              "Check for updates..." in the tray menu (updater.py).
"""

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import time
import traceback
import winreg

import pythoncom
import win32api
import win32con
import win32gui
import win32com.client

# --------------------------------------------------------------------------
# Win32 plumbing
# --------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = wt.LPARAM
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.GetForegroundWindow.restype = wt.HWND
user32.RegisterHotKey.argtypes = [wt.HWND, ctypes.c_int, wt.UINT, wt.UINT]
user32.RegisterHotKey.restype = wt.BOOL
user32.UnregisterHotKey.argtypes = [wt.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wt.BOOL
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t

WINEVENTPROC = ctypes.WINFUNCTYPE(
    None, wt.HANDLE, wt.DWORD, wt.HWND, wt.LONG, wt.LONG, wt.DWORD, wt.DWORD
)
user32.SetWinEventHook.argtypes = [
    wt.DWORD, wt.DWORD, wt.HMODULE, WINEVENTPROC, wt.DWORD, wt.DWORD, wt.DWORD
]
user32.SetWinEventHook.restype = wt.HANDLE

EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000
WINEVENT_SKIPOWNPROCESS = 0x0002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MOD_NOREPEAT = 0x4000

WM_APP_FOREGROUND = win32con.WM_APP + 1
HOTKEY_ID = 1
TIMER_ID = 1

# Menu command ids
CMD_FOLDER_BASE = 1000
CMD_TOGGLE_AUTOSWITCH = 10
CMD_TOGGLE_ON_OPEN = 11
CMD_TOGGLE_MENU_ON_OPEN = 12
CMD_TOGGLE_GLOBAL_AUTO = 13
CMD_AUTOSTART = 20
CMD_EDIT_CONFIG = 21
CMD_RELOAD = 22
CMD_OPEN_LOG = 23
CMD_CHECK_UPDATES = 24
CMD_EXIT = 99

WM_APP_TRAY = win32con.WM_APP + 2
WM_APP_QUIT = win32con.WM_APP + 3       # posted by the updater thread before installing
TRAY_ID = 1

FROZEN = getattr(sys, "frozen", False)  # packaged as an .exe (PyInstaller)
REPO = "tirlibibi17/quickswitch-py"
INSTALLER_NAME = "QuickSwitch-Setup-{version}.exe"   # release file name

# quickswitch_version.py is written by the release build (GitHub Actions)
try:
    from quickswitch_version import __version__
except ImportError:
    __version__ = "dev"
# The .exe itself when packaged, this .py file otherwise
SCRIPT_PATH = sys.executable if FROZEN else os.path.abspath(__file__)
CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "QuickSwitchPy")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
LOG_PATH = os.path.join(CONFIG_DIR, "quickswitch.log")
UPDATE_STATE_PATH = os.path.join(CONFIG_DIR, "update.json")  # last automatic update check


# --------------------------------------------------------------------------
# Logging: always to a file, and to the console with --console
# --------------------------------------------------------------------------
CONSOLE = False


def init_log():
    os.makedirs(CONFIG_DIR, exist_ok=True)
    try:
        if os.path.getsize(LOG_PATH) > 512_000:
            os.replace(LOG_PATH, LOG_PATH + ".old")
    except OSError:
        pass


def log(*args):
    line = time.strftime("%Y-%m-%d %H:%M:%S ") + " ".join(str(a) for a in args)
    if CONSOLE and sys.stdout:
        print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# --------------------------------------------------------------------------
# Hidden start and "Start with Windows"
# --------------------------------------------------------------------------
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "QuickSwitchPy"


def pythonw_exe():
    folder, name = os.path.split(sys.executable)
    if name.lower() == "python.exe":
        candidate = os.path.join(folder, "pythonw.exe")
        if os.path.exists(candidate):
            return candidate
    return sys.executable


def autostart_command():
    if FROZEN:
        return f'"{SCRIPT_PATH}"'
    return f'"{pythonw_exe()}" "{SCRIPT_PATH}"'


def autostart_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_VALUE)[0]
    except OSError:
        return None


def set_autostart(enabled):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if enabled:
            winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, RUN_VALUE)
            except FileNotFoundError:
                pass


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

DEFAULT_CONFIG = {
    "hotkey": "ctrl+q",
    # Follow Explorer when you Alt-Tab Explorer -> dialog
    "auto_switch": True,
    # When a dialog first opens, jump to the most recent Explorer folder
    "switch_on_open": True,
    # When a dialog first opens, show the menu instead
    "menu_on_open": False,
    # Executables (lower case, e.g. "notepad.exe") where auto switch is off
    "auto_switch_disabled_apps": [],
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        pass
    except Exception as e:  # corrupt file: keep defaults
        log("config read error:", e)
    return cfg


def save_config(cfg):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def parse_hotkey(text):
    mods_map = {"ctrl": win32con.MOD_CONTROL, "control": win32con.MOD_CONTROL,
                "alt": win32con.MOD_ALT, "shift": win32con.MOD_SHIFT,
                "win": win32con.MOD_WIN}
    parts = [p.strip().lower() for p in text.split("+") if p.strip()]
    mods = MOD_NOREPEAT
    for p in parts[:-1]:
        mods |= mods_map[p]
    key = parts[-1]
    if len(key) == 1:
        vk = ord(key.upper())
    elif key.startswith("f") and key[1:].isdigit():
        vk = win32con.VK_F1 + int(key[1:]) - 1
    else:
        vk = {"space": win32con.VK_SPACE, "tab": win32con.VK_TAB,
              "insert": win32con.VK_INSERT, "home": win32con.VK_HOME,
              "end": win32con.VK_END, "pause": win32con.VK_PAUSE}[key]
    return mods, vk


# --------------------------------------------------------------------------
# Window helpers
# --------------------------------------------------------------------------
def class_name(hwnd):
    try:
        return win32gui.GetClassName(hwnd)
    except win32gui.error:
        return ""


def child_windows(hwnd):
    out = []

    def cb(h, _):
        out.append(h)
        return True

    try:
        win32gui.EnumChildWindows(hwnd, cb, None)
    except win32gui.error:
        pass
    return out


def top_level_zorder():
    """Top-level windows, topmost / most recently active first."""
    out = []
    win32gui.EnumWindows(lambda h, _: out.append(h) or True, None)
    return out


user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                                       wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)]
user32.SendMessageTimeoutW.restype = wt.LPARAM
SMTO_ABORTIFHUNG = 0x0002


def send_timeout(hwnd, msg, wparam, lparam, timeout_ms=500):
    """SendMessage that gives up instead of hanging if the target is busy."""
    result = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(hwnd, msg, wparam, lparam,
                                    SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result))
    return result.value if ok else None


def get_text(hwnd):
    n = send_timeout(hwnd, win32con.WM_GETTEXTLENGTH, 0, 0)
    if not n:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    send_timeout(hwnd, win32con.WM_GETTEXT, n + 1, ctypes.addressof(buf))
    return buf.value


def set_text(hwnd, text):
    buf = ctypes.create_unicode_buffer(text)
    send_timeout(hwnd, win32con.WM_SETTEXT, 0, ctypes.addressof(buf))


def process_exe(hwnd):
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def force_foreground(hwnd):
    """SetForegroundWindow that also works when we are not the active app."""
    fg = user32.GetForegroundWindow()
    me = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    if other and other != me:
        user32.AttachThreadInput(me, other, True)
    try:
        user32.SetForegroundWindow(hwnd)
    finally:
        if other and other != me:
            user32.AttachThreadInput(me, other, False)


# --------------------------------------------------------------------------
# File dialog detection and navigation
# --------------------------------------------------------------------------
def find_filename_edit(dlg):
    """The 'File name:' edit box of a common file dialog (Open or Save)."""
    edits = [h for h in child_windows(dlg)
             if class_name(h) == "Edit" and win32gui.IsWindowVisible(h)]
    # Open dialog: ComboBoxEx32 (id 1148) > ComboBox > Edit
    for h in edits:
        p = h
        while p and p != dlg:
            if win32gui.GetDlgCtrlID(p) == 1148:
                return h
            p = win32gui.GetParent(p)
    # Save dialog: ... > FloatNotifySink > ComboBox (id 1001) > Edit
    for h in edits:
        parent = win32gui.GetParent(h)
        if class_name(parent) == "ComboBox":
            return h
    return edits[0] if edits else None


def is_file_dialog(hwnd):
    if not hwnd or class_name(hwnd) != "#32770":
        return False
    kids = {class_name(h) for h in child_windows(hwnd)}
    if not ({"DirectUIHWND", "SHELLDLL_DefView"} & kids):
        return False
    return find_filename_edit(hwnd) is not None


def address_text(dlg):
    """Text of the dialog's address bar ("Address: C:\\...") or None."""
    for h in child_windows(dlg):
        if class_name(h) == "ToolbarWindow32" and class_name(win32gui.GetParent(h)) == "Breadcrumb Parent":
            return get_text(h)
    return None


def is_folder_picker(dlg):
    """True for a "Select folder" dialog (e.g. VS Code's Open Folder).

    Open and Save dialogs have a file type list (combo box id 1136); folder
    pickers don't. In a folder picker, typing a path in the bottom box and
    pressing OK selects that folder and closes the dialog, so navigation has
    to go through the address bar instead."""
    for h in child_windows(dlg):
        if (win32gui.GetDlgCtrlID(h) == 1136 and class_name(h) == "ComboBox"
                and win32gui.IsWindowVisible(h)):
            return False
    return True


def address_edit(dlg):
    """The (normally hidden) edit box of the dialog's address bar."""
    for h in child_windows(dlg):
        if class_name(h) != "Edit":
            continue
        p = win32gui.GetParent(h)
        while p and p != dlg:
            if class_name(p) == "Address Band Root":
                return h
            p = win32gui.GetParent(p)
    return None


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hwndActive", wt.HWND),
                ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND), ("hwndMenuOwner", wt.HWND),
                ("hwndMoveSize", wt.HWND), ("hwndCaret", wt.HWND), ("rcCaret", wt.RECT)]


def focused_window(hwnd):
    """The control that has the keyboard focus in hwnd's thread, or None."""
    info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
    thread = user32.GetWindowThreadProcessId(hwnd, None)
    if thread and user32.GetGUIThreadInfo(thread, ctypes.byref(info)):
        return info.hwndFocus
    return None


def wait_address_change(dlg, before, timeout):
    """"changed", "closed" (the dialog went away) or "timeout"."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.03)
        if not win32gui.IsWindow(dlg) or not win32gui.IsWindowVisible(dlg):
            return "closed"
        now = address_text(dlg)
        if before is not None and now and now != before:
            return "changed"
    return "timeout"


def press_keys(*vks):
    """Real key presses, for the window that has the focus."""
    for vk in vks:
        win32api.keybd_event(vk, 0, 0, 0)
    for vk in reversed(vks):
        win32api.keybd_event(vk, 0, win32con.KEYEVENTF_KEYUP, 0)


def focused_address_edit(dlg):
    """The address bar's edit box if it has the focus in the active dialog."""
    if user32.GetForegroundWindow() != dlg:
        return None
    edit = address_edit(dlg)
    return edit if edit and focused_window(dlg) == edit else None


def navigate_folder_picker(dlg, path):
    """Jump a folder picker to `path` through its address bar.

    The address bar must really have the focus when Enter is pressed: an
    Enter that reaches the dialog any other way presses its default button,
    "Select folder", which closes the dialog."""
    before = address_text(dlg)
    for name, keys in (("Ctrl+L", (win32con.VK_CONTROL, ord("L"))),
                       ("F4", (win32con.VK_F4,))):
        force_foreground(dlg)
        deadline = time.time() + 0.5
        while user32.GetForegroundWindow() != dlg and time.time() < deadline:
            time.sleep(0.02)
        if user32.GetForegroundWindow() != dlg:
            log("could not activate the folder picker")
            return False
        press_keys(*keys)
        edit = None
        deadline = time.time() + 0.7
        while not edit and time.time() < deadline:
            time.sleep(0.03)
            edit = focused_address_edit(dlg)
        if not edit:
            log(f"{name} did not open the address bar")
            continue
        set_text(edit, path)
        if (os.path.normcase(get_text(edit)) != os.path.normcase(path)
                or focused_address_edit(dlg) != edit):
            log("address bar lost the focus or the path, Enter not pressed")
            continue
        press_keys(win32con.VK_RETURN)
        result = wait_address_change(dlg, before, 1.5)
        if result == "changed":
            log(f"navigated (address bar, {name}) to", path)
        elif result == "closed":
            log("the folder picker closed instead of navigating to", path)
        else:
            log("navigation not confirmed (already in this folder?):", path)
        return result == "changed"
    log("could not reach the address bar of the folder picker")
    return False


def dump_dialog(dlg):
    """Log the dialog's controls (--console only), to diagnose odd dialogs."""
    if not CONSOLE:
        return
    log(f"dialog {dlg:#x} class={class_name(dlg)!r} title={win32gui.GetWindowText(dlg)!r}")
    for h in child_windows(dlg):
        depth, p = 0, win32gui.GetParent(h)
        while p and p != dlg and depth < 20:
            depth, p = depth + 1, win32gui.GetParent(p)
        text = get_text(h) if class_name(h) in ("Edit", "Static", "Button", "ComboBox",
                                                 "ToolbarWindow32") else ""
        log(f"  {'  ' * depth}{class_name(h)} id={win32gui.GetDlgCtrlID(h)} "
            f"visible={bool(win32gui.IsWindowVisible(h))} text={text[:60]!r}")


def navigate_dialog(dlg, path):
    """Jump the dialog to `path` by typing it in the file name box + OK."""
    dump_dialog(dlg)
    picker = is_folder_picker(dlg)
    log("dialog kind:", "folder picker (address bar)" if picker else "file dialog (file name box)")
    if picker:
        return navigate_folder_picker(dlg, path)
    edit = find_filename_edit(dlg)
    if not edit:
        log("no filename edit in dialog")
        return False
    old = get_text(edit)
    target = path if path.endswith("\\") else path + "\\"
    addr_before = address_text(dlg)
    set_text(edit, target)
    try:
        ok = win32gui.GetDlgItem(dlg, win32con.IDOK)
    except win32gui.error:
        ok = 0
    # Post the click instead of sending it: with a sent (synchronous) click,
    # dialogs that make COM calls while handling OK, like WhatsApp's, fail with
    # "an outgoing call cannot be made ... input-synchronous call".
    if ok:
        win32gui.PostMessage(ok, win32con.BM_CLICK, 0, 0)
    else:
        win32gui.PostMessage(edit, win32con.WM_KEYDOWN, win32con.VK_RETURN, 0)
        win32gui.PostMessage(edit, win32con.WM_KEYUP, win32con.VK_RETURN, 0)

    # Wait until the dialog has handled the click (address bar changed, or the
    # dialog replaced the text we typed) before restoring the file name.
    # Restoring too early would make the click act on the old file name.
    confirmed = False
    deadline = time.time() + 2.0
    while time.time() < deadline:
        time.sleep(0.03)
        if not win32gui.IsWindow(dlg) or not win32gui.IsWindow(edit):
            return True
        addr = address_text(dlg)
        if addr_before is not None and addr is not None and addr != addr_before:
            confirmed = True
            break
        if get_text(edit) != target:
            confirmed = True
            break
    if not confirmed:
        # Same folder as before, or the dialog is slow: give it a moment more
        log("navigation not confirmed for", path)
        time.sleep(0.2)
    else:
        time.sleep(0.05)
    # Put back whatever file name the user/app had typed
    if win32gui.IsWindow(edit) and get_text(edit) in (target, ""):
        set_text(edit, old)
    log("navigated to", path)
    return True


# --------------------------------------------------------------------------
# Explorer folders
# --------------------------------------------------------------------------
def explorer_folders():
    """
    List of dicts {path, hwnd, active} for every Explorer window/tab showing
    a real file-system folder, most recently used window first and the
    visible tab of each window before its other tabs.
    """
    z = {h: i for i, h in enumerate(top_level_zorder())}
    out = []
    try:
        shell = win32com.client.Dispatch("Shell.Application")
        windows = shell.Windows()
    except pythoncom.com_error as e:
        log("Shell.Application error:", e)
        return out
    for i in range(windows.Count):
        try:
            w = windows.Item(i)
            if w is None or not str(w.FullName).lower().endswith("explorer.exe"):
                continue
            path = str(w.Document.Folder.Self.Path)
            hwnd = int(w.HWND)
            name = str(w.LocationName)
        except Exception:
            continue
        if not os.path.isdir(path):  # skip "This PC", Recycle Bin, etc.
            continue
        title = win32gui.GetWindowText(hwnd)
        # The window title reflects the visible tab (Windows 11 tabs)
        active = title == name or title.startswith(name + " - ")
        out.append({"path": path, "hwnd": hwnd, "active": active})
    out.sort(key=lambda f: (z.get(f["hwnd"], 1 << 30), not f["active"]))
    seen, unique = set(), []
    for f in out:
        key = os.path.normcase(f["path"])
        if key not in seen:
            seen.add(key)
            unique.append(f)
    return unique


def active_folder_of(explorer_hwnd, folders=None):
    folders = folders if folders is not None else explorer_folders()
    for f in folders:  # already sorted active-tab first
        if f["hwnd"] == explorer_hwnd:
            return f["path"]
    return None


# --------------------------------------------------------------------------
# Menu and icon helpers
# --------------------------------------------------------------------------
def check(flag):
    return win32con.MF_STRING | (win32con.MF_CHECKED if flag else 0)


def embedded_icon_path():
    """Write the icon embedded at the end of this script to the settings folder."""
    import base64
    data = base64.b64decode("".join(EMBEDDED_ICON_B64.split()))
    path = os.path.join(CONFIG_DIR, "quickswitch_embedded.ico")
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return path
    except OSError:
        pass
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    return path


def load_tray_icon():
    """
    quickswitch.ico next to the script if present, else the icon embedded in
    this script, else a stock folder icon from Windows.
    """
    cx = win32api.GetSystemMetrics(win32con.SM_CXSMICON)
    cy = win32api.GetSystemMetrics(win32con.SM_CYSMICON)
    custom = os.path.splitext(SCRIPT_PATH)[0] + ".ico"
    candidates = [custom] if os.path.exists(custom) else []
    try:
        candidates.append(embedded_icon_path())
    except Exception as e:
        log("could not prepare embedded icon:", e)
    for path in candidates:
        try:
            return win32gui.LoadImage(0, path, win32con.IMAGE_ICON, cx, cy,
                                      win32con.LR_LOADFROMFILE)
        except win32gui.error as e:
            log("could not load", path, e)
    try:
        large, small = win32gui.ExtractIconEx("shell32.dll", 4, 1)  # open folder
        for h in large:
            win32gui.DestroyIcon(h)
        if small:
            return small[0]
    except win32gui.error:
        pass
    return win32gui.LoadIcon(0, win32con.IDI_APPLICATION)


# --------------------------------------------------------------------------
# The app
# --------------------------------------------------------------------------
class QuickSwitch:
    def __init__(self):
        self.cfg = load_config()
        try:
            self.hotkey = parse_hotkey(self.cfg["hotkey"])
        except (KeyError, ValueError, IndexError):
            log("invalid hotkey in settings:", self.cfg["hotkey"], "- using ctrl+q")
            self.cfg["hotkey"] = "ctrl+q"
            self.hotkey = parse_hotkey("ctrl+q")
        self.hotkey_registered = False
        self.prev_fg = None
        self.seen_dialogs = set()
        self.current_dialog = None

        wc = win32gui.WNDCLASS()
        wc.lpszClassName = "QuickSwitchPy"
        wc.lpfnWndProc = self.wndproc
        wc.hInstance = win32api.GetModuleHandle(None)
        win32gui.RegisterClass(wc)
        self.hwnd = win32gui.CreateWindow(
            "QuickSwitchPy", "QuickSwitchPy", 0, 0, 0, 0, 0, 0, 0, wc.hInstance, None
        )

        # Keep a reference to the callback, otherwise it gets garbage collected
        self._hook_proc = WINEVENTPROC(self.on_win_event)
        self._hook = user32.SetWinEventHook(
            EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND, None,
            self._hook_proc, 0, 0,
            WINEVENT_OUTOFCONTEXT | WINEVENT_SKIPOWNPROCESS,
        )
        # Poll the foreground window to switch the hotkey on/off. Foreground
        # events alone can be missed when a dialog is still being built.
        self._dialog_ok = set()
        user32.SetTimer(self.hwnd, TIMER_ID, 200, None)

        from updater import Updater
        # quit_app posts a message: the updater runs in its own thread
        self.updater = Updater(
            "QuickSwitch", REPO, __version__, INSTALLER_NAME, UPDATE_STATE_PATH,
            quit_app=lambda: win32gui.PostMessage(self.hwnd, WM_APP_QUIT, 0, 0),
            log=log)
        self.updater.start_daily_check(on_start=True)

        # Tray icon (re-added if Explorer restarts and the taskbar is rebuilt)
        self.taskbar_created_msg = win32gui.RegisterWindowMessage("TaskbarCreated")
        self.icon = load_tray_icon()
        self.add_tray_icon()

        # If "Start with Windows" is on but the script or Python moved, fix it
        value = autostart_value()
        if value and value != autostart_command():
            try:
                set_autostart(True)
                log("updated startup entry to", autostart_command())
            except OSError as e:
                log("could not update startup entry:", e)

        log("QuickSwitch running, hotkey:", self.cfg["hotkey"])

    # -- tray icon -------------------------------------------------------------
    def tray_tip(self):
        return f"QuickSwitch: {self.cfg['hotkey']} in a file dialog"[:127]

    def add_tray_icon(self):
        nid = (self.hwnd, TRAY_ID,
               win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP,
               WM_APP_TRAY, self.icon, self.tray_tip())
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
        except win32gui.error as e:
            # Taskbar not ready yet (early at logon): TaskbarCreated will retry
            log("could not add tray icon yet:", e)

    def update_tray_tip(self):
        nid = (self.hwnd, TRAY_ID, win32gui.NIF_TIP, WM_APP_TRAY, self.icon, self.tray_tip())
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except win32gui.error:
            pass

    def remove_tray_icon(self):
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, TRAY_ID))
        except win32gui.error:
            pass

    def check_dialog(self, hwnd):
        """is_file_dialog with a cache of positive answers."""
        if not hwnd or class_name(hwnd) != "#32770":
            return False
        if hwnd in self._dialog_ok:
            return True
        if is_file_dialog(hwnd):
            self._dialog_ok.add(hwnd)
            return True
        return False

    def on_timer(self):
        fg = user32.GetForegroundWindow()
        if not fg or fg == self.hwnd:  # our own menu is open
            return
        self._dialog_ok = {h for h in self._dialog_ok if win32gui.IsWindow(h)}
        if self.check_dialog(fg):
            self.current_dialog = fg
            self.register_hotkey()
        else:
            self.current_dialog = None
            self.unregister_hotkey()

    # -- events -------------------------------------------------------------
    def on_win_event(self, hook, event, hwnd, id_obj, id_child, thread, time_ms):
        # Do the real work in the window procedure, outside the hook callback
        if hwnd and id_obj == 0:
            win32gui.PostMessage(self.hwnd, WM_APP_FOREGROUND, hwnd, 0)

    def wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_APP_FOREGROUND:
                self.on_foreground(wparam)
                return 0
            if msg == win32con.WM_TIMER and wparam == TIMER_ID:
                self.on_timer()
                return 0
            if msg == win32con.WM_HOTKEY and wparam == HOTKEY_ID:
                log("hotkey pressed")
                fg = user32.GetForegroundWindow()
                if self.check_dialog(fg):
                    self.show_menu(fg)
                return 0
            if msg == WM_APP_TRAY:
                if lparam in (win32con.WM_LBUTTONUP, win32con.WM_RBUTTONUP):
                    self.show_tray_menu()
                return 0
            if msg == WM_APP_QUIT:
                log("closing for an update")
                self.quit()
                return 0
            if msg == self.taskbar_created_msg:
                self.add_tray_icon()
                return 0
        except Exception:
            log("error:\n" + traceback.format_exc())
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def on_foreground(self, hwnd):
        if hwnd == self.hwnd:
            return
        prev, self.prev_fg = self.prev_fg, hwnd

        self.seen_dialogs = {h for h in self.seen_dialogs if win32gui.IsWindow(h)}

        if class_name(hwnd) != "#32770":
            return
        # Dialogs can become foreground before their controls exist: retry a bit
        for _ in range(5):
            if self.check_dialog(hwnd):
                break
            time.sleep(0.1)
        else:
            return

        self.current_dialog = hwnd
        self.register_hotkey()
        exe = process_exe(hwnd)
        auto_ok = self.cfg["auto_switch"] and exe not in self.cfg["auto_switch_disabled_apps"]
        is_new = hwnd not in self.seen_dialogs
        self.seen_dialogs.add(hwnd)
        log("file dialog", "opened" if is_new else "activated", "in", exe)

        # Came back from Explorer: follow its current folder
        if prev and class_name(prev) == "CabinetWClass" and auto_ok:
            path = active_folder_of(prev)
            if path:
                navigate_dialog(hwnd, path)
            return

        if is_new:
            if self.cfg["menu_on_open"]:
                self.show_menu(hwnd)
            elif self.cfg["switch_on_open"] and auto_ok:
                folders = explorer_folders()
                if folders:
                    navigate_dialog(hwnd, folders[0]["path"])

    def leave_dialog(self):
        self.current_dialog = None
        self.unregister_hotkey()

    # -- hotkey only while a dialog is active, so we never steal it elsewhere -
    def register_hotkey(self):
        if not self.hotkey_registered:
            mods, vk = self.hotkey
            if user32.RegisterHotKey(self.hwnd, HOTKEY_ID, mods, vk):
                self.hotkey_registered = True
                log("hotkey registered:", self.cfg["hotkey"])
            else:
                err = ctypes.get_last_error()
                if err == 1409:  # ERROR_HOTKEY_ALREADY_REGISTERED
                    log(f"hotkey {self.cfg['hotkey']} is already taken by another "
                        "program; pick another one in", CONFIG_PATH)
                else:
                    log(f"could not register hotkey {self.cfg['hotkey']}: "
                        f"error {err} ({ctypes.FormatError(err).strip()})")

    def unregister_hotkey(self):
        if self.hotkey_registered:
            user32.UnregisterHotKey(self.hwnd, HOTKEY_ID)
            self.hotkey_registered = False

    # -- menu ---------------------------------------------------------------
    def show_menu(self, dlg):
        folders = explorer_folders()
        exe = process_exe(dlg)
        app_auto = exe not in self.cfg["auto_switch_disabled_apps"]

        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0,
                            "QuickSwitch: Explorer folders")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        if folders:
            for i, f in enumerate(folders):
                accel = f"&{(i + 1) % 10}  " if i < 10 else "    "
                label = accel + f["path"].replace("&", "&&")
                win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_FOLDER_BASE + i, label)
        else:
            win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0,
                                "(no folders open in Explorer)")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(
            menu,
            check(app_auto) | (0 if self.cfg["auto_switch"] else win32con.MF_GRAYED),
            CMD_TOGGLE_AUTOSWITCH, f"Auto switch in {exe or 'this app'}")
        self.append_dialog_settings(menu)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EXIT, "Exit QuickSwitch")

        # Position under the file name box (fallback: mouse cursor)
        edit = find_filename_edit(dlg)
        if edit:
            left, top, right, bottom = win32gui.GetWindowRect(edit)
            x, y = left, bottom
        else:
            x, y = win32gui.GetCursorPos()

        cmd = self.popup(menu, x, y)

        if win32gui.IsWindow(dlg):
            force_foreground(dlg)

        if cmd >= CMD_FOLDER_BASE:
            navigate_dialog(dlg, folders[cmd - CMD_FOLDER_BASE]["path"])
        elif cmd == CMD_TOGGLE_AUTOSWITCH and exe:
            lst = self.cfg["auto_switch_disabled_apps"]
            if exe in lst:
                lst.remove(exe)
            else:
                lst.append(exe)
            save_config(self.cfg)
        else:
            self.handle_common_cmd(cmd)

    def show_tray_menu(self):
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_STRING | win32con.MF_GRAYED, 0,
                            f"QuickSwitch: press {self.cfg['hotkey']} in a file dialog")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, check(self.cfg["auto_switch"]), CMD_TOGGLE_GLOBAL_AUTO,
                            "Auto switch when coming back from Explorer")
        self.append_dialog_settings(menu)
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, check(autostart_value() is not None), CMD_AUTOSTART,
                            "Start with Windows")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EDIT_CONFIG, "Edit settings file...")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_RELOAD, "Reload settings")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_OPEN_LOG, "Open log")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_CHECK_UPDATES,
                            f"Check for updates...  ({__version__})")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_EXIT, "Exit QuickSwitch")
        x, y = win32gui.GetCursorPos()
        self.handle_common_cmd(self.popup(menu, x, y))

    def append_dialog_settings(self, menu):
        win32gui.AppendMenu(menu, check(self.cfg["switch_on_open"]), CMD_TOGGLE_ON_OPEN,
                            "Jump to last Explorer folder when a dialog opens")
        win32gui.AppendMenu(menu, check(self.cfg["menu_on_open"]), CMD_TOGGLE_MENU_ON_OPEN,
                            "Show the folder menu when a dialog opens")

    def popup(self, menu, x, y):
        force_foreground(self.hwnd)
        cmd = win32gui.TrackPopupMenu(
            menu, win32con.TPM_RETURNCMD | win32con.TPM_NONOTIFY | win32con.TPM_LEFTALIGN,
            x, y, 0, self.hwnd, None,
        )
        win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)
        return cmd

    def handle_common_cmd(self, cmd):
        if cmd == CMD_TOGGLE_GLOBAL_AUTO:
            self.cfg["auto_switch"] = not self.cfg["auto_switch"]
            save_config(self.cfg)
        elif cmd == CMD_TOGGLE_ON_OPEN:
            self.cfg["switch_on_open"] = not self.cfg["switch_on_open"]
            save_config(self.cfg)
        elif cmd == CMD_TOGGLE_MENU_ON_OPEN:
            self.cfg["menu_on_open"] = not self.cfg["menu_on_open"]
            save_config(self.cfg)
        elif cmd == CMD_AUTOSTART:
            enable = autostart_value() is None
            try:
                set_autostart(enable)
                log("start with Windows:", "on" if enable else "off")
            except OSError as e:
                log("could not change startup entry:", e)
                win32api.MessageBox(0, f"Could not change the startup setting:\n{e}",
                                    "QuickSwitch", win32con.MB_ICONWARNING)
        elif cmd == CMD_EDIT_CONFIG:
            if not os.path.exists(CONFIG_PATH):
                save_config(self.cfg)
            os.startfile(CONFIG_PATH)
        elif cmd == CMD_RELOAD:
            self.reload_config()
        elif cmd == CMD_OPEN_LOG:
            if os.path.exists(LOG_PATH):
                os.startfile(LOG_PATH)
        elif cmd == CMD_CHECK_UPDATES:
            self.updater.check_in_background(manual=True)
        elif cmd == CMD_EXIT:
            self.quit()

    def reload_config(self):
        self.cfg = load_config()
        self.unregister_hotkey()  # re-registered with the new key by the timer
        try:
            self.hotkey = parse_hotkey(self.cfg["hotkey"])
        except (KeyError, ValueError, IndexError):
            log("invalid hotkey in settings:", self.cfg["hotkey"], "- using ctrl+q")
            self.cfg["hotkey"] = "ctrl+q"
            self.hotkey = parse_hotkey("ctrl+q")
        self.update_tray_tip()
        log("settings reloaded, hotkey:", self.cfg["hotkey"])

    def quit(self):
        self.remove_tray_icon()
        self.unregister_hotkey()
        if self._hook:
            user32.UnhookWinEvent(self._hook)
        win32gui.PostQuitMessage(0)

    def run(self):
        win32gui.PumpMessages()


def main():
    global CONSOLE
    if sys.platform != "win32":
        sys.exit("QuickSwitch.py only runs on Windows.")

    CONSOLE = "--console" in sys.argv[1:]
    # Started with python.exe (console): relaunch hidden with pythonw.exe
    if not FROZEN and not CONSOLE and pythonw_exe() != sys.executable:
        subprocess.Popen(
            [pythonw_exe(), SCRIPT_PATH],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            close_fds=True,
        )
        return

    init_log()
    # Single instance
    kernel32.CreateMutexW.restype = wt.HANDLE
    mutex = kernel32.CreateMutexW(None, False, "QuickSwitchPy_SingleInstance")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        log("already running, exiting")
        if CONSOLE:
            print("QuickSwitch is already running (see the tray icon).")
        return
    pythoncom.CoInitialize()
    try:
        QuickSwitch().run()
    except Exception:
        log("fatal error:\n" + traceback.format_exc())
        raise
    finally:
        kernel32.CloseHandle(mutex)


# --------------------------------------------------------------------------
# Embedded tray icon (multi-size .ico, base64). Replace it, or simply put a
# quickswitch.ico next to this script, to use another icon.
# --------------------------------------------------------------------------
EMBEDDED_ICON_B64 = """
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
SUVORK5CYII=
"""


if __name__ == "__main__":
    main()
