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
#   dev/env.sh reset                   stop and delete all HA state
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
# Docker, or Podman (e.g. Podman Desktop on macOS) when Docker isn't installed.
if [[ -z "${COMPOSE:-}" ]]; then
    if command -v docker >/dev/null 2>&1; then
        COMPOSE="docker compose"
    elif command -v podman >/dev/null 2>&1; then
        COMPOSE="podman compose"
    else
        echo "Docker or Podman is required." >&2
        exit 1
    fi
fi
read -r -a COMPOSE_CMD <<< "$COMPOSE"

export HA_PORT="${HA_PORT:-8123}"

# The mock routers live in the "mock" profile; real-router mode turns it off.
export COMPOSE_PROFILES=mock

compose() {
    "${COMPOSE_CMD[@]}" -f "$COMPOSE_FILE" "$@"
}

usage() {
    sed -n '2,21p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
    exit "${1:-0}"
}

print_status() {
    local mode="mock"
    [[ -f "$STATE_DIR/mode" ]] && mode="$(cat "$STATE_DIR/mode")"
    echo ""
    echo "Home Assistant: http://localhost:$HA_PORT  (login: wrt / wrt-test-123)"
    echo "Routers:        $mode"
    if [[ -f "$STATE_DIR/token" ]]; then
        echo "API token:      $STATE_DIR/token"
        echo ""
        echo "E2E tests:"
        echo "  HA_URL=http://localhost:$HA_PORT HA_TOKEN=\$(cat dev/.state/token) \\"
        echo "    python -m pytest tests/e2e -v -p no:cacheprovider"
    fi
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

    local services="homeassistant routers"
    if [[ -n "$real_hosts" ]]; then
        services="homeassistant"
        export ROUTER_HOSTS="$real_hosts"
        export ROUTER_USERNAME="${ROUTER_USERNAME:-hass}"
        if [[ -z "${ROUTER_PASSWORD:-}" ]]; then
            read -r -s -p "Password for '$ROUTER_USERNAME' on $real_hosts: " ROUTER_PASSWORD
            echo ""
        fi
        export ROUTER_PASSWORD
        # A previous mock run may have left mock routers running.
        compose rm -sf routers >/dev/null 2>&1 || true
        COMPOSE_PROFILES=""
    fi
    [[ -n "$scenario" ]] && export SCENARIO="$scenario"

    echo "Starting Home Assistant ($mode)..."
    # shellcheck disable=SC2086
    compose up -d $services
    # The mock writes its port file on start; recreate it if the file is gone.
    if [[ -z "$real_hosts" && ! -f "$STATE_DIR/routers.json" ]]; then
        compose up -d --force-recreate routers
    fi
    # Run the one-shot setup in the foreground: its exit code is reliable on
    # every Compose provider (docker compose, docker-compose, podman compose).
    echo "Setting up HA (onboarding + integration + dashboard)..."
    if ! compose run --rm --no-deps setup > "$STATE_DIR/setup.log" 2>&1; then
        echo "Setup failed. Its log:" >&2
        cat "$STATE_DIR/setup.log" >&2
        exit 1
    fi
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

cmd_reset() {
    compose down -v --remove-orphans
    # On Linux, HA writes its files as root; delete them from a container.
    if ! rm -rf "$STATE_DIR" 2>/dev/null; then
        compose run --rm --no-deps --entrypoint sh setup -c 'rm -rf /state/* /state/.[!.]*'
        rm -rf "$STATE_DIR"
    fi
    echo "Removed $STATE_DIR"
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
    -h|--help|help) usage ;;
    *) echo "Unknown command: $command" >&2; usage 1 ;;
esac
