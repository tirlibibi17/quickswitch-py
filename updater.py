"""
updater.py - "Check for updates" for a Windows app published as GitHub releases.

Shared by Desk Clock, QuickSwitch, Wireproxy UI and Replicon Export (same
file in each repository: change it in one, copy it to the others).
Messages in English, or French with lang="fr".

    updater = Updater("Desk Clock", "tirlibibi17/desk-clock", __version__,
                      "DeskClock-Setup-{version}.exe", state_path, quit_app, log)
    updater.start_daily_check()        # silent unless an update is found
    updater.check_in_background(manual=True)   # "Check for updates..." menu

How it works
  * The latest release is found by following github.com/<repo>/releases/latest,
    which redirects to the newest release's page. That is a plain web page,
    not the GitHub API, so it is not subject to the API's limit of 60
    anonymous requests per hour (shared by everyone behind the same
    company address).
  * If a newer version exists, a Windows task dialog offers to install it
    now or later, with a "Show what's new" section that loads the release
    notes when opened, and a link to the release page. (An app can show its
    own dialog instead with ask=; Replicon Export does.)
  * Install: the installer is downloaded to %TEMP%, checked against the
    SHA256SUMS.txt file published with the release, then started with
    /SILENT (progress window, no questions) and /RELAUNCH=1 (the installer
    starts the app again when it is done); the app quits so it can be
    replaced. The installer keeps the previous choices: all users or
    current user, desktop icon, start with Windows.
  * The portable version cannot replace itself while running: the release
    page is opened instead.
  * Automatic checks are silent on errors (offline, proxy...) and happen
    at most once a day; a manual check reports every outcome.
"""

import ctypes
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
import webbrowser

VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
CHECK_INTERVAL_S = 24 * 3600
FIRST_CHECK_DELAY_S = 30          # leave the network and the app time to start
STARTUP_CHECK_DELAY_S = 5         # on_start=True: check soon after the window opens
TIMEOUT_S = 20

# MessageBoxW flags and answers
MB_OK, MB_YESNOCANCEL = 0x0, 0x3
MB_ICONWARNING, MB_ICONINFORMATION, MB_ICONQUESTION = 0x30, 0x40, 0x20
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
IDYES, IDNO = 6, 7


MESSAGES = {
    "en": {
        "check_failed": "Could not check for updates:\n{error}",
        "no_release": "No release has been published yet.",
        "not_release_build": "This copy was not built from a release (version: {current}).\n"
                             "The latest release is {latest}.",
        "up_to_date": "{app} {current} is up to date.",
        "available": "{app} {latest} is available (you have {current}).\n\n"
                     "Yes: download and install it now ({app} restarts)\n"
                     "No: show what's new\n"
                     "Cancel: not now",
        "not_installed": "This copy is not the installed version (portable, or run from "
                         "source): download the new version from the page that opens.",
        "download_failed": "The update could not be downloaded:\n{error}\n\n"
                           "The release page will open instead.",
        "start_failed": "The installer could not be started:\n{error}",
        "not_ready": "{app} {latest} has been published, but its files are not "
                     "attached yet (missing: {missing}).\n\n"
                     "The release is probably still being built: try again in a few minutes.",
        # update dialog (task dialog with a "what's new" section)
        "dlg_title": "{app} update",
        "dlg_main": "{app} {latest} is available",
        "dlg_content": "You have version {current}. Installing it restarts {app}.",
        "dlg_install": "Install now",
        "dlg_later": "Later",
        "dlg_show_notes": "Show what's new",
        "dlg_hide_notes": "Hide what's new",
        "dlg_loading": "Loading what's new…",
        "dlg_no_notes": "(no notes for this version)",
        "dlg_notes_failed": "What's new could not be loaded:\n{error}",
        "dlg_more": "… (more on the release page)",
        "dlg_footer": '<a href="page">Open the release page</a>',
    },
    "fr": {
        "check_failed": "Impossible de vérifier les mises à jour :\n{error}",
        "no_release": "Aucune version n'a encore été publiée.",
        "not_release_build": "Cette copie ne vient pas d'une version publiée (version : {current}).\n"
                             "La dernière version est la {latest}.",
        "up_to_date": "{app} {current} est à jour.",
        "available": "{app} {latest} est disponible (vous avez la {current}).\n\n"
                     "Oui : la télécharger et l'installer maintenant ({app} redémarre)\n"
                     "Non : voir les nouveautés\n"
                     "Annuler : plus tard",
        "not_installed": "Cette copie n'est pas la version installée (portable, ou lancée depuis "
                         "les sources) : téléchargez la nouvelle version sur la page qui s'ouvre.",
        "download_failed": "La mise à jour n'a pas pu être téléchargée :\n{error}\n\n"
                           "La page de la version va s'ouvrir.",
        "start_failed": "L'installeur n'a pas pu être lancé :\n{error}",
        "not_ready": "{app} {latest} a été publiée, mais ses fichiers ne sont pas "
                     "encore joints (manquants : {missing}).\n\n"
                     "La version est sans doute encore en cours de construction : "
                     "réessayez dans quelques minutes.",
        "dlg_title": "Mise à jour de {app}",
        "dlg_main": "{app} {latest} est disponible",
        "dlg_content": "Vous avez la version {current}. L'installer redémarre {app}.",
        "dlg_install": "Installer maintenant",
        "dlg_later": "Plus tard",
        "dlg_show_notes": "Afficher les nouveautés",
        "dlg_hide_notes": "Masquer les nouveautés",
        "dlg_loading": "Chargement des nouveautés…",
        "dlg_no_notes": "(pas de notes pour cette version)",
        "dlg_notes_failed": "Les nouveautés n'ont pas pu être chargées :\n{error}",
        "dlg_more": "… (la suite sur la page de la version)",
        "dlg_footer": '<a href="page">Ouvrir la page de la version</a>',
    },
}


def clean_child_env():
    """
    Environment for a program we start that must outlive us (the installer,
    which then starts the new exe). A PyInstaller one-file exe leaves
    _PYI_* / _MEIPASS2 variables that tell a frozen child to reuse its temporary
    _MEI folder; that folder is deleted when we quit, so the new exe would fail
    with "Failed to load Python DLL ... _MEIxxxx\\python3xx.dll".
    """
    env = {k: v for k, v in os.environ.items()
           if not (k.upper().startswith("_PYI_") or k.upper() == "_MEIPASS2")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # PyInstaller >= 6.10
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        # The bootloader points the DLL search path at _MEI; don't pass it on
        try:
            ctypes.windll.kernel32.SetDllDirectoryW(None)
        except Exception:
            pass
        # PATH may have had the _MEI folder prepended too
        mei = getattr(sys, "_MEIPASS", None)
        if mei and "PATH" in env:
            env["PATH"] = os.pathsep.join(
                p for p in env["PATH"].split(os.pathsep)
                if os.path.normcase(p.rstrip("\\")) != os.path.normcase(mei.rstrip("\\")))
    return env


def parse_version(text):
    """'v1.2.3' or '1.2.3' -> (1, 2, 3); anything else -> None."""
    match = VERSION_RE.match((text or "").strip())
    return tuple(int(n) for n in match.groups()) if match else None


def markdown_to_text(markdown):
    """Release notes in Markdown -> readable plain text for a text box."""
    lines = []
    for line in markdown.replace("\r\n", "\n").split("\n"):
        if re.match(r"^\s*<!--.*-->\s*$", line):
            continue                                   # hidden markers
        line = re.sub(r"\s\([0-9a-f]{7,40}\)$", "", line.rstrip())   # commit ids
        line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)                # bold
        line = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", line)  # links
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            if lines and lines[-1]:
                lines.append("")
            lines.append(heading.group(2).upper() if len(heading.group(1)) <= 2
                         else heading.group(2))
            continue
        bullet = re.match(r"^(\s*)[-*]\s+(.*)$", line)
        if bullet:
            line = ("    – " if bullet.group(1) else "• ") + bullet.group(2)
        lines.append(line)
    text = "\n".join(lines).strip()
    return re.sub(r"\n{3,}", "\n\n", text)


# ----- update dialog: Windows task dialog with a "what's new" section --------
NOTES_MAX_LINES = 40
_comctl = None          # comctl32 v6 handle, once found


def _comctl32_v6():
    """comctl32.dll version 6, which has TaskDialogIndirect.

    A PyInstaller exe asks for version 6 in its manifest; python.exe may not,
    so fall back to an activation context made from a small manifest."""
    global _comctl
    if _comctl is not None:
        return _comctl
    try:
        lib = ctypes.WinDLL("comctl32")
        lib.TaskDialogIndirect                       # raises if only v5 is loaded
        _comctl = lib
        return lib
    except (OSError, AttributeError):
        pass
    from ctypes import wintypes as wt

    class ACTCTXW(ctypes.Structure):
        _fields_ = [("cbSize", wt.ULONG), ("dwFlags", wt.DWORD), ("lpSource", wt.LPCWSTR),
                    ("wProcessorArchitecture", wt.USHORT), ("wLangId", wt.USHORT),
                    ("lpAssemblyDirectory", wt.LPCWSTR), ("lpResourceName", wt.LPCWSTR),
                    ("lpApplicationName", wt.LPCWSTR), ("hModule", wt.HMODULE)]

    manifest = os.path.join(tempfile.gettempdir(), "updater_comctl6.manifest")
    with open(manifest, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">'
                '<dependency><dependentAssembly><assemblyIdentity type="win32" '
                'name="Microsoft.Windows.Common-Controls" version="6.0.0.0" '
                'processorArchitecture="*" publicKeyToken="6595b64144ccf1df" language="*"/>'
                '</dependentAssembly></dependency></assembly>')
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateActCtxW.restype = wt.HANDLE
    ctx = ACTCTXW(cbSize=ctypes.sizeof(ACTCTXW), lpSource=manifest)
    handle = kernel32.CreateActCtxW(ctypes.byref(ctx))
    if handle in (None, 0, -1, ctypes.c_void_p(-1).value):
        raise OSError("could not activate Common Controls 6")
    cookie = ctypes.c_size_t()
    kernel32.ActivateActCtx(wt.HANDLE(handle), ctypes.byref(cookie))
    kernel32.LoadLibraryW.restype = wt.HMODULE
    module = kernel32.LoadLibraryW("comctl32.dll")   # the v6 copy, side by side
    lib = ctypes.WinDLL("comctl32", handle=module)
    lib.TaskDialogIndirect                           # still v5: let the caller fall back
    _comctl = lib
    return lib


def task_dialog_ask(texts, app, latest, current, fetch_notes, open_page):
    """Offer the update in a task dialog. Returns "install" or "later".

    The expander ("Show what's new") loads the release notes the first time
    it is opened, in the background, so the daily check never needs them.
    Raises if task dialogs are not available (the caller falls back)."""
    from ctypes import wintypes as wt
    comctl = _comctl32_v6()
    user32 = ctypes.WinDLL("user32")      # own instance: argtypes don't clash with the app's
    user32.IsWindow.argtypes = [wt.HWND]
    user32.SetForegroundWindow.argtypes = [wt.HWND]
    user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wt.UINT]
    user32.SendMessageTimeoutW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT,
                                           wt.UINT, ctypes.POINTER(ctypes.c_size_t)]

    class BUTTON(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("nButtonID", ctypes.c_int), ("pszButtonText", wt.LPCWSTR)]

    CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_long, wt.HWND, wt.UINT, wt.WPARAM,
                                  wt.LPARAM, ctypes.c_ssize_t)

    class CONFIG(ctypes.Structure):
        _pack_ = 1
        _fields_ = [("cbSize", wt.UINT), ("hwndParent", wt.HWND), ("hInstance", wt.HINSTANCE),
                    ("dwFlags", ctypes.c_int), ("dwCommonButtons", ctypes.c_int),
                    ("pszWindowTitle", wt.LPCWSTR), ("pszMainIcon", ctypes.c_void_p),
                    ("pszMainInstruction", wt.LPCWSTR), ("pszContent", wt.LPCWSTR),
                    ("cButtons", wt.UINT), ("pButtons", ctypes.POINTER(BUTTON)),
                    ("nDefaultButton", ctypes.c_int), ("cRadioButtons", wt.UINT),
                    ("pRadioButtons", ctypes.c_void_p), ("nDefaultRadioButton", ctypes.c_int),
                    ("pszVerificationText", wt.LPCWSTR), ("pszExpandedInformation", wt.LPCWSTR),
                    ("pszExpandedControlText", wt.LPCWSTR),
                    ("pszCollapsedControlText", wt.LPCWSTR), ("pszFooterIcon", ctypes.c_void_p),
                    ("pszFooter", wt.LPCWSTR), ("pfCallback", CALLBACK),
                    ("lpCallbackData", ctypes.c_ssize_t), ("cxWidth", wt.UINT)]

    TDF_ENABLE_HYPERLINKS, TDF_ALLOW_DIALOG_CANCELLATION = 0x0001, 0x0008
    TDF_EXPAND_FOOTER_AREA, TDF_POSITION_RELATIVE_TO_WINDOW = 0x0040, 0x1000
    TDN_CREATED, TDN_HYPERLINK_CLICKED, TDN_EXPANDO_BUTTON_CLICKED = 0, 3, 10
    TDM_SET_ELEMENT_TEXT, TDE_EXPANDED_INFORMATION = 0x0400 + 108, 1
    TD_INFORMATION_ICON = 0x10000 - 3                # MAKEINTRESOURCEW(-3)
    ID_INSTALL, ID_LATER = 100, 101
    HWND_TOPMOST, SWP_NOSIZE_NOMOVE = -1, 0x0001 | 0x0002

    keep = []                                       # buffers the dialog points to
    state = {"loaded": False}

    def set_notes(hwnd, text):
        buf = ctypes.create_unicode_buffer(text)
        keep.append(buf)
        if user32.IsWindow(hwnd):
            result = ctypes.c_size_t()
            user32.SendMessageTimeoutW(wt.HWND(hwnd), TDM_SET_ELEMENT_TEXT,
                                       TDE_EXPANDED_INFORMATION, ctypes.addressof(buf),
                                       0x0002, 5000, ctypes.byref(result))

    def load_notes(hwnd):
        try:
            text = fetch_notes() or texts["dlg_no_notes"]
        except Exception as exc:
            text = texts["dlg_notes_failed"].format(error=exc)
        lines = text.split("\n")
        if len(lines) > NOTES_MAX_LINES:
            text = "\n".join(lines[:NOTES_MAX_LINES] + [texts["dlg_more"]])
        set_notes(hwnd, text)

    def callback(hwnd, msg, wparam, lparam, _data):
        try:
            if msg == TDN_CREATED:
                user32.SetWindowPos(wt.HWND(hwnd), wt.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                                    SWP_NOSIZE_NOMOVE)
                user32.SetForegroundWindow(wt.HWND(hwnd))
            elif msg == TDN_EXPANDO_BUTTON_CLICKED and wparam and not state["loaded"]:
                state["loaded"] = True
                threading.Thread(target=load_notes, args=(hwnd,), daemon=True).start()
            elif msg == TDN_HYPERLINK_CLICKED:
                open_page()
        except Exception:
            pass
        return 0

    buttons = (BUTTON * 2)(BUTTON(ID_INSTALL, texts["dlg_install"]),
                           BUTTON(ID_LATER, texts["dlg_later"]))
    fill = dict(app=app, latest=latest, current=current)
    cb = CALLBACK(callback)
    config = CONFIG(
        cbSize=ctypes.sizeof(CONFIG),
        dwFlags=(TDF_ENABLE_HYPERLINKS | TDF_ALLOW_DIALOG_CANCELLATION
                 | TDF_EXPAND_FOOTER_AREA | TDF_POSITION_RELATIVE_TO_WINDOW),
        pszWindowTitle=texts["dlg_title"].format(**fill),
        pszMainIcon=TD_INFORMATION_ICON,
        pszMainInstruction=texts["dlg_main"].format(**fill),
        pszContent=texts["dlg_content"].format(**fill),
        cButtons=2, pButtons=buttons, nDefaultButton=ID_INSTALL,
        pszExpandedInformation=texts["dlg_loading"],
        pszExpandedControlText=texts["dlg_hide_notes"],
        pszCollapsedControlText=texts["dlg_show_notes"],
        pszFooter=texts["dlg_footer"], pfCallback=cb)
    pressed = ctypes.c_int(0)
    comctl.TaskDialogIndirect.argtypes = [ctypes.POINTER(CONFIG), ctypes.POINTER(ctypes.c_int),
                                          ctypes.c_void_p, ctypes.c_void_p]
    hr = comctl.TaskDialogIndirect(ctypes.byref(config), ctypes.byref(pressed), None, None)
    if hr != 0:
        raise OSError(f"TaskDialogIndirect failed: 0x{hr & 0xFFFFFFFF:08X}")
    return "install" if pressed.value == ID_INSTALL else "later"


class Updater:
    def __init__(self, app_name, repo, current_version, installer_name,
                 state_path, quit_app, log=None, lang="en", ask=None):
        """
        installer_name: release file name, with {version} for the number,
                        e.g. "DeskClock-Setup-{version}.exe"
        state_path:     small JSON file remembering the last automatic check
        quit_app:       callable, safe to call from another thread, that
                        closes the app (the installer replaces it)
        log:            optional callable(str)
        lang:           "en" or "fr" for the messages
        ask:            optional callable(latest_version, fetch_notes) -> "install",
                        "page" or "later", called from the updater's thread, to
                        offer the update in the app's own dialog; fetch_notes()
                        returns the release notes as plain text (may raise).
                        Default: a Windows message box (Yes / No / Cancel).
        """
        self.app_name = app_name
        self.repo = repo
        self.current = current_version
        self.installer_name = installer_name
        self.state_path = state_path
        self.quit_app = quit_app
        self.log = log or (lambda message: None)
        self.texts = MESSAGES.get(lang, MESSAGES["en"])
        self.ask = ask
        self._busy = threading.Lock()

    # ----- public ---------------------------------------------------------
    def start_daily_check(self, on_start=False):
        """Automatic check FIRST_CHECK_DELAY_S after start, then once a day.

        With on_start=True the first check always runs, even if the last
        one was less than a day ago."""
        def loop():
            time.sleep(STARTUP_CHECK_DELAY_S if on_start else FIRST_CHECK_DELAY_S)
            if on_start:
                self._check(manual=False)
            while True:
                if self._due():
                    self._check(manual=False)
                time.sleep(3600)
        threading.Thread(target=loop, daemon=True).start()

    def check_in_background(self, manual=True):
        threading.Thread(target=self._check, args=(manual,), daemon=True).start()

    def is_installed(self):
        """True for the installed exe (the installer put an uninstaller next to it)."""
        if not getattr(sys, "frozen", False):
            return False
        folder = os.path.dirname(sys.executable)
        return any(name.lower().startswith("unins") and name.lower().endswith(".exe")
                   for name in os.listdir(folder))

    def release_page(self, tag=None):
        base = f"https://github.com/{self.repo}/releases"
        return f"{base}/tag/{urllib.parse.quote(tag)}" if tag else base

    # ----- check ----------------------------------------------------------
    def _check(self, manual):
        if not self._busy.acquire(blocking=False):
            return                              # a check is already running
        try:
            self._save_state(last_check=time.time())
            try:
                tag = self._latest_tag()
            except Exception as exc:
                self.log(f"update check failed: {exc!r}")
                if manual:
                    self._message(self._t("check_failed", error=exc), MB_ICONWARNING)
                return
            if not tag:
                if manual:
                    self._message(self._t("no_release"), MB_ICONINFORMATION)
                return

            latest, current = parse_version(tag), parse_version(self.current)
            number = tag.lstrip("v")
            self.log(f"update check: running {self.current}, latest {number}")
            if current is None:                 # run from source or a test build
                if manual:
                    self._message(self._t("not_release_build", latest=number), MB_ICONINFORMATION)
                return
            if latest is None or latest <= current:
                if manual:
                    self._message(self._t("up_to_date"), MB_ICONINFORMATION)
                return

            missing = self._missing_files(tag)
            if missing:
                self.log(f"update {number} not ready, missing: {', '.join(missing)}")
                if manual:
                    self._message(self._t("not_ready", latest=number,
                                          missing=", ".join(missing)), MB_ICONINFORMATION)
                return

            if self.ask:
                choice = self.ask(number, lambda: self.release_notes(tag))
                answer = {"install": IDYES, "page": IDNO}.get(choice, 0)
            else:
                try:
                    choice = task_dialog_ask(
                        self.texts, self.app_name, number, self.current,
                        lambda: self.release_notes(tag),
                        lambda: webbrowser.open(self.release_page(tag)))
                    answer = IDYES if choice == "install" else 0
                except Exception as exc:        # very old Windows, odd setups
                    self.log(f"task dialog unavailable ({exc!r}), using a message box")
                    answer = self._message(self._t("available", latest=number),
                                           MB_YESNOCANCEL | MB_ICONQUESTION)
            if answer == IDNO:
                webbrowser.open(self.release_page(tag))
            elif answer == IDYES:
                if self.is_installed():
                    self._install(tag)
                else:
                    self._message(self._t("not_installed"), MB_ICONINFORMATION)
                    webbrowser.open(self.release_page(tag))
        finally:
            self._busy.release()

    def release_notes(self, tag):
        """Release notes of `tag` as plain text (GitHub API, one request).

        Called only when the user asks for them, so the daily check stays
        clear of the API's limit of 60 anonymous requests per hour."""
        request = urllib.request.Request(
            f"https://api.github.com/repos/{self.repo}/releases/tags/{urllib.parse.quote(tag)}",
            headers={"User-Agent": f"{self.app_name}/{self.current}",
                     "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            body = json.loads(response.read().decode("utf-8")).get("body") or ""
        return markdown_to_text(body)

    def _latest_tag(self):
        """Tag of the latest release, from the redirect of /releases/latest."""
        request = urllib.request.Request(
            f"https://github.com/{self.repo}/releases/latest", method="HEAD",
            headers=self._headers())
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            final_url = response.geturl()
        match = re.search(r"/releases/tag/([^/?#]+)$", final_url)
        return urllib.parse.unquote(match.group(1)) if match else None

    def _headers(self):
        # no-cache: ask proxies on the way (company proxies especially) not to
        # answer from their cache, e.g. a 404 kept from before the upload
        return {"User-Agent": f"{self.app_name}/{self.current}",
                "Cache-Control": "no-cache", "Pragma": "no-cache"}

    def _release_files(self, tag):
        """{file name: download url} of the files the installer needs."""
        base = f"https://github.com/{self.repo}/releases/download/{urllib.parse.quote(tag)}/"
        name = self.installer_name.format(version=tag.lstrip("v"))
        return {name: base + urllib.parse.quote(name),
                "SHA256SUMS.txt": base + "SHA256SUMS.txt"}

    def _missing_files(self, tag):
        """Names of the release files that GitHub does not have yet (404).

        A release is live as soon as it is published on the website, but the
        build attaches its files only minutes later. Other errors (no
        network...) don't count as missing: the download reports them."""
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None            # a redirect to the storage means: present
        opener = urllib.request.build_opener(NoRedirect)
        missing = []
        for name, url in self._release_files(tag).items():
            request = urllib.request.Request(url, method="HEAD", headers=self._headers())
            try:
                opener.open(request, timeout=TIMEOUT_S).close()
            except urllib.error.HTTPError as exc:
                if exc.code == 404:
                    missing.append(name)
            except Exception as exc:
                self.log(f"could not check {url}: {exc!r}")
        return missing

    # ----- install --------------------------------------------------------
    def _install(self, tag):
        name = self.installer_name.format(version=tag.lstrip("v"))
        files = self._release_files(tag)
        try:
            expected = self._checksums(files["SHA256SUMS.txt"]).get(name)
            if not expected:
                raise RuntimeError(f"{name} is not listed in SHA256SUMS.txt")
            path = os.path.join(tempfile.gettempdir(), name)
            actual = self._download(files[name], path)
            if actual != expected:
                os.remove(path)
                raise RuntimeError("the downloaded file does not match its checksum")
        except Exception as exc:
            self.log(f"update download failed: {exc!r}")
            self._message(self._t("download_failed", error=exc), MB_ICONWARNING)
            webbrowser.open(self.release_page(tag))
            return

        self.log(f"starting installer {path}")
        try:
            subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
                              "/RELAUNCH=1"], close_fds=True, env=clean_child_env())
        except OSError as exc:
            self._message(self._t("start_failed", error=exc), MB_ICONWARNING)
            return
        self.quit_app()          # the installer replaces the running exe

    def _get(self, url):
        request = urllib.request.Request(url, headers=self._headers())
        try:
            return urllib.request.urlopen(request, timeout=TIMEOUT_S)
        except urllib.error.HTTPError as exc:
            # name the file: a bare "404" doesn't say which one failed
            raise RuntimeError(f"HTTP {exc.code} {exc.reason} for {url}") from exc

    def _checksums(self, url):
        """'<sha256>  <file name>' lines -> {file name: sha256}."""
        with self._get(url) as response:
            text = response.read().decode("utf-8", "replace")
        sums = {}
        for line in text.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
                sums[parts[-1].lstrip("*")] = parts[0].lower()
        return sums

    def _download(self, url, path):
        """Downloads url to path; returns the file's sha256."""
        digest = hashlib.sha256()
        with self._get(url) as response, open(path, "wb") as out:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
                out.write(chunk)
        return digest.hexdigest()

    # ----- helpers --------------------------------------------------------
    def _t(self, key, **values):
        return self.texts[key].format(app=self.app_name, current=self.current, **values)

    def _message(self, text, flags):
        """Windows message box, safe from any thread; returns the button id."""
        try:
            return ctypes.windll.user32.MessageBoxW(
                None, text, self.app_name, flags | MB_SETFOREGROUND | MB_TOPMOST)
        except (AttributeError, OSError):   # not on Windows (tests)
            self.log(text)
            return 0

    def _load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, **values):
        data = self._load_state()
        data.update(values)
        try:
            os.makedirs(os.path.dirname(self.state_path) or ".", exist_ok=True)
            with open(self.state_path, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except OSError:
            pass

    def _due(self):
        return time.time() - float(self._load_state().get("last_check", 0)) >= CHECK_INTERVAL_S
