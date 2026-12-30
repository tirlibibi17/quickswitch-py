# QuickSwitch.py

Jump Windows Open/Save file dialogs to folders that are open in File Explorer.

A small, single-file Python tool for Windows 10 and 11, inspired by the
[QuickSwitch](https://github.com/gepruts/QuickSwitch) AutoHotkey script and
written from scratch. It only supports File Explorer, including Windows 11 tabs.

![icon](docs/icon_preview.png)

## Features

- **Folder menu**: in any Open/Save dialog, press **Ctrl+Q** to get a menu
  of every folder open in Explorer, most recently used first. Pick one and
  the dialog jumps there.
- **Auto switch**: switch to an Explorer window, browse to a folder, switch
  back to the dialog and it follows you. Can be turned off globally or per
  application.
- **On open**: optionally jump to the last Explorer folder, or show the menu,
  as soon as a dialog opens.
- **Tray icon**: runs hidden, with settings, *Start with Windows*, the log
  file and Exit in the notification-area menu.
- The hotkey is only registered while a file dialog is active, so it never
  steals Ctrl+Q from other apps.

## Requirements

- Windows 10 or 11
- Python 3.8+ and pywin32: `pip install -r requirements.txt`

## Usage

```
python quickswitch.py            # starts hidden (relaunches with pythonw.exe)
python quickswitch.py --console  # stays in the console and prints the log
```

Settings: `%APPDATA%\QuickSwitchPy\config.json` (use *Edit settings file* and
*Reload settings* in the tray menu). Log: `%APPDATA%\QuickSwitchPy\quickswitch.log`.

```json
{
  "hotkey": "ctrl+q",
  "auto_switch": true,
  "switch_on_open": true,
  "menu_on_open": false,
  "auto_switch_disabled_apps": []
}
```

## Icon

The tray icon is embedded in the script. To use another one, put a
`quickswitch.ico` next to the script (or the .exe). `tools/make_icon.py`
regenerates the default icon (needs Pillow).

## Download

Ready-made builds are on the [Releases](../../releases) page (no Python
needed):

- **QuickSwitch-Setup-x.y.z.exe**: installer. Installs for the current user
  without admin rights, adds a Start menu shortcut, can start QuickSwitch with
  Windows, and has an uninstaller (Settings > Apps). Your settings in
  `%APPDATA%\QuickSwitchPy` are kept when uninstalling.
- **QuickSwitch.exe**: portable version, just run it.

The *Source code* archives on each release are added by GitHub automatically.

### Updates

The installed version checks for a new release at startup and then once a
day while it runs, and
**Check for updates...** in the tray menu checks at once (it also shows the
running version). When a new version is out, QuickSwitch offers to install it,
to show what's new, or to wait. Installing downloads the installer, checks
it against the `SHA256SUMS.txt` file published with the release, installs
it with your previous choices and restarts QuickSwitch. The portable version
opens the release page instead (it cannot replace itself while running).
The check goes to github.com only; when offline it stays silent.

Each release lists its changes, taken from the commit history, then the
changes of every earlier release of the same major version
(`tools/release_notes.py`). There is no need to click *Generate release
notes* when publishing: the *Release notes* workflow fills the text in.
Anything written by hand on the release page is kept under *Notes*. To
refresh an existing release: *Actions* > *Release notes* > *Run workflow*,
with its tag.

## Build an .exe

GitHub Actions builds the exe and the installer on every push (see the
*Actions* tab, artifact `QuickSwitch-...`). Pushing a tag such as `v1.0.0`, or
publishing a release on GitHub, attaches both to the release. The installer
script is `installer/quickswitch.iss` ([Inno Setup](https://jrsoftware.org/isinfo.php) 6).

To build it yourself:

```
pip install pyinstaller
pyinstaller --onefile --noconsole --icon quickswitch.ico --name QuickSwitch quickswitch.py
```

The result is `dist\QuickSwitch.exe`. If antivirus software flags the
single-file build, use `--onedir` instead of `--onefile`.

## Limitations

- File Explorer only (no Total Commander, Directory Opus, XYPlorer).
- Virtual locations (This PC, Recycle Bin) are skipped.
- Apps with non-standard file dialogs are not detected.

### Publish a release from a PC

```
python tools/new_release.py
```

The script asks which number to increase (patch, minor or major), then
publishes the release with [GitHub CLI](https://cli.github.com) (`gh`), signed
in with `gh auth login`. The release contains what is on GitHub, so push your
changes first. Add `--dry-run` to publish nothing.

## License

MIT, see [LICENSE](LICENSE).
