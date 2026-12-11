#!/usr/bin/env python3
"""Version helpers for the release workflow.

Usage:
    release_version.py bump <current> <patch|minor|major|rc>
    release_version.py is-prerelease <version>
"""

import re
import sys

_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-rc\.(\d+))?$")


def parse(version: str) -> tuple[int, int, int, int | None]:
    """Split X.Y.Z or X.Y.Z-rc.N into its parts."""
    match = _VERSION_RE.match(version.strip().lstrip("v"))
    if not match:
        raise ValueError(f"Unsupported version format: {version!r}")
    major, minor, patch, rc = match.groups()
    return int(major), int(minor), int(patch), int(rc) if rc else None


def bump(current: str, kind: str) -> str:
    """Return the next version.

    A release candidate is promoted to its final version by patch, and by
    minor/major when it is already a .0 of that level (1.1.0-rc.2 -> 1.1.0).
    "rc" starts or continues a release candidate series.
    """
    major, minor, patch, rc = parse(current)

    if kind == "rc":
        if rc is not None:
            return f"{major}.{minor}.{patch}-rc.{rc + 1}"
        return f"{major}.{minor}.{patch + 1}-rc.1"
    if kind == "patch":
        return f"{major}.{minor}.{patch}" if rc is not None else f"{major}.{minor}.{patch + 1}"
    if kind == "minor":
        if rc is not None and patch == 0:
            return f"{major}.{minor}.0"
        return f"{major}.{minor + 1}.0"
    if kind == "major":
        if rc is not None and minor == 0 and patch == 0:
            return f"{major}.0.0"
        return f"{major + 1}.0.0"
    raise ValueError(f"Invalid bump type: {kind!r}")


def is_prerelease(version: str) -> bool:
    """Return True for any X.Y.Z-suffix version, which must not be the HACS latest."""
    return "-" in version.strip()


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "bump":
        print(bump(argv[1], argv[2]))
        return 0
    if len(argv) == 2 and argv[0] == "is-prerelease":
        print("true" if is_prerelease(argv[1]) else "false")
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
