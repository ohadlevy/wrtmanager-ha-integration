# Local test environment

One command brings up a real Home Assistant (the official container, latest
stable release by default) with this repo's `custom_components/wrtmanager`
mounted in, plus a set of mock OpenWrt routers. It is already onboarded, the
integration is configured, and a **WrtManager** sidebar dashboard with every
card is created.

Requires Docker or Podman with a Compose provider. Docker Desktop and Podman
Desktop on macOS both work. Docker is used when its daemon is running,
otherwise Podman (so a stopped Docker Desktop is fine). Tested with Docker Compose 2.2.3, 2.19 and 5.7, and with
podman-compose 1.6.0 (`podman compose version` shows which one `podman
compose` uses). Nothing else is installed on your machine: the mock routers
and the setup job run in the HA image too.

```bash
dev/env.sh up          # HA + mock routers, ready in ~15s once the image is pulled
```

Open <http://localhost:8123/wrt-manager> (**WrtManager** in the sidebar) and
log in as `wrt` / `wrt-test-123`. On HA 2026.12 and later the sidebar's
Overview is HA's auto-generated Home panel, not the cards.

| Command | What it does |
|---|---|
| `dev/env.sh up` | Start HA + mock routers (safe to re-run) |
| `dev/env.sh up --real 192.168.1.1[,192.168.1.2]` | Start HA against real routers instead of mocks |
| `dev/env.sh restart` | Restart HA to load your code changes |
| `dev/env.sh update` | Pull the newest image for `HA_VERSION` (e.g. a new stable) and restart on it |
| `dev/env.sh logs [homeassistant\|routers\|setup]` | Follow logs |
| `dev/env.sh status` | Containers, URL, token |
| `dev/env.sh down` | Stop (HA state is kept in `dev/.state/`) |
| `dev/env.sh reset` | Stop and delete all HA state |
| `dev/env.sh venv` | Create `.venv` with the test dependencies (see below) |
| `dev/env.sh e2e [pytest args]` | Run the E2E tests against the running environment |
| `dev/env.sh upgrade-test [TAG]` | Install release `TAG` (default: newest tag), upgrade to this checkout, check nothing broke |

Settings (environment variables):

| Variable | Default | Use |
|---|---|---|
| `HA_PORT` | `8123` | Port on your machine (also `up --port`) |
| `HA_VERSION` | `stable` | HA release to test, e.g. `2026.12.3` or `beta`. CI's unit tests use the HA release matching `pytest-homeassistant` in `pyproject.toml` |
| `HA_IMAGE` | `ghcr.io/home-assistant/home-assistant` | Or `homeassistant/home-assistant` (Docker Hub) |
| `SCENARIO` | `scenarios/default.json` | Mock scenario, relative to `dev/` (also `up --scenario`) |
| `ROUTER_USERNAME` / `ROUTER_PASSWORD` | `hass` / prompt | Credentials for `--real` |
| `COMPOSE` | `docker compose` if Docker is running, else `podman compose` | Force one, e.g. `COMPOSE="podman compose"` |
| `COMPOSE_PROJECT_NAME` | `wrtmanager-dev` | Set it (and `HA_PORT`) to run a second copy, e.g. from a git worktree |

## Mock routers

`mock_ubus_server.py` serves the ubus JSON-RPC API for every router in the
scenario (`dev/scenarios/default.json`), at `routers:18001`, `routers:18002`
and so on inside the Docker network. Clients roam, connect and disconnect over
time. Any username and password are accepted. The same routers also answer to
`mock-routers:<port>`, which is handy for testing a host change.

Code changes under `custom_components/` need `dev/env.sh restart`. Changes to
the mock server or scenario need `docker compose -f dev/docker-compose.yml
restart routers`.

## Real routers

```bash
dev/env.sh reset                     # the integration is set up once per mode
ROUTER_PASSWORD=... dev/env.sh up --real 192.168.1.1,192.168.1.2
```

Each router is checked first (ubus login from the same network HA uses). A
router that doesn't answer, or rejects the login, is reported and skipped,
and the rest are still added. Routers are named after their hostname
(`system.board`); duplicates get the IP appended. Look for `Skipping router`
in the output.

The routers need the `hass` user and ACL first:
`scripts/setup_openwrt_ha_integration.sh <router-ip>`. With Docker Desktop the
HA container reaches your LAN through the Mac, so LAN IPs just work.

### OpenWrt VMs on Proxmox

Throwaway OpenWrt VMs are the safest real routers to test against, and you can
keep one per OpenWrt release (for example 24.10 and 25.12) to catch
version-specific behaviour. An x86 VM has no Wi-Fi radios, so it won't report
wireless clients. It does exercise real ubus, rpcd ACLs, DHCP leases and
system sensors, which is where most version differences show up.

1. On the Proxmox host, download the image from
   <https://downloads.openwrt.org/releases/> (`targets/x86/64/`,
   `openwrt-<version>-x86-64-generic-ext4-combined.img.gz`) and `gunzip` it.
2. Create the VM and import the disk:
   ```bash
   qm create 9025 --name openwrt-25-12 --memory 256 --net0 virtio,bridge=vmbr0 --ostype l26
   qm importdisk 9025 openwrt-*.img local-lvm
   qm set 9025 --scsihw virtio-scsi-pci --scsi0 local-lvm:vm-9025-disk-0 --boot order=scsi0
   qm start 9025
   ```
3. In the VM console, give the LAN interface an address on your network
   (`uci set network.lan.ipaddr=192.168.1.250; uci commit network; service network restart`)
   and set a root password with `passwd`.
4. From your Mac: `scripts/setup_openwrt_ha_integration.sh 192.168.1.250`.
5. `dev/env.sh reset && dev/env.sh up --real 192.168.1.250`.

## Upgrade test

Before a release, check that users upgrading from the last one keep their
setup:

```bash
dev/env.sh reset
dev/env.sh upgrade-test            # from the newest tag; or e.g. upgrade-test v1.0.1
```

It installs that release with the mock routers (without their timed roaming
events, so clients stay put), puts each router in an area, then switches HA to
this checkout the way a HACS update does. It fails if an entity changed its
entity ID or device, disappeared or is no longer provided (except removals
listed in `dev/upgrade_check.py`), if a device or its area was lost, if the
cards' Lovelace resource still points at the old version, or if the log has
wrtmanager errors. New entities and warnings are listed as notes. Snapshots
and the log are in `dev/.state/upgrade/`; the environment stays up on this
checkout, so you can look at it in the browser afterwards.

## Unit and E2E tests

The tests need Python 3.14 and the HA version CI pins. `dev/env.sh venv`
creates `.venv` with them, using [uv](https://docs.astral.sh/uv/) if you have it
(`brew install uv`; it downloads Python 3.14 itself), else `python3.14`.

```bash
dev/env.sh venv
PYTHONPATH=. .venv/bin/python -m pytest tests/ -v      # unit tests, no HA needed
```

Run the E2E tests against the running environment (extra arguments go to
pytest, e.g. `-k edit_router`):

```bash
dev/env.sh e2e
```

That is the same as the command below; `up` writes the long-lived API token to
`dev/.state/token`. Use `127.0.0.1`, not `localhost`: on macOS `localhost` can
resolve to IPv6 `::1` first.

```bash
HA_URL=http://127.0.0.1:8123 HA_TOKEN=$(cat dev/.state/token) \
  .venv/bin/python -m pytest tests/e2e -v -p no:cacheprovider
```

`tests/e2e/test_e2e_edit_router.py` changes a router's host to another name for
the same router; against the mocks it switches `routers:<port>` to
`mock-routers:<port>` by itself. Set `E2E_EDIT_ROUTER_HOST` to choose the new
host, e.g. for real routers.

## The issue pipeline

`work-issue.sh`, `sessions.sh`, `setup-worktree.sh`, `ha-env.sh` and friends are
the older automated issue pipeline (one worktree, mock servers and HA
container per issue). They use Podman and are described in `CLAUDE.md`. They
share `mock_ubus_server.py`, the scenarios and `setup-ha.py` with `env.sh`.
