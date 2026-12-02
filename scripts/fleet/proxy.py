"""The fleet's Velocity topology, read out of configs/pins.env.

The whole module is pins-on-purpose: the proxy's address, the backend port and the list of
proxied nodes are the same values scripts/fleet/30-create-proxy.sh and tasks/gameserver.py
act on, so they cannot disagree. The forwarding secret is deliberately *not* a pin — it is
generated once on the proxy and only ever moved around by path, never by value.
"""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# scripts/ holds plain scripts, not a package; import pin the way the tasks import render_quadlet.
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nodes  # noqa: E402
import render_quadlet  # noqa: E402

PROXY_NAME = "velocity"
PROXY_DATA_DIR = "/srv/velocity/data"
PROXY_SECRET_FILE = PROXY_DATA_DIR + "/forwarding.secret"

# The backends are the fleet, in the order scripts/fleet/nodes.py lists it: `try` picks the first
# entry, and the [servers] body is written in it. Derived rather than restated, so a node cannot exist
# in the fleet and be missing from the proxy (which would make it unreachable to players, silently).
NODES = nodes.node_names()


def proxy_bind() -> str:
    return f"{render_quadlet.pin('PROXY_BIND')}:{render_quadlet.pin('PROXY_PORT')}"


def proxy_servers() -> list[tuple[str, str]]:
    """`velocity.toml`'s [servers] body: a name for the player, an `ip:port` for the proxy."""
    port = render_quadlet.pin("BACKEND_PORT")
    return [(n, f"{render_quadlet.pin('IP_' + n.upper())}:{port}") for n in NODES]


def proxy_try() -> str:
    """Where a player lands. With no routing plugin this is the only entry point, so a name
    that is not in [servers] means the proxy refuses everyone."""
    name = render_quadlet.pin("PROXY_TRY")
    if name not in [n for n, _ in proxy_servers()]:
        raise SystemExit(
            f"PROXY_TRY={name} names no server in [servers] "
            f"({', '.join(n for n, _ in proxy_servers())}); every join would be refused"
        )
    return name


def proxy_nodes() -> list[str]:
    """Who sits behind the proxy. Empty is a real answer: no node is proxied, and a deploy
    changes nothing about them."""
    return render_quadlet.pin("PROXY_NODES").split()


def proxy_online_mode() -> str:
    """One value, two files: velocity.toml's `online-mode`, and each backend's
    `proxies.velocity.online-mode`, which the forwarding doc says mirrors velocity's."""
    return render_quadlet.pin("PROXY_ONLINE_MODE")


def ensure_secret_cmd() -> str:
    """Create the forwarding secret when absent, and never print it.

    `umask 077` before the write, not `chmod` after it: `openssl rand > file` creates the
    file with the current umask, so a later chmod leaves a window in which it is readable.
    """
    return (
        f"[ -f {PROXY_SECRET_FILE} ] || "
        f"{{ umask 077; openssl rand -hex 16 > {PROXY_SECRET_FILE}; }}; "
        f"chmod 600 {PROXY_SECRET_FILE}"
    )


def fetch_secret(ip: str, run=subprocess.run) -> str:
    """The proxy's secret, over ssh — fetched, never duplicated into the repo.

    `run` is a parameter so the failure paths are testable without a network.
    """
    result = run(
        # `podman unshare` because the file is owned by the container's uid 1000 (mode 0600):
        # host user `core` cannot read it, and loosening the mode to make the read easy would
        # put the secret where any local user can read it.
        ["ssh", "-o", "BatchMode=yes", f"core@{ip}", f"podman unshare cat {PROXY_SECRET_FILE}"],
        capture_output=True,
        text=True,
    )
    secret = result.stdout.strip()
    if result.returncode != 0 or not secret:
        raise SystemExit(
            f"cannot read {PROXY_SECRET_FILE} from core@{ip} (configs/pins.env IP_VELOCITY). "
            "Deploy the proxy first (uv run pyinfra inventory/hosts.py --limit velocity "
            "tasks/proxy.py creates the secret), or remove this node from PROXY_NODES — a "
            "backend with online-mode=false and no secret is an open door to impostors."
        )
    return secret
