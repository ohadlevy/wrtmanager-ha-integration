# Local test environment

One command brings up a real Home Assistant (the official container, latest
stable release by default) with this repo's `custom_components/wrtmanager`
mounted in, plus a set of mock OpenWrt routers. It is already onboarded, the
integration is configured, and a dashboard with every WrtManager card is
created.

Requires Docker or Podman (Docker Desktop and Podman Desktop on macOS both
work). Podman is used automatically when Docker isn't installed; it needs a
Compose provider, which Podman Desktop offers to install (`podman compose
version` should work). Nothing else is installed on your machine: the mock
routers and the setup job run in the HA image too.

```bash
dev/env.sh up          # HA + mock routers, ready in ~15s once the image is pulled
```

Open <http://localhost:8123> and log in as `wrt` / `wrt-test-123`.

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

Settings (environment variables):

| Variable | Default | Use |
|---|---|---|
| `HA_PORT` | `8123` | Port on your machine (also `up --port`) |
| `HA_VERSION` | `stable` | HA release to test, e.g. `2026.10.4` (what CI's unit tests use) or `beta` |
| `HA_IMAGE` | `ghcr.io/home-assistant/home-assistant` | Or `homeassistant/home-assistant` (Docker Hub) |
| `SCENARIO` | `scenarios/default.json` | Mock scenario, relative to `dev/` (also `up --scenario`) |
| `ROUTER_USERNAME` / `ROUTER_PASSWORD` | `hass` / prompt | Credentials for `--real` |
| `COMPOSE` | `docker compose`, else `podman compose` | Force one, e.g. `COMPOSE="podman compose"` |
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

## E2E tests

`up` writes a long-lived API token to `dev/.state/token`:

```bash
HA_URL=http://localhost:8123 HA_TOKEN=$(cat dev/.state/token) \
  python -m pytest tests/e2e -v -p no:cacheprovider
```

`tests/e2e/test_e2e_edit_router.py` changes a router's host; against the mocks,
run it with `E2E_EDIT_ROUTER_HOST=mock-routers:18001`.

## The issue pipeline

`work-issue.sh`, `sessions.sh`, `setup-worktree.sh`, `ha-env.sh` and friends are
the older automated issue pipeline (one worktree, mock servers and HA
container per issue). They use Podman and are described in `CLAUDE.md`. They
share `mock_ubus_server.py`, the scenarios and `setup-ha.py` with `env.sh`.
