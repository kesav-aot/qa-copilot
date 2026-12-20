"""The release bumps four files; they must move together or not at all."""

import importlib.util
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("bump_version", ROOT / "scripts" / "bump_version.py")
bump = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bump)


@pytest.fixture
def repo(tmp_path):
    for rel in bump.FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    return tmp_path


def test_the_checked_in_files_agree():
    assert len(set(bump.read_versions().values())) == 1


def test_a_bump_moves_every_file_and_keeps_the_rest(repo, capsys):
    before = (repo / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
    assert bump.main(["--set", "1.2.3"], root=repo) == 0
    assert set(bump.read_versions(repo).values()) == {"1.2.3"}
    assert bump.main(["--bump", "minor"], root=repo) == 0
    assert set(bump.read_versions(repo).values()) == {"1.3.0"}
    after = (repo / ".claude-plugin/marketplace.json").read_text(encoding="utf-8")
    # Only the version line changed; nothing was reformatted.
    changed = [a for a, b in zip(before.splitlines(), after.splitlines()) if a != b]
    assert len(changed) == 1 and '"version"' in changed[0]


def test_disagreeing_files_fail_the_check(repo):
    path = repo / "pyproject.toml"
    path.write_text(path.read_text(encoding="utf-8").replace('version = "', 'version = "9', 1))
    assert bump.main(["--check"], root=repo) == 1


@pytest.mark.parametrize("current,part,expected", [
    ("0.4.1", "patch", "0.4.2"), ("0.4.1", "minor", "0.5.0"), ("0.4.1", "major", "1.0.0"),
])
def test_next_version(current, part, expected):
    assert bump.next_version(current, part) == expected
