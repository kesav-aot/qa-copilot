"""Keep the version the same in every file that carries it.

The version is written in four places, and a release whose extension says one
version while PyPI says another is a support ticket waiting to happen:

    python scripts/bump_version.py --check          # exit 1 if they disagree
    python scripts/bump_version.py --bump minor     # 0.4.1 -> 0.5.0, all four
    python scripts/bump_version.py --set 1.0.0

Standard library only, and edits text in place rather than re-serialising,
so the files keep their formatting and comments. Prints the version on stdout.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# path -> a pattern whose group 1 is the text before the version, group 2 the version.
FILES: dict[str, re.Pattern[str]] = {
    "pyproject.toml": re.compile(r'(?m)^(version\s*=\s*")([^"]+)"'),
    "packaging/mcpb/manifest.json": re.compile(r'(?m)^(  "version":\s*")([^"]+)"'),
    ".claude-plugin/plugin.json": re.compile(r'(?m)^(  "version":\s*")([^"]+)"'),
    ".claude-plugin/marketplace.json": re.compile(r'(?m)^(\s+"version":\s*")([^"]+)"'),
}

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def read_versions(root: Path = ROOT) -> dict[str, str]:
    found = {}
    for rel, pattern in FILES.items():
        matches = pattern.findall((root / rel).read_text(encoding="utf-8"))
        if len(matches) != 1:
            raise SystemExit(f"{rel}: expected exactly one version, found {len(matches)}")
        found[rel] = matches[0][1]
    return found


def next_version(current: str, part: str) -> str:
    m = SEMVER.match(current)
    if not m:
        raise SystemExit(f"{current!r} is not MAJOR.MINOR.PATCH")
    major, minor, patch = map(int, m.groups())
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise SystemExit(f"unknown part {part!r}: use patch, minor or major")


def write_version(version: str, root: Path = ROOT) -> None:
    if not SEMVER.match(version):
        raise SystemExit(f"{version!r} is not MAJOR.MINOR.PATCH")
    for rel, pattern in FILES.items():
        path = root / rel
        text = path.read_text(encoding="utf-8")
        updated, n = pattern.subn(lambda m: f'{m.group(1)}{version}"', text, count=1)
        if n != 1:
            raise SystemExit(f"{rel}: could not find the version to replace")
        path.write_text(updated, encoding="utf-8")


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--bump", choices=["patch", "minor", "major"])
    group.add_argument("--set", metavar="X.Y.Z")
    args = ap.parse_args(argv)

    versions = read_versions(root)
    distinct = set(versions.values())
    if len(distinct) != 1:
        for rel, v in versions.items():
            print(f"  {v:10} {rel}", file=sys.stderr)
        print("the version files disagree", file=sys.stderr)
        return 1
    current = distinct.pop()

    if args.check:
        print(current)
        return 0
    new = args.set.removeprefix("v") if args.set else next_version(current, args.bump)
    write_version(new, root)
    print(new)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
