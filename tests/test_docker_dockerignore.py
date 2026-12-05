"""Keep compose secret files out of every docker build context (#175).

Docker builds an agent with `context: .` in its own docker/<agent>/ directory,
and the repo root is a second context, so a key file under
docker/<agent>/secrets/ must be named by an ignore file in both places.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCKER_DIR = REPO_ROOT / "docker"
KEY_PATH = "docker/grid-signals/secrets/electricity_maps_api_key"


def _patterns(ignore_file: Path) -> list[str]:
    lines = ignore_file.read_text(encoding="utf-8").splitlines()
    return [ln.strip().rstrip("/") for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def _matches(pattern: str, path: str) -> bool:
    """True when the pattern matches the path or one of its parent directories.

    Dockerignore globs match per path segment: `*` never crosses a slash,
    which fnmatch on the whole path would get wrong.
    """
    parts = path.split("/")
    want = pattern.split("/")
    for depth in range(1, len(parts) + 1):
        head = parts[:depth]
        if len(head) == len(want) and all(fnmatch.fnmatchcase(p, w) for p, w in zip(head, want, strict=True)):
            return True
    return False


def is_ignored(patterns: list[str], path: str) -> bool:
    """Apply the patterns in order; the last match wins and `!` re-includes."""
    ignored = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        if _matches(pattern.removeprefix("!"), path):
            ignored = not negated
    return ignored


def _secret_files(compose: Path) -> list[str]:
    """The `file:` paths of the compose file's top-level secrets, as written."""
    secrets = (yaml.safe_load(compose.read_text(encoding="utf-8")) or {}).get("secrets") or {}
    return [s["file"] for s in secrets.values() if isinstance(s, dict) and s.get("file")]


def test_matcher_control_is_per_segment() -> None:
    assert is_ignored(["docker/*/secrets"], "docker/a/secrets/k")
    assert not is_ignored(["docker/secrets"], "docker/a/secrets/k")
    assert not is_ignored(["docker/*/secrets"], "docker/a/b/secrets/k")


def test_every_agent_with_a_secret_file_ignores_it_in_its_own_context() -> None:
    checked = 0
    for compose in sorted(DOCKER_DIR.glob("*/docker-compose.yml")):
        for rel in _secret_files(compose):
            ignore = compose.parent / ".dockerignore"
            assert ignore.is_file(), f"{compose.parent.name} declares secret {rel} but has no .dockerignore"
            relative = Path(rel).as_posix().removeprefix("./")
            assert is_ignored(_patterns(ignore), relative), f"{ignore} does not exclude {relative}"
            checked += 1
    # Control: the grid-signals key is the one secret declared today.
    assert checked >= 1


def test_root_dockerignore_excludes_an_agent_key_file() -> None:
    patterns = _patterns(REPO_ROOT / ".dockerignore")
    assert is_ignored(patterns, KEY_PATH), patterns


def test_root_dockerignore_excludes_the_server_jwt_secret_directory() -> None:
    # docker/server/.env.example names docker/secrets/ for the JWT secret, and
    # the server builds with the repo root as its context.
    patterns = _patterns(REPO_ROOT / ".dockerignore")
    assert is_ignored(patterns, "docker/secrets/jwt_secret_key"), patterns


def test_a_later_reinclude_line_wins_over_an_earlier_exclude() -> None:
    key = "secrets/electricity_maps_api_key"
    assert is_ignored(["secrets"], key)
    assert not is_ignored(["secrets", f"!{key}"], key)
    assert is_ignored(["secrets", f"!{key}", "secrets"], key)
    # Control: only the named file is re-included.
    assert is_ignored(["secrets", f"!{key}"], "secrets/other_key")
