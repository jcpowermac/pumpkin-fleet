#!/usr/bin/env python3
"""Boot and confirm every game server image the fleet runs, on one node, one at a time.

Why this exists: the canary is a *node*, so the pre-promotion channel only ever exercised the one
server that node ran, and every other server reached `stable` unproven. This proves them all, from
one machine. For each server image: boot it, confirm a real Minecraft status ping answers, stop it
cleanly, next. Only one can run at a time — the servers use `Network=host` and all bind the backend
port — so the cycle is start, confirm, stop, and that order is not a style choice.

What a pass means for an image: it runs on this architecture, the server starts, its mods/plugins
get far enough to open the port and answer a status query, a world generates, and it shuts down on
SIGTERM (a server that cannot is losing world state on every update). What it does not cover: the
quadlet unit, the zvol mount and podman auto-update — those are per-node, proven by deploying the
node. `--memory` and `JAVA_MEMORY` come from the same table the deploy uses, so a limit this node
cannot hold fails here instead of at 3am.

The container is a throwaway with its own volume, and the node's own server is stopped for the
duration and restored on the way out: two servers inside one 4 GB VM fail for memory, and that
would read as a broken image. It refuses outright if anyone is playing. The volume is reused, so a
second run proves boot *on an existing world*, which is what promoting an image does to a node; to
start over, `podman volume rm prove-<image>` on the node. The stopped container is left behind on
purpose — `podman logs prove-<image>` is the first thing you want after a failure.

Usage (from the laptop, against CANARY_NODE unless --node names another):

    python3 scripts/fleet/prove-images.py [--channel TAG] [--node NAME] [--dry-run]
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import nodes  # noqa: E402
import render_quadlet  # noqa: E402

MC_PING = "/usr/local/lib/fleet/mc-ping.py"
POLL_SECONDS = 5
# One ceiling for every type. It is generous on purpose: the first boot of a server generates a
# world, and NeoForge loads hundreds of mods. A type that needs more gets its own number, not a
# guess now.
TIMEOUT_SECONDS = 300
LOG_TAIL = 40


def game_servers(manifest: list[dict]) -> list[dict]:
    """The `containers/images.json` entries this rig boots, in file order.

    Derived, not restated: a server added to the manifest is proved by the next run. The test is its
    `type`, so the proxy falls out on its own (its type is not a game type — it has no world to
    generate and answers on its own bind port) and no image name is hardcoded here. A server whose
    type is missing or unknown to `nodes.py` is skipped by that same rule, and
    `tests/test_node_lists_agree.py` is what makes that impossible to miss.
    """
    return [entry for entry in manifest if entry.get("type") in nodes.SERVER_TYPES]


def ssh(host: str, command: str) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"core@{host}", command]


def _run(run, host: str, command: str) -> subprocess.CompletedProcess:
    return run(ssh(host, command), capture_output=True, text=True)


def _ping_command() -> str:
    return f"python3 {MC_PING} 127.0.0.1 {render_quadlet.pin('BACKEND_PORT')}"


def _payload(stdout: str) -> dict | None:
    """The status JSON, or None when the server did not answer with readable JSON."""
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def players_online(host: str, run) -> int:
    """Who is on the node's own server right now. 0 covers "nobody" and "nothing is running" — the
    ping is silent when the port is closed, and a dead container is not hosting players."""
    result = _run(run, host, f"{_ping_command()} 2>/dev/null || true")
    payload = _payload(result.stdout.strip())
    if payload is None:
        return 0
    return int(payload.get("players", {}).get("online", 0))


def describe(payload: dict) -> str:
    """A short, honest description of what answered: the MOTD and the player count."""
    motd = payload.get("description")
    text = motd.get("text", "") if isinstance(motd, dict) else str(motd or "")
    online = payload.get("players", {}).get("online")
    return f"motd={text[:40]!r} players={online}"


def prove(image: str, channel: str, host: str, run, log, limits: nodes.ServerType,
          sleep=time.sleep) -> tuple[bool, str]:
    """Boot one server image, confirm it answers, stop it cleanly. Returns (passed, one-line summary)."""
    name = f"prove-{image}"
    reference = f"{nodes.REGISTRY}/{image}:{channel}"
    _run(run, host, f"podman rm -f {name} >/dev/null 2>&1 || true")
    started = _run(
        run,
        host,
        f"podman run -d --name {name} --network host --memory {limits.memory} "
        f"-e EULA=true -e JAVA_MEMORY={limits.java_memory} -v {name}:/data:Z "
        f"--stop-timeout 60 {reference}",
    )
    if started.returncode != 0:
        return False, f"{reference}: {(started.stderr or started.stdout).strip()[:200]}"

    waited, payload = 0, None
    while waited < TIMEOUT_SECONDS:
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS
        # One ssh round trip per poll, answering both questions: is the container still up, and what
        # did the status ping say. Checking the container too is what turns a 5-minute timeout on a
        # server that crashed at second 3 into a refusal that names the crash.
        probe = _run(
            run, host, f"podman ps -q --filter name=^{name}$ --filter status=running | wc -l; "
            f"{_ping_command()} || true"
        )
        lines = probe.stdout.split("\n", 1)
        if lines and lines[0].strip() == "0":
            logs = _run(run, host, f"podman logs --tail {LOG_TAIL} {name}").stdout
            return False, (
                f"{reference}: the container left running after {waited}s — last {LOG_TAIL} log "
                f"lines:\n{logs}"
            )
        payload = _payload(lines[1].strip() if len(lines) > 1 else "")
        if payload is not None and "players" in payload:
            break
    if payload is None:
        logs = _run(run, host, f"podman logs --tail {LOG_TAIL} {name}").stdout
        return False, (
            f"{reference}: no status ping on port {render_quadlet.pin('BACKEND_PORT')} within "
            f"{TIMEOUT_SECONDS}s — last {LOG_TAIL} log lines:\n{logs}"
        )

    # A clean stop is part of the proof, not housekeeping: the world is saved on SIGTERM.
    stopped = _run(run, host, f"podman stop -t 60 {name}")
    # Four braces per side in the f-string, two in the command: podman's template is `{{.State}}`, and
    # a miscount here yields a state that reads empty and looks like a server that would not stop.
    state = _run(run, host, f"podman ps -a --filter name=^{name}$ --format {{{{.State}}}}")
    final = state.stdout.strip()
    if stopped.returncode != 0 or final != "exited":
        return False, f"{reference}: answered, then stopped as {final!r} ({stopped.returncode})"
    return True, f"{reference}: answered in {waited}s, {describe(payload)}, stopped clean"


def main(argv: list[str] | None = None, run=subprocess.run, log=print, sleep=time.sleep) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--channel", default=None, help="image tag to prove (default: the canary channel)")
    parser.add_argument("--node", default=None, help="node to prove on (default: CANARY_NODE)")
    parser.add_argument("--dry-run", action="store_true", help="print what would run, touch nothing")
    args = parser.parse_args(argv)

    node = args.node or render_quadlet.pin("CANARY_NODE")
    if node not in nodes.NODE_TYPES:
        log(f"{node} is not a fleet node (this fleet: {', '.join(nodes.node_names())})")
        return 2
    host = render_quadlet.pin(f"IP_{node.upper()}")
    channel = args.channel or render_quadlet.pin("FLEET_CHANNEL_CANARY")
    manifest = json.loads((REPO / "containers" / "images.json").read_text())
    servers = game_servers(manifest)
    images = [entry["name"] for entry in servers]
    # Limits come from the same table the deploy uses, per server: guessing one is how a proof passes
    # on memory no node will ever run that image with.
    limits = {entry["name"]: nodes.limits_for_type(entry["type"]) for entry in servers}

    if args.dry_run:
        log(f"would prove on {node} ({host}): {', '.join(images)} at {channel}")
        for image in images:
            log(
                f"  stop {node}.service, then podman run -d --name prove-{image} --network host "
                f"--memory {limits[image].memory} -e JAVA_MEMORY={limits[image].java_memory} "
                f"-v prove-{image}:/data:Z {nodes.REGISTRY}/{image}:{channel}; "
                f"poll mc-ping; podman stop -t 60 prove-{image}"
            )
        return 0

    online = players_online(host, run)
    if online:
        log(f"{node} is hosting {online} player(s) — refusing to stop its server. Prove the images"
            " when the server is empty, or --node another one.")
        return 1

    log(f"proving {len(images)} game images on {node} ({host}) at {channel}; {node}.service is"
        " stopped for the run and restored at the end")
    results = []
    stopped = False
    try:
        stop = _run(run, host, f"systemctl --user stop {node}.service")
        if stop.returncode != 0:
            log(f"could not stop {node}.service: {(stop.stderr or stop.stdout).strip()[:200]}")
            return 1
        stopped = True
        for image in images:
            passed, note = prove(image, channel, host, run, log, limits[image], sleep=sleep)
            log(f"{'ok  ' if passed else 'FAIL'} {note}")
            results.append(passed)
    finally:
        if stopped:
            rest = _run(run, host, f"systemctl --user start {node}.service")
            log(
                f"{node}.service restored"
                if rest.returncode == 0
                else f"MANUAL ACTION: {node}.service did not come back ({(rest.stderr or '').strip()[:200]})"
            )
    failed = sum(1 for passed in results if not passed)
    log(f"{'all proven' if not failed else f'{failed} of {len(images)} failed'}: {', '.join(images)}")
    return 1 if failed or len(results) != len(images) else 0


if __name__ == "__main__":
    sys.exit(main())
