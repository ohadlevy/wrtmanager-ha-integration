"""Tests for the local dev environment (dev/env.sh, dev/docker-compose.yml, dev/setup-ha.py)."""

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest
import yaml

DEV_DIR = Path(__file__).parent.parent / "dev"


@pytest.fixture(scope="module")
def setup_ha():
    spec = importlib.util.spec_from_file_location("setup_ha", DEV_DIR / "setup-ha.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def compose():
    return yaml.safe_load((DEV_DIR / "docker-compose.yml").read_text())


def test_real_router_hosts_use_given_credentials(setup_ha):
    configs = setup_ha.resolve_router_configs(
        router_hosts="192.168.1.1, 192.168.1.2,",
        mock_port_file="/does/not/matter.json",
        username="admin",
        password="secret",
    )
    assert configs == [
        {
            "host": "192.168.1.1",
            "name": "Router 192.168.1.1",
            "username": "admin",
            "password": "secret",
        },
        {
            "host": "192.168.1.2",
            "name": "Router 192.168.1.2",
            "username": "admin",
            "password": "secret",
        },
    ]


def test_mock_port_file_routers(setup_ha, tmp_path):
    routers = [
        {"host": "routers:18001", "name": "Main Router", "username": "hass", "password": "x"}
    ]
    port_file = tmp_path / "routers.json"
    port_file.write_text(json.dumps({"ports": {"router1": 18001}, "routers": routers}))

    assert setup_ha.resolve_router_configs(None, str(port_file)) == routers


def test_missing_port_file_gives_no_routers(setup_ha, tmp_path):
    assert setup_ha.resolve_router_configs(None, str(tmp_path / "missing.json")) == []
    assert setup_ha.resolve_router_configs(None, None) == []


def test_waits_for_port_file(setup_ha, tmp_path, monkeypatch):
    """The mock server writes its port file after startup; setup waits for it."""
    port_file = tmp_path / "routers.json"
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        port_file.write_text(json.dumps({"routers": [{"host": "routers:18001"}]}))

    monkeypatch.setattr(setup_ha.time, "sleep", fake_sleep)
    configs = setup_ha.resolve_router_configs(None, str(port_file), wait_timeout=30)

    assert configs == [{"host": "routers:18001"}]
    assert sleeps == [1]


def test_compose_mounts_existing_paths(compose):
    """Every bind-mounted repo path in the compose file must exist."""
    for service in compose["services"].values():
        for volume in service.get("volumes", []):
            source = volume.split(":")[0]
            if source.startswith("./.state"):
                continue  # created at runtime, gitignored
            assert (DEV_DIR / source).exists(), f"{source} missing"


def test_compose_mock_routers_are_optional(compose):
    """Real-router mode turns the mock profile off; setup must not require it."""
    services = compose["services"]
    assert services["routers"]["profiles"] == ["mock"]
    assert "profiles" not in services["homeassistant"]
    assert "profiles" not in services["setup"]
    # `depends_on: {required: false}` breaks Compose < 2.20 (e.g. Podman
    # Desktop's bundled provider); setup waits for HA and the mocks itself.
    assert "depends_on" not in services["setup"]


def test_compose_setup_reaches_ha_and_mocks(compose):
    services = compose["services"]
    setup_cmd = services["setup"]["command"]
    assert setup_cmd[setup_cmd.index("--ha-url") + 1] == "http://homeassistant:8123"
    assert setup_cmd[setup_cmd.index("--token-file") + 1] == "/state/token"
    routers_cmd = services["routers"]["command"]
    assert routers_cmd[routers_cmd.index("--port-file") + 1] == "/state/routers.json"
    assert setup_cmd[setup_cmd.index("--mock-port-file") + 1] == "/state/routers.json"


def test_ha_version_defaults_to_stable_and_is_overridable(compose):
    """Dev HA tracks the latest stable release; HA_VERSION pins another one."""
    image = compose["services"]["homeassistant"]["image"]
    assert image.endswith(":${HA_VERSION:-stable}")
    # The mock routers and setup job run on the same image.
    assert compose["services"]["routers"]["image"] == image
    assert compose["services"]["setup"]["image"] == image


def test_env_sh_is_valid_bash():
    subprocess.run(["bash", "-n", str(DEV_DIR / "env.sh")], check=True)


def test_env_sh_rejects_mode_switch_without_reset(tmp_path):
    """Switching between mock and real routers needs a reset first."""
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "env.sh").write_text((DEV_DIR / "env.sh").read_text())
    (dev / ".state").mkdir()
    (dev / ".state" / "mode").write_text("mock\n")

    result = subprocess.run(
        ["bash", str(dev / "env.sh"), "up", "--real", "192.168.1.1"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "COMPOSE": "false"},
        check=False,
    )
    assert result.returncode == 1
    assert "dev/env.sh reset" in result.stderr
