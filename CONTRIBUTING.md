# Contributing to WrtManager

## Set up

You need Python 3.14 (what current Home Assistant releases use). With
[uv](https://docs.astral.sh/uv/) installed, this downloads it for you:

```bash
git clone https://github.com/ohadlevy/wrtmanager-ha-integration.git
cd wrtmanager-ha-integration
dev/env.sh venv                 # .venv with the integration + test/lint tools
source .venv/bin/activate
pre-commit install              # black, isort, flake8, pylint and tests on every commit
```

Without uv, `python3.14 -m venv .venv && .venv/bin/pip install -e ".[dev]"` does the same.

## Test

```bash
PYTHONPATH=. python -m pytest tests/ -v     # unit tests, no Home Assistant needed
pre-commit run --all-files                  # formatting, lint and unit tests, like CI
```

Every change needs tests. Mock router calls (see `tests/` for `aioresponses`
and coordinator fixtures); never talk to a real router from a unit test.

## Try it in a real Home Assistant

```bash
dev/env.sh up                        # HA + mock OpenWrt routers (Docker or Podman)
dev/env.sh up --real 192.168.1.1     # or against your own routers
dev/env.sh restart                   # reload after code changes
dev/env.sh e2e                       # E2E tests against it
```

Open http://localhost:8123/wrt-manager (login `wrt` / `wrt-test-123`). See
[dev/README.md](dev/README.md) for all options, OpenWrt VMs on Proxmox, and the
automated issue pipeline.

## Pull requests

- Branch from `main`; keep each PR to one change.
- Include tests, plus manual steps a reviewer can follow to check the change.
- For card, config flow or dashboard changes, add screenshots from a real HA
  (`dev/env.sh up`), before and after where it helps. Cards must follow the
  design principles in [CLAUDE.md](CLAUDE.md#card-design-principles).
- Commit messages explain why, not just what.
- Never log passwords or session tokens.

CI runs the unit tests (Python 3.14, the Home Assistant version pinned in
`pyproject.toml`), black/isort/flake8/pylint, a security scan, hassfest and the
HACS validation.

## Code layout

```
custom_components/wrtmanager/
  __init__.py        setup, card registration
  config_flow.py     add / edit / remove routers
  coordinator.py     polls all routers in parallel, aggregates the data
  ubus_client.py     HTTP ubus JSON-RPC client
  sensor.py, binary_sensor.py, button.py   entities
  device_manager.py  MAC vendor lookup
  www/               Lovelace cards (one JS file)
scripts/             router setup script (users download it from the README), release helper
dev/                 local HA environment, mock routers, issue pipeline
```

Data flows `ubus_client -> coordinator -> entities`. A ubus result of `[0]` is
success with no data; error `-32002` means the router's ACL denies the call
(fix it in `scripts/setup_openwrt_ha_integration.sh`).

## Releasing

Releases are automated by the **Release Automation** workflow:

1. In GitHub Actions, run **Release Automation** and pick the bump:
   `patch`, `minor`, `major`, `rc` (1.1.0-rc.2 → 1.1.0-rc.3, or 1.0.1 → 1.0.2-rc.1)
   or `custom`. A patch/minor/major on a release candidate promotes it
   (1.1.0-rc.2 → 1.1.0).
2. The workflow opens a PR from `release/vX.Y.Z` that bumps the version in
   `pyproject.toml` and `manifest.json`.
3. When that PR merges, the workflow tags the merge commit `vX.Y.Z` and
   publishes a GitHub Release with notes from the merged PRs. Versions with a
   suffix (`-rc.N`, `-beta.N`) are marked prerelease, so HACS keeps offering the
   latest stable release.

If the workflow fails, bump the version in both files on `main`, then
`git tag -a vX.Y.Z -m "Release vX.Y.Z" && git push origin vX.Y.Z` and create the
release in the GitHub UI.

Versions follow [Semantic Versioning](https://semver.org/).
