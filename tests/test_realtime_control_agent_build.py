"""docker/realtime-control-agent build gating (#68): the shared
docker/lib/check-clean.sh dirty-checkout refusal reached through this
agent's own wrapper, and build.sh's archive isolation and labeling for the
rt_control package layout (no src/ prefix, unlike interoperability-service).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CHECK_CLEAN = REPO_ROOT / "docker" / "realtime-control-agent" / "check-clean.sh"
BUILD_SH = REPO_ROOT / "docker" / "realtime-control-agent" / "build.sh"


def _run_check_clean(checkout: Path, allow_dirty: str | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.pop("ALLOW_DIRTY", None)
    if allow_dirty is not None:
        env["ALLOW_DIRTY"] = allow_dirty
    return subprocess.run(
        ["bash", str(CHECK_CLEAN), str(checkout)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def scratch_checkout(tmp_path: Path) -> Path:
    """A throwaway git repo with one committed file."""
    repo = tmp_path / "agent-src"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    (repo / "agent.py").write_text("# placeholder\n")
    _git(repo, "add", "agent.py")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_clean_checkout_passes(scratch_checkout: Path) -> None:
    result = _run_check_clean(scratch_checkout)
    assert result.returncode == 0, result.stderr


def test_dirty_checkout_is_refused(scratch_checkout: Path) -> None:
    # Control: the wrapper must actually be able to fail on a dirty checkout,
    # proving it reaches the shared docker/lib/check-clean.sh logic and does
    # not just always exit 0.
    (scratch_checkout / "agent.py").write_text("# changed\n")
    result = _run_check_clean(scratch_checkout)
    assert result.returncode == 1
    assert "uncommitted changes" in result.stderr


def test_allow_dirty_bypasses_the_refusal(scratch_checkout: Path) -> None:
    (scratch_checkout / "agent.py").write_text("# changed\n")
    result = _run_check_clean(scratch_checkout, allow_dirty="1")
    assert result.returncode == 0, result.stderr


def test_wrapper_forwards_the_shared_script_message() -> None:
    # The wrapper execs docker/lib/check-clean.sh rather than reimplementing
    # it; the shared script's own full message proves the exec happened.
    target = REPO_ROOT / "docker" / "realtime-control-agent" / "config.example.json"
    result = _run_check_clean(target)
    assert result.returncode == 1
    assert f"check-clean: {target} is not a git checkout" in result.stderr


# --- build.sh: archive isolation, committed-content-only, rt_control layout -
#
# build.sh's last step is "docker compose ... build"; these tests stub
# `docker` on PATH so no image is ever built.


@pytest.fixture
def agent_checkout(tmp_path: Path) -> Path:
    """A throwaway git repo shaped like realtime-control-agent: a committed
    rt_control/agent.py at the repository root, no src/ prefix, matching
    what build.sh archives and the Dockerfile copies."""
    repo = tmp_path / "agent-src"
    (repo / "rt_control").mkdir(parents=True)
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    (repo / "rt_control" / "agent.py").write_text("# placeholder\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _stub_docker_bin(bin_dir: Path, log_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "docker"
    stub.write_text(f"""#!/usr/bin/env bash
set -euo pipefail
if [ "$1" = "image" ] && [ "$2" = "inspect" ]; then
  exit 0
fi
if [ "$1" = "compose" ]; then
  printf '%s' "${{DER_AGENT_SRC:-}}" > "{log_dir}/der_agent_src.txt"
  printf '%s' "${{AGENT_REVISION:-}}" > "{log_dir}/agent_revision.txt"
  printf '%s\\n' "$@" > "{log_dir}/compose_args.txt"
  if [ -f "${{DER_AGENT_SRC:-/nonexistent}}/rt_control/agent.py" ]; then
    echo present > "{log_dir}/agent_py.txt"
  else
    echo absent > "{log_dir}/agent_py.txt"
  fi
  if [ -f "${{DER_AGENT_SRC:-/nonexistent}}/rt_control/leaked-secret.txt" ]; then
    echo present > "{log_dir}/leaked.txt"
  else
    echo absent > "{log_dir}/leaked.txt"
  fi
  exit 0
fi
echo "stub docker: unexpected invocation: $*" >&2
exit 1
""")
    stub.chmod(0o755)


def _run_build_sh(
    tmp_path: Path,
    *,
    cwd: Path,
    der_agent_src: str,
    allow_dirty: str | None = None,
    docker_on_path: bool = True,
    overlay: str | None = None,
    build_sh: Path = BUILD_SH,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    log_dir = tmp_path / "stub-log"
    log_dir.mkdir()
    bin_dir = tmp_path / "stub-bin"
    _stub_docker_bin(bin_dir, log_dir)

    env = dict(os.environ)
    if docker_on_path:
        env["PATH"] = f"{bin_dir}:{env['PATH']}"
    else:
        # A PATH holding only the tools build.sh needs before its docker
        # check, so no docker binary can be found.
        bare_bin = tmp_path / "bare-bin"
        bare_bin.mkdir()
        for tool in ("dirname", "git", "tar", "mktemp", "rm"):
            (bare_bin / tool).symlink_to(shutil.which(tool) or tool)
        env["PATH"] = str(bare_bin)
    env["DER_AGENT_SRC"] = der_agent_src
    env.pop("ALLOW_DIRTY", None)
    env.pop("DERHOST_BUILD_OVERLAY", None)
    if allow_dirty is not None:
        env["ALLOW_DIRTY"] = allow_dirty
    if overlay is not None:
        env["DERHOST_BUILD_OVERLAY"] = overlay

    result = subprocess.run(
        [shutil.which("bash") or "bash", str(build_sh)],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(cwd),
        check=False,
    )
    return result, log_dir


def test_build_exports_the_archive_dir_not_the_checkout(agent_checkout: Path, tmp_path: Path) -> None:
    """DER_AGENT_SRC must reach compose as the git-archive export directory,
    never agent_src itself (#68)."""
    caller_cwd = tmp_path / "somewhere-else"
    caller_cwd.mkdir()
    relative = os.path.relpath(agent_checkout, start=caller_cwd)

    result, log_dir = _run_build_sh(tmp_path, cwd=caller_cwd, der_agent_src=relative)
    assert result.returncode == 0, result.stderr

    exported = (log_dir / "der_agent_src.txt").read_text()
    assert Path(exported).is_absolute(), exported
    assert Path(exported) != agent_checkout


def test_build_archives_rt_control_with_no_src_prefix(agent_checkout: Path, tmp_path: Path) -> None:
    # realtime-control-agent's package sits at the repository root
    # (pyproject.toml: packages = [{include = "rt_control"}]), unlike
    # interoperability-service's src/ layout; build.sh must archive
    # "rt_control", not "src/rt_control" (#68).
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 0, result.stderr
    assert (log_dir / "agent_py.txt").read_text().strip() == "present"


def test_build_never_ships_an_uncommitted_file(agent_checkout: Path, tmp_path: Path) -> None:
    (agent_checkout / "rt_control" / "leaked-secret.txt").write_text("JWT_SECRET_KEY=MARKER\n")

    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), allow_dirty="1")
    assert result.returncode == 0, result.stderr
    assert (log_dir / "agent_py.txt").read_text().strip() == "present"
    assert (log_dir / "leaked.txt").read_text().strip() == "absent"


def test_build_label_never_claims_dirty_content_it_does_not_ship(agent_checkout: Path, tmp_path: Path) -> None:
    clean_result, clean_log = _run_build_sh(tmp_path / "clean-run", cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert clean_result.returncode == 0, clean_result.stderr
    clean_revision = (clean_log / "agent_revision.txt").read_text()
    assert not clean_revision.endswith("-dirty"), clean_revision

    (agent_checkout / "rt_control" / "agent.py").write_text("# changed\n")
    dirty_result, dirty_log = _run_build_sh(
        tmp_path / "dirty-run", cwd=tmp_path, der_agent_src=str(agent_checkout), allow_dirty="1"
    )
    assert dirty_result.returncode == 0, dirty_result.stderr
    dirty_revision = (dirty_log / "agent_revision.txt").read_text()
    assert dirty_revision == clean_revision, dirty_revision


def _git_head(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def test_build_stamps_the_agent_checkout_head_as_the_revision(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 0, result.stderr
    revision = (log_dir / "agent_revision.txt").read_text()
    assert len(revision) == 40, revision
    assert revision == _git_head(agent_checkout)


def test_build_refuses_a_dirty_checkout_before_any_compose_call(agent_checkout: Path, tmp_path: Path) -> None:
    (agent_checkout / "rt_control" / "agent.py").write_text("# changed\n")
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 1, result.stderr
    assert "uncommitted changes" in result.stderr
    assert " M rt_control/agent.py" in result.stderr
    assert not (log_dir / "der_agent_src.txt").exists()


def test_build_refuses_an_untracked_file_before_any_compose_call(agent_checkout: Path, tmp_path: Path) -> None:
    (agent_checkout / "rt_control" / "leaked-secret.txt").write_text("JWT_SECRET_KEY=MARKER\n")
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 1, result.stderr
    assert "?? rt_control/leaked-secret.txt" in result.stderr
    assert not (log_dir / "der_agent_src.txt").exists()


def test_build_refuses_when_docker_is_not_on_path(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), docker_on_path=False)
    assert result.returncode == 1, result.stderr
    assert "build: docker is required and not on PATH" in result.stderr
    assert not (log_dir / "der_agent_src.txt").exists()


# --- docker-compose.yml: DER_AGENT_SRC has no default (#68) -----------------

COMPOSE_FILE = REPO_ROOT / "docker" / "realtime-control-agent" / "docker-compose.yml"


def _run_compose_config(der_agent_src: str | None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    if der_agent_src is None:
        env.pop("DER_AGENT_SRC", None)
    else:
        env["DER_AGENT_SRC"] = der_agent_src
    return subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "config"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_compose_refuses_to_resolve_without_der_agent_src() -> None:
    result = _run_compose_config(None)
    assert result.returncode != 0
    assert "DER_AGENT_SRC" in result.stderr


def test_compose_resolves_once_der_agent_src_is_set() -> None:
    result = _run_compose_config("/dev/null/no-build")
    assert result.returncode == 0, result.stderr
    assert "agent_src:" in result.stdout


def test_build_honors_an_exported_der_agent_src(agent_checkout: Path, tmp_path: Path) -> None:
    # `stack-up C=all` refuses an exported DER_AGENT_SRC because it would hit
    # every agent; a single agent's build.sh must keep building from it.
    (agent_checkout / "rt_control" / "extra.py").write_text("# second commit\n")
    _git(agent_checkout, "add", "-A")
    _git(agent_checkout, "commit", "-q", "-m", "second")
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 0, result.stderr
    assert (log_dir / "agent_revision.txt").read_text() == _git_head(agent_checkout)
    assert (log_dir / "agent_py.txt").read_text().strip() == "present"
    assert (log_dir / "der_agent_src.txt").read_text() != str(agent_checkout)


# --- the smoke overlay: build the :smoke image, never write :local (#95) ----

BASE_COMPOSE = REPO_ROOT / "docker" / "realtime-control-agent" / "docker-compose.yml"
SMOKE_OVERLAY = REPO_ROOT / "docker" / "realtime-control-agent" / "compose.smoke.yml"


def test_build_without_an_overlay_builds_the_base_file_alone(agent_checkout: Path, tmp_path: Path) -> None:
    # stack-up reaches build.sh with no overlay, and the base file's image
    # is the :local tag it runs.
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout))
    assert result.returncode == 0, result.stderr
    assert (log_dir / "compose_args.txt").read_text().splitlines() == ["compose", "-f", str(BASE_COMPOSE), "build"]
    assert "image: derhost-realtime-control-agent:local" in BASE_COMPOSE.read_text(encoding="utf-8")


def test_build_with_an_overlay_adds_it_after_the_base_file(agent_checkout: Path, tmp_path: Path) -> None:
    result, log_dir = _run_build_sh(
        tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), overlay=str(SMOKE_OVERLAY)
    )
    assert result.returncode == 0, result.stderr
    assert (log_dir / "compose_args.txt").read_text().splitlines() == [
        "compose",
        "-f",
        str(BASE_COMPOSE),
        "-f",
        str(SMOKE_OVERLAY),
        "build",
    ]
    assert "image: derhost-realtime-control-agent:smoke" in SMOKE_OVERLAY.read_text(encoding="utf-8")


def test_build_refuses_an_overlay_that_is_not_a_file_before_any_compose_call(
    agent_checkout: Path, tmp_path: Path
) -> None:
    missing = tmp_path / "no-such-overlay.yml"
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), overlay=str(missing))
    assert result.returncode == 1, result.stderr
    assert f"DERHOST_BUILD_OVERLAY {missing} is not this agent's compose.smoke.yml" in result.stderr
    assert not (log_dir / "compose_args.txt").exists()


@pytest.mark.parametrize(
    "other",
    [
        REPO_ROOT / "docker" / "interoperability-service" / "compose.smoke.yml",
        REPO_ROOT / "docker" / "server" / "compose.smoke.yml",
        REPO_ROOT / "docker" / "realtime-control-agent" / "docker-compose.yml",
    ],
)
def test_build_refuses_an_existing_file_that_is_not_its_own_overlay(
    agent_checkout: Path, tmp_path: Path, other: Path
) -> None:
    # A file that exists is not enough: another agent's overlay, the server's,
    # or the base file itself would rename or replace what this build tags.
    assert other.is_file(), other
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), overlay=str(other))
    assert result.returncode == 1, result.stderr
    assert f"DERHOST_BUILD_OVERLAY {other} is not this agent's compose.smoke.yml" in result.stderr
    assert str(SMOKE_OVERLAY) in result.stderr
    assert not (log_dir / "compose_args.txt").exists()


def test_build_refuses_an_overlay_outside_the_docker_tree_even_when_it_has_the_right_name(
    agent_checkout: Path, tmp_path: Path
) -> None:
    lookalike = tmp_path / "elsewhere" / "compose.smoke.yml"
    lookalike.parent.mkdir()
    lookalike.write_text(SMOKE_OVERLAY.read_text(encoding="utf-8"), encoding="utf-8")
    result, log_dir = _run_build_sh(tmp_path, cwd=tmp_path, der_agent_src=str(agent_checkout), overlay=str(lookalike))
    assert result.returncode == 1, result.stderr
    assert "is not this agent's compose.smoke.yml" in result.stderr
    assert not (log_dir / "compose_args.txt").exists()


def _copy_docker_tree(source: Path, dest: Path) -> None:
    """Copy docker/ without any developer's compose secret files."""
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns("secrets"))


def test_copied_docker_tree_leaves_a_developers_key_file_behind(tmp_path: Path) -> None:
    source = tmp_path / "developer-docker"
    key = source / "grid-signals" / "secrets" / "electricity_maps_api_key"
    key.parent.mkdir(parents=True)
    key.write_text("MARKER-NOT-A-REAL-KEY\n")
    (source / "grid-signals" / "Dockerfile").write_text("FROM scratch\n")
    _copy_docker_tree(source, tmp_path / "tree" / "docker")
    assert not (tmp_path / "tree" / "docker" / "grid-signals" / "secrets").exists()
    # Control: the rest of the agent directory is copied.
    assert (tmp_path / "tree" / "docker" / "grid-signals" / "Dockerfile").read_text() == "FROM scratch\n"
    assert key.read_text() == "MARKER-NOT-A-REAL-KEY\n"


def test_build_refuses_its_own_overlay_path_when_that_file_is_missing(agent_checkout: Path, tmp_path: Path) -> None:
    # The path matches this agent's compose.smoke.yml, so only the file check
    # refuses it. A copy of docker/ lets the overlay be absent without
    # touching the real one.
    tree = tmp_path / "tree"
    _copy_docker_tree(REPO_ROOT / "docker", tree / "docker")
    own_overlay = (tree / "docker" / "realtime-control-agent" / "compose.smoke.yml").resolve()
    own_overlay.unlink()
    result, log_dir = _run_build_sh(
        tmp_path / "run",
        cwd=tmp_path,
        der_agent_src=str(agent_checkout),
        overlay=str(own_overlay),
        build_sh=tree / "docker" / "realtime-control-agent" / "build.sh",
    )
    assert result.returncode == 1, result.stderr
    assert f"build: DERHOST_BUILD_OVERLAY {own_overlay} is not a file" in result.stderr
    assert "is not this agent's compose.smoke.yml" not in result.stderr
    assert not (log_dir / "compose_args.txt").exists()
