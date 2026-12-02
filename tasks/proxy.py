"""The Velocity proxy: one quadlet container on VM 205, following an image channel tag.

Same shape as tasks/gameserver.py — the unit is the desired state, podman's own timer is the
reconciler — with the whole world-disk middle section dropped: a proxy holds no world. What
replaces it is the fleet's topology as `Environment=` lines (bind port, backends, `try`,
forwarding) and one generated secret that only ever moves by path.

Usage: uv run pyinfra inventory/hosts.py --limit velocity tasks/proxy.py
"""
import base64
import sys
from pathlib import Path

from pyinfra import host
from pyinfra.operations import files, server

REPO = Path(__file__).resolve().parent.parent
# scripts/ holds plain scripts, not a package; pyinfra runs this from tasks/.
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "scripts" / "fleet"))
import nodes  # noqa: E402
import proxy  # noqa: E402
import render_quadlet  # noqa: E402

REGISTRY = nodes.REGISTRY

# The proxy's shape. `Memory` is the container limit and JAVA_MEMORY the heap at half of it:
# Velocity's tuning doc says a container's allocation is not all heap (the rest is metaspace,
# direct buffers and the JVM itself), and a proxy that exceeds its limit is OOM-killed instead
# of degraded. A game node's memory lives in the node table, scripts/fleet/nodes.py.
IMAGE_NAME = "velocity"
MEMORY = "2g"
JAVA_MEMORY = "1G"
# The proxy always forwards in modern mode: the backends' front-door converge
# (containers/lib/proxy-config.sh) writes the secret and the online-mode mirror for that mode,
# and the jar's own default is "NONE" — a proxy that had merely started would forward nothing
# and every player would arrive at a backend with an offline UUID.
FORWARDING_MODE = "modern"


def _push(name: str, text: str, dest: str, *, sudo: bool) -> None:
    """Paste multi-line text with base64-to-tee — the same way the game nodes get their units."""
    privileged = "sudo " if sudo else ""
    server.shell(
        name=name,
        commands=(
            f"echo {base64.b64encode(text.encode()).decode()} "
            f"| base64 -d | {privileged}tee {dest} >/dev/null"
        ),
    )


node = host.name
image = f"{REGISTRY}/{IMAGE_NAME}"
channel = render_quadlet.channel_for(node)
ip = host.data.ssh_hostname
port = render_quadlet.pin("PROXY_PORT")
data_dir = proxy.PROXY_DATA_DIR
unit = f"~/.config/containers/systemd/{node}.container"

# Rootless podman containers die with the SSH session that started them unless the user
# lingers (logind tears down user@N and its container scopes).
server.shell(name="Enable linger for the service user", commands="loginctl enable-linger core", _sudo=True)

files.directory(path=data_dir, _sudo=True)
# files.directory creates it root-owned; the container writes velocity.toml, its logs and the
# secret here as uid 1000, which for rootless podman is a uid inside `core`'s subuid range.
# Not -R: the contents keep whatever ownership the container gave them.
server.shell(name=f"Hand {data_dir} to the service user", commands=f"chown core:core {data_dir}", _sudo=True)
server.shell(
    name=f"Own {data_dir} by container uid 1000",
    commands=f"podman unshare chown -R 1000:1000 {data_dir}",
)

# The forwarding secret, before the container starts: Velocity will not come up in modern mode
# without its secret file, so starting first would crash-loop on a message that reads like a
# proxy bug. Created inside the container's user namespace and owned by its uid, because the
# proxy reads it as uid 1000 and 0600 is what keeps it private — which is also why
# tasks/gameserver.py reads it back through `podman unshare`, and why nothing here prints it.
server.shell(
    name="Ensure the forwarding secret exists (created once, never printed)",
    commands=(
        f"podman unshare sh -c '{proxy.ensure_secret_cmd()}'"
        f" && podman unshare chown 1000:1000 {proxy.PROXY_SECRET_FILE}"
    ),
)

# The listen port is the entire reason 205 exists, and uCore's default zone (`FedoraServer`) has
# only ssh/cockpit open, so without this rule every check that runs *on* the node passes while a
# client on the LAN gets "Connection refused". Same idiom as the game ports in gameserver.py.
server.shell(
    name=f"Allow {port}/tcp through firewalld",
    commands=f"firewall-cmd --add-port={port}/tcp --permanent && firewall-cmd --reload",
    _sudo=True,
)

server.shell(
    name=f"Pull {image}:{channel} (skip if already local)",
    commands=f"podman image exists {image}:{channel} || podman pull {image}:{channel}",
)

# --- the container's unit -------------------------------------------------
# A user unit, because the proxy runs rootless as `core`. Quadlet generates the service from
# this file, so it is never `systemctl enable`d: boot starts come from the `[Install]` section
# the generator applies on every daemon-reload (podman-systemd.unit(5)).
server.shell(name="Create the quadlet unit directory", commands="mkdir -p ~/.config/containers/systemd")
_push(
    name=f"Install the {node} quadlet unit",
    text=render_quadlet.render_container_unit(
        node,
        image,
        channel,
        MEMORY,
        JAVA_MEMORY,
        data_dir,
        env=[
            ("PROXY_BIND", proxy.proxy_bind()),
            ("PROXY_SERVERS", ",".join(f"{n}={a}" for n, a in proxy.proxy_servers())),
            ("PROXY_TRY", proxy.proxy_try()),
            ("PROXY_ONLINE_MODE", proxy.proxy_online_mode()),
            ("PROXY_FORWARDING_MODE", FORWARDING_MODE),
        ],
        # 205 deliberately has no data zvol (spec §3): losing this directory costs a re-render
        # and a re-deploy of the proxied nodes, not a world — and the game nodes' boot guard
        # would skip this unit at every boot, because nothing is ever mounted here.
        require_data_mount=False,
    ),
    dest=unit,
    sudo=False,
)
# Hand over any container an earlier `podman run` deploy left under this name: the unit refuses
# to start while the name is taken.
server.shell(
    name=f"Hand any pre-quadlet {node} container over to the unit",
    commands=render_quadlet.handover_command(node),
)
# `start` on an already-running unit is a no-op, so a redeploy never bounces a live proxy; a new
# image arrives through podman-auto-update.timer instead.
server.shell(
    name=f"Start {node}.service",
    commands=f"systemctl --user daemon-reload && systemctl --user start {node}.service",
)
# The same Condition-skip trap as the game nodes, minus the mount: `start` does not fail when a
# Condition* is unmet — it skips, silently and with no retry — so ask the user manager what
# happened instead of reporting a start that never happened.
server.shell(
    name=f"{node}.service is active after start, or say why not",
    commands=(
        f"systemctl --user is-active --quiet {node}.service && exit 0; "
        f"echo '{node}.service is inactive after start:'; "
        f"systemctl --user show -p ActiveState -p SubState -p Result {node}.service; "
        f"journalctl --user -u {node}.service -n 20 --no-pager || true; exit 1"
    ),
)
# Velocity converges `velocity.toml` from the unit's `Environment=` lines *when it starts*, so a
# deploy that rewrote the unit — a renamed backend, a new `try` order — leaves a running proxy
# serving the old topology: green, answering on 24587, and routing to backend names that no longer
# exist. Measured on 205 after the node rename: the unit said `knighted`/`survival`, the running
# config still said `plugins`/`vanilla`. `start` is a no-op on a running unit by design (this is what
# stops a redeploy dropping every player), so name the restart rather than implying the change landed.
server.shell(
    name=f"The running {node} was started from the unit this deploy wrote",
    commands=(
        f"started=$(podman inspect --format '{{{{.State.StartedTime}}}}' {node} 2>/dev/null || true); "
        f'[ -n "$started" ] || exit 0; '
        f'started=$(date -d "$started" +%s 2>/dev/null || echo 0); '
        f"unit=$(stat -c %Y {unit} 2>/dev/null || echo 0); "
        f'[ "$unit" -le $((started + 5)) ] && exit 0; '
        f'echo "the unit was written after {node} started, so the proxy is still serving the topology '
        f'in its own velocity.toml; this deploy does not restart a live proxy — check who is online, '
        f'then run: systemctl --user restart {node}.service"; exit 1'
    ),
)

# The timer ships at both system and user level; the user one is what matches rootless quadlets.
server.shell(
    name="Enable podman-auto-update.timer (user unit)",
    commands="systemctl --user enable --now podman-auto-update.timer",
)

# No plugin check on this node: `velocity` declares `"plugins": []` in containers/images.json,
# so verify-plugins.py would have an empty declared set and nothing it could say about it.

# The bind port is what the design hangs on: the Omada forward and every client assume 24587,
# while the proxy's own default config says 25565 — a proxy that ignored the converge would
# look healthy and listen somewhere nobody sends traffic. Retried because Velocity binds only
# after it has read and converged its config.
server.shell(name=f"Create {render_quadlet.FLEET_LIB}", commands=f"mkdir -p {render_quadlet.FLEET_LIB}", _sudo=True)
_push(
    name=f"Install mc-ping.py ({node})",
    text=(REPO / "scripts" / "mc-ping.py").read_text(),
    dest=f"{render_quadlet.FLEET_LIB}/mc-ping.py",
    sudo=True,
)
server.shell(
    name=f"{ip}:{port} answers a Minecraft status ping",
    commands=(
        f"for i in 1 2 3 4 5 6 7 8 9 10 11 12; do "
        f"python3 {render_quadlet.FLEET_LIB}/mc-ping.py {ip} {port} && exit 0; "
        f"sleep 5; done; "
        f"echo '{ip}:{port} did not answer within 60s — velocity.toml bind and the unit are:'; "
        f"grep -E '^bind' {data_dir}/velocity.toml; "
        f"systemctl --user status {node}.service --no-pager || true; exit 1"
    ),
    _timeout=180,
)
