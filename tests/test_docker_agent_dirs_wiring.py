"""docker/docker.mk's real AGENT_DIRS default (#68, #162): it names
interoperability-service, realtime-control-agent and grid-signals, so
`stack-up C=all` must start the server then the three agents, `stack-down`
must stop the three agents before the server, and `stack-up C=all` must refuse
while grid-signals' key file is absent. test_docker_stack_commands.py exercises this wiring
mechanism generically with a synthetic override; these tests exercise the
actual default this PR sets, with no override, through the same kind of
stub `docker` on PATH so no real daemon or image build is reached. The stub
loads each compose file with the real `docker compose config`, as docker
itself does before `up`, `down`, `ps` and `build`, and fails when it cannot.
"""

from __future__ import annotations

import os
import shlex
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
STACK_PORT = 5410
# The value docker.mk gives DER_AGENT_SRC where no build happens: absolute and
# never a directory, so it cannot resolve to a real build context (#86, #148).
NO_BUILD_PLACEHOLDER = "/dev/null/no-build"
# The key file `stack-up C=all` requires for the default grid-signals agent.
GRID_SIGNALS_KEY = "docker/grid-signals/secrets/electricity_maps_api_key"

_OVERRIDE_KEYS = ("DERHOST_PUBLISH_HOST", "EXPECTED", "DERHOST_CHECK_BASE_URL", "C")
_MAKE_RECURSION_KEYS = ("MAKELEVEL", "MAKEFLAGS", "MFLAGS")

_DOCKER_STUB = """#!/usr/bin/env bash
set -euo pipefail
{
    printf 'DER_AGENT_SRC=%s ARGS:' "${DER_AGENT_SRC-unset}"
    printf ' %q' "$@"
    printf '\\n'
} >> "$STUB_LOG"

if [ "${1-}" = "compose" ]; then
    shift
    sub=""
    pre=()
    for arg in "$@"; do
        case "$arg" in
            up|down|ps|build|config) sub="$arg"; break ;;
        esac
        pre+=("$arg")
    done
    case "$sub" in
        config) exec "$STUB_REAL_DOCKER" compose "$@" ;;
        up|down|ps|build)
            # STUB_FAIL lists "<subcommand>:<project directory name>" pairs
            # whose call fails, after it is logged, as a daemon error would.
            where=""
            for ((i = 0; i < ${#pre[@]}; i++)); do
                if [ "${pre[$i]}" = "--project-directory" ]; then
                    where="$(basename "${pre[$((i + 1))]}")"
                fi
            done
            case " ${STUB_FAIL-} " in
                *" $sub:$where "*)
                    echo "stub: forced failure of $sub for $where" >&2
                    exit 1
                    ;;
            esac
            # Docker loads the compose file before any of these; a file it
            # cannot load (a required variable unset) fails the call here too.
            rc=0
            "$STUB_REAL_DOCKER" compose "${pre[@]}" config -q >/dev/null 2>&1 || rc=$?
            printf '%s rc=%s\\n' "$sub" "$rc" >> "$STUB_LOG.load"
            exit "$rc"
            ;;
        *)
            echo "stub: unexpected docker compose invocation: $*" >&2
            exit 1
            ;;
    esac
elif [ "${1-}" = "inspect" ]; then
    printf 'healthy\\n'
    exit 0
elif [ "${1-}" = "image" ] && [ "${2-}" = "inspect" ]; then
    exit 0
else
    echo "stub: unexpected docker invocation: $*" >&2
    exit 1
fi
"""


@pytest.fixture
def docker_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    stub_path = bin_dir / "docker"
    stub_path.write_text(_DOCKER_STUB)
    stub_path.chmod(0o755)
    real_docker = shutil.which("docker")
    assert real_docker is not None, "the real docker CLI must be on PATH to forward `compose ... config`"
    log_path = tmp_path / "stub.log"
    log_path.write_text("")
    Path(f"{log_path}.load").write_text("")
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(log_path))
    monkeypatch.setenv("STUB_REAL_DOCKER", real_docker)
    return log_path


def _run_make(
    *args: str, overrides: dict[str, str] | None = None, cwd: Path = REPO_ROOT
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    for key in (*_OVERRIDE_KEYS, "DER_AGENT_SRC", *_MAKE_RECURSION_KEYS):
        env.pop(key, None)
    if overrides:
        env.update(overrides)
    return subprocess.run(
        ["make", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def _stub_calls(log_text: str) -> list[list[str]]:
    calls = []
    for line in log_text.splitlines():
        if not line.strip():
            continue
        _, _, rest = line.partition("ARGS:")
        calls.append(shlex.split(rest))
    return calls


def _project_dirs(calls: list[list[str]], subcommand: str) -> list[str]:
    dirs = []
    for call in calls:
        if not call or call[0] != "compose" or subcommand not in call:
            continue
        idx = call.index("--project-directory")
        dirs.append(call[idx + 1])
    return dirs


def _load_results(log_path: Path) -> list[str]:
    return Path(f"{log_path}.load").read_text().splitlines()


def _agent_events(log_text: str) -> list[tuple[str, str, str, list[str]]]:
    """(subcommand, agent directory name, DER_AGENT_SRC seen, args) for every
    compose call that names an agent's own compose file or project directory."""
    events = []
    for line in log_text.splitlines():
        if "ARGS:" not in line:
            continue
        head, _, rest = line.partition(" ARGS:")
        der_agent_src = head.removeprefix("DER_AGENT_SRC=")
        call = shlex.split(rest)
        if not call or call[0] != "compose":
            continue
        sub = next((a for a in call[1:] if a in ("up", "down", "ps", "build")), None)
        if sub is None:
            continue
        if "--project-directory" in call:
            where = call[call.index("--project-directory") + 1]
        else:
            where = str(Path(call[call.index("-f") + 1]).parent)
        name = Path(where).name
        if name == "server":
            continue
        events.append((sub, name, der_agent_src, call))
    return events


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _committed_checkout(repo: Path, *archived_paths: str) -> None:
    for archived_path in archived_paths:
        (repo / archived_path).mkdir(parents=True)
        (repo / archived_path / "agent.py").write_text("# placeholder\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")


def _stack_tree(tmp_path: Path, *, with_interoperability: bool = True, with_grid_signals_key: bool = True) -> Path:
    """A copy of this repo's Makefile and docker/ beside one committed
    checkout per agent. build.sh resolves each agent as a sibling of its
    repository root, so no DER_AGENT_SRC is needed, which `C=all` requires.
    A developer's own secrets/ directories are not copied, so the key file is
    exactly what this call makes: an empty one, or none. Returns the copied
    repository root."""
    repo = tmp_path / "tree" / "der-control-fastlib"
    repo.mkdir(parents=True)
    shutil.copy(REPO_ROOT / "Makefile", repo / "Makefile")
    shutil.copytree(REPO_ROOT / "docker", repo / "docker", ignore=shutil.ignore_patterns("secrets"))
    interop_path = "src/interoperability" if with_interoperability else "elsewhere"
    _committed_checkout(repo.parent / "interoperability-service", interop_path)
    _committed_checkout(repo.parent / "realtime-control-agent", "rt_control")
    _committed_checkout(repo.parent / "grid-signals", "grid_signals_agent", "price_signal", "co2_signal")
    if with_grid_signals_key:
        key = repo / GRID_SIGNALS_KEY
        key.parent.mkdir()
        key.write_text("")
    return repo


def _require_free_stack_port() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("127.0.0.1", STACK_PORT))
    except OSError:
        pytest.skip(f"127.0.0.1:{STACK_PORT} is already held by something else on this host")
    finally:
        sock.close()


def test_stub_refuses_an_agent_compose_file_it_cannot_load(docker_stub: Path) -> None:
    # Control: the stub must fail where real docker fails. Without
    # DER_AGENT_SRC an agent's compose file does not load, so `up` exits
    # non-zero and the load log records it.
    env = dict(os.environ)
    env.pop("DER_AGENT_SRC", None)
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "derhost-x",
            "-f",
            "docker/realtime-control-agent/docker-compose.yml",
            "--project-directory",
            "docker/realtime-control-agent",
            "up",
            "-d",
            "--no-build",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert _load_results(docker_stub) == ["up rc=1"]


def test_stack_down_default_stops_all_three_agents_before_the_server(docker_stub: Path) -> None:
    result = _run_make("stack-down")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _stub_calls(docker_stub.read_text())
    dirs = _project_dirs(calls, "down")
    assert dirs == [
        "docker/interoperability-service",
        "docker/realtime-control-agent",
        "docker/grid-signals",
        "docker/server",
    ], dirs
    # Each call must have loaded: an agent compose file that cannot load makes
    # `down` fail, which the recipe's `|| true` hides, leaving the agent up.
    assert _load_results(docker_stub) == ["down rc=0"] * 4
    agent_downs = [(name, src) for sub, name, src, _ in _agent_events(docker_stub.read_text()) if sub == "down"]
    assert agent_downs == [
        ("interoperability-service", NO_BUILD_PLACEHOLDER),
        ("realtime-control-agent", NO_BUILD_PLACEHOLDER),
        ("grid-signals", NO_BUILD_PLACEHOLDER),
    ], agent_downs


def test_stack_status_default_covers_the_server_and_all_three_agents(docker_stub: Path) -> None:
    result = _run_make("stack-status")
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _stub_calls(docker_stub.read_text())
    dirs = _project_dirs(calls, "ps")
    assert dirs == [
        "docker/server",
        "docker/interoperability-service",
        "docker/realtime-control-agent",
        "docker/grid-signals",
    ], dirs
    assert _load_results(docker_stub) == ["ps rc=0"] * 4
    agent_ps = [(name, src) for sub, name, src, _ in _agent_events(docker_stub.read_text()) if sub == "ps"]
    assert agent_ps == [
        ("interoperability-service", NO_BUILD_PLACEHOLDER),
        ("realtime-control-agent", NO_BUILD_PLACEHOLDER),
        ("grid-signals", NO_BUILD_PLACEHOLDER),
    ], agent_ps


def test_stack_up_all_default_builds_and_starts_the_server_then_the_three_agents(
    docker_stub: Path, tmp_path: Path
) -> None:
    _require_free_stack_port()
    tree = _stack_tree(tmp_path)
    result = _run_make("stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = _stub_calls(docker_stub.read_text())
    dirs = _project_dirs(calls, "up")
    assert dirs == [
        "docker/server",
        "docker/interoperability-service",
        "docker/realtime-control-agent",
        "docker/grid-signals",
    ], dirs
    # Each agent is built by its own build.sh (check-clean and git archive
    # included) and then started without a build, under a placeholder
    # DER_AGENT_SRC so its compose file loads.
    events = _agent_events(docker_stub.read_text())
    assert [(sub, name) for sub, name, _, _ in events] == [
        ("build", "interoperability-service"),
        ("up", "interoperability-service"),
        ("build", "realtime-control-agent"),
        ("up", "realtime-control-agent"),
        ("build", "grid-signals"),
        ("up", "grid-signals"),
    ], events
    sibling_checkouts = {
        str(tree.parent / "interoperability-service"),
        str(tree.parent / "realtime-control-agent"),
        str(tree.parent / "grid-signals"),
    }
    for sub, _, der_agent_src, call in events:
        if sub == "build":
            assert der_agent_src != NO_BUILD_PLACEHOLDER and der_agent_src not in sibling_checkouts, der_agent_src
        else:
            assert der_agent_src == NO_BUILD_PLACEHOLDER, der_agent_src
            assert "--no-build" in call and "--build" not in call, call
    assert set(_load_results(docker_stub)) == {"build rc=0", "up rc=0"}


def test_stack_up_all_stops_at_the_first_failing_agent(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree = _stack_tree(tmp_path, with_interoperability=False)
    result = _run_make("stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Error: build.sh failed for interoperability-service" in result.stderr, result.stderr
    events = _agent_events(docker_stub.read_text())
    assert [name for _, name, _, _ in events if name == "realtime-control-agent"] == [], events
    assert [sub for sub, name, _, _ in events if name == "interoperability-service"] == [], events


def test_stack_up_all_stops_when_the_first_agent_fails_to_start(
    docker_stub: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _require_free_stack_port()
    tree = _stack_tree(tmp_path)
    monkeypatch.setenv("STUB_FAIL", "up:interoperability-service")
    result = _run_make("stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Error: starting interoperability-service failed" in result.stderr, result.stderr
    events = _agent_events(docker_stub.read_text())
    assert [(sub, name) for sub, name, _, _ in events] == [
        ("build", "interoperability-service"),
        ("up", "interoperability-service"),
    ], events


def test_stack_up_all_refuses_an_exported_der_agent_src_before_starting_anything(
    docker_stub: Path, tmp_path: Path
) -> None:
    result = _run_make("stack-up", overrides={"C": "all", "DER_AGENT_SRC": str(tmp_path)})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "DER_AGENT_SRC is set" in result.stderr, result.stderr
    assert "build.sh resolves each agent's checkout itself" in result.stderr, result.stderr
    # Not even the preflight's `compose config` ran.
    assert docker_stub.read_text() == ""


def test_stack_up_all_refuses_an_exported_build_overlay_before_starting_anything(
    docker_stub: Path, tmp_path: Path
) -> None:
    # build.sh would tag :smoke while stack-up starts the base file's :local.
    overlay = REPO_ROOT / "docker" / "realtime-control-agent" / "compose.smoke.yml"
    result = _run_make("stack-up", overrides={"C": "all", "DERHOST_BUILD_OVERLAY": str(overlay)})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "DERHOST_BUILD_OVERLAY is set" in result.stderr, result.stderr
    assert "make stack-smoke sets it for its own builds" in result.stderr, result.stderr
    assert docker_stub.read_text() == ""


def test_stack_up_server_ignores_an_exported_build_overlay(docker_stub: Path, tmp_path: Path) -> None:
    # Control for the refusal above: only C=all builds agents, so only C=all refuses.
    _require_free_stack_port()
    overlay = REPO_ROOT / "docker" / "realtime-control-agent" / "compose.smoke.yml"
    result = _run_make("stack-up", overrides={"C": "server", "DERHOST_BUILD_OVERLAY": str(overlay)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DERHOST_BUILD_OVERLAY is set" not in result.stderr, result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "up") == ["docker/server"]


def test_stack_up_server_ignores_an_exported_der_agent_src(docker_stub: Path, tmp_path: Path) -> None:
    # Control for the refusal above: only C=all refuses, since only C=all
    # builds agents.
    _require_free_stack_port()
    result = _run_make("stack-up", overrides={"C": "server", "DER_AGENT_SRC": str(tmp_path)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DER_AGENT_SRC is set" not in result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "up") == ["docker/server"]


def test_stack_down_carries_on_past_a_failing_agent_then_exits_non_zero(
    docker_stub: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STUB_FAIL", "down:interoperability-service")
    result = _run_make("stack-down")
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Error: down failed for: interoperability-service" in result.stderr, result.stderr
    assert "realtime-control-agent" not in result.stderr, result.stderr
    # The failing agent does not stop the other agents or the server.
    dirs = _project_dirs(_stub_calls(docker_stub.read_text()), "down")
    assert dirs == [
        "docker/interoperability-service",
        "docker/realtime-control-agent",
        "docker/grid-signals",
        "docker/server",
    ], dirs


def test_stack_down_names_every_agent_whose_down_failed(docker_stub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STUB_FAIL", "down:interoperability-service down:realtime-control-agent")
    result = _run_make("stack-down")
    assert result.returncode != 0, result.stdout + result.stderr
    assert "Error: down failed for: interoperability-service realtime-control-agent" in result.stderr, result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "down")[-1] == "docker/server"


def test_stack_down_still_ignores_a_failing_server_down(docker_stub: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STUB_FAIL", "down:server")
    result = _run_make("stack-down")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Warning: server down failed (ignored)" in result.stderr, result.stderr


# --- stack-up C=all refuses an agent whose declared secret file is absent. ---

SECRET_AGENT = "secret-agent"
SECRET_NAME = "marker_key"
_SECRET_COMPOSE = f"""services:
  agent:
    image: example.invalid/{SECRET_AGENT}:local
    secrets:
      - {SECRET_NAME}
secrets:
  {SECRET_NAME}:
    file: ./secrets/{SECRET_NAME}
"""


_TWO_SECRET_COMPOSE = f"""services:
  agent:
    image: example.invalid/{SECRET_AGENT}:local
    secrets:
      - a_present_key
      - {SECRET_NAME}
secrets:
  a_present_key:
    file: ./secrets/a_present_key
  {SECRET_NAME}:
    file: ./secrets/{SECRET_NAME}
"""


def _secret_agent_tree(tmp_path: Path) -> tuple[Path, Path]:
    """A copied repo root holding one fixture agent that declares a compose
    secret; returns the root and the path the secret's file would sit at."""
    tree = _stack_tree(tmp_path)
    agent = tree / "docker" / SECRET_AGENT
    (agent / "secrets").mkdir(parents=True)
    (agent / "docker-compose.yml").write_text(_SECRET_COMPOSE)
    (agent / "build.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    return tree, agent / "secrets" / SECRET_NAME


def _build_and_up_calls(log_text: str) -> list[list[str]]:
    return [c for c in _stub_calls(log_text) if c and c[0] == "compose" and ("up" in c or "build" in c)]


def _assert_refused_before_anything_starts(result: subprocess.CompletedProcess[str], log: Path) -> None:
    assert result.returncode != 0, result.stdout + result.stderr
    # The path is printed relative to the repo root, never absolute.
    expected = f"Error: secret file docker/{SECRET_AGENT}/secrets/{SECRET_NAME} is missing or not a regular file"
    assert expected in result.stderr, result.stderr
    # Neither the server's `up` nor any agent `build` or `up` ran.
    assert _build_and_up_calls(log.read_text()) == [], log.read_text()


def test_stack_up_all_refuses_a_missing_secret_file_before_starting_anything(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree, _ = _secret_agent_tree(tmp_path)
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    _assert_refused_before_anything_starts(result, docker_stub)


def test_stack_up_all_refuses_when_only_the_second_declared_secret_is_missing(
    docker_stub: Path, tmp_path: Path
) -> None:
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    present = secret.parent / "a_present_key"
    present.write_text("")
    # Compose lists secrets by name, so the present one is checked before the missing one.
    (secret.parent.parent / "docker-compose.yml").write_text(_TWO_SECRET_COMPOSE)
    assert present.is_file() and not secret.exists()
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    _assert_refused_before_anything_starts(result, docker_stub)
    assert "a_present_key" not in result.stderr, result.stderr


def test_stack_up_all_refuses_an_agent_whose_compose_config_fails(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    (secret.parent.parent / "docker-compose.yml").unlink()
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "docker compose config failed" in result.stderr, result.stderr
    assert _build_and_up_calls(docker_stub.read_text()) == [], docker_stub.read_text()


def test_stack_up_all_refuses_a_directory_at_the_secret_path(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    secret.mkdir()
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    _assert_refused_before_anything_starts(result, docker_stub)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 000 file, so the refusal cannot be provoked")
def test_stack_up_all_refuses_an_unreadable_secret_file(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    secret.write_text("")
    secret.chmod(0o000)
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = (
        f"Error: secret file docker/{SECRET_AGENT}/secrets/{SECRET_NAME} is not readable by the user running make; "
        "grant that user read access to it and search access to its directories"
    )
    assert expected in result.stderr, result.stderr
    assert "container user" not in result.stderr, result.stderr
    assert _build_and_up_calls(docker_stub.read_text()) == [], docker_stub.read_text()


@pytest.mark.skipif(os.geteuid() == 0, reason="root searches a mode 000 directory, so the refusal cannot be provoked")
def test_stack_up_all_reports_a_key_in_an_unsearchable_directory_as_unreadable(
    docker_stub: Path, tmp_path: Path
) -> None:
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    secret.write_text("")
    secrets_dir = secret.parent
    secrets_dir.chmod(0o000)
    try:
        result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    finally:
        secrets_dir.chmod(0o755)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = f"Error: secret file docker/{SECRET_AGENT}/secrets/{SECRET_NAME} is not readable"
    assert expected in result.stderr, result.stderr
    assert "missing" not in result.stderr, result.stderr
    assert _build_and_up_calls(docker_stub.read_text()) == [], docker_stub.read_text()


def test_stack_up_all_accepts_an_empty_secret_file(docker_stub: Path, tmp_path: Path) -> None:
    # Control: an empty file is the explicit "no key" choice, so the refusal
    # above is about absence, not about the secret being declared.
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    secret.write_text("")
    assert secret.stat().st_size == 0
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "up") == ["docker/server", f"docker/{SECRET_AGENT}"]


def test_stack_up_server_ignores_a_missing_secret_file(docker_stub: Path, tmp_path: Path) -> None:
    # Control: only C=all starts agents, so only C=all checks their secrets.
    _require_free_stack_port()
    tree, secret = _secret_agent_tree(tmp_path)
    assert not secret.exists()
    result = _run_make(f"AGENT_DIRS={SECRET_AGENT}", "stack-up", overrides={"C": "server"}, cwd=tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "up") == ["docker/server"]


# --- The real default's grid-signals key file (#162). ------------------------


def test_stack_up_all_default_refuses_without_the_grid_signals_key_file(docker_stub: Path, tmp_path: Path) -> None:
    _require_free_stack_port()
    tree = _stack_tree(tmp_path, with_grid_signals_key=False)
    assert not (tree / GRID_SIGNALS_KEY).exists()
    result = _run_make("stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode != 0, result.stdout + result.stderr
    expected = f"Error: secret file {GRID_SIGNALS_KEY} is missing or not a regular file"
    assert expected in result.stderr, result.stderr
    # Neither the server's `up` nor any agent `build` or `up` ran.
    assert _build_and_up_calls(docker_stub.read_text()) == [], docker_stub.read_text()


def test_stack_up_all_default_starts_the_server_then_three_agents_with_an_empty_key_file(
    docker_stub: Path, tmp_path: Path
) -> None:
    # Control for the refusal above: an empty file is the "no key" choice.
    _require_free_stack_port()
    tree = _stack_tree(tmp_path)
    assert (tree / GRID_SIGNALS_KEY).stat().st_size == 0
    result = _run_make("stack-up", overrides={"C": "all"}, cwd=tree)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _project_dirs(_stub_calls(docker_stub.read_text()), "up") == [
        "docker/server",
        "docker/interoperability-service",
        "docker/realtime-control-agent",
        "docker/grid-signals",
    ]
