"""The fleet's node table: a node names a *server type*, and the type names the image and its limits.

Two levels on purpose. `nodes.py` says what runs where; `containers/images.json` says what is in the
image; `configs/pins.env` says where it lives (VMID, IP, channel). A node is therefore never
associated with an image directly: `lobby` and `survival` are the same type, get the same image and the
same limits, and neither name appears in `containers/` at all. Adding a second server of a type the
fleet already runs is one line in `NODE_TYPES`.

Node order is load-bearing, not cosmetic: `scripts/fleet/proxy.py` writes Velocity's `[servers]` body in
this order, and `lobby` — first — is the server a player lands on.
"""
from typing import NamedTuple


# Where the fleet's images live. The deploys and the proof rig read it from here so they cannot
# point at different repositories while claiming to follow the same channel.
REGISTRY = "ghcr.io/jcpowermac/pumpkin-fleet"


class ServerType(NamedTuple):
    """`memory` is the podman `--memory` limit, `java_memory` the `JAVA_MEMORY` the entrypoint gives the
    JVM. Both travel with the type, because what a server needs is a property of the software, not of
    the VM it happens to run on."""

    image: str
    memory: str
    java_memory: str


SERVER_TYPES = {
    "fabric": ServerType("fabric", "3g", "2G"),
    "neoforge": ServerType("neoforge", "6g", "4G"),
    "papermc": ServerType("papermc", "4g", "2G"),
}

# Name a type, never an image. Ordered: this is the proxy's backend order (see the module docstring).
NODE_TYPES = {
    "lobby": "fabric",
    "knighted": "papermc",
    "survival": "fabric",
    "neoforge": "neoforge",
}


def node_names() -> tuple[str, ...]:
    return tuple(NODE_TYPES)


def _known(node: str) -> str:
    if node not in NODE_TYPES:
        raise KeyError(f"{node!r} is not a fleet node (this fleet: {', '.join(node_names())})")
    return node


def type_for(node: str) -> str:
    """The server type of a node. Raises rather than defaulting: a typo here would silently deploy
    nothing, or the wrong thing, onto a VM."""
    return NODE_TYPES[_known(node)]


def limits_for(node: str) -> ServerType:
    """The container limits that node's server type needs."""
    return SERVER_TYPES[type_for(node)]
