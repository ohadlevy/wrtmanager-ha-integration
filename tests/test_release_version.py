"""Tests for the release workflow's version helpers."""

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location(
    "release_version", Path(__file__).parent.parent / "scripts" / "release_version.py"
)
release_version = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(release_version)


@pytest.mark.parametrize(
    ("current", "kind", "expected"),
    [
        ("1.0.1", "patch", "1.0.2"),
        ("1.0.1", "minor", "1.1.0"),
        ("1.0.1", "major", "2.0.0"),
        ("1.0.1", "rc", "1.0.2-rc.1"),
        ("1.1.0-rc.2", "patch", "1.1.0"),
        ("1.1.0-rc.2", "minor", "1.1.0"),
        ("1.1.0-rc.2", "major", "2.0.0"),
        ("1.1.0-rc.2", "rc", "1.1.0-rc.3"),
        ("2.0.0-rc.1", "major", "2.0.0"),
        ("1.1.1-rc.1", "minor", "1.2.0"),
        ("v1.2.3", "patch", "1.2.4"),
    ],
)
def test_bump(current, kind, expected):
    assert release_version.bump(current, kind) == expected


@pytest.mark.parametrize("version", ["1.1", "1.1.0-beta.1", "latest"])
def test_parse_rejects_unsupported_versions(version):
    with pytest.raises(ValueError):
        release_version.parse(version)


def test_bump_rejects_unknown_kind():
    with pytest.raises(ValueError):
        release_version.bump("1.0.0", "huge")


def test_is_prerelease():
    assert release_version.is_prerelease("1.1.0-rc.2")
    assert release_version.is_prerelease("1.0.0-beta.1")
    assert not release_version.is_prerelease("1.1.0")


def test_cli(capsys):
    assert release_version.main(["bump", "1.1.0-rc.2", "patch"]) == 0
    assert capsys.readouterr().out.strip() == "1.1.0"
    assert release_version.main(["is-prerelease", "1.1.0-rc.2"]) == 0
    assert capsys.readouterr().out.strip() == "true"
    assert release_version.main([]) == 2
