"""
Publishes a new release on GitHub: asks which number to increase, then runs

    gh release create 1.1.5 -R owner/repo --title "Project Name 1.1.5" --generate-notes

  python tools/new_release.py                             the repository of this folder
  python tools/new_release.py -R tirlibibi17/desk-clock   any other repository
  python tools/new_release.py patch                       without the first question
  python tools/new_release.py --dry-run                   shows the command, publishes nothing

The project name is MyAppName in the repository's Inno Setup script
(installer/*.iss), or else the name of the repository. GitHub builds what is on
its default branch, not the files of this PC.

Needs Python 3.8+ and the GitHub CLI (https://cli.github.com), signed in with
"gh auth login". The same file works in every repository.
"""

import argparse
import json
import os
import re
import subprocess
import sys

VERSION_RE = re.compile(r"(v?)(\d+)\.(\d+)\.(\d+)")
HERE = os.path.dirname(os.path.abspath(__file__))
PARTS = ("patch", "minor", "major")
HINTS = {"patch": "fixes", "minor": "new features", "major": "big or incompatible changes"}


def run(*command):
    """Output of a command. Raises CalledProcessError if it fails."""
    return subprocess.run(command, cwd=HERE, check=True, capture_output=True,
                          text=True, encoding="utf-8", errors="replace").stdout


def api(path):
    return json.loads(run("gh", "api", path))


def local_repo():
    """owner/repo of the folder where this script is, or None."""
    try:
        url = run("git", "remote", "get-url", "origin").strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(\.git)?/?$", url)
    return match.group(1) if match else None


def project_name(repo):
    try:
        files = [f["path"] for f in api(f"repos/{repo}/contents/installer")
                 if f["name"].lower().endswith(".iss")]
    except subprocess.CalledProcessError:      # no installer folder
        files = []
    for path in files:
        text = run("gh", "api", "-H", "Accept: application/vnd.github.raw",
                   f"repos/{repo}/contents/{path}")
        match = re.search(r'^\s*#define\s+MyAppName\s+"([^"]+)"', text, re.M)
        if match:
            return match.group(1)
    return repo.split("/")[1]


def latest_tag(repo):
    """Tag of the highest version released, or None."""
    tags = [release["tag_name"] for release in api(f"repos/{repo}/releases?per_page=100")]
    tags = [tag for tag in tags if VERSION_RE.fullmatch(tag)]
    return max(tags, key=lambda tag: [int(n) for n in VERSION_RE.fullmatch(tag).groups()[1:]],
               default=None)


def next_tags(tag):
    """{"patch": x.x.N, "minor": x.N.0, "major": N.0.0} after this tag."""
    v, major, minor, patch = VERSION_RE.fullmatch(tag).groups()
    major, minor, patch = int(major), int(minor), int(patch)
    return {"patch": f"{v}{major}.{minor}.{patch + 1}",
            "minor": f"{v}{major}.{minor + 1}.0",
            "major": f"{v}{major + 1}.0.0"}


def show_changes(repo, tag):
    """The commits that the release will contain."""
    branch = api(f"repos/{repo}")["default_branch"]
    commits = api(f"repos/{repo}/compare/{tag}...{branch}")["commits"]
    print(f"\nChanges since {tag}:" if commits else f"\nNo commits since {tag}.")
    for commit in reversed(commits[-20:]):
        print("  - " + commit["commit"]["message"].splitlines()[0])
    if len(commits) > 20:
        print(f"  ... and {len(commits) - 20} older")


def warn_if_not_pushed():
    try:
        if run("git", "status", "--porcelain", "--untracked-files=no").strip():
            print("\nWarning: this folder has changes that are not committed. "
                  "They will not be in the release.")
        if run("git", "log", "--oneline", "@{upstream}..HEAD").strip():
            print("\nWarning: this folder has commits that are not pushed. "
                  "They will not be in the release.")
    except subprocess.CalledProcessError:      # no upstream branch
        pass


def choose(tags):
    print("\nNew version:")
    for number, part in enumerate(PARTS, 1):
        print(f"  {number}. {part}  {tags[part]:<10} {HINTS[part]}")
    while True:
        answer = input("Your choice [1]: ").strip().lower() or "1"
        if answer in ("1", "2", "3"):
            return PARTS[int(answer) - 1]
        if answer in PARTS:
            return answer
        print("Type 1, 2 or 3 (Ctrl+C to give up).")


def main():
    parser = argparse.ArgumentParser(description="Publishes a new release on GitHub.")
    parser.add_argument("part", nargs="?", choices=PARTS, help="number to increase (default: ask)")
    parser.add_argument("-R", "--repo", metavar="OWNER/REPO",
                        help="repository (default: the one of this folder)")
    parser.add_argument("--dry-run", action="store_true", help="publish nothing")
    args = parser.parse_args()
    sys.stdout.reconfigure(errors="replace")

    here = local_repo()
    repo = args.repo or here
    if not repo or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise SystemExit("Give the repository, for example: -R tirlibibi17/desk-clock")

    name, latest = project_name(repo), latest_tag(repo)
    print(f"{name} ({repo}), latest release: {latest or 'none'}")
    if latest:
        show_changes(repo, latest)
    if here and repo.lower() == here.lower():
        warn_if_not_pushed()
    if latest:
        tags = next_tags(latest)
        tag = tags[args.part or choose(tags)]
    else:
        tag = "1.0.0"                          # first release

    title = f"{name} {tag}"
    command = ["gh", "release", "create", tag, "-R", repo, "--title", title, "--generate-notes"]
    if args.dry_run:
        print("\nWould run: " + subprocess.list2cmdline(command))
        return
    if input(f'\nPublish "{title}" on GitHub? [y/N]: ').strip().lower() not in ("y", "yes", "o", "oui"):
        print("Nothing published.")
        return
    code = subprocess.run(command).returncode  # gh shows the address of the release
    if code:
        raise SystemExit(code)
    print(f"Published. The build now attaches the files: https://github.com/{repo}/actions")


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError as exc:
        raise SystemExit(f"Program not found: {exc.filename}. "
                         "Install the GitHub CLI: winget install GitHub.cli")
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"{subprocess.list2cmdline(exc.cmd)}\n{(exc.stderr or '').strip()}")
    except (KeyboardInterrupt, EOFError):
        raise SystemExit("\nNothing published.")
