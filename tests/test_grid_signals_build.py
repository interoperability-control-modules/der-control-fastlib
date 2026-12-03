"""docker/grid-signals/build.sh archive isolation (#161).

The agent's checkout also holds `config` and `config_example` files that carry
an Electricity Maps key field; build.sh must archive exactly the three package
directories so neither can reach the image. `docker` is stubbed on PATH, so no
image is built.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILD_SH = REPO_ROOT / "docker" / "grid-signals" / "build.sh"
PACKAGES = ("co2_signal", "grid_signals_agent", "price_signal")
MARKER = "MARKER-NOT-A-KEY"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def agent_checkout(tmp_path: Path) -> Path:
    """A repo shaped like grid-signals: three packages plus root files that must not ship."""
    repo = tmp_path / "agent-src"
    for package in PACKAGES:
        (repo / package).mkdir(parents=True)
        (repo / package / "__init__.py").write_text("# placeholder\n")
    for name in ("config", "config_example", "config.json", "setup.py"):
        (repo / name).write_text(f'{{"API_key": "{MARKER}"}}\n')
    (repo / "data").mkdir()
    (repo / "data" / "prices.csv").write_text("1,2\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _stub_docker_bin(bin_dir: Path, log_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    # Records the top level of the exported tree, which is what the compose build sees.
    stub.write_text(f"""#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then
  exit 0
fi
if [ "$1" = "compose" ]; then
  (cd "${{DER_AGENT_SRC}}" && LC_ALL=C ls -A | LC_ALL=C sort) > "{log_dir}/top_level.txt"
  printf '%s' "${{AGENT_REVISION:-}}" > "{log_dir}/agent_revision.txt"
  printf '%s\\n' "$@" > "{log_dir}/compose_args.txt"
  exit 0
fi
echo "stub docker: unexpected invocation: $*" >&2
exit 1
""")
    stub.chmod(0o755)


def _run_build_sh(tmp_path: Path, checkout: Path) -> tuple[subprocess.CompletedProcess[str], Path]:
    log_dir = tmp_path / "stub-log"
    log_dir.mkdir()
    bin_dir = tmp_path / "stub-bin"
    _stub_docker_bin(bin_dir, log_dir)
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["DER_AGENT_SRC"] = str(checkout)
    env.pop("ALLOW_DIRTY", None)
    env.pop("DERHOST_BUILD_OVERLAY", None)
    result = subprocess.run(
        [shutil.which("bash") or "bash", str(BUILD_SH)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(tmp_path),
        check=False,
    )
    return result, log_dir


def test_build_archives_exactly_the_three_package_paths(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(tmp_path, agent_checkout)
    assert result.returncode == 0, result.stderr
    exported = (log_dir / "top_level.txt").read_text().split()
    assert exported == sorted(PACKAGES), exported


def test_build_never_exports_the_checkouts_config_files(agent_checkout: Path, tmp_path: Path) -> None:
    # Control for the test above: those files are committed in the checkout, so
    # only the path list keeps them out.
    tracked = subprocess.run(
        ["git", "-C", str(agent_checkout), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert {"config", "config_example", "config.json"} <= set(tracked), tracked
    result, log_dir = _run_build_sh(tmp_path, agent_checkout)
    assert result.returncode == 0, result.stderr
    exported = set((log_dir / "top_level.txt").read_text().split())
    assert exported.isdisjoint({"config", "config_example", "config.json", "setup.py", "data"}), exported


def test_build_stamps_the_checkout_head_as_the_revision(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(tmp_path, agent_checkout)
    assert result.returncode == 0, result.stderr
    head = subprocess.run(
        ["git", "-C", str(agent_checkout), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert (log_dir / "agent_revision.txt").read_text() == head
    assert len(head) == 40, head


def test_build_names_the_grid_signals_base_file_only(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(tmp_path, agent_checkout)
    assert result.returncode == 0, result.stderr
    assert (log_dir / "compose_args.txt").read_text().splitlines() == [
        "compose",
        "-f",
        str(BUILD_SH.parent / "docker-compose.yml"),
        "build",
    ]


def test_build_refuses_a_checkout_missing_a_package(agent_checkout: Path, tmp_path: Path) -> None:
    # Control: the archive step fails loudly when a named path is absent, so
    # the export test above cannot pass on an empty directory.
    _git(agent_checkout, "rm", "-q", "-r", "price_signal")
    _git(agent_checkout, "commit", "-q", "-m", "drop")
    result, log_dir = _run_build_sh(tmp_path, agent_checkout)
    assert result.returncode != 0, result.stdout
    assert not (log_dir / "top_level.txt").exists()
