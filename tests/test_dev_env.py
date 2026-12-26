"""Tests for the local dev environment (dev/env.sh, dev/docker-compose.yml, dev/setup-ha.py)."""

import importlib.util
import json
import os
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
            "name": None,
            "username": "admin",
            "password": "secret",
        },
        {
            "host": "192.168.1.2",
            "name": None,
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
            if source.startswith("${"):  # ${VAR:-default}: check the default
                source = volume[volume.index(":-") + 2 : volume.index("}")]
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


def _router(host, name=None):
    return {"host": host, "name": name, "username": "hass", "password": "pw"}


def test_preflight_skips_unreachable_and_names_by_hostname(setup_ha):
    """A typo'd router is reported and skipped; the rest are kept."""
    answers = {
        "192.168.13.1": (True, "main-router"),
        "192.168.2.7": (False, "http://192.168.2.7/ubus: timed out"),
        "192.168.13.2": (True, ""),  # ACL hides system.board
    }
    result = setup_ha.preflight_routers(
        [_router("192.168.13.1"), _router("192.168.2.7"), _router("192.168.13.2")],
        probe=lambda host, user, pw: answers[host],
    )
    assert [(r["host"], r["name"]) for r in result] == [
        ("192.168.13.1", "main-router"),
        ("192.168.13.2", "Router 192.168.13.2"),
    ]


def test_preflight_keeps_given_names_and_dedupes(setup_ha):
    result = setup_ha.preflight_routers(
        [_router("10.0.0.1"), _router("10.0.0.2"), _router("routers:18001", "Main Router")],
        probe=lambda host, user, pw: (True, "OpenWrt"),
    )
    assert [r["name"] for r in result] == [
        "OpenWrt (10.0.0.1)",
        "OpenWrt (10.0.0.2)",
        "Main Router",
    ]


@pytest.fixture
def mock_router_port(socket_enabled):
    """Run the mock routers in a background thread; yield the first router's port."""
    import asyncio
    import socket
    import sys
    import threading

    sys.path.insert(0, str(DEV_DIR))
    try:
        import mock_ubus_server  # pylint: disable=import-outside-toplevel
    finally:
        sys.path.remove(str(DEV_DIR))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base_port = sock.getsockname()[1]
    manager = mock_ubus_server.MockUbusServerManager(
        str(DEV_DIR / "scenarios" / "default.json"), base_port
    )
    loop = asyncio.new_event_loop()
    started = threading.Event()

    def run():
        asyncio.set_event_loop(loop)
        loop.run_until_complete(manager.start())
        started.set()
        loop.run_forever()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    assert started.wait(10)
    yield base_port
    asyncio.run_coroutine_threadsafe(manager.stop(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    thread.join(10)


def test_probe_router_against_mock(setup_ha, mock_router_port):
    """probe_router logs in over ubus and reads the hostname from system.board."""
    ok, hostname = setup_ha.probe_router(f"127.0.0.1:{mock_router_port}", "hass", "any")
    assert ok
    assert hostname

    ok, reason = setup_ha.probe_router("127.0.0.1:1", "hass", "any")
    assert not ok
    assert "127.0.0.1:1" in reason


def test_sidebar_dashboard_has_every_card(setup_ha):
    """HA needs a hyphen in a dashboard URL path; the dashboard holds all cards."""
    assert "-" in setup_ha.DASHBOARD_URL_PATH
    cards_js = (
        DEV_DIR.parent / "custom_components" / "wrtmanager" / "www" / "wrtmanager-cards.js"
    ).read_text()
    for card in setup_ha.DASHBOARD_CONFIG["views"][0]["cards"]:
        assert card["type"].removeprefix("custom:") in cards_js


def _fake_runtime(bin_dir, name, info_ok):
    """A docker/podman stand-in: `info` succeeds or fails, other calls are logged."""
    script = bin_dir / name
    script.write_text(
        "#!/bin/sh\n"
        f'if [ "$1" = info ]; then exit {0 if info_ok else 1}; fi\n'
        f'echo "{name} $*" >> "{bin_dir}/calls.log"\n'
    )
    script.chmod(0o755)


def _run_env_sh(bin_dir, *args):
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(bin_dir)}
    return subprocess.run(
        ["bash", str(DEV_DIR / "env.sh"), *args],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def test_env_sh_uses_podman_when_docker_daemon_is_stopped(tmp_path):
    """A Docker CLI whose daemon isn't running must not be picked."""
    _fake_runtime(tmp_path, "docker", info_ok=False)
    _fake_runtime(tmp_path, "podman", info_ok=True)

    _run_env_sh(tmp_path, "status")

    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert calls
    assert all(call.startswith("podman compose") for call in calls)


def test_env_sh_prefers_running_docker(tmp_path):
    _fake_runtime(tmp_path, "docker", info_ok=True)
    _fake_runtime(tmp_path, "podman", info_ok=True)

    _run_env_sh(tmp_path, "status")

    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert calls
    assert all(call.startswith("docker compose") for call in calls)


def test_env_sh_explains_when_nothing_is_running(tmp_path):
    _fake_runtime(tmp_path, "docker", info_ok=False)
    _fake_runtime(tmp_path, "podman", info_ok=False)

    result = _run_env_sh(tmp_path, "status")

    assert result.returncode == 1
    assert "podman machine start" in result.stderr


@pytest.fixture(scope="module")
def edit_router_e2e():
    path = DEV_DIR.parent / "tests" / "e2e" / "test_e2e_edit_router.py"
    spec = importlib.util.spec_from_file_location("e2e_edit_router", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("host", "alt"),
    [
        ("routers:18001", "mock-routers:18001"),
        ("mock-routers:18002", "routers:18002"),
        ("127.0.0.1:18001", "localhost:18001"),
        ("localhost", "127.0.0.1"),
    ],
)
def test_edit_router_e2e_finds_alt_host_for_mocks(edit_router_e2e, monkeypatch, host, alt):
    """Against dev/env.sh mocks the edit-router E2E test runs without setup."""
    monkeypatch.delenv("E2E_EDIT_ROUTER_HOST", raising=False)
    assert edit_router_e2e._alt_host(host) == alt


def test_e2e_tests_allow_ipv6_loopback():
    """On macOS localhost may resolve to ::1; the E2E tests must allow it."""
    for name in ("test_e2e_edit_router.py", "test_entities.py"):
        text = (DEV_DIR.parent / "tests" / "e2e" / name).read_text()
        assert '"::1"' in text, name


# --- dev/env.sh upgrade-test (dev/upgrade_check.py) ---------------------------


@pytest.fixture(scope="module")
def upgrade_check():
    spec = importlib.util.spec_from_file_location("upgrade_check", DEV_DIR / "upgrade_check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _entity(entity_id, device="dev1", state="on", restored=False):
    return {
        "entity_id": entity_id,
        "device_id": device,
        "disabled_by": None,
        "state": state,
        "restored": restored,
    }


def _snapshot(entities, resources=("/wrtmanager/wrtmanager-cards.js?v=1.1.0",)):
    return {
        "entities": entities,
        "devices": {
            "dev1": {
                "identifiers": [["wrtmanager", "routers:18001"]],
                "name": "Main",
                "area_id": "a",
            }
        },
        "resources": list(resources),
    }


def test_upgrade_check_passes_clean_upgrade(upgrade_check):
    before = _snapshot(
        {
            "wrtmanager_main_memory_usage": _entity("sensor.main_memory_usage"),
            "wrtmanager_main_temperature": _entity("sensor.main_temperature", state="unavailable"),
        },
        resources=["/wrtmanager/wrtmanager-cards.js?v=1.1.0-rc.1"],
    )
    after = _snapshot(
        {
            "wrtmanager_main_memory_usage": _entity("sensor.main_memory_usage"),
            "wrtmanager_main_uptime": _entity("sensor.main_uptime"),
        }
    )
    log = "WARNING [homeassistant.loader] wrtmanager has not been tested by Home Assistant"

    problems, notes = upgrade_check.compare(before, after, log, "1.1.0")

    assert problems == []
    assert any("temperature" in n for n in notes)
    assert any("sensor.main_uptime" in n for n in notes)


def test_upgrade_check_reports_breakage(upgrade_check):
    before = _snapshot(
        {
            "wrtmanager_main_memory_usage": _entity("sensor.main_memory_usage"),
            "wrtmanager_main_load": _entity("sensor.main_load"),
            "wrtmanager_aa_presence": _entity("binary_sensor.aa_presence"),
            "wrtmanager_main_cpu": _entity("sensor.main_cpu"),
        }
    )
    after = _snapshot(
        {
            "wrtmanager_main_memory_usage": _entity("sensor.main_memory_usage_2"),
            "wrtmanager_aa_presence": _entity("binary_sensor.aa_presence", restored=True),
            "wrtmanager_main_cpu": _entity("sensor.main_cpu", device="dev2"),
        },
        resources=["/wrtmanager/wrtmanager-cards.js?v=1.1.0-rc.1"],
    )
    after["devices"] = {}
    log = (
        "2026-12-11 ERROR (MainThread) [custom_components.wrtmanager.coordinator] boom\n"
        "2026-12-11 ERROR (MainThread) [homeassistant.components.other] not ours\n"
    )

    problems, _ = upgrade_check.compare(before, after, log, "1.1.0")
    text = "\n".join(problems)

    assert "entity_id changed: sensor.main_memory_usage -> sensor.main_memory_usage_2" in text
    assert "entity lost: sensor.main_load" in text
    assert "binary_sensor.aa_presence is no longer provided" in text
    assert "sensor.main_cpu moved to another device" in text
    assert "device lost: Main" in text
    assert "Lovelace resource" in text
    assert "boom" in text and "not ours" not in text


def test_upgrade_check_static_scenario_drops_timed_events(upgrade_check, tmp_path):
    out = tmp_path / "scenario.json"
    upgrade_check.static_scenario(str(DEV_DIR / "scenarios" / "default.json"), str(out))
    scenario = json.loads(out.read_text())
    assert scenario["time_events"] == []
    assert scenario["routers"]


def test_env_sh_upgrade_test_needs_fresh_state(tmp_path):
    """upgrade-test refuses to run over an existing HA (it would mix versions)."""
    dev = tmp_path / "dev"
    dev.mkdir()
    (dev / "env.sh").write_text((DEV_DIR / "env.sh").read_text())
    (dev / ".state" / "ha-config").mkdir(parents=True)
    result = subprocess.run(
        ["bash", str(dev / "env.sh"), "upgrade-test", "v1.0.1"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin", "COMPOSE": "false"},
        check=False,
    )
    assert result.returncode == 1
    assert "dev/env.sh reset" in result.stderr


def test_venv_removes_replaced_test_package_before_install(tmp_path):
    """The old and new Home Assistant pytest plugins clash if both are installed."""
    calls = tmp_path / "calls"
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n')
    fake_uv.chmod(0o755)

    subprocess.run(
        ["bash", str(DEV_DIR / "env.sh"), "venv"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "COMPOSE": "docker compose"},
        check=True,
        capture_output=True,
    )

    create, uninstall, install = calls.read_text().splitlines()
    assert create.startswith("venv ")
    assert uninstall.startswith("pip uninstall ")
    assert uninstall.endswith(" pytest-homeassistant-custom-component")
    assert install.startswith("pip install ")
