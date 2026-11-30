"""
Tests that the Docker image gets the same version as the PyPI package.

The builder stage of the Dockerfile builds the wheel, and hatch-vcs derives the
version from git. If a file tracked by git is missing from the builder stage, git
sees the tree as dirty and the version of a release like 2.0.0 becomes
"2.0.0.post1.dev0+g<hash>.d<date>". So the builder must copy the whole build
context, and .dockerignore must exclude only untracked files.
"""

import fnmatch
import os
import re
import shutil
import subprocess

import pytest

THIS_SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.realpath(THIS_SCRIPT_DIR + "/..")
DOCKERFILE = os.path.join(REPO_DIR, "Dockerfile")
DOCKERIGNORE = os.path.join(REPO_DIR, ".dockerignore")


def builder_stage() -> str:
    with open(DOCKERFILE, encoding="utf-8") as f:
        text = f.read()
    # the builder stage runs from its FROM line to the next FROM line
    stages = re.split(r"^FROM\s", text, flags=re.MULTILINE)
    builders = [s for s in stages if re.match(r"\S+\s+AS\s+builder\b", s, re.I)]
    assert len(builders) == 1, "expected exactly one 'AS builder' stage"
    return builders[0]


def dockerignore_patterns() -> list:
    with open(DOCKERIGNORE, encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    patterns = [line for line in lines if line and not line.startswith("#")]
    # negated patterns would need the full Docker matching rules
    assert not any(p.startswith("!") for p in patterns)
    return [p.strip("/") for p in patterns]


def is_excluded(path: str, patterns: list) -> bool:
    """
    Returns True if a .dockerignore pattern excludes the path, or one of its parent
    directories (which excludes everything below it). Supports plain names, globs and
    a leading "**/" (any depth), which is all .dockerignore uses.
    """
    parts = path.split("/")
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    for pattern in patterns:
        if pattern.startswith("**/"):
            sub = pattern[3:]
            # the pattern may match starting at any directory level
            candidates = [
                "/".join(parts[i : j + 1])
                for i in range(len(parts))
                for j in range(i, len(parts))
            ]
            if any(fnmatch.fnmatchcase(c, sub) for c in candidates):
                return True
        elif any(fnmatch.fnmatchcase(p, pattern) for p in prefixes):
            return True
    return False


def tracked_files() -> list:
    if shutil.which("git") is None:
        pytest.skip("git is not installed")
    result = subprocess.run(
        ["git", "ls-files"], cwd=REPO_DIR, capture_output=True, text=True
    )
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    return result.stdout.splitlines()


def test_builder_copies_the_whole_build_context():
    copies = re.findall(r"^COPY\s+(.+)$", builder_stage(), flags=re.MULTILINE)
    assert any(
        c.split()[0] in (".", "./") for c in copies
    ), "the builder stage must COPY the whole context, so the git tree is clean"


def test_builder_copies_the_context_before_building_the_wheel():
    stage = builder_stage()
    copy_all = re.search(r"^COPY\s+\.\/?\s", stage, flags=re.MULTILINE)
    build = re.search(r"^RUN .*python -m build", stage, flags=re.MULTILINE)
    assert copy_all and build and copy_all.start() < build.start()


def test_dockerignore_excludes_no_tracked_file():
    patterns = dockerignore_patterns()
    excluded = [f for f in tracked_files() if is_excluded(f, patterns)]
    assert excluded == [], (
        "these files are tracked by git, so excluding them from the Docker build "
        f"context makes the image version dirty: {excluded}"
    )


def test_dockerignore_keeps_git_metadata():
    patterns = dockerignore_patterns()
    assert not is_excluded(".git", patterns)
    assert not is_excluded(".git/HEAD", patterns)


@pytest.mark.parametrize(
    "path, expected",
    [
        (".venv/bin/python", True),
        ("src/optolink2mqtt/__pycache__/main.cpython-314.pyc", True),
        ("viessmann_optolink2mqtt.egg-info/PKG-INFO", True),
        ("src/optolink2mqtt/_optolink2mqtt_version.py", True),
        ("dist/x.whl", True),
        ("src/optolink2mqtt/main.py", False),
        ("tests/test_config.py", False),
        ("Dockerfile", False),
    ],
)
def test_dockerignore_matcher(path, expected):
    assert is_excluded(path, dockerignore_patterns()) == expected
