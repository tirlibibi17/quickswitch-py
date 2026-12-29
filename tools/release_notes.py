"""
Builds the release notes of a version from the git history.

  py tools/release_notes.py 1.2.0 [--existing current_body.md] [--updater 1.0.1] > notes.md

The same file is used in app-updater (which has its tests), Desk Clock,
QuickSwitch, Wireproxy UI, Replicon Export and Toolbox.

Layout:
  - the changes of this version, with the details of each commit;
  - the changes of the shared updater, if its version is not the one of the
    previous release;
  - the changes of every earlier release of the same major version
    (1.1.0, 1.0.0 for 1.2.0), commit titles only, newest first;
  - a link to the full comparison with the previous release.

Tags may be written with or without "v" (1.0.0, v1.2.0). Merge commits and
commit trailers (Co-Authored-By, Claude-Session...) are left out.
With --existing, text already written on the release page is kept under
"Notes", unless it is only GitHub's "Full Changelog" link. The generated part
sits between two hidden markers, so running the script again replaces it
instead of keeping it as a note.

The updater comes from the app-updater repository, so the app's own history
says nothing about it. --updater gives the version packed in this release. It
is kept in a hidden marker, where the notes of the next release find it, and
where running the script again finds it without --updater.

Needs the gh program (with GH_TOKEN) to read the notes of the previous release
and the updater's commits; without it, these details are left out.
Needs the full history and the tags: actions/checkout with fetch-depth: 0.
"""

import argparse
import json
import os
import re
import subprocess
import sys

VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
TRAILER_RE = re.compile(r"^[A-Za-z-]+: \S")  # Co-Authored-By: ..., Claude-Session: ...
UPDATER_REPO = "tirlibibi17/app-updater"
UPDATER_RE = re.compile(r"<!-- app-updater: (\d+\.\d+\.\d+) -->")
START, END = "<!-- release-notes:start -->", "<!-- release-notes:end -->"


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


def gh_api(path):
    """Answer of the GitHub API, or None (no release, no network, no gh...)."""
    try:
        out = subprocess.run(["gh", "api", path], check=True, capture_output=True,
                             text=True, encoding="utf-8").stdout
        return json.loads(out)
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        print(f"gh api {path}: {getattr(exc, 'stderr', None) or exc}", file=sys.stderr)
        return None


def updater_in(body):
    """Version of the updater recorded in the text of a release, or None."""
    match = UPDATER_RE.search(body or "")
    return match.group(1) if match else None


def updater_lines(version, previous_tag):
    """The "Shared updater" section, empty if the version has not changed."""
    repo = os.environ.get("GITHUB_REPOSITORY")
    release = (gh_api(f"repos/{repo}/releases/tags/{previous_tag}")
               if repo and previous_tag else None)
    before = updater_in(release["body"]) if release else None
    if before == version:
        return []
    lines = ["## Shared updater", ""]
    if not before:                             # not recorded at the time
        return lines + [f"- This release contains app-updater {version}.", ""]
    lines.append(f"- app-updater: {before} to {version}")
    if version_of(before) < version_of(version):
        changes = gh_api(f"repos/{UPDATER_REPO}/compare/{before}...{version}") or {}
        for commit in reversed(changes.get("commits", [])):
            if len(commit["parents"]) < 2:
                lines.append("  - " + commit["commit"]["message"].splitlines()[0])
    return lines + [""]


def version_of(tag):
    match = VERSION_RE.match(tag)
    return tuple(int(n) for n in match.groups()) if match else None


def release_tags():
    """Version tags, oldest first."""
    tags = [t for t in git("tag", "--list").split() if version_of(t)]
    return sorted(tags, key=version_of)


def commits(rev_range):
    """[(short sha, title, [detail lines])], newest first, merges excluded."""
    out = git("log", "--no-merges", "--format=%h%x1f%s%x1f%b%x1e", rev_range)
    result = []
    for record in out.split("\x1e"):
        record = record.strip("\n")
        if not record:
            continue
        sha, title, body = (record.split("\x1f") + ["", ""])[:3]
        details = [line.rstrip() for line in body.splitlines()
                   if line.strip() and not TRAILER_RE.match(line.strip())]
        result.append((sha, title.strip(), details))
    return result


def tag_date(tag):
    return git("log", "-1", "--format=%cs", tag).strip()


def range_for(tags, index):
    """Commits of the release at tags[index]: since the previous tag."""
    return f"{tags[index - 1]}..{tags[index]}" if index > 0 else tags[index]


def build_notes(tag, existing="", updater=None):
    tags = release_tags()
    if tag not in tags:
        raise SystemExit(f"Tag {tag} not found (tags: {', '.join(tags) or 'none'})")
    index = tags.index(tag)
    major = version_of(tag)[0]
    number = tag.lstrip("v")
    lines = [START, f"## What's new in {number}", ""]

    # Already recorded: a later run must not replace it with today's version
    updater = updater_in(existing) or updater
    shared = updater_lines(updater, tags[index - 1] if index > 0 else None) if updater else []

    current = commits(range_for(tags, index))
    if not current and shared:
        lines.append("- No changes in the app itself.")
    elif not current:
        lines.append("- No code changes since the previous release.")
    for sha, title, details in current:
        lines.append(f"- {title} ({sha})")
        for detail in details:
            text = detail.strip()
            if text.startswith(("- ", "* ")):
                lines.append(f"  - {text[2:]}")
            elif lines[-1].startswith("  - "):
                lines[-1] += " " + text          # continuation of a bullet
            else:
                lines.append(f"  - {text}")
    lines.append("")
    lines += shared

    earlier = [i for i in range(index - 1, -1, -1) if version_of(tags[i])[0] == major]
    if earlier:
        lines += [f"## Earlier {major}.x releases", ""]
        for i in earlier:
            lines.append(f"### {tags[i].lstrip('v')} ({tag_date(tags[i])})")
            for sha, title, _ in commits(range_for(tags, i)):
                lines.append(f"- {title} ({sha})")
            lines.append("")

    repo = os.environ.get("GITHUB_REPOSITORY")
    if repo and index > 0:
        lines += [f"**Full changelog**: https://github.com/{repo}/compare/"
                  f"{tags[index - 1]}...{tag}", ""]
    if updater:
        lines.append(f"<!-- app-updater: {updater} -->")
    lines.append(END)

    # Keep what was written by hand on the release page, minus a previous
    # generated block and GitHub's lone "Full Changelog" line
    existing = re.sub(re.escape(START) + r".*?" + re.escape(END), "", existing,
                      flags=re.S).strip()
    existing = re.sub(r"^## Notes\s*", "", existing).strip()  # heading added by a previous run
    if existing and not re.fullmatch(r"\*\*Full Changelog\*\*: \S+", existing):
        lines += ["", "## Notes", "", existing]
    return "\n".join(lines).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("tag")
    parser.add_argument("--existing", help="file with the release's current text")
    parser.add_argument("--updater", help="version of app-updater packed in this release")
    args = parser.parse_args()
    updater = (args.updater or "").strip().lstrip("v")
    if updater and not version_of(updater):
        raise SystemExit(f"--updater: not a version: {updater}")
    existing = ""
    if args.existing and os.path.exists(args.existing):
        with open(args.existing, encoding="utf-8") as f:
            existing = f.read()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(build_notes(args.tag, existing, updater or None))


if __name__ == "__main__":
    main()
