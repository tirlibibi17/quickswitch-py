"""
Builds the release notes of a version from the git history.

  py tools/release_notes.py 1.2.0 [--existing current_body.md] > notes.md

Layout:
  - the changes of this version, with the details of each commit;
  - the changes of every earlier release of the same major version
    (1.1.0, 1.0.0 for 1.2.0), commit titles only, newest first;
  - a link to the full comparison with the previous release.

Tags may be written with or without "v" (1.0.0, v1.2.0). Merge commits and
commit trailers (Co-Authored-By, Claude-Session...) are left out.
With --existing, text already written on the release page is kept under
"Notes", unless it is only GitHub's "Full Changelog" link. The generated part
sits between two hidden markers, so running the script again replaces it
instead of keeping it as a note.

Needs the full history and the tags: actions/checkout with fetch-depth: 0.
"""

import argparse
import os
import re
import subprocess
import sys

VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
TRAILER_RE = re.compile(r"^[A-Za-z-]+: \S")  # Co-Authored-By: ..., Claude-Session: ...
START, END = "<!-- release-notes:start -->", "<!-- release-notes:end -->"


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout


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


def build_notes(tag, existing=""):
    tags = release_tags()
    if tag not in tags:
        raise SystemExit(f"Tag {tag} not found (tags: {', '.join(tags) or 'none'})")
    index = tags.index(tag)
    major = version_of(tag)[0]
    number = tag.lstrip("v")
    lines = [START, f"## What's new in {number}", ""]

    current = commits(range_for(tags, index))
    if not current:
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
    args = parser.parse_args()
    existing = ""
    if args.existing and os.path.exists(args.existing):
        with open(args.existing, encoding="utf-8") as f:
            existing = f.read()
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdout.write(build_notes(args.tag, existing))


if __name__ == "__main__":
    main()
