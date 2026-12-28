"""
updater.py - "Check for updates" for a Windows app published as GitHub releases.

Shared by Desk Clock, QuickSwitch and Replicon Export (same file in each
repository). Messages in English, or French with lang="fr".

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
