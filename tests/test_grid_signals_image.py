"""Static content checks for docker/grid-signals (#161).

test_docker_layout.py's generic rules cover compose hardening; these cover what
is specific to this agent: no checkout config file in the image, no key in the
baked config, the identity, and the key arriving only as a compose secret. Each
check is run against a violating fixture too, so a pass is not a check that
could never fail.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = REPO_ROOT / "docker" / "grid-signals"
PACKAGES = ("grid_signals_agent", "price_signal", "co2_signal")
SECRET = "electricity_maps_api_key"
SERVICE = "derhost-grid-signals"

_COPY_FROM = re.compile(r"^COPY --from=agent_src --chown=root:root (\S+) \./(\S+)$")


def _dockerfile() -> str:
    return (AGENT_DIR / "Dockerfile").read_text(encoding="utf-8")


def check_copies_exactly_the_packages(text: str) -> None:
    copied = []
    for line in text.splitlines():
        if "--from=agent_src" not in line:
            continue
        match = _COPY_FROM.match(line.strip())
        if not match or match.group(1) != match.group(2):
            raise AssertionError(f"unexpected COPY --from=agent_src line: {line!r}")
        copied.append(match.group(1))
    if sorted(copied) != sorted(PACKAGES):
        raise AssertionError(f"copies {sorted(copied)}, want {sorted(PACKAGES)}")


def check_no_checkout_config_copied(text: str) -> None:
    # Only the key-free example may be copied from the build directory; the
    # checkout's own `config` and `config_example` carry a key field.
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("COPY "):
            continue
        if "--from=agent_src" in stripped:
            continue
        if (
            stripped != "COPY --chown=root:root config.example.json ./config.json"
            and "requirements.txt" not in stripped
        ):
            raise AssertionError(f"unexpected COPY line: {line!r}")


def test_dockerfile_copies_exactly_the_three_packages() -> None:
    check_copies_exactly_the_packages(_dockerfile())
    assert len(PACKAGES) == 3


def test_dockerfile_copies_no_checkout_config_file() -> None:
    check_no_checkout_config_copied(_dockerfile())


def test_copy_checks_fixtures_fail() -> None:
    # Controls: a whole-context copy, a missing package, and a config copy each trip a check.
    with pytest.raises(AssertionError, match="unexpected COPY --from=agent_src"):
        check_copies_exactly_the_packages("COPY --from=agent_src . ./\n")
    with pytest.raises(AssertionError, match="copies"):
        check_copies_exactly_the_packages(
            "COPY --from=agent_src --chown=root:root grid_signals_agent ./grid_signals_agent\n"
        )
    with pytest.raises(AssertionError, match="unexpected COPY line"):
        check_no_checkout_config_copied("COPY --chown=root:root config_example ./config.json\n")
    with pytest.raises(AssertionError, match="unexpected COPY line"):
        check_no_checkout_config_copied("COPY --chown=root:root config ./config\n")


def _config() -> dict[str, Any]:
    return json.loads((AGENT_DIR / "config.example.json").read_text(encoding="utf-8"))


def test_dockerfile_bakes_the_example_config_as_config_json() -> None:
    text = _dockerfile()
    assert "COPY --chown=root:root config.example.json ./config.json" in text, text
    assert '"--config", "config.json"' in text, text


def test_baked_config_has_no_api_key_field_at_any_depth() -> None:
    raw = (AGENT_DIR / "config.example.json").read_text(encoding="utf-8")
    assert "API_key" not in raw, raw
    assert "api_key" not in raw.lower(), raw


def test_baked_config_keeps_the_settings_the_agent_needs() -> None:
    config = _config()
    signals = config["type_of_grid_service_signals"]
    assert config["campus"] == "PNNL"
    assert signals["price"]["type_of_price_signal"] == "TOU"
    assert signals["price"]["TOU_pricing"]["pricing"] == {"off-peak": 0.13246, "mid-peak": 0.15878, "on-peak": 0.19598}
    # CO2 is configured but carries no key, so it stays off until a key file is mounted.
    assert signals["co2"]["API_information"] == {"zone": "US-CAL-BANC"}


def test_dockerfile_cmd_identity_is_der_grid_signals() -> None:
    text = _dockerfile()
    cmd = [line for line in text.splitlines() if line.startswith("CMD [")]
    assert len(cmd) == 1, cmd
    argv = json.loads(cmd[0].removeprefix("CMD "))
    assert argv[argv.index("--identity") + 1] == "der.grid_signals", argv
    assert argv[argv.index("--module") + 1] == "grid_signals_agent.agent", argv


def _requirement_names(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def test_requirements_are_exactly_pandas_numpy_requests() -> None:
    names = _requirement_names((AGENT_DIR / "requirements.txt").read_text(encoding="utf-8"))
    assert sorted(names) == ["numpy", "pandas", "requests"], names


def test_requirement_names_fixture_sees_volttron() -> None:
    # Control: the uncommented-line reader reports a package that is really listed.
    assert _requirement_names("# volttron is excluded\nvolttron>=11\npandas\n") == ["volttron>=11", "pandas"]


def test_dockerfile_never_installs_the_agent_package_or_volttron() -> None:
    installs = [line for line in _dockerfile().splitlines() if "pip install" in line]
    assert [line.strip().rstrip("\\").strip() for line in installs] == [
        "RUN /app/.venv/bin/pip install -r requirements.txt"
    ]
    code = "\n".join(line for line in _dockerfile().splitlines() if not line.strip().startswith("#"))
    assert "volttron" not in code, code


def test_dockerfile_stamps_the_revision_label() -> None:
    lines = [line.strip() for line in _dockerfile().splitlines()]
    label = "LABEL org.opencontainers.image.revision=${AGENT_REVISION}"
    assert label in lines
    assert "ARG AGENT_REVISION=unknown" in lines[: lines.index(label)]


def test_the_key_reaches_the_service_only_as_the_declared_secret() -> None:
    compose = yaml.safe_load((AGENT_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"][SERVICE]
    assert service["secrets"] == [SECRET]
    assert compose["secrets"] == {SECRET: {"file": f"./secrets/{SECRET}"}}
    assert service["environment"]["ELECTRICITY_MAPS_API_KEY_FILE"] == f"/run/secrets/{SECRET}"
    # No other environment value may carry the key or name an env_file.
    assert "env_file" not in service
    assert [k for k in service["environment"] if "KEY" in k.upper()] == ["ELECTRICITY_MAPS_API_KEY_FILE"]


def test_the_smoke_overlay_names_the_committed_empty_file() -> None:
    overlay = yaml.safe_load((AGENT_DIR / "compose.smoke.yml").read_text(encoding="utf-8"))
    assert overlay["secrets"] == {SECRET: {"file": f"./smoke/{SECRET}"}}
    committed = AGENT_DIR / "smoke" / SECRET
    assert committed.is_file()
    assert committed.stat().st_size == 0


def test_the_secrets_directory_is_gitignored() -> None:
    ignore = (REPO_ROOT / "docker" / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "secrets/" in ignore
