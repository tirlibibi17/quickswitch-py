"""
updater.py - "Check for updates" for a Windows app published as GitHub releases.

Shared by Desk Clock and QuickSwitch (same file in both repositories).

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
  * If a newer version exists, a Windows message box offers to install it,
    to show what's new (the release page), or to wait.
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
import urllib.request
import webbrowser

VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
CHECK_INTERVAL_S = 24 * 3600
FIRST_CHECK_DELAY_S = 30          # leave the network and the app time to start
TIMEOUT_S = 20

# MessageBoxW flags and answers
MB_OK, MB_YESNOCANCEL = 0x0, 0x3
MB_ICONWARNING, MB_ICONINFORMATION, MB_ICONQUESTION = 0x30, 0x40, 0x20
MB_SETFOREGROUND, MB_TOPMOST = 0x10000, 0x40000
IDYES, IDNO = 6, 7


def parse_version(text):
    """'v1.2.3' or '1.2.3' -> (1, 2, 3); anything else -> None."""
    match = VERSION_RE.match((text or "").strip())
    return tuple(int(n) for n in match.groups()) if match else None


class Updater:
    def __init__(self, app_name, repo, current_version, installer_name,
                 state_path, quit_app, log=None):
        """
        installer_name: release file name, with {version} for the number,
                        e.g. "DeskClock-Setup-{version}.exe"
        state_path:     small JSON file remembering the last automatic check
        quit_app:       callable, safe to call from another thread, that
                        closes the app (the installer replaces it)
        log:            optional callable(str)
        """
        self.app_name = app_name
        self.repo = repo
        self.current = current_version
        self.installer_name = installer_name
        self.state_path = state_path
        self.quit_app = quit_app
        self.log = log or (lambda message: None)
        self._busy = threading.Lock()

    # ----- public ---------------------------------------------------------
    def start_daily_check(self):
        """Automatic check FIRST_CHECK_DELAY_S after start, then once a day."""
        def loop():
            time.sleep(FIRST_CHECK_DELAY_S)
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
                    self._message(f"Could not check for updates:\n{exc}", MB_ICONWARNING)
                return
            if not tag:
                if manual:
                    self._message("No release has been published yet.", MB_ICONINFORMATION)
                return

            latest, current = parse_version(tag), parse_version(self.current)
            number = tag.lstrip("v")
            self.log(f"update check: running {self.current}, latest {number}")
            if current is None:                 # run from source or a test build
                if manual:
                    self._message(f"This copy was not built from a release "
                                  f"(version: {self.current}).\nThe latest release is {number}.",
                                  MB_ICONINFORMATION)
                return
            if latest is None or latest <= current:
                if manual:
                    self._message(f"{self.app_name} {self.current} is up to date.",
                                  MB_ICONINFORMATION)
                return

            answer = self._message(
                f"{self.app_name} {number} is available (you have {self.current}).\n\n"
                f"Yes: download and install it now ({self.app_name} restarts)\n"
                f"No: show what's new\n"
                f"Cancel: not now",
                MB_YESNOCANCEL | MB_ICONQUESTION)
            if answer == IDNO:
                webbrowser.open(self.release_page(tag))
            elif answer == IDYES:
                if self.is_installed():
                    self._install(tag)
                else:
                    self._message("This copy is not the installed version (portable, or run "
                                  "from source): download the new version from the page "
                                  "that opens.", MB_ICONINFORMATION)
                    webbrowser.open(self.release_page(tag))
        finally:
            self._busy.release()

    def _latest_tag(self):
        """Tag of the latest release, from the redirect of /releases/latest."""
        request = urllib.request.Request(
            f"https://github.com/{self.repo}/releases/latest", method="HEAD",
            headers={"User-Agent": f"{self.app_name}/{self.current}"})
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            final_url = response.geturl()
        match = re.search(r"/releases/tag/([^/?#]+)$", final_url)
        return urllib.parse.unquote(match.group(1)) if match else None

    # ----- install --------------------------------------------------------
    def _install(self, tag):
        name = self.installer_name.format(version=tag.lstrip("v"))
        base = f"https://github.com/{self.repo}/releases/download/{urllib.parse.quote(tag)}/"
        try:
            expected = self._checksums(base + "SHA256SUMS.txt").get(name)
            if not expected:
                raise RuntimeError(f"{name} is not listed in SHA256SUMS.txt")
            path = os.path.join(tempfile.gettempdir(), name)
            actual = self._download(base + urllib.parse.quote(name), path)
            if actual != expected:
                os.remove(path)
                raise RuntimeError("the downloaded file does not match its checksum")
        except Exception as exc:
            self.log(f"update download failed: {exc!r}")
            self._message(f"The update could not be downloaded:\n{exc}\n\n"
                          f"The release page will open instead.", MB_ICONWARNING)
            webbrowser.open(self.release_page(tag))
            return

        self.log(f"starting installer {path}")
        try:
            subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-",
                              "/RELAUNCH=1"], close_fds=True)
        except OSError as exc:
            self._message(f"The installer could not be started:\n{exc}", MB_ICONWARNING)
            return
        self.quit_app()          # the installer replaces the running exe

    def _get(self, url):
        request = urllib.request.Request(url, headers={"User-Agent": f"{self.app_name}/{self.current}"})
        return urllib.request.urlopen(request, timeout=TIMEOUT_S)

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
