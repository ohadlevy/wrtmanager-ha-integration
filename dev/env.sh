#!/usr/bin/env bash
# Local Home Assistant test environment for wrtmanager (Docker Compose).
#
#   dev/env.sh up                      HA + 3 mock OpenWrt routers
#   dev/env.sh up --real 192.168.1.1   HA + your real router(s), no mocks
#   dev/env.sh restart                 restart HA to load code changes
#   dev/env.sh update                  pull the newest HA image and restart on it
#   dev/env.sh logs [service]          follow logs (default: homeassistant)
#   dev/env.sh status                  URL, login, token, containers
#   dev/env.sh down                    stop everything (state kept)
#   dev/env.sh venv                    create .venv for unit/E2E tests (Python 3.14)
#   dev/env.sh e2e [pytest args]       run the E2E tests against this environment
#   dev/env.sh reset                   stop and delete all HA state
#   dev/env.sh upgrade-test [TAG]      install release TAG (default: newest tag),
#                                      upgrade to this checkout, check nothing broke
#
# Options for `up`:
#   --real HOSTS     comma-separated router hosts; prompts for the password
#                    (or set ROUTER_PASSWORD; ROUTER_USERNAME defaults to hass)
#   --port PORT      HA port on this machine (default 8123, or HA_PORT)
#   --scenario FILE  mock scenario, relative to dev/ (default scenarios/default.json)
#
# Works with Docker Desktop or Podman Desktop on macOS, and Docker or Podman
# on Linux. Podman is used when Docker isn't installed (or set
# COMPOSE="podman compose"). Bash 3.2 compatible.

set -euo pipefail

DEV_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STATE_DIR="$DEV_DIR/.state"
COMPOSE_FILE="$DEV_DIR/docker-compose.yml"
# Docker if its daemon is running, else Podman (e.g. Podman Desktop on
# macOS). A Docker CLI with a stopped daemon doesn't count.
if [[ -z "${COMPOSE:-}" ]]; then
    if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
        COMPOSE="docker compose"
    elif command -v podman >/dev/null 2>&1 && podman info >/dev/null 2>&1; then
        COMPOSE="podman compose"
    else
        echo "Neither Docker nor Podman is running." >&2
        echo "Start Docker Desktop, or run 'podman machine start' for Podman." >&2
        exit 1
    fi
fi
read -r -a COMPOSE_CMD <<< "$COMPOSE"
# The container CLI behind it, used to read the setup job's exit code.
RUNTIME=docker
case "$COMPOSE" in *podman*) RUNTIME=podman ;; esac

export HA_PORT="${HA_PORT:-8123}"

# The mock routers live in the "mock" profile; real-router mode turns it off.
# (A --profile flag rather than COMPOSE_PROFILES, which not every provider reads.)
PROFILE_FLAG="--profile mock"

export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-wrtmanager-dev}"

compose() {
    # shellcheck disable=SC2086
    "${COMPOSE_CMD[@]}" -p "$COMPOSE_PROJECT_NAME" -f "$COMPOSE_FILE" $PROFILE_FLAG "$@"
}

usage() {
    sed -n '2,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

print_status() {
    local mode="mock"
    [[ -f "$STATE_DIR/mode" ]] && mode="$(cat "$STATE_DIR/mode")"
    echo ""
    echo "Home Assistant: http://localhost:$HA_PORT  (login: wrt / wrt-test-123)"
    echo "Dashboard:      http://localhost:$HA_PORT/wrt-manager  (WrtManager in the sidebar)"
    echo "Routers:        $mode"
    if [[ -f "$STATE_DIR/token" ]]; then
        echo "API token:      $STATE_DIR/token"
        echo ""
        echo "E2E tests:      dev/env.sh e2e"
    fi
}

# Run the one-shot setup job in the foreground. --no-deps because it waits for
# HA and the mocks itself. The exit code comes from `docker/podman inspect`,
# since `compose wait`, `ps --format` and even `run`'s own exit code differ
# between docker compose, old docker-compose and podman-compose.
run_setup() {
    local name="${COMPOSE_PROJECT_NAME}-setup-run" rc=0 status
    "$RUNTIME" rm -f "$name" >/dev/null 2>&1 || true
    compose run --no-deps --name "$name" setup || rc=$?
    status="$("$RUNTIME" inspect -f '{{.State.ExitCode}}' "$name" 2>/dev/null || echo "$rc")"
    "$RUNTIME" rm -f "$name" >/dev/null 2>&1 || true
    [[ "$status" == "0" ]]
}

cmd_up() {
    local real_hosts="" scenario=""
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --real) real_hosts="${2:?--real needs a host list}"; shift 2 ;;
            --port) HA_PORT="${2:?--port needs a number}"; export HA_PORT; shift 2 ;;
            --scenario) scenario="${2:?--scenario needs a file}"; shift 2 ;;
            -h|--help) usage ;;
            *) echo "Unknown option: $1" >&2; usage 1 ;;
        esac
    done

    local mode="mock"
    [[ -n "$real_hosts" ]] && mode="real: $real_hosts"

    # The integration is configured once; switching modes needs a clean HA.
    if [[ -f "$STATE_DIR/mode" && "$(cat "$STATE_DIR/mode")" != "$mode" ]]; then
        echo "This environment was set up for routers ($(cat "$STATE_DIR/mode"))." >&2
        echo "Run 'dev/env.sh reset' first to switch to ($mode)." >&2
        exit 1
    fi

    mkdir -p "$STATE_DIR/ha-config"

    if [[ -n "$real_hosts" ]]; then
        export ROUTER_HOSTS="$real_hosts"
        export ROUTER_USERNAME="${ROUTER_USERNAME:-hass}"
        if [[ -z "${ROUTER_PASSWORD:-}" ]]; then
            read -r -s -p "Password for '$ROUTER_USERNAME' on $real_hosts: " ROUTER_PASSWORD
            echo ""
        fi
        export ROUTER_PASSWORD
        # A previous mock run may have left mock routers running.
        compose rm -sf routers >/dev/null 2>&1 || true
        PROFILE_FLAG=""
    fi
    [[ -n "$scenario" ]] && export SCENARIO="$scenario"

    echo "Starting Home Assistant ($mode)..."
    compose up -d homeassistant
    if [[ -z "$real_hosts" ]]; then
        # The mocks write their port file once they listen, and setup waits
        # for it, so start them fresh to never hand setup a stale file.
        rm -f "$STATE_DIR/routers.json"
        compose up -d --force-recreate routers
    fi
    echo "Setting up HA (onboarding + integration + dashboard)..."
    if ! run_setup > "$STATE_DIR/setup.log" 2>&1; then
        echo "Setup failed. Its log:" >&2
        cat "$STATE_DIR/setup.log" >&2
        exit 1
    fi
    grep -E "WARNING|Skipping" "$STATE_DIR/setup.log" | sed 's/^[0-9: ,-]*//' || true
    echo "$mode" > "$STATE_DIR/mode"
    print_status
}

cmd_restart() {
    compose restart homeassistant
    echo "Home Assistant restarting; it is ready again in about 20 seconds."
}

cmd_update() {
    compose pull homeassistant
    compose up -d homeassistant
    echo "Home Assistant is restarting on the new image."
}

cmd_logs() {
    compose logs -f --tail 200 "${1:-homeassistant}"
}

cmd_status() {
    compose ps
    print_status
}

cmd_down() {
    compose down
}

# The unit tests need the HA version CI pins, which needs Python 3.14.
# uv fetches that Python itself; otherwise python3.14 must be installed.
# Run the E2E tests against this environment. 127.0.0.1, not localhost: on
# macOS localhost can resolve to ::1 first.
cmd_e2e() {
    local repo
    repo="$(cd "$DEV_DIR/.." && pwd)"
    if [[ ! -f "$STATE_DIR/token" ]]; then
        echo "No environment yet: run 'dev/env.sh up' first." >&2
        exit 1
    fi
    if [[ ! -x "$repo/.venv/bin/python" ]]; then
        echo "No .venv yet: run 'dev/env.sh venv' first." >&2
        exit 1
    fi
    cd "$repo"
    HA_URL="http://127.0.0.1:$HA_PORT" HA_TOKEN="$(cat "$STATE_DIR/token")" \
        PYTHONPATH=. .venv/bin/python -m pytest tests/e2e -v -p no:cacheprovider "$@"
}

cmd_venv() {
    local repo
    repo="$(cd "$DEV_DIR/.." && pwd)"
    if command -v uv >/dev/null 2>&1; then
        uv venv --allow-existing -p 3.14 "$repo/.venv"
        # An older .venv still has the package pytest-homeassistant replaced;
        # their pytest plugins clash when both are installed.
        uv pip uninstall -q -p "$repo/.venv/bin/python" pytest-homeassistant-custom-component
        uv pip install -p "$repo/.venv/bin/python" -e "$repo[dev]"
    elif command -v python3.14 >/dev/null 2>&1; then
        python3.14 -m venv "$repo/.venv"
        "$repo/.venv/bin/pip" uninstall -q -y pytest-homeassistant-custom-component
        "$repo/.venv/bin/pip" install -e "$repo[dev]"
    else
        echo "Needs uv (brew install uv) or python3.14 (brew install python@3.14)." >&2
        exit 1
    fi
    echo ""
    echo "Unit tests: PYTHONPATH=. .venv/bin/python -m pytest tests/ -v"
}

cmd_reset() {
    compose down -v --remove-orphans
    # On Linux, HA writes its files as root; delete them from a container.
    if ! rm -rf "$STATE_DIR" 2>/dev/null; then
        compose run --rm --no-deps --entrypoint sh setup -c 'rm -rf /state/* /state/.[!.]*'
        rm -rf "$STATE_DIR"
    fi
    echo "Removed $STATE_DIR"
}

# Install an older release with the mock routers, then switch HA to this
# checkout (what a HACS update does) and check entities, devices, the cards'
# resource and the log. Needs a fresh environment.
cmd_upgrade_test() {
    local repo from work version
    repo="$(cd "$DEV_DIR/.." && pwd)"
    from="${1:-$(git -C "$repo" tag --sort=-creatordate | head -n 1)}"
    if [[ -d "$STATE_DIR/ha-config" ]]; then
        echo "upgrade-test needs a fresh HA: run 'dev/env.sh reset' first." >&2
        exit 1
    fi
    work="$STATE_DIR/upgrade"
    mkdir -p "$work/src"
    git -C "$repo" archive "$from" custom_components/wrtmanager | tar -x -C "$work/src"
    version="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' \
        "$repo/custom_components/wrtmanager/manifest.json")"

    # Mock routers without timed events, so clients stay put across the upgrade
    check static-scenario "${SCENARIO:-scenarios/default.json}" /state/upgrade/scenario.json
    export SCENARIO=.state/upgrade/scenario.json

    echo "== Installing $from"
    export WRTMANAGER_SRC="$work/src/custom_components/wrtmanager"
    cmd_up
    check snapshot /state/upgrade/before.json --prepare

    echo "== Upgrading to this checkout ($version)"
    unset WRTMANAGER_SRC
    compose up -d homeassistant  # the mount changed, so HA is recreated
    check snapshot /state/upgrade/after.json
    compose logs --no-color homeassistant > "$work/ha.log" 2>&1
    check compare /state/upgrade/before.json /state/upgrade/after.json \
        --log /state/upgrade/ha.log --version "$version"
}

# Run dev/upgrade_check.py in the HA image, on the compose network.
check() {
    compose run --rm --no-deps --entrypoint python3 setup upgrade_check.py "$@"
}

[[ $# -lt 1 ]] && usage 1
command="$1"
shift
case "$command" in
    up) cmd_up "$@" ;;
    restart) cmd_restart ;;
    update) cmd_update ;;
    logs) cmd_logs "$@" ;;
    status) cmd_status ;;
    down) cmd_down ;;
    reset) cmd_reset ;;
    venv) cmd_venv ;;
    e2e) cmd_e2e "$@" ;;
    upgrade-test) cmd_upgrade_test "$@" ;;
    -h|--help|help) usage ;;
    *) echo "Unknown command: $command" >&2; usage 1 ;;
esac
