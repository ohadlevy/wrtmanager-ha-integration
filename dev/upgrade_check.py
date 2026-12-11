#!/usr/bin/env python3
"""Check that upgrading wrtmanager keeps a user's entities, devices and cards.

Used by `dev/env.sh upgrade-test`, which installs an older release, takes a
snapshot, switches HA to this checkout and takes another. Runs in the HA image
(Python + aiohttp), next to HA on the compose network.

    upgrade_check.py snapshot OUT.json [--prepare]   wait for HA to settle, save state
    upgrade_check.py compare BEFORE AFTER --log HA.log --version X   report, exit 1 on problems

--prepare puts the routers in different areas first (and reloads), so the
area SSID entities exist before the upgrade too.

The mock routers run without their timed events (static_scenario): a client
that roams or leaves between the snapshots would look like a lost entity.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

HA_URL = "http://homeassistant:8123"
TOKEN_FILE = Path("/state/token")
DOMAIN = "wrtmanager"
CARDS_URL = f"/{DOMAIN}/wrtmanager-cards.js"

# Entities a newer version removes on purpose: (unique_id pattern, why)
EXPECTED_REMOVALS = [
    (re.compile(r"^wrtmanager_.+_temperature$"), "temperature sensor removed in 1.1.0"),
]

# HA log lines that are about the environment, not the integration
IGNORED_LOG = re.compile(r"homeassistant_alerts|has not been tested by Home Assistant")


# --- talking to HA -----------------------------------------------------------


async def _ws(commands: list[dict]) -> list:
    import aiohttp  # only in the HA image; compare() is testable without it

    token = TOKEN_FILE.read_text().strip()
    results = []
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(f"{HA_URL}/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": token})
            if (await ws.receive_json()).get("type") != "auth_ok":
                raise SystemExit("HA rejected the token in /state/token")
            for msg_id, command in enumerate(commands, 1):
                await ws.send_json({**command, "id": msg_id})
                while (reply := await ws.receive_json()).get("id") != msg_id:
                    pass
                if not reply.get("success"):
                    raise SystemExit(f"{command['type']} failed: {reply.get('error')}")
                results.append(reply["result"])
    return results


def ws(*commands: dict) -> list:
    return asyncio.run(_ws(list(commands)))


def wait_settled(timeout: float = 300, quiet: float = 40) -> None:
    """Wait until HA is RUNNING and the set of wrtmanager entities stopped changing.

    `quiet` is longer than the 30s poll interval, so entities added on a later
    poll (new clients, SSIDs) are in.
    """
    deadline = time.time() + timeout
    last, since = None, time.time()
    while time.time() < deadline:
        try:
            config, entities = ws({"type": "get_config"}, {"type": "config/entity_registry/list"})
        except Exception:  # pylint: disable=broad-except  # HA (re)starting
            time.sleep(2)
            continue
        current = sorted(e["unique_id"] for e in entities if e["platform"] == DOMAIN)
        if config.get("state") != "RUNNING" or not current or current != last:
            last, since = current, time.time()
        elif time.time() - since >= quiet:
            return
        time.sleep(2)
    raise SystemExit("HA did not settle (still starting, or entities kept changing)")


async def _reload(entry_id: str) -> None:
    import aiohttp

    headers = {"Authorization": f"Bearer {TOKEN_FILE.read_text().strip()}"}
    async with aiohttp.ClientSession(headers=headers) as session:
        url = f"{HA_URL}/api/config/config_entries/entry/{entry_id}/reload"
        async with session.post(url) as resp:
            resp.raise_for_status()


def prepare() -> None:
    """Put each router in its own area, so area SSID entities get created."""
    areas, devices, entries = ws(
        {"type": "config/area_registry/list"},
        {"type": "config/device_registry/list"},
        {"type": "config_entries/get", "domain": DOMAIN},
    )
    # Routers are the integration's devices with a web UI link; clients have none
    routers = [
        d
        for d in devices
        if d.get("configuration_url") and any(i[0] == DOMAIN for i in d["identifiers"])
    ]
    pairs = list(zip(routers, [a["area_id"] for a in areas]))
    for device, area_id in pairs:
        ws({"type": "config/device_registry/update", "device_id": device["id"], "area_id": area_id})
    for entry in entries:
        asyncio.run(_reload(entry["entry_id"]))
    print(f"Put {len(pairs)} routers in areas and reloaded")


def snapshot() -> dict:
    entities, devices, states, resources = ws(
        {"type": "config/entity_registry/list"},
        {"type": "config/device_registry/list"},
        {"type": "get_states"},
        {"type": "lovelace/resources"},
    )
    state_by_id = {s["entity_id"]: s for s in states}
    return {
        "entities": {
            e["unique_id"]: {
                "entity_id": e["entity_id"],
                "device_id": e["device_id"],
                "disabled_by": e["disabled_by"],
                "state": state_by_id.get(e["entity_id"], {}).get("state"),
                "restored": state_by_id.get(e["entity_id"], {})
                .get("attributes", {})
                .get("restored", False),
            }
            for e in entities
            if e["platform"] == DOMAIN
        },
        "devices": {
            d["id"]: {
                "identifiers": sorted(tuple(i) for i in d["identifiers"]),
                "name": d["name_by_user"] or d["name"],
                "area_id": d["area_id"],
                "via_device_id": d["via_device_id"],
            }
            for d in devices
            if any(i[0] == DOMAIN for i in d["identifiers"])
        },
        "resources": [r["url"] for r in resources if r["url"].startswith(CARDS_URL)],
    }


def static_scenario(source: str, out: str) -> None:
    """Write the scenario without its timed events (roaming, connects, leaves)."""
    scenario = json.loads(Path(source).read_text())
    scenario["time_events"] = []
    Path(out).write_text(json.dumps(scenario, indent=1))


# --- comparing ---------------------------------------------------------------


def _expected_removal(unique_id: str) -> str | None:
    return next((why for pattern, why in EXPECTED_REMOVALS if pattern.match(unique_id)), None)


def compare(before: dict, after: dict, log: str, version: str) -> tuple[list[str], list[str]]:
    """Return (problems, notes). Problems fail the check; notes are for a human."""
    problems: list[str] = []
    notes: list[str] = []
    old, new = before["entities"], after["entities"]

    for unique_id, entity in old.items():
        if unique_id not in new:
            why = _expected_removal(unique_id)
            if why:
                notes.append(f"removed {entity['entity_id']} ({why})")
            else:
                problems.append(f"entity lost: {entity['entity_id']} ({unique_id})")
            continue
        now = new[unique_id]
        if now["entity_id"] != entity["entity_id"]:
            problems.append(f"entity_id changed: {entity['entity_id']} -> {now['entity_id']}")
        if now["device_id"] != entity["device_id"]:
            problems.append(f"{entity['entity_id']} moved to another device")
        if entity["state"] not in ("unavailable", None) and now["state"] in ("unavailable", None):
            notes.append(f"{now['entity_id']} was {entity['state']}, now unavailable")

    for unique_id, entity in new.items():
        if _expected_removal(unique_id):
            problems.append(f"entity that should be removed is back: {entity['entity_id']}")
        elif unique_id not in old:
            notes.append(f"new entity {entity['entity_id']} ({entity['state']})")
        if entity["restored"] and unique_id in old and not old[unique_id]["restored"]:
            problems.append(f"{entity['entity_id']} is no longer provided (restored placeholder)")

    for device_id, device in before["devices"].items():
        now = after["devices"].get(device_id)
        if now is None:
            problems.append(f"device lost: {device['name']}")
        elif now["identifiers"] != device["identifiers"]:
            problems.append(f"device {device['name']} identifiers changed")
        elif now["area_id"] != device["area_id"]:
            problems.append(f"device {device['name']} lost its area")
    for device_id, device in after["devices"].items():
        if device_id not in before["devices"]:
            notes.append(f"new device {device['name']}")

    expected_url = f"{CARDS_URL}?v={version}"
    if after["resources"] != [expected_url]:
        problems.append(
            f"Lovelace resource is {after['resources']}, expected [{expected_url}] "
            "(browsers would keep the old cards)"
        )

    for line in log.splitlines():
        if DOMAIN not in line or IGNORED_LOG.search(line):
            continue
        if re.search(r"\b(ERROR|CRITICAL)\b|Traceback", line):
            problems.append(f"log: {line.strip()[:300]}")
        elif re.search(r"\bWARNING\b", line):
            notes.append(f"log: {line.strip()[:300]}")
    return problems, notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot")
    snap.add_argument("out")
    snap.add_argument("--prepare", action="store_true")
    static = sub.add_parser("static-scenario")
    static.add_argument("source")
    static.add_argument("out")
    cmp_ = sub.add_parser("compare")
    cmp_.add_argument("before")
    cmp_.add_argument("after")
    cmp_.add_argument("--log", required=True)
    cmp_.add_argument("--version", required=True)
    args = parser.parse_args()

    if args.command == "static-scenario":
        static_scenario(args.source, args.out)
        return 0
    if args.command == "snapshot":
        wait_settled()
        if args.prepare:
            prepare()
            wait_settled()
        data = snapshot()
        Path(args.out).write_text(json.dumps(data, indent=1, sort_keys=True))
        print(f"{len(data['entities'])} entities, {len(data['devices'])} devices -> {args.out}")
        return 0

    before = json.loads(Path(args.before).read_text())
    after = json.loads(Path(args.after).read_text())
    log = Path(args.log).read_text(errors="replace")
    problems, notes = compare(before, after, log, args.version)
    print(f"Entities {len(before['entities'])} -> {len(after['entities'])}, ", end="")
    print(f"devices {len(before['devices'])} -> {len(after['devices'])}")
    for note in notes:
        print(f"  note: {note}")
    for problem in problems:
        print(f"  PROBLEM: {problem}")
    print("Upgrade check " + ("FAILED" if problems else "passed"))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
